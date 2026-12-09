from __future__ import annotations

import json
import re
import traceback
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from sklearn.model_selection import GroupShuffleSplit, train_test_split

from . import db
from .analysis_modules import (
    bootstrap_cox_hazard_ratios, lifelines_cox_hazard_ratios, cohort_descriptives,
    clinical_exposure_risk_summary, dose_response_summary, joint_exposure_summary,
    kaplan_meier_group_curves, multidimensional_profile, partial_dependence_surface,
    paired_c_index_comparisons, propensity_score_survival_match,
    permutation_c_index_importance, shap_relative_importance_bootstrap,
    subgroup_survival_summary,
)
from .catalog_schema import FLAGS as CATALOG_FLAGS
from .data import read_dataset
from .preprocessing import SurvivalPreprocessor, apply_row_preprocessing
from .settings import N_JOBS, RUNS


def _json_safe(value, path: str = "$", non_finite_paths: list[str] | None = None):
    """Convert result values to strict JSON types and mark undefined numbers null."""
    if non_finite_paths is None:
        non_finite_paths = []
    if isinstance(value, dict):
        return {str(key): _json_safe(item, f"{path}.{key}", non_finite_paths)
                for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item, f"{path}[{index}]", non_finite_paths)
                for index, item in enumerate(value)]
    if isinstance(value, np.generic):
        return _json_safe(value.item(), path, non_finite_paths)
    if value is pd.NA or value is pd.NaT:
        non_finite_paths.append(path)
        return None
    if isinstance(value, float) and not np.isfinite(value):
        non_finite_paths.append(path)
        return None
    if isinstance(value, (pd.Timestamp, pd.Timedelta)):
        return value.isoformat()
    return value


def _split_indices(event: pd.Series, test_size: float, seed: int,
                   subject_ids: pd.Series | None = None) -> tuple[np.ndarray, np.ndarray, bool]:
    """Keep repeated rows for the same subject on one side of the split."""
    rows = np.arange(len(event))
    stratify = event if event.value_counts().min() >= 2 else None
    if subject_ids is None:
        train, test = train_test_split(rows, test_size=test_size, random_state=seed, stratify=stratify)
        return train, test, False

    ids = subject_ids.reset_index(drop=True).astype("string")
    groups = ids.astype(object).to_numpy()
    for index, value in enumerate(groups):
        if pd.isna(value):
            groups[index] = f"__missing_subject_row_{index}"
    if len(pd.unique(groups)) < 2:
        raise ValueError("Lo split per soggetto richiede almeno due ID distinti.")

    splitter = GroupShuffleSplit(n_splits=40, test_size=test_size, random_state=seed)
    event_values = event.to_numpy(dtype=int)
    prevalence = float(event_values.mean())
    candidates = []
    for train, test in splitter.split(rows, event_values, groups):
        test_rate = float(event_values[test].mean()) if len(test) else 0.0
        train_rate = float(event_values[train].mean()) if len(train) else 0.0
        score = (abs(len(test) / len(rows) - test_size)
                 + abs(test_rate - prevalence) + 0.25 * abs(train_rate - prevalence))
        valid_classes = (np.unique(event_values[train]).size == 2
                         and np.unique(event_values[test]).size == 2)
        candidates.append((not valid_classes, score, train, test))
    if not candidates:
        raise ValueError("Impossibile dividere i soggetti in training e test.")
    _, _, train, test = min(candidates, key=lambda item: (item[0], item[1]))
    if set(groups[train]) & set(groups[test]):
        raise RuntimeError("Lo split per soggetto ha separato righe dello stesso ID.")
    return train, test, True


class XGBSurvivalWrapper:
    """Adapter for the XGBoost Cox objective used by the SMC analyses."""

    def __init__(self, seed: int, params: dict | None = None):
        from xgboost import XGBRegressor
        params = params or {}
        self.model = XGBRegressor(objective="survival:cox", n_estimators=250,
            learning_rate=0.05, max_depth=5, min_child_weight=2,
            subsample=0.8, colsample_bytree=0.8, tree_method="hist",
            n_jobs=N_JOBS, random_state=seed, eval_metric="cox-nloglik")
        self.model.set_params(**{key: params[key] for key in (
            "n_estimators", "learning_rate", "max_depth", "min_child_weight", "subsample", "colsample_bytree"
        ) if key in params})

    def fit(self, X, y):
        target = np.where(y["event"], y["time"], -y["time"])
        self.model.fit(X, target)
        # XGBoost's Cox objective returns the log-risk (raw margin). The Breslow
        # baseline is estimated on exp(log-risk), not on the margin itself.
        risk = np.exp(np.clip(np.asarray(self.model.predict(X), dtype=float), -30, 30))
        duration = np.asarray(y["time"], dtype=float)
        event = np.asarray(y["event"], dtype=bool)
        self.baseline_times_ = np.unique(duration[event])
        increments = []
        for time in self.baseline_times_:
            deaths = int(np.sum(event & (duration == time)))
            risk_sum = float(risk[duration >= time].sum())
            increments.append(deaths / risk_sum if risk_sum > 0 else 0.0)
        self.baseline_cumulative_hazard_ = np.cumsum(increments, dtype=float)
        return self

    def predict(self, X):
        return self.model.predict(X)

    def predict_survival_probability(self, X, times):
        baseline = np.interp(times, self.baseline_times_, self.baseline_cumulative_hazard_,
                             left=0.0, right=self.baseline_cumulative_hazard_[-1])
        risk = np.exp(np.clip(np.asarray(self.model.predict(X), dtype=float), -30, 30))
        return np.exp(-risk[:, None] * baseline[None, :])


class SurvivalSVMScoreWrapper:
    """Score-only adapter for FastSurvivalSVM (no survival probabilities)."""

    def __init__(self, seed: int, params: dict | None = None):
        from sksurv.svm import FastSurvivalSVM
        params = params or {}
        self.model = FastSurvivalSVM(
            max_iter=int(params.get("max_iter", 1000)),
            tol=float(params.get("tol", 1e-5)),
            random_state=seed,
        )

    def fit(self, X, y):
        self.model.fit(X, y)
        return self

    def predict(self, X):
        return self.model.predict(X)


def _make_model(name: str, seed: int, params: dict | None = None):
    params = params or {}
    if name == "XGBoost Cox":
        return XGBSurvivalWrapper(seed, params)
    if name == "Survival SVM":
        return SurvivalSVMScoreWrapper(seed, params)
    from sksurv.ensemble import RandomSurvivalForest
    from sksurv.linear_model import CoxPHSurvivalAnalysis
    if name == "Random Survival Forest":
        return RandomSurvivalForest(n_estimators=params.get("n_estimators", 150),
            min_samples_split=params.get("min_samples_split", 10),
            min_samples_leaf=params.get("min_samples_leaf", 15),
            n_jobs=N_JOBS, random_state=seed)
    if name == "Cox PH":
        return CoxPHSurvivalAnalysis(alpha=params.get("alpha", 0.01))
    raise ValueError(f"Modello non riconosciuto: {name}")


def _apply_reference_feature_transforms(frame: pd.DataFrame, selected_features: list[str],
                                        cfg: dict) -> tuple[list[str], dict]:
    """Apply only declarative transforms attached to an explicitly selected paper preset."""
    model_features = list(selected_features)
    audit = {"excluded_by_preset_patterns": [], "transforms": []}
    for pattern in cfg.get("reference_feature_exclude_patterns", []):
        removed = [column for column in model_features if re.search(str(pattern), str(column), flags=re.I)]
        if removed:
            model_features = [column for column in model_features if column not in set(removed)]
            audit["excluded_by_preset_patterns"].extend(removed)

    casefolded = {str(column).casefold(): str(column) for column in frame.columns}
    for spec in cfg.get("reference_feature_transforms", []):
        if spec.get("kind") != "quantile_score_dummies":
            raise ValueError(f"Trasformazione preset non supportata: {spec.get('kind')}.")
        source = next((casefolded.get(str(candidate).casefold())
                       for candidate in spec.get("source_candidates", [])
                       if casefolded.get(str(candidate).casefold())), None)
        item = {"kind": spec["kind"], "source_column": source,
                "score_name": str(spec.get("score_name", "SES_Score"))}
        if source is None:
            item["status"] = "source_column_not_found"
            audit["transforms"].append(item)
            continue
        if spec.get("source_must_be_selected", True) and source not in model_features:
            item["status"] = "source_column_not_selected"
            audit["transforms"].append(item)
            continue

        values = pd.to_numeric(frame[source], errors="coerce")
        missing = int(values.isna().sum())
        if missing:
            raise ValueError(
                f"Il preset richiede valori completi in {source} per derivare "
                f"{item['score_name']}; trovati {missing} valori mancanti.")
        score_labels = [int(value) for value in spec.get("score_labels", [1, 2, 3])]
        quantiles = int(spec.get("quantiles", len(score_labels)))
        if quantiles != len(score_labels) or quantiles < 2:
            raise ValueError("Le classi SES del preset non corrispondono ai quantili configurati.")
        ranked = values.rank(method=str(spec.get("rank_method", "first")))
        score = pd.qcut(ranked, q=quantiles, labels=score_labels).astype(int)
        frame[item["score_name"]] = score
        class_labels = list(spec.get("category_labels", ["Low", "Middle", "High"]))
        if len(class_labels) != len(score_labels):
            raise ValueError("Le etichette delle classi SES non corrispondono ai punteggi.")
        class_map = dict(zip(score_labels, class_labels))
        class_column = f"__{item['score_name']}_class__"
        frame[class_column] = score.map(class_map)
        prefix = str(spec.get("category_prefix", "SES"))
        dummies = pd.get_dummies(frame[class_column], prefix=prefix).astype(int)
        frame.drop(columns=[class_column], inplace=True)
        for column in dummies.columns:
            frame[column] = dummies[column]

        excluded_sources = []
        source_position = model_features.index(source) if source in model_features else None
        if spec.get("drop_source_from_model", True) and source_position is not None:
            model_features.remove(source)
            excluded_sources.append(source)
        derived_features = [item["score_name"], *list(dummies.columns)]
        model_features = [column for column in model_features if column not in derived_features]
        if source_position is None:
            model_features.extend(derived_features)
        else:
            insert_at = min(source_position, len(model_features))
            model_features[insert_at:insert_at] = derived_features
        item.update({"status": "applied", "rank_method": spec.get("rank_method", "first"),
                     "quantiles": quantiles, "rows": int(len(frame)),
                     "derived_features": derived_features,
                     "removed_source_from_model": excluded_sources})
        audit["transforms"].append(item)

    audit["excluded_by_preset_patterns"] = list(dict.fromkeys(audit["excluded_by_preset_patterns"]))
    audit["effective_model_features"] = list(dict.fromkeys(model_features))
    return list(dict.fromkeys(model_features)), audit


def _as_survival(event: pd.Series, duration: pd.Series) -> np.ndarray:
    from sksurv.util import Surv
    return Surv.from_arrays(event=event.astype(bool).to_numpy(), time=duration.astype(float).to_numpy())


def _encode_split(train: pd.DataFrame, test: pd.DataFrame, config: dict) -> tuple[pd.DataFrame, pd.DataFrame, SurvivalPreprocessor]:
    preprocessor = SurvivalPreprocessor(
        numeric_imputation=config.get("numeric_imputation", "none"),
        categorical_imputation=config.get("categorical_imputation", "none"),
        numeric_constant=config.get("numeric_constant", 0.0),
        categorical_constant=config.get("categorical_constant", "__missing__"),
        categorical_encoding=config.get("categorical_encoding", "none"),
        scaling=config.get("scaling", "none"),
        column_rules=config.get("column_rules"),
    )
    xtr = preprocessor.fit_transform(train)
    xte = preprocessor.transform(test)
    return xtr, xte, preprocessor


def _cindex(event: np.ndarray, duration: np.ndarray, risk: np.ndarray) -> float:
    from sksurv.metrics import concordance_index_censored
    return float(concordance_index_censored(event.astype(bool), duration.astype(float), risk.astype(float))[0])


def _survival_matrix(model, X: pd.DataFrame, times: np.ndarray) -> np.ndarray:
    times = np.atleast_1d(np.asarray(times, dtype=float))
    expected_shape = (len(X), len(times))
    if hasattr(model, "predict_survival_probability"):
        matrix = np.asarray(model.predict_survival_probability(X, times), dtype=float)
    else:
        functions = model.predict_survival_function(X)
        # Some scikit-survival step functions return a scalar when evaluated at
        # one time point. Promote every row to 1D before stacking so the shared
        # API always returns (subjects, horizons).
        rows = [np.atleast_1d(np.asarray(function(times), dtype=float)) for function in functions]
        matrix = np.vstack(rows) if rows else np.empty(expected_shape, dtype=float)

    if matrix.shape != expected_shape:
        if matrix.size == expected_shape[0] * expected_shape[1]:
            matrix = matrix.reshape(expected_shape)
        elif matrix.T.shape == expected_shape:
            matrix = matrix.T
        else:
            raise ValueError(
                "La predizione survival ha forma inattesa: "
                f"{matrix.shape}; attesa {expected_shape}."
            )
    return matrix


def _predict_survival_risk_at(model, X: pd.DataFrame, horizon: float,
                              batch_size: int = 2000) -> np.ndarray:
    parts = []
    for start in range(0, len(X), batch_size):
        chunk = X.iloc[start:start + batch_size]
        survival = _survival_matrix(model, chunk, np.asarray([horizon], dtype=float))[:, 0]
        parts.append(1.0 - np.clip(survival, 0.0, 1.0))
    return np.concatenate(parts) if parts else np.empty(0, dtype=float)


def _fit_ipcw_isotonic_calibrator(train_risk: np.ndarray, y_train: np.ndarray,
                                  horizon: float):
    """Fit an isotonic horizon-risk map on training rows with IPCW labels.

    Events by the horizon are positive; observed follow-up beyond the horizon
    is negative; censoring before the horizon is unknown and excluded. Weights
    use the reverse Kaplan–Meier estimate of censoring survival.
    """
    from sklearn.isotonic import IsotonicRegression
    from sksurv.nonparametric import kaplan_meier_estimator

    train_risk = np.asarray(train_risk, dtype=float).reshape(-1)
    event = np.asarray(y_train["event"], dtype=bool)
    duration = np.asarray(y_train["time"], dtype=float)
    if len(train_risk) != len(event) or len(duration) != len(event):
        raise ValueError("Rischio e target del training hanno lunghezze diverse.")
    censor_times, censor_survival = kaplan_meier_estimator(~event, duration)

    def censor_prob(time: float, side: str) -> float:
        index = int(np.searchsorted(censor_times, time, side=side) - 1)
        return 1.0 if index < 0 else float(censor_survival[index])

    case = event & (duration <= horizon)
    control = duration > horizon
    observed = case | control
    target = case[observed].astype(int)
    selected_risk = train_risk[observed]
    weights = np.asarray([
        1.0 / max(censor_prob(float(time), "left"), 1e-6) if is_case
        else 1.0 / max(censor_prob(float(horizon), "right"), 1e-6)
        for time, is_case in zip(duration[observed], case[observed])
    ], dtype=float)
    valid = np.isfinite(selected_risk) & np.isfinite(weights) & (weights > 0)
    selected_risk, target, weights = selected_risk[valid], target[valid], weights[valid]
    if len(selected_risk) < 20 or np.unique(target).size < 2:
        return None, {"fit_rows": int(len(selected_risk)), "fit_events_by_horizon": int(target.sum()),
                      "status": "insufficient_known_training_outcomes"}
    calibrator = IsotonicRegression(y_min=0.0, y_max=1.0, out_of_bounds="clip", increasing=True)
    calibrator.fit(selected_risk, target, sample_weight=weights)
    return calibrator, {"fit_rows": int(len(selected_risk)), "fit_events_by_horizon": int(target.sum()),
                        "status": "fit_on_training_with_ipcw", "weighting": "reverse_kaplan_meier_ipcw"}


def _brier_and_calibration(model, X_train: pd.DataFrame, X_test: pd.DataFrame,
                           y_train: np.ndarray, y_test: np.ndarray, horizons: list[float],
                           model_name: str, landmark: int, calibration_bins: int = 5,
                           isotonic_horizon: float | None = None
                           ) -> tuple[list[dict], list[dict], list[dict]]:
    from sksurv.metrics import brier_score
    from sksurv.nonparametric import kaplan_meier_estimator

    train_times = np.asarray(y_train["time"], dtype=float)
    test_times = np.asarray(y_test["time"], dtype=float)
    valid_horizons = np.asarray([float(t) for t in horizons
                                 if float(t) >= float(test_times.min())
                                 and float(t) < float(test_times.max())
                                 and float(t) < float(train_times.max())], dtype=float)
    if not len(valid_horizons):
        return [], [], []
    survival = np.clip(_survival_matrix(model, X_test, valid_horizons), 0.0, 1.0)
    times, scores = brier_score(y_train, y_test, survival, valid_horizons)
    brier_rows = [{"model": model_name, "landmark": int(landmark), "horizon": float(time),
                   "brier_score": float(score), "n_test": int(len(y_test))}
                  for time, score in zip(times, scores)]

    event = np.asarray(y_test["event"], dtype=bool)
    calibration_rows, distribution_rows = [], []
    for horizon_index, horizon in enumerate(valid_horizons):
        raw_risk = np.clip(1.0 - survival[:, horizon_index], 0.0, 1.0)
        series = [("raw", raw_risk)]
        if isotonic_horizon is not None and np.isclose(float(horizon), float(isotonic_horizon)):
            train_risk = _predict_survival_risk_at(model, X_train, float(horizon))
            calibrator, calibration_meta = _fit_ipcw_isotonic_calibrator(train_risk, y_train, float(horizon))
            if calibrator is not None:
                calibrated_risk = np.clip(calibrator.predict(raw_risk), 0.0, 1.0)
                series.append(("isotonic_train_ipcw", calibrated_risk))
                edges = np.linspace(0.0, 1.0, 26)
                for label, values in series:
                    counts, bin_edges = np.histogram(values, bins=edges)
                    for bin_no, (count, low, high) in enumerate(zip(counts, bin_edges[:-1], bin_edges[1:])):
                        distribution_rows.append({"model": model_name, "landmark": int(landmark),
                            "horizon": float(horizon), "series": label, "bin": int(bin_no + 1),
                            "bin_low": float(low), "bin_high": float(high), "count": int(count),
                            "n_test": int(len(values))})
            else:
                calibration_meta = {**calibration_meta, "status": "not_applied"}
        else:
            calibration_meta = None

        for label, predicted_risk in series:
            bin_count = min(int(calibration_bins), max(2, len(predicted_risk) // 10))
            bins = pd.qcut(pd.Series(predicted_risk), q=bin_count, labels=False, duplicates="drop")
            for group_no in sorted(bins.dropna().unique()):
                selected = np.asarray(bins == group_no)
                km_times, km_survival = kaplan_meier_estimator(event[selected], test_times[selected])
                km_index = int(np.searchsorted(km_times, horizon, side="right") - 1)
                observed_survival = float(km_survival[km_index]) if km_index >= 0 else 1.0
                calibration_rows.append({"model": model_name, "landmark": int(landmark),
                    "horizon": float(horizon), "calibration_series": label,
                    "risk_bin": int(group_no) + 1, "n": int(selected.sum()),
                    "predicted_risk": float(predicted_risk[selected].mean()),
                    "observed_risk_km": float(1.0 - observed_survival),
                    "calibration_method": "isotonic training fit with IPCW" if label == "isotonic_train_ipcw" else "raw risk",
                    "calibration_fit_partition": "training" if label == "isotonic_train_ipcw" else None,
                    "calibration_fit_rows": calibration_meta.get("fit_rows") if label == "isotonic_train_ipcw" and calibration_meta else None})
    return brier_rows, calibration_rows, distribution_rows


def _integrated_brier_score(y_train: np.ndarray, y_test: np.ndarray,
                            survival: np.ndarray, horizons: list[float],
                            model_name: str, landmark: int) -> dict | None:
    from sksurv.metrics import integrated_brier_score

    if len(horizons) < 2:
        return None
    try:
        score = integrated_brier_score(y_train, y_test, survival, np.asarray(horizons, dtype=float))
    except (ValueError, IndexError):
        return None
    return {"model": model_name, "landmark": int(landmark),
            "integrated_brier_score": float(score), "horizon_min": float(min(horizons)),
            "horizon_max": float(max(horizons)), "n_test": int(len(y_test))}


def _time_dependent_auc(risk: np.ndarray, y_train: np.ndarray, y_test: np.ndarray,
                        horizons: list[float], model_name: str, landmark: int) -> list[dict]:
    from sksurv.metrics import cumulative_dynamic_auc

    train_times = np.asarray(y_train["time"], dtype=float)
    test_times = np.asarray(y_test["time"], dtype=float)
    valid = np.asarray([float(time) for time in horizons
                        if float(time) >= float(test_times.min())
                        and float(time) < float(test_times.max())
                        and float(time) < float(train_times.max())], dtype=float)
    if not len(valid):
        return []
    auc, mean_auc = cumulative_dynamic_auc(y_train, y_test, np.asarray(risk, dtype=float), valid)
    rows = [{"model": model_name, "landmark": int(landmark), "horizon": float(time),
             "auc": float(value), "mean_auc": float(mean_auc), "n_test": int(len(y_test))}
            for time, value in zip(valid, auc)]
    return rows


def _bootstrap_scores(event: np.ndarray, duration: np.ndarray, risk: np.ndarray,
                      reps: int, seed: int) -> list[float]:
    rng = np.random.default_rng(seed)
    n = len(event)
    scores = []
    for _ in range(reps):
        ix = rng.integers(0, n, n)
        try:
            scores.append(_cindex(event[ix], duration[ix], risk[ix]))
        except (ValueError, ZeroDivisionError):
            continue
    if len(scores) < max(10, reps // 5):
        return []
    return [float(score) for score in scores]


def _bootstrap_ci(event: np.ndarray, duration: np.ndarray, risk: np.ndarray, reps: int, seed: int) -> tuple[float, float]:
    scores = _bootstrap_scores(event, duration, risk, reps, seed)
    if not scores:
        return float("nan"), float("nan")
    return tuple(float(x) for x in np.quantile(scores, [0.025, 0.975]))


def _feature_importance(model, X: pd.DataFrame, name: str, out_dir: Path, key: str,
                        use_shap: bool = True, group_values: pd.Series | None = None,
                        group_column: str | None = None, top_k: int = 25,
                        importance_enabled: bool = True, included_features: list[str] | None = None,
                        excluded_features: list[str] | None = None, shap_top_k: int = 20,
                        shap_features: list[str] | None = None, dependence_feature: str | None = None,
                        color_feature: str | None = None, group_features: list[str] | None = None,
                        group_levels: list[str] | None = None, group_excluded_levels: list[str] | None = None,
                        group_top_k: int = 20) -> dict | None:
    values = None
    source = ""
    if name == "XGBoost Cox":
        if use_shap:
            try:
                import shap
                inner = model.model
                sample = X.sample(n=min(250, len(X)), random_state=42)
                explainer = shap.TreeExplainer(inner)
                shap_values = explainer.shap_values(sample, check_additivity=False)
                values = np.abs(np.asarray(shap_values)).mean(axis=0)
                source = "SHAP |media|"
            except Exception:
                values = None
        if values is None:
            booster = getattr(getattr(model, "model", None), "get_booster", lambda: None)()
            if booster is None:
                return None
            raw = booster.get_score(importance_type="gain")
            names = list(getattr(booster, "feature_names", None) or X.columns)
            values = np.array([raw.get(str(name), raw.get(f"f{i}", 0.0)) for i, name in enumerate(names)])
            source = "gain XGBoost (SHAP disattivato)" if not use_shap else "gain XGBoost (fallback; SHAP non disponibile)"
    elif name == "Cox PH":
        coef = np.asarray(getattr(model, "coef_", []))
        if len(coef) == X.shape[1]:
            values = np.abs(coef)
            source = "|coefficiente Cox|"
    if values is None or len(values) != len(X.columns):
        return None
    def matches(encoded_name: str, requested: list[str] | None) -> bool:
        return any(encoded_name == raw or encoded_name.startswith(f"{raw}=") or encoded_name.startswith(f"{raw}_")
                   for raw in (requested or []))

    excluded = excluded_features or []
    indices = [int(i) for i in np.argsort(values)[::-1]
               if (not included_features or matches(str(X.columns[i]), included_features))
               and not matches(str(X.columns[i]), excluded)]
    order = indices[:max(1, min(1000, int(top_k)))]
    rows = [{"feature": str(X.columns[i]), "importance": float(values[i]), "source": source} for i in order]
    image_path = table_path = None
    if importance_enabled:
        table = pd.DataFrame(rows)
        table_path, image_path = f"importance_{key}.csv", f"importance_{key}.png"
        table.to_csv(out_dir / table_path, index=False)
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        fig, ax = plt.subplots(figsize=(9, max(4, len(rows) * .28)))
        view = table.iloc[::-1]
        ax.barh(view["feature"], view["importance"], color="#20a994")
        ax.set_title(source)
        ax.set_xlabel("Importanza media")
        fig.tight_layout()
        fig.savefig(out_dir / image_path, dpi=140, bbox_inches="tight")
        plt.close(fig)
    additional_figures = []
    shap_by_group_rows = []
    if name == "XGBoost Cox" and use_shap and "shap_values" in locals():
        try:
            shap_array = np.asarray(shap_values, dtype=float)
            if shap_array.ndim == 3:
                shap_array = shap_array[..., 0]
            sample = sample.loc[:, X.columns]
            if group_values is not None and group_column:
                labels = group_values.reindex(sample.index)
                if pd.api.types.is_numeric_dtype(labels) and labels.nunique(dropna=True) > 12:
                    labels = pd.qcut(labels, q=3, duplicates="drop").astype("string")
                labels = labels.astype("string").fillna("__missing__").astype(str)
                group_importance = np.abs(shap_array).mean(axis=0)
                group_order = [int(i) for i in np.argsort(group_importance)[::-1]
                               if not group_features or matches(str(X.columns[i]), group_features)]
                top_group_features = group_order[:max(1, min(1000, int(group_top_k)))]
                allowed_levels = set(group_levels or [])
                excluded_levels = set(group_excluded_levels or [])
                for group in sorted(labels.unique()):
                    if (allowed_levels and group not in allowed_levels) or group in excluded_levels:
                        continue
                    selected = (labels == group).to_numpy()
                    if int(selected.sum()) < 10:
                        continue
                    group_importance = np.abs(shap_array[selected]).mean(axis=0)
                    for feature_idx in top_group_features:
                        shap_by_group_rows.append({"group_column": group_column, "group": group,
                            "feature": str(X.columns[feature_idx]),
                            "mean_abs_shap": float(group_importance[feature_idx]),
                            "n": int(selected.sum())})
            shap_cache = out_dir / "shap_cache" / f"{key}_n250.joblib"
            shap_cache.parent.mkdir(parents=True, exist_ok=True)
            joblib.dump({"features": list(sample.columns), "values": sample.to_numpy(dtype=float),
                         "shap": shap_array}, shap_cache, compress=3)
            import matplotlib.pyplot as plt
            # A compact SHAP summary plot generated without SHAP's global plotting state.
            shap_importance = np.abs(shap_array).mean(axis=0)
            shap_order = [int(i) for i in np.argsort(shap_importance)[::-1]
                          if not shap_features or matches(str(X.columns[i]), shap_features)]
            top_indices = shap_order[:max(1, min(int(shap_top_k), len(shap_order)))]
            if not top_indices:
                top_indices = list(np.argsort(shap_importance)[::-1][:min(1, len(X.columns))])
            fig, ax = plt.subplots(figsize=(9, max(4, len(top_indices) * .3)))
            color_idx = next((i for i, col in enumerate(X.columns) if color_feature and
                              (str(col) == color_feature or str(col).startswith(f"{color_feature}=") or str(col).startswith(f"{color_feature}_"))), None)
            for row_no, feature_idx in enumerate(top_indices):
                feature_values = pd.to_numeric(sample.iloc[:, feature_idx], errors="coerce").to_numpy()
                shap_feature = shap_array[:, feature_idx]
                if not np.isfinite(feature_values).all():
                    feature_values = pd.Series(sample.iloc[:, feature_idx]).astype("category").cat.codes.to_numpy()
                point_color = feature_values
                color_label = str(X.columns[feature_idx])
                if color_idx is not None:
                    point_color = pd.to_numeric(sample.iloc[:, color_idx], errors="coerce").to_numpy()
                    if not np.isfinite(point_color).all():
                        point_color = pd.Series(sample.iloc[:, color_idx]).astype("category").cat.codes.to_numpy()
                    color_label = str(X.columns[color_idx])
                spread = np.random.default_rng(42 + feature_idx).uniform(-.23, .23, len(shap_feature))
                scatter = ax.scatter(shap_feature, row_no + spread, c=point_color, cmap="coolwarm",
                                     s=9, alpha=.58, linewidths=0)
            ax.axvline(0, color="#82939e", linestyle="--", linewidth=1)
            ax.set_yticks(np.arange(len(top_indices)), [str(X.columns[i]) for i in top_indices])
            ax.invert_yaxis(); ax.set_xlabel("Valore SHAP (impatto sul log-risk)")
            ax.set_title("Riepilogo SHAP · test set")
            fig.colorbar(scatter, ax=ax, label=f"{color_label} (basso → alto)", shrink=.8)
            fig.tight_layout()
            summary_name = f"shap_summary_{key}.png"
            fig.savefig(out_dir / summary_name, dpi=140, bbox_inches="tight"); plt.close(fig)
            additional_figures.append({"name": "Riepilogo SHAP", "path": summary_name})

            # A configured dependence feature takes precedence over the default top features.
            configured_dependence = [i for i, col in enumerate(X.columns) if dependence_feature and
                (str(col) == dependence_feature or str(col).startswith(f"{dependence_feature}=") or str(col).startswith(f"{dependence_feature}_"))]
            dependence_indices = configured_dependence[:1] if configured_dependence else top_indices[:5]
            for feature_idx in dependence_indices:
                feature_name = str(X.columns[feature_idx])
                feature_values = pd.to_numeric(sample.iloc[:, feature_idx], errors="coerce").to_numpy()
                valid = np.isfinite(feature_values) & np.isfinite(shap_array[:, feature_idx])
                if valid.sum() < 10:
                    continue
                fig, ax = plt.subplots(figsize=(6.5, 4.5))
                ax.scatter(feature_values[valid], shap_array[valid, feature_idx], s=12,
                           alpha=.5, color="#20a994", linewidths=0)
                ax.axhline(0, color="#82939e", linestyle="--", linewidth=1)
                ax.set_xlabel(feature_name); ax.set_ylabel("Valore SHAP")
                ax.set_title(f"SHAP dependence · {feature_name}")
                fig.tight_layout()
                dep_name = f"shap_dependence_{key}_{feature_idx}.png"
                fig.savefig(out_dir / dep_name, dpi=140, bbox_inches="tight"); plt.close(fig)
                additional_figures.append({"name": f"SHAP dependence · {feature_name}", "path": dep_name})
        except Exception:
            # Keep the global importance result even if an optional diagnostic plot fails.
            pass
    return {"source": source, "features": rows, "image": image_path,
            "table": table_path, "additional_figures": additional_figures,
            "shap_by_group_rows": shap_by_group_rows}


def _write_brier_artifacts(results: dict, out_dir: Path) -> None:
    if not results["brier"]:
        return
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    brier = pd.DataFrame(results["brier"])
    brier.to_csv(out_dir / "brier_scores.csv", index=False)
    results["artifacts"].append({"name": "Brier score per orizzonte", "path": "brier_scores.csv", "type": "csv"})
    fig, ax = plt.subplots(figsize=(8, 4.5))
    for (model, landmark), group in brier.groupby(["model", "landmark"]):
        group = group.sort_values("horizon")
        ax.plot(group["horizon"], group["brier_score"], marker="o", label=f"{model} · T={landmark}")
    ax.set_xlabel("Orizzonte")
    ax.set_ylabel("Brier score (più basso è meglio)")
    ax.set_title("Errore predittivo survival")
    ax.legend(fontsize=8)
    fig.tight_layout()
    fig.savefig(out_dir / "brier_scores.png", dpi=140, bbox_inches="tight")
    plt.close(fig)
    results["artifacts"].append({"name": "Grafico Brier score", "path": "brier_scores.png", "type": "image"})

    if results.get("integrated_brier"):
        integrated = pd.DataFrame(results["integrated_brier"])
        integrated.to_csv(out_dir / "integrated_brier_scores.csv", index=False)
        results["artifacts"].append({"name": "Integrated Brier score", "path": "integrated_brier_scores.csv", "type": "csv"})

    if not results["calibration"]:
        return
    calibration = pd.DataFrame(results["calibration"])
    calibration.to_csv(out_dir / "calibration_points.csv", index=False)
    results["artifacts"].append({"name": "Punti di calibrazione Kaplan–Meier", "path": "calibration_points.csv", "type": "csv"})
    if results.get("calibration_distributions"):
        distributions = pd.DataFrame(results["calibration_distributions"])
        distributions.to_csv(out_dir / "calibration_risk_distributions.csv", index=False)
        results["artifacts"].append({"name": "Distribuzioni rischio raw/calibrato", "path": "calibration_risk_distributions.csv", "type": "csv"})
        fig, ax = plt.subplots(figsize=(8, 4.5))
        for (model, series), group in distributions.groupby(["model", "series"]):
            group = group.sort_values("bin_low")
            widths = group["bin_high"].to_numpy() - group["bin_low"].to_numpy()
            ax.bar(group["bin_low"], group["count"], width=widths, align="edge", alpha=.45,
                   label=f"{model} · {series}")
        ax.set_xlabel("Rischio predetto a 5 anni")
        ax.set_ylabel("Numero di soggetti test")
        ax.set_title("Distribuzione del rischio prima/dopo calibrazione")
        ax.legend(fontsize=7)
        fig.tight_layout()
        fig.savefig(out_dir / "calibration_risk_distributions.png", dpi=140, bbox_inches="tight")
        plt.close(fig)
        results["artifacts"].append({"name": "Distribuzione rischio raw/calibrato", "path": "calibration_risk_distributions.png", "type": "image"})
    figure_names = []
    for horizon, horizon_rows in calibration.groupby("horizon"):
        fig, ax = plt.subplots(figsize=(6, 5))
        ax.plot([0, 1], [0, 1], linestyle="--", color="#9aa8b0", label="Calibrazione ideale")
        group_columns = ["model", "landmark"]
        if "calibration_series" in horizon_rows:
            group_columns.append("calibration_series")
        for group_key, group in horizon_rows.groupby(group_columns):
            model, landmark = group_key[:2]
            series = group_key[2] if len(group_key) > 2 else "raw"
            group = group.sort_values("predicted_risk")
            ax.plot(group["predicted_risk"], group["observed_risk_km"], marker="o",
                    label=f"{model} · T={landmark} · {series}")
        ax.set_xlim(0, 1); ax.set_ylim(0, 1)
        ax.set_xlabel("Rischio medio predetto")
        ax.set_ylabel("Rischio osservato KM")
        ax.set_title(f"Calibrazione a {horizon:g}")
        ax.legend(fontsize=7)
        fig.tight_layout()
        figure_name = f"calibration_{horizon:g}.png"
        fig.savefig(out_dir / figure_name, dpi=140, bbox_inches="tight")
        plt.close(fig)
        figure_names.append(figure_name)
        results["artifacts"].append({"name": f"Calibrazione a {horizon:g}", "path": figure_name, "type": "image"})
    results["calibration_figures"] = figure_names


def _write_cindex_comparison_artifacts(rows: list[dict], out_dir: Path, results: dict) -> None:
    if not rows:
        return
    table = pd.DataFrame(rows)
    table.to_csv(out_dir / "model_comparisons.csv", index=False)
    results["artifacts"].append({"name": "Confronto appaiato dei modelli", "path": "model_comparisons.csv", "type": "csv"})
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    labels = [f"{row['model_a']} − {row['model_b']} · T={row['landmark']}" for row in rows]
    values = np.asarray([row["delta_c_index"] for row in rows], dtype=float)
    low = np.asarray([row["ci_low"] for row in rows], dtype=float)
    high = np.asarray([row["ci_high"] for row in rows], dtype=float)
    y = np.arange(len(rows))
    fig, ax = plt.subplots(figsize=(9, max(3.5, len(rows) * .38)))
    ax.errorbar(values, y, xerr=np.vstack([np.maximum(0, values - low), np.maximum(0, high - values)]),
                fmt="o", color="#159d8d", capsize=3)
    ax.axvline(0, color="#82939e", linestyle="--", linewidth=1)
    ax.set_yticks(y, labels)
    ax.invert_yaxis()
    ax.set_xlabel("Δ C-index (positivo: modello A migliore)")
    ax.set_title("Confronto appaiato con bootstrap percentile 95%")
    ax.grid(axis="x", linestyle=":", alpha=.5)
    fig.tight_layout()
    name = "model_comparisons.png"
    fig.savefig(out_dir / name, dpi=140, bbox_inches="tight")
    plt.close(fig)
    results["artifacts"].append({"name": "Grafico confronto modelli", "path": name, "type": "image"})


def _write_cox_hr_forest(rows: list[dict], out_dir: Path, results: dict) -> None:
    if not rows:
        return
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    frame = pd.DataFrame(rows).sort_values(["landmark", "hazard_ratio"])
    labels = [f"{row.feature} · T={row.landmark}" for row in frame.itertuples()]
    point = np.maximum(frame["hazard_ratio"].to_numpy(dtype=float), 1e-9)
    low = np.maximum(frame["hr_ci_low"].to_numpy(dtype=float), 1e-9)
    high = np.maximum(frame["hr_ci_high"].to_numpy(dtype=float), point)
    y = np.arange(len(frame))
    fig, ax = plt.subplots(figsize=(9, max(4, len(frame) * .28)))
    ax.errorbar(point, y, xerr=np.vstack([np.maximum(0, point - low), np.maximum(0, high - point)]),
                fmt="o", color="#159d8d", capsize=3)
    ax.axvline(1, color="#82939e", linestyle="--", linewidth=1)
    ax.set_xscale("log"); ax.set_yticks(y, labels); ax.invert_yaxis()
    ax.set_xlabel("Hazard ratio (scala log; unità feature trasformata)")
    method = rows[0].get("ci_method", "Bootstrap percentile 95%")
    ax.set_title(f"Cox PH · {method}")
    ax.grid(axis="x", linestyle=":", alpha=.5)
    fig.tight_layout()
    name = "cox_hazard_ratios.png"
    fig.savefig(out_dir / name, dpi=140, bbox_inches="tight"); plt.close(fig)
    results["artifacts"].append({"name": "Forest plot hazard ratio Cox", "path": name, "type": "image"})


def _exposure_scenario_rows(model, preprocessor: SurvivalPreprocessor, X_raw: pd.DataFrame,
                            features: list[str], horizon: float, increase_pct: float,
                            targets: dict[str, float], model_name: str, landmark: int,
                            seed: int, plausible_limits: dict[str, list[float]] | None = None) -> list[dict]:
    available = [column for column in features if column in X_raw.columns]
    if not available or X_raw.empty:
        return []
    if len(X_raw) > 2000:
        X_raw = X_raw.sample(n=2000, random_state=seed)
    baseline = 1.0 - _survival_matrix(model, preprocessor.transform(X_raw), np.asarray([horizon]))[:, 0]
    rows = []
    plausible_limits = plausible_limits or {}
    for column in available:
        original = pd.to_numeric(X_raw[column], errors="coerce")
        valid = original.notna()
        if int(valid.sum()) < 10:
            continue
        candidate_scenarios = [(f"{increase_pct:+g}% {column}", original * (1 + increase_pct / 100))]
        if column in targets:
            candidate_scenarios.append((f"Target {column}={targets[column]:g}", pd.Series(targets[column], index=X_raw.index)))
        for scenario_name, scenario_values in candidate_scenarios:
            bounds = plausible_limits.get(column)
            if bounds:
                scenario_values = scenario_values.clip(lower=float(bounds[0]), upper=float(bounds[1]))
            scenario = X_raw.loc[valid].copy()
            scenario[column] = scenario_values.loc[valid]
            current_risk = baseline[valid.to_numpy()]
            simulated = 1.0 - _survival_matrix(model, preprocessor.transform(scenario), np.asarray([horizon]))[:, 0]
            delta = simulated - current_risk
            rng = np.random.default_rng(seed + sum(ord(char) for char in column + scenario_name))
            boot_means = [float(np.mean(delta[rng.integers(0, len(delta), len(delta))]))
                          for _ in range(500)] if len(delta) > 1 else [float(delta[0])]
            ci_low, ci_high = np.quantile(boot_means, [.025, .975])
            rows.append({"model": model_name, "landmark": int(landmark), "feature": column,
                         "scenario": scenario_name, "horizon_from_landmark": float(horizon),
                         "horizon_absolute": float(horizon + landmark), "n": int(len(scenario)),
                         "scenario_value_mean": float(pd.to_numeric(scenario[column], errors="coerce").mean()),
                         "current_risk_mean": float(np.mean(current_risk)),
                         "scenario_risk_mean": float(np.mean(simulated)),
                         "risk_difference": float(np.mean(delta)),
                         "risk_difference_ci_low": float(ci_low),
                         "risk_difference_ci_high": float(ci_high),
                         "plausible_min": float(bounds[0]) if bounds else None,
                         "plausible_max": float(bounds[1]) if bounds else None})
    return rows


def _spatial_risk_map(model, preprocessor: SurvivalPreprocessor, X_raw: pd.DataFrame,
                      latitude_column: str, longitude_column: str, horizon: float,
                      model_name: str, landmark: int, out_dir: Path,
                      model_key: str, exposure_columns: list[str] | None = None,
                      ses_column: str | None = None, area_column: str | None = None,
                      spatial_metrics: dict[str, pd.Series] | None = None,
                      spatial_metric_metadata: dict[str, dict] | None = None) -> dict | None:
    if latitude_column not in X_raw or longitude_column not in X_raw or horizon <= 0:
        return None
    coordinates = pd.DataFrame({
        "latitude": pd.to_numeric(X_raw[latitude_column], errors="coerce"),
        "longitude": pd.to_numeric(X_raw[longitude_column], errors="coerce"),
    }, index=X_raw.index)
    valid = coordinates.notna().all(axis=1)
    if int(valid.sum()) < 10:
        return None
    X_valid = X_raw.loc[valid]
    risk = 1.0 - _survival_matrix(model, preprocessor.transform(X_valid), np.asarray([horizon]))[:, 0]
    export = coordinates.loc[valid].copy()
    export["predicted_risk"] = np.clip(risk, 0, 1)
    exposure_columns = [column for column in (exposure_columns or [])
                        if column in X_valid.columns and column not in {latitude_column, longitude_column}]
    for column in exposure_columns:
        export[f"exposure::{column}"] = pd.to_numeric(X_valid[column], errors="coerce").to_numpy()
    for metric_column, values in (spatial_metrics or {}).items():
        if metric_column.startswith(("rap::", "shap::")):
            export[metric_column] = pd.to_numeric(values.reindex(X_valid.index), errors="coerce").to_numpy()
    if ses_column and ses_column in X_valid.columns:
        export[f"ses::{ses_column}"] = pd.to_numeric(X_valid[ses_column], errors="coerce").to_numpy()
    area_columns = [column for column in X_valid.columns if str(column).casefold().startswith("den_asc_")]
    if area_column and area_column in X_valid.columns:
        export["area"] = X_valid[area_column].astype("string").fillna("").to_numpy()
    elif area_columns:
        area_values = X_valid[area_columns].apply(pd.to_numeric, errors="coerce").fillna(0)
        area_names = [re.sub(r"^den_asc_", "", str(column), flags=re.IGNORECASE).replace("_", " ")
                      for column in area_columns]
        area_index = area_values.to_numpy().argmax(axis=1)
        area_peak = area_values.to_numpy().max(axis=1)
        export["area"] = [area_names[index] if area_peak[row] > 0 else ""
                           for row, index in enumerate(area_index)]
    elif "DEN_ASC" in X_valid.columns:
        export["area"] = X_valid["DEN_ASC"].astype("string").fillna("").to_numpy()
    csv_name = f"spatial_risk_{model_key}.csv"
    export.to_csv(out_dir / csv_name, index=False)
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    fig, ax = plt.subplots(figsize=(7, 6))
    if len(export) >= 80:
        image = ax.hexbin(export["longitude"], export["latitude"], C=export["predicted_risk"],
                          reduce_C_function=np.mean, gridsize=40, mincnt=1, cmap="magma", vmin=0, vmax=1)
    else:
        image = ax.scatter(export["longitude"], export["latitude"], c=export["predicted_risk"],
                           cmap="magma", vmin=0, vmax=1, s=20, alpha=.8)
    fig.colorbar(image, ax=ax, label="Rischio medio predetto")
    ax.set_xlabel(longitude_column); ax.set_ylabel(latitude_column)
    ax.set_title(f"Rischio spaziale · {model_name} · T={landmark} · h={horizon:g}")
    ax.set_aspect("equal", adjustable="datalim")
    fig.tight_layout()
    image_name = f"spatial_risk_{model_key}.png"
    fig.savefig(out_dir / image_name, dpi=140, bbox_inches="tight"); plt.close(fig)
    return {"model": model_name, "landmark": int(landmark), "horizon_absolute": float(horizon + landmark),
            "n_coordinates": int(len(export)), "image": image_name, "table": csv_name,
            "context_included": True, "metric_metadata": spatial_metric_metadata or {}}


def _spatial_shap_metrics(model, X: pd.DataFrame, raw_features: list[str],
                         preprocessor: SurvivalPreprocessor | None = None,
                         max_rows: int = 1200, seed: int = 42) -> tuple[dict[str, pd.Series], dict[str, dict]]:
    """Return sampled mean-|SHAP| contribution series for selected raw features."""
    if not raw_features or not len(X) or not hasattr(model, "model"):
        return {}, {}
    import shap

    positions = np.linspace(0, len(X) - 1, min(int(max_rows), len(X))).astype(int)
    sample = X.iloc[positions]
    values = np.asarray(shap.TreeExplainer(model.model).shap_values(sample, check_additivity=False), dtype=float)
    if values.ndim == 3:
        values = values[..., 0]
    if values.shape != (len(sample), X.shape[1]):
        raise ValueError(f"SHAP per mappa ha forma {values.shape}; attesa {(len(sample), X.shape[1])}.")
    metrics, metadata = {}, {}
    encoded_names = [str(column) for column in X.columns]
    for raw_feature in list(dict.fromkeys(raw_features)):
        if raw_feature in encoded_names:
            indices = [encoded_names.index(raw_feature)]
        elif (preprocessor is not None and raw_feature in getattr(preprocessor, "onehot_columns_", [])
              and getattr(preprocessor, "encoder_", None) is not None):
            encoded_columns = list(preprocessor.onehot_output_columns_)
            offset = 0
            indices = []
            for column_index, column_name in enumerate(preprocessor.onehot_columns_):
                category_count = len(preprocessor.encoder_.categories_[column_index])
                infrequent = getattr(preprocessor.encoder_, "infrequent_categories_", None)
                if infrequent is not None and infrequent[column_index] is not None:
                    category_count -= len(infrequent[column_index]) - 1
                if column_name == raw_feature:
                    selected_names = set(str(name) for name in encoded_columns[offset:offset + category_count])
                    indices = [index for index, name in enumerate(encoded_names) if name in selected_names]
                    break
                offset += category_count
        else:
            indices = [index for index, name in enumerate(encoded_names)
                       if name.startswith(f"{raw_feature}=") or name.startswith(f"{raw_feature}_")]
        if not indices:
            continue
        contribution = np.abs(values[:, indices]).sum(axis=1)
        full = np.full(len(X), np.nan, dtype=float)
        full[positions] = contribution
        metric_key = f"shap::{raw_feature}"
        metrics[metric_key] = pd.Series(full, index=X.index, dtype=float)
        metadata[metric_key] = {"label": f"Intensità SHAP · {raw_feature}",
            "unit": "contributo assoluto aggregato · log-risk", "aggregation": "media per cella",
            "sample_rows": int(len(sample)), "features_aggregated": [encoded_names[index] for index in indices]}
    return metrics, metadata


def _spatial_rap_metrics(model, preprocessor: SurvivalPreprocessor, X_train_raw: pd.DataFrame,
                         X_test_raw: pd.DataFrame, age_column: str,
                         exposure_features: list[str]) -> tuple[dict[str, pd.Series], dict[str, dict]]:
    """Map Cox age-equivalent exposure deviations relative to training medians."""
    if not age_column or age_column not in X_train_raw or age_column not in X_test_raw:
        return {}, {}
    encoded_columns = list(preprocessor.output_features_)
    coefficients = np.asarray(getattr(model, "coef_", []), dtype=float).reshape(-1)
    if len(coefficients) != len(encoded_columns):
        return {}, {}
    coefficient_map = dict(zip(encoded_columns, coefficients))
    scales = getattr(preprocessor, "scale_factors_", {})
    beta_age = coefficient_map.get(age_column, 0.0) / scales.get(age_column, 1.0)
    if not np.isfinite(beta_age) or abs(beta_age) < 1e-12:
        return {}, {}
    metrics, metadata = {}, {}
    for feature in list(dict.fromkeys(exposure_features)):
        if feature not in X_train_raw or feature not in X_test_raw:
            continue
        train_values = pd.to_numeric(X_train_raw[feature], errors="coerce")
        test_values = pd.to_numeric(X_test_raw[feature], errors="coerce")
        reference = float(train_values.median()) if train_values.notna().any() else np.nan
        beta = coefficient_map.get(feature)
        if not np.isfinite(reference) or beta is None:
            continue
        beta_raw = beta / scales.get(feature, 1.0)
        if not np.isfinite(beta_raw):
            continue
        key = f"rap::{feature}"
        metrics[key] = ((test_values - reference) * beta_raw / beta_age).astype(float)
        metadata[key] = {
            "label": f"RAP territoriale · {feature}",
            "unit": "anni equivalenti rispetto alla mediana del train",
            "aggregation": "media degli scostamenti individuali",
            "reference_median": reference,
            "exposure_unit": "unità raw della feature",
            "age_column": age_column,
            "interpretation": "equivalenza di rischio del modello Cox, non effetto causale",
        }
    return metrics, metadata


def execute_run(run: dict) -> None:
    run_id = run["id"]
    cfg = run["config"]
    out_dir = RUNS / run_id
    models_dir = out_dir / "models"
    out_dir.mkdir(parents=True, exist_ok=True)
    models_dir.mkdir(parents=True, exist_ok=True)
    logs = []
    results = {"metrics": [], "bootstrap_distributions": [], "importance": [], "brier": [], "integrated_brier": [],
               "time_dependent_auc": [], "calibration": [], "calibration_distributions": [],
               "feature_transformations": {},
               "cohort": {}, "cohort_descriptives": [],
               "model_comparisons": [], "subgroups": [], "kaplan_meier_curves": [],
               "subgroup_risk_table": [], "dose_response": [], "clinical_synergy": [],
               "joint_exposure_associations": [], "joint_exposure_cells": [], "joint_exposure_points": [], "psm": [],
               "partial_dependence": [], "shap": [], "shap_by_group": [],
               "shap_relative_importance": [], "multidimensional_profile": [],
               "spatial_maps": [], "scenarios": [], "rap": [],
               "cox_hazard_ratios": [], "artifacts": []}

    def stage(label: str, progress: int, message: str):
        db.update_run(run_id, status="running", stage=label, progress=progress)
        db.append_log(run_id, message)

    try:
        stage("Lettura dataset", 5, "Caricamento dataset e controllo colonne")
        df = read_dataset(run["dataset"]["path"])
        time_col, event_col = cfg["time_col"], cfg["event_col"]
        required = [time_col, event_col, *cfg["features"]]
        missing = [c for c in required if c not in df.columns]
        if missing:
            raise ValueError("Colonne non trovate nel dataset: " + ", ".join(missing))
        df, positive_event, prep_audit = apply_row_preprocessing(
            df, cfg.get("preprocessing", {}), time_col, event_col, cfg.get("event_value"),
            cfg["features"], int(cfg.get("seed", 42)))
        db.append_log(run_id, "Preprocessing: " + json.dumps(prep_audit, ensure_ascii=False, default=str))
        results["preprocessing"] = prep_audit
        model_feature_columns, feature_transform_audit = _apply_reference_feature_transforms(
            df, cfg["features"], cfg)
        results["feature_transformations"] = feature_transform_audit
        if feature_transform_audit.get("transforms") or feature_transform_audit.get("excluded_by_preset_patterns"):
            db.append_log(run_id, "Feature derivate del preset: "
                          + json.dumps(feature_transform_audit, ensure_ascii=False, default=str))
        event_values = sorted(df[event_col].dropna().unique().tolist(), key=str)
        if len(event_values) != 2:
            raise ValueError(f"La colonna evento deve avere due valori distinti; trovati {len(event_values)}.")
        # apply_row_preprocessing has already mapped the selected source value to 1
        # and all other event values to 0. Re-comparing to the raw UI string (for
        # example "true" against numeric 0/1) would silently produce no events.
        event_numeric = pd.to_numeric(df[event_col], errors="coerce")
        if event_numeric.isna().any() or not set(event_numeric.dropna().unique()).issubset({0, 1}):
            raise ValueError("La codifica binaria dell'evento non è valida dopo il preprocessing.")
        event = event_numeric.eq(1).astype(int)
        if int(event.sum()) < 2:
            observed = ", ".join(map(str, event_values))
            raise ValueError(f"Il valore evento selezionato '{positive_event}' ha {int(event.sum())} osservazioni; "
                             f"valori trovati nella colonna: {observed}.")
        df["__event__"] = event
        results["cohort"] = {
            "n": int(len(df)), "events": int(event.sum()), "censored": int(len(df)-event.sum()),
            "event_rate": round(float(event.mean()), 4), "duration_median": float(df[time_col].median()),
            "time_column": time_col, "event_column": event_col,
            "time_unit": cfg.get("time_unit", "unità temporali"),
        }
        cohort_display = cfg.get("analysis_instances", {}).get("cohort_profile", {})
        results["cohort"]["display_metrics"] = cohort_display.get(
            "display_metrics", ["events", "censored", "event_rate", "duration_median"])
        results["cohort"]["precision"] = int(cohort_display.get("precision", 1))
        results["artifacts"].append({"name": "Profilo coorte", "path": "cohort.json", "type": "json"})
        (out_dir / "cohort.json").write_text(json.dumps(results["cohort"], indent=2), encoding="utf-8")
        description_params = cfg.get("analysis_instances", {}).get("cohort_descriptives", {})
        results["cohort_descriptives_display"] = {
            "precision": int(description_params.get("precision", 3)),
            "show_missing": bool(description_params.get("show_missing", True)),
            "show_missing_pct": bool(description_params.get("show_missing_pct", False)),
            "show_numeric_stats": bool(description_params.get("show_numeric_stats", True)),
        }
        if cfg.get("analysis_flags", {}).get("cohort_descriptives", True):
            description_features = description_params.get("features", cfg["features"])
            description_excluded = set(description_params.get("excluded_features", []))
            description_features = [column for column in description_features
                                    if column in df.columns and column not in {time_col, event_col, "__event__"}
                                    and column not in description_excluded]
            descriptive = cohort_descriptives(df, time_col, event_col, description_features)
            descriptive.to_csv(out_dir / "cohort_descriptives.csv", index=False)
            max_description_rows = int(description_params.get("max_rows", 200))
            # Cast mixed columns to object before replacing NaN: nullable numeric
            # summary fields are intentionally absent for categorical features.
            clean_descriptive = descriptive.head(max_description_rows).astype(object)
            clean_descriptive = clean_descriptive.where(pd.notna(clean_descriptive), None)
            results["cohort_descriptives"] = clean_descriptive.to_dict(orient="records")
            results["artifacts"].append({"name": "Descrittive della coorte", "path": "cohort_descriptives.csv", "type": "csv"})

        modes = cfg.get("modes", ["baseline"])
        landmark_values = [0] if "baseline" in modes else []
        if "landmark" in modes:
            landmark_values.extend(int(v) for v in cfg.get("landmarks", [365, 1095, 1825]))
        landmark_values = sorted(set(landmark_values))
        model_names = cfg.get("models", ["XGBoost Cox", "Random Survival Forest"])
        seed, test_size = int(cfg.get("seed", 42)), float(cfg.get("test_size", .25))
        reps = int(cfg.get("bootstrap_reps", 100))
        analysis_flags = cfg.get("analysis_flags", {})
        bootstrap_enabled = analysis_flags.get("bootstrap_ci", True)
        importance_enabled = analysis_flags.get("feature_importance", True)
        shap_enabled = analysis_flags.get("shap", True)
        brier_enabled = analysis_flags.get("brier_calibration", False)
        auc_enabled = analysis_flags.get("time_dependent_auc", False)
        model_comparison_enabled = analysis_flags.get("model_comparison", True)
        age_baseline_enabled = analysis_flags.get("age_baseline", False)
        subgroup_enabled = analysis_flags.get("subgroup", False)
        dose_response_enabled = analysis_flags.get("dose_response", False)
        clinical_synergy_enabled = analysis_flags.get("clinical_synergy", False)
        joint_exposure_enabled = analysis_flags.get("joint_exposure_analysis", False)
        partial_dependence_enabled = analysis_flags.get("partial_dependence", False)
        shap_by_group_enabled = analysis_flags.get("shap_by_group", False)
        multidimensional_profile_enabled = analysis_flags.get("multidimensional_profile", False)
        psm_enabled = analysis_flags.get("propensity_score_matching", False)
        spatial_map_enabled = analysis_flags.get("spatial_risk_map", False)
        spatial_hotspots_enabled = analysis_flags.get("spatial_hotspots", False)
        exposure_scenario_enabled = analysis_flags.get("exposure_scenario", False)
        rap_enabled = analysis_flags.get("risk_advancement_period", False)
        cox_hr_enabled = analysis_flags.get("cox_hazard_ratios", False)
        correlation_enabled = analysis_flags.get("feature_correlation", False)
        options = cfg.get("analysis_options", {})
        instances = cfg.get("analysis_instances", {})
        def module_params(module: str) -> dict:
            value = instances.get(module, {}) if isinstance(instances, dict) else {}
            return value if isinstance(value, dict) else {}
        age_column = module_params("age_baseline").get("age_column", options.get("age_column"))
        group_column = options.get("group_column")
        scenario_features = options.get("scenario_features", [])
        clinical_features = options.get("clinical_features", [])
        correlation_features = options.get("correlation_features", [])
        subject_id_column = options.get("subject_id_column")
        scenario_increase_pct = float(options.get("scenario_increase_pct", 15))
        scenario_targets = options.get("scenario_targets", {})
        analysis_horizon = float(options.get("horizon", 1825))
        rap_params = module_params("risk_advancement_period")
        rap_age_column = rap_params.get("age_column", options.get("age_column"))
        rap_features = rap_params.get("scenario_features", scenario_features)
        rap_increment = float(rap_params.get("rap_increment", options.get("rap_increment", 5)))
        rap_increments = rap_params.get("rap_increments", {})
        rap_units = rap_params.get("rap_units", {})
        cox_bootstrap_reps = int(module_params("cox_hazard_ratios").get("bootstrap_reps", reps))
        subgroup_params = module_params("subgroups")
        subgroup_group = subgroup_params.get("group_column", group_column)
        subgroup_horizon = float(subgroup_params.get("horizon", analysis_horizon))
        subgroup_min_rows = int(subgroup_params.get("min_rows", 30))
        subgroup_min_events = int(subgroup_params.get("min_events", 5))
        subgroup_numeric_bins = int(subgroup_params.get("numeric_bins", 5))
        subgroup_included_levels = [v.strip() for v in str(subgroup_params.get("included_levels", "")).split(",") if v.strip()]
        subgroup_excluded_levels = [v.strip() for v in str(subgroup_params.get("excluded_levels", "")).split(",") if v.strip()]
        dose_params = module_params("dose_response")
        dose_features = dose_params.get("scenario_features", scenario_features)
        dose_excluded = set(dose_params.get("excluded_features", []))
        dose_features = [feature for feature in dose_features if feature not in dose_excluded]
        dose_horizon = float(dose_params.get("horizon", analysis_horizon))
        dose_bins = int(dose_params.get("bins", 5))
        dose_min_rows = int(dose_params.get("min_rows", 20))
        dose_min_events = int(dose_params.get("min_events", 3))
        synergy_params = module_params("clinical_synergy")
        synergy_exposures = synergy_params.get("scenario_features", scenario_features)
        synergy_modifiers = synergy_params.get("clinical_features", clinical_features)
        synergy_horizon = float(synergy_params.get("horizon", analysis_horizon))
        synergy_bins = int(synergy_params.get("bins", 3))
        synergy_min_rows = int(synergy_params.get("min_rows", 15))
        synergy_included_levels = [v.strip() for v in str(synergy_params.get("included_levels", "")).split(",") if v.strip()]
        synergy_excluded_levels = [v.strip() for v in str(synergy_params.get("excluded_levels", "")).split(",") if v.strip()]
        synergy_include_joint = bool(synergy_params.get("include_joint_profile", True))
        joint_params = module_params("joint_exposure_analysis")
        joint_exposures = joint_params.get("scenario_features") or scenario_features
        joint_group = joint_params.get("group_column") or group_column
        joint_horizon = float(joint_params.get("horizon", analysis_horizon))
        joint_bins = int(joint_params.get("bins", 3))
        joint_min_rows = int(joint_params.get("min_rows", 15))
        joint_min_events = int(joint_params.get("min_events", 3))
        pdp_params = module_params("partial_dependence")
        pdp_exposures = pdp_params.get("scenario_features", scenario_features)
        pdp_modifiers = pdp_params.get("clinical_features", clinical_features)
        pdp_grid_size = int(pdp_params.get("grid_size", 9))
        pdp_min_group = int(pdp_params.get("min_group", 10))
        pdp_horizon = float(pdp_params.get("horizon", analysis_horizon))
        profile_params = module_params("multidimensional_profile")
        profile_features_selected = list(dict.fromkeys(
            profile_params.get("features", [])
            + profile_params.get("scenario_features", scenario_features)
            + profile_params.get("clinical_features", clinical_features)))
        profile_features_selected = [feature for feature in profile_features_selected
                                     if feature not in set(profile_params.get("excluded_features", []))]
        profile_risk_groups = int(profile_params.get("risk_groups", 3))
        profile_max_rows = int(profile_params.get("max_rows", 2000))
        profile_horizon = float(profile_params.get("horizon", analysis_horizon))
        map_params = module_params("spatial_map")
        map_latitude = map_params.get("latitude_column", options.get("latitude_column"))
        map_longitude = map_params.get("longitude_column", options.get("longitude_column"))
        map_exposures = map_params.get("scenario_features") or cfg.get("feature_roles", {}).get("pollutants", [])
        map_area = map_params.get("area_column") or next((column for column in cfg.get("feature_roles", {}).get("geography", [])
            if column in df.columns and not pd.api.types.is_numeric_dtype(df[column])), None)
        map_shap_features = list(dict.fromkeys(map_params.get("shap_features", [])))
        map_horizon = float(map_params.get("horizon", analysis_horizon))
        map_ses = module_params("spatial_hotspots").get("spatial_ses_column", options.get("spatial_ses_column"))
        custom_map_params = module_params("custom_map_index")
        custom_map_columns = [column for column in custom_map_params.get("variables", []) if column != "risk"]
        map_context_columns = list(dict.fromkeys([*map_exposures, *custom_map_columns, map_ses, map_area]))
        scenario_params = module_params("exposure_scenarios")
        scenario_exposures = scenario_params.get("scenario_features", scenario_features)
        scenario_change = float(scenario_params.get("scenario_increase_pct", scenario_increase_pct))
        scenario_targets = scenario_params.get("scenario_targets", scenario_targets)
        scenario_limits = scenario_params.get("plausible_limits", {})
        scenario_horizon = float(scenario_params.get("horizon", analysis_horizon))
        cindex_reps = int(module_params("c_index_bootstrap").get("bootstrap_reps", reps))
        comparison_reps = int(module_params("paired_model_comparison").get("bootstrap_reps", reps))
        auc_horizons = module_params("time_dependent_auc").get("evaluation_horizons", cfg.get("evaluation_horizons", [365, 1095, 1825]))
        brier_horizons = module_params("brier_calibration").get("evaluation_horizons", cfg.get("evaluation_horizons", [365, 1095, 1825]))
        calibration_bins = int(module_params("brier_calibration").get("calibration_bins", 5))
        psm_params = module_params("propensity_matching")
        psm_treatment = psm_params.get("treatment_column", options.get("treatment_column"))
        psm_treatment_value = psm_params.get("treatment_value", options.get("treatment_value"))
        psm_confounders = psm_params.get("psm_confounders", options.get("psm_confounders", []))
        psm_caliper = float(psm_params.get("psm_caliper", options.get("psm_caliper", .2)))
        psm_horizon = float(psm_params.get("horizon", analysis_horizon))
        psm_reps = int(psm_params.get("bootstrap_reps", reps))
        psm_seed = int(psm_params.get("seed", seed))
        if psm_enabled:
            try:
                stage("Propensity score matching", 8,
                      "Stima del propensity score, matching 1:1 e controllo del bilanciamento")
                results["psm"] = [propensity_score_survival_match(
                    df, psm_treatment, psm_treatment_value,
                    psm_confounders, time_col, "__event__", psm_horizon,
                    bootstrap_reps=min(500, psm_reps), seed=psm_seed, caliper_sd=psm_caliper)]
            except Exception as analysis_error:
                db.append_log(run_id, f"PSM non disponibile: {type(analysis_error).__name__}: {analysis_error}", "warning")
        skipped = []
        if not bootstrap_enabled:
            skipped.append("intervalli bootstrap")
        if not importance_enabled:
            skipped.append("importanza feature")
        elif not shap_enabled:
            skipped.append("SHAP (si userà il gain nativo di XGBoost)")
        if skipped:
            db.append_log(run_id, "Analisi opzionali disattivate: " + ", ".join(skipped) + ".")
        if correlation_enabled:
            correlation_params = module_params("correlation")
            correlation_columns = correlation_params.get("correlation_features", correlation_features)
            correlation_columns = [c for c in correlation_columns if c not in set(correlation_params.get("excluded_features", []))]
            numeric_features = [column for column in correlation_columns
                                if column in df.columns and pd.api.types.is_numeric_dtype(df[column])]
            if len(numeric_features) >= 2:
                correlation_data = df[numeric_features[:50]].replace([np.inf, -np.inf], np.nan)
                variable_order = correlation_params.get("variable_order", "dataset")
                if variable_order == "alphabetical":
                    correlation_data = correlation_data.reindex(sorted(correlation_data.columns), axis=1)
                elif variable_order == "mean_abs":
                    initial_corr = correlation_data.corr(method="pearson").abs()
                    ordered = initial_corr.mean(axis=0).sort_values(ascending=False).index.tolist()
                    correlation_data = correlation_data.reindex(ordered, axis=1)
                pearson = correlation_data.corr(method="pearson")
                spearman = correlation_data.corr(method="spearman")
                valid = correlation_data.notna().astype("int64")
                pair_counts = valid.T.dot(valid)

                def matrix_values(matrix):
                    return [[None if pd.isna(value) else float(value) for value in row]
                            for row in matrix.to_numpy(dtype=object).tolist()]

                results["correlations"] = {
                    "columns": list(pearson.columns),
                    "pearson": matrix_values(pearson),
                    "spearman": matrix_values(spearman),
                    "n": matrix_values(pair_counts),
                    "shape": correlation_params.get("heatmap_shape", "full"),
                    "show_diagonal": bool(correlation_params.get("show_diagonal", True)),
                    "show_coefficients": bool(correlation_params.get("show_coefficients", False)),
                    "threshold_abs": float(correlation_params.get("threshold_abs", 0)),
                    "variable_order": variable_order,
                }
                correlation_exports = [
                    (pearson, "feature_correlations.csv", "Correlazioni Pearson delle feature"),
                    (spearman, "feature_correlations_spearman.csv", "Correlazioni Spearman delle feature"),
                    (pair_counts, "feature_correlations_n.csv", "Coppie valide per correlazione"),
                ]
                for matrix, filename, label in correlation_exports:
                    matrix.to_csv(out_dir / filename)
                    results["artifacts"].append({"name": label, "path": filename, "type": "csv"})
                import matplotlib
                matplotlib.use("Agg")
                import matplotlib.pyplot as plt
                fig, ax = plt.subplots(figsize=(max(6, len(pearson) * .45), max(5, len(pearson) * .4)))
                correlation_method = correlation_params.get("correlation_method", "pearson")
                display_correlation = spearman if correlation_method == "spearman" else pearson
                correlation_matrix = display_correlation.to_numpy(dtype=float).copy()
                corr_shape = correlation_params.get("heatmap_shape", "full")
                if corr_shape == "lower":
                    correlation_matrix[np.triu_indices_from(correlation_matrix, k=1)] = np.nan
                elif corr_shape == "upper":
                    correlation_matrix[np.tril_indices_from(correlation_matrix, k=-1)] = np.nan
                if not correlation_params.get("show_diagonal", True):
                    np.fill_diagonal(correlation_matrix, np.nan)
                correlation_threshold = float(correlation_params.get("threshold_abs", 0))
                correlation_matrix[np.abs(correlation_matrix) < correlation_threshold] = np.nan
                correlation_label = "Spearman ρ" if correlation_method == "spearman" else "Pearson r"
                image = ax.imshow(np.ma.masked_invalid(correlation_matrix), cmap="coolwarm", vmin=-1, vmax=1, aspect="auto")
                if correlation_params.get("show_coefficients", False) and len(display_correlation) <= 25:
                    for row_index in range(len(display_correlation)):
                        for column_index in range(len(display_correlation)):
                            value = correlation_matrix[row_index, column_index]
                            if np.isfinite(value):
                                ax.text(column_index, row_index, f"{value:.2f}", ha="center", va="center",
                                        fontsize=max(5, min(8, 100 // len(display_correlation))), color="#263c4a")
                ax.set_xticks(np.arange(len(display_correlation)), display_correlation.columns, rotation=90, fontsize=7)
                ax.set_yticks(np.arange(len(display_correlation)), display_correlation.index, fontsize=7)
                ax.set_title(f"Correlazione {correlation_label} fra feature numeriche")
                fig.colorbar(image, ax=ax, label=correlation_label, shrink=.75)
                fig.tight_layout(); fig.savefig(out_dir / "feature_correlations.png", dpi=140, bbox_inches="tight"); plt.close(fig)
                results["artifacts"].append({"name": "Matrice di correlazione", "path": "feature_correlations.png", "type": "image"})
            else:
                db.append_log(run_id, "Matrice di correlazione saltata: servono almeno due feature numeriche.", "warning")
        total_steps = max(1, len(landmark_values) * len(model_names))
        step_no = 0
        counterfactual_sets = {}
        for landmark in landmark_values:
            eligible = df[df[time_col] > landmark].copy() if landmark > 0 else df.copy()
            if len(eligible) < 20:
                db.append_log(run_id, f"Landmark {landmark}: coorte eleggibile insufficiente ({len(eligible)}), salto.", "warning")
                continue
            duration = pd.to_numeric(eligible[time_col], errors="coerce") - landmark
            y_event = eligible["__event__"].astype(int)
            feat_df = eligible[model_feature_columns].copy()
            for temporal_feature in cfg.get("temporal_features", []):
                flag_column = next((name for name in temporal_feature.get("flag", []) if name in eligible.columns), None)
                diagnosis_time = temporal_feature.get("time")
                if flag_column and diagnosis_time in eligible.columns:
                    flag = pd.to_numeric(eligible[flag_column], errors="coerce").fillna(0).eq(1)
                    diagnosed = pd.to_numeric(eligible[diagnosis_time], errors="coerce").le(landmark)
                    feat_df[temporal_feature["name"]] = (flag & diagnosed).astype(int)
                elif cfg.get("reference_preset"):
                    db.append_log(run_id, f"Feature temporale {temporal_feature.get('name')} non derivata: manca {diagnosis_time} o il flag corrispondente.", "warning")
            split_ids = eligible[subject_id_column] if subject_id_column in eligible.columns else None
            try:
                tr_idx, te_idx, grouped_split = _split_indices(y_event, test_size, seed, split_ids)
            except ValueError as split_error:
                if subject_id_column:
                    raise ValueError(f"Split per soggetto non riuscito: {split_error}") from split_error
                raise
            if landmark == landmark_values[0]:
                db.append_log(run_id, "Split train/test " +
                    (f"per soggetto ({subject_id_column}), senza ID condivisi tra i set." if grouped_split
                     else "stratificato per evento a livello di riga."))
            Xtr_raw, Xte_raw = feat_df.iloc[tr_idx], feat_df.iloc[te_idx].copy()
            counterfactual_sets[str(landmark)] = {
                "reference": Xtr_raw.sample(n=min(600, len(Xtr_raw)), random_state=seed).reset_index(drop=True),
                "candidates": Xte_raw.sample(n=min(80, len(Xte_raw)), random_state=seed).reset_index(drop=True),
            }
            if spatial_map_enabled:
                for column in dict.fromkeys([map_latitude, map_longitude, *map_context_columns]):
                    if column and column in eligible.columns and column not in Xte_raw.columns:
                        Xte_raw[column] = eligible.iloc[te_idx][column].to_numpy()
            if subgroup_enabled and subgroup_group in Xte_raw.columns and landmark < subgroup_horizon:
                try:
                    curves, risk_table = kaplan_meier_group_curves(
                        y_event.iloc[te_idx].to_numpy(dtype=bool), duration.iloc[te_idx].to_numpy(dtype=float),
                        Xte_raw[subgroup_group], subgroup_horizon - landmark,
                        min_rows=subgroup_min_rows, min_events=subgroup_min_events,
                        numeric_bins=subgroup_numeric_bins,
                        included_levels=subgroup_included_levels,
                        excluded_levels=subgroup_excluded_levels)
                    results["kaplan_meier_curves"].extend(
                        {"landmark": landmark, "group_column": subgroup_group, **item} for item in curves)
                    results["subgroup_risk_table"].extend(
                        {"landmark": landmark, "group_column": subgroup_group, **item} for item in risk_table)
                except Exception as analysis_error:
                    db.append_log(run_id, f"Curve Kaplan–Meier per sottogruppi T={landmark} non disponibili: {type(analysis_error).__name__}: {analysis_error}", "warning")
            Xtr, Xte, preprocessor = _encode_split(Xtr_raw, Xte_raw, cfg.get("preprocessing", {}))
            if joint_group and joint_group not in Xte_raw.columns and joint_group in eligible.columns:
                Xte_raw[joint_group] = eligible.iloc[te_idx][joint_group].to_numpy()
            ytr = _as_survival(y_event.iloc[tr_idx], duration.iloc[tr_idx])
            yte = _as_survival(y_event.iloc[te_idx], duration.iloc[te_idx])
            model_predictions = {}
            for model_name in model_names:
                step_no += 1
                progress = min(90, 10 + int(75 * step_no / total_steps))
                stage(f"Training {model_name} · T={landmark}", progress,
                      f"Addestramento {model_name} sul landmark T={landmark}")
                model_params = cfg.get("model_params", {}).get(model_name, {})
                model = _make_model(model_name, seed, model_params)
                key_model = {"XGBoost Cox": "xgb", "Random Survival Forest": "rsf",
                             "Survival SVM": "ssvm", "Cox PH": "cox"}[model_name]
                model_key = f"{key_model}_t{landmark}"
                try:
                    model.fit(Xtr, ytr)
                    risk = np.asarray(model.predict(Xte), dtype=float)
                    point = _cindex(yte["event"], yte["time"], risk)
                    if bootstrap_enabled:
                        bootstrap_scores = _bootstrap_scores(
                            yte["event"], yte["time"], risk, cindex_reps, seed + landmark)
                        low, high = (tuple(float(x) for x in np.quantile(bootstrap_scores, [0.025, 0.975]))
                                     if bootstrap_scores else (float("nan"), float("nan")))
                    else:
                        bootstrap_scores = []
                        low, high = float("nan"), float("nan")
                except Exception as model_error:
                    db.append_log(run_id, f"{model_name} T={landmark} non completato: {type(model_error).__name__}: {model_error}", "warning")
                    continue
                model_predictions[model_name] = risk
                for replicate, score in enumerate(bootstrap_scores, start=1):
                    results["bootstrap_distributions"].append({
                        "model": model_name, "landmark": int(landmark),
                        "replicate": replicate, "c_index": score,
                    })
                model_path = models_dir / f"{model_key}.joblib"
                joblib.dump({"model": model, "preprocessor": preprocessor, "features": list(Xtr.columns), "model_name": model_name,
                             "landmark": landmark, "max_followup": float(np.max(ytr["time"])),
                             "config": cfg}, model_path)
                metric = {"model": model_name, "mode": "Baseline T=0" if landmark == 0 else "Landmark",
                          "landmark": landmark, "n_train": int(len(tr_idx)), "n_test": int(len(te_idx)),
                          "events_test": int(yte["event"].sum()), "c_index": point,
                          "bootstrap_mean": float(np.mean(bootstrap_scores)) if bootstrap_scores else None,
                          "bootstrap_valid": len(bootstrap_scores),
                          "ci_low": low if np.isfinite(low) else None,
                          "ci_high": high if np.isfinite(high) else None}
                results["metrics"].append(metric)
                results["artifacts"].append({"name": f"Modello {model_name} T={landmark}",
                    "path": f"models/{model_key}.joblib", "type": "model"})
                if model_name == "Survival SVM":
                    unsupported = []
                    if brier_enabled:
                        unsupported.append("Brier e calibrazione")
                    if any((subgroup_enabled, dose_response_enabled, clinical_synergy_enabled, joint_exposure_enabled,
                            partial_dependence_enabled, multidimensional_profile_enabled,
                            spatial_map_enabled, exposure_scenario_enabled)):
                        unsupported.append("analisi basate su probabilità survival")
                    if unsupported:
                        db.append_log(run_id, f"{', '.join(unsupported)} non applicati a Survival SVM T={landmark}: il modello produce score di rischio, non curve probabilistiche.")
                if brier_enabled:
                    if model_name != "Survival SVM":
                        try:
                            isotonic_horizon = 1825.0 if cfg.get("reference_preset") == "smc_mortality_2026" and landmark == 0 else None
                            brier_rows, calibration_rows, distribution_rows = _brier_and_calibration(
                                model, Xtr, Xte, ytr, yte, brier_horizons,
                                model_name, landmark, calibration_bins, isotonic_horizon)
                            results["brier"].extend(brier_rows)
                            results["calibration"].extend(calibration_rows)
                            results["calibration_distributions"].extend(distribution_rows)
                            valid_horizons = sorted({row["horizon"] for row in brier_rows})
                            if len(valid_horizons) >= 2:
                                try:
                                    survival = np.clip(_survival_matrix(model, Xte, np.asarray(valid_horizons)), 0.0, 1.0)
                                    integrated = _integrated_brier_score(ytr, yte, survival, valid_horizons,
                                                                         model_name, landmark)
                                    if integrated:
                                        results["integrated_brier"].append(integrated)
                                except Exception as analysis_error:
                                    db.append_log(run_id, f"Integrated Brier {model_name} T={landmark} non disponibile: {type(analysis_error).__name__}: {analysis_error}", "warning")
                            if not brier_rows:
                                db.append_log(run_id, f"Brier/calibrazione {model_name} T={landmark}: nessun orizzonte compatibile con il follow-up.", "warning")
                        except Exception as analysis_error:
                            db.append_log(run_id, f"Brier/calibrazione {model_name} T={landmark} non disponibile: {type(analysis_error).__name__}: {analysis_error}", "warning")
                if auc_enabled:
                    try:
                        auc_rows = _time_dependent_auc(risk, ytr, yte, auc_horizons,
                                                       model_name, landmark)
                        results["time_dependent_auc"].extend(auc_rows)
                        if not auc_rows:
                            db.append_log(run_id, f"AUC time-dependent {model_name} T={landmark}: nessun orizzonte compatibile con il follow-up.", "warning")
                    except Exception as analysis_error:
                        db.append_log(run_id, f"AUC time-dependent {model_name} T={landmark} non disponibile: {type(analysis_error).__name__}: {analysis_error}", "warning")
                if cox_hr_enabled and model_name == "Cox PH":
                    try:
                        if cfg.get("reference_preset") == "smc_toward":
                            hr_rows, cox_fit_audit = lifelines_cox_hazard_ratios(
                                Xtr, ytr,
                                penalizer=float(model_params.get("penalizer", 0.1)),
                                fallback_penalizer=float(model_params.get("fallback_penalizer", 0.5)))
                            results.setdefault("cox_table_fit", []).append(
                                {"landmark": int(landmark), **cox_fit_audit})
                            db.append_log(run_id, "Tabella Cox Toward: "
                                          + json.dumps(cox_fit_audit, ensure_ascii=False, default=str))
                            if cox_fit_audit["fallback_used"]:
                                db.append_log(run_id, "Il Cox Toward ha usato il fallback penalizer "
                                              f"{cox_fit_audit['penalizer']:g} dopo la mancata convergenza al penalizer primario "
                                              f"{cox_fit_audit['primary_penalizer']:g}.", "warning")
                        else:
                            alpha = float(model_params.get("alpha", 0.01))
                            hr_rows = bootstrap_cox_hazard_ratios(
                                Xtr, ytr, alpha, cox_bootstrap_reps, seed + landmark + 773)
                        hr_params = module_params("cox_hazard_ratios")
                        hr_features = hr_params.get("features", [])
                        if hr_features:
                            hr_rows = [row for row in hr_rows if any(
                                row["feature"] == feature or row["feature"].startswith(f"{feature}=")
                                or row["feature"].startswith(f"{feature}_") for feature in hr_features)]
                        feature_order = hr_params.get("feature_order", "importance")
                        if feature_order == "alphabetical":
                            hr_rows.sort(key=lambda row: row["feature"].casefold())
                        elif feature_order == "hazard_ratio":
                            hr_rows.sort(key=lambda row: row["hazard_ratio"])
                        else:
                            hr_rows.sort(key=lambda row: abs(row["coefficient"]), reverse=True)
                        hr_rows = hr_rows[:int(hr_params.get("top_k", 25))]
                        results["cox_hazard_ratios"].extend({"model": model_name, "landmark": landmark, **row}
                                                             for row in hr_rows)
                    except Exception as analysis_error:
                        db.append_log(run_id, f"Hazard ratio Cox T={landmark} non disponibili: {type(analysis_error).__name__}: {analysis_error}", "warning")
                shap_group_column = module_params("shap_by_group").get("group_column", group_column)
                shap_group_values = Xte_raw[shap_group_column] if shap_group_column in Xte_raw.columns else None
                importance_params = module_params("feature_importance")
                importance_method = importance_params.get("method", "automatic")
                native_importance_enabled = importance_enabled and importance_method in {"automatic", "both"}
                permutation_enabled = importance_enabled and (
                    importance_method in {"permutation", "both"}
                    or (importance_method == "automatic" and model_name in {"Random Survival Forest", "Survival SVM"}))
                shap_params = module_params("shap")
                shap_group_params = module_params("shap_by_group")
                shap_group_levels = [value.strip() for value in str(shap_group_params.get("included_levels", "")).split(",") if value.strip()]
                shap_group_excluded_levels = [value.strip() for value in str(shap_group_params.get("excluded_levels", "")).split(",") if value.strip()]
                importance = (_feature_importance(model, Xte, model_name, out_dir, model_key,
                    use_shap=shap_enabled,
                    group_values=shap_group_values if shap_by_group_enabled else None,
                    group_column=shap_group_column if shap_by_group_enabled else None,
                    top_k=int(importance_params.get("top_k", 25)),
                    importance_enabled=native_importance_enabled,
                    included_features=importance_params.get("included_features"),
                    excluded_features=importance_params.get("excluded_features"),
                    shap_top_k=int(shap_params.get("top_k", 20)),
                    shap_features=shap_params.get("features"),
                    dependence_feature=shap_params.get("dependence_feature"),
                    color_feature=shap_params.get("color_feature"),
                    group_features=shap_group_params.get("features"),
                    group_levels=shap_group_levels,
                    group_excluded_levels=shap_group_excluded_levels,
                    group_top_k=int(shap_group_params.get("top_k", 20)))
                              if (native_importance_enabled or shap_enabled or shap_by_group_enabled) else None)
                if importance:
                    results["shap_by_group"].extend({"model": model_name, "landmark": landmark, **item}
                        for item in importance.get("shap_by_group_rows", []))
                    shap_figures = importance.get("additional_figures", []) if model_name == "XGBoost Cox" and shap_enabled else []
                    if shap_figures:
                        results["shap"].append({"model": model_name, "landmark": landmark,
                            "figures": shap_figures, "top_k": int(shap_params.get("top_k", 20))})
                    if native_importance_enabled and importance.get("image") and importance.get("table"):
                        results["importance"].append({"model": model_name, "landmark": landmark, **importance})
                        results["artifacts"].append({"name": f"Importanza {model_name} T={landmark}",
                            "path": importance["image"], "type": "image"})
                        results["artifacts"].append({"name": f"Tabella importanza {model_name} T={landmark}",
                            "path": importance["table"], "type": "csv"})
                    for figure in importance.get("additional_figures", []):
                        results["artifacts"].append({"name": figure["name"], "path": figure["path"], "type": "image"})
                if (cfg.get("reference_preset") == "smc_toward" and landmark == 0
                        and model_name == "XGBoost Cox" and shap_enabled and importance_enabled):
                    try:
                        import shap

                        # The source paper explains the complete eligible cohort;
                        # preprocessing parameters remain fitted on training only.
                        full_encoded = preprocessor.transform(feat_df)
                        explainer = shap.TreeExplainer(model.model)
                        toward_shap_values = explainer.shap_values(
                            full_encoded, check_additivity=False)
                        table_rows = shap_relative_importance_bootstrap(
                            toward_shap_values, list(full_encoded.columns),
                            bootstrap_reps=int(cfg.get("bootstrap_reps", 300)),
                            seed=seed, top_k=20)
                        table_name = "shap_relative_importance_t0.csv"
                        pd.DataFrame(table_rows).to_csv(out_dir / table_name, index=False)
                        results["shap_relative_importance"].extend(
                            {"model": model_name, "landmark": landmark, **row}
                            for row in table_rows)
                        results["artifacts"].append({
                            "name": "Tabella III · importanza SHAP relativa con IC",
                            "path": table_name, "type": "csv"})
                        db.append_log(run_id,
                            "Tabella III Toward calcolata sull'intera coorte eleggibile; "
                            f"il modello XGBoost è addestrato solo sul training. n={len(full_encoded)}, "
                            f"bootstrap={int(cfg.get('bootstrap_reps', 300))}, seed={seed}.")
                    except Exception as analysis_error:
                        db.append_log(run_id,
                            "Tabella III SHAP Toward non disponibile: "
                            f"{type(analysis_error).__name__}: {analysis_error}", "warning")
                if permutation_enabled:
                    try:
                        importance_params = module_params("feature_importance")
                        permutation_rows = permutation_c_index_importance(
                            model, Xte, yte["event"], yte["time"],
                            repeats=int(importance_params.get("permutation_repeats", 3)),
                            seed=seed + landmark,
                            max_rows=int(importance_params.get("permutation_max_rows", 1500)))
                        if permutation_rows:
                            importance_top_k = int(importance_params.get("top_k", 25))
                            includes = importance_params.get("included_features", []) or []
                            excludes = importance_params.get("excluded_features", []) or []
                            def matches_importance(raw_name, requested):
                                return any(raw_name == feature or raw_name.startswith(f"{feature}=")
                                           or raw_name.startswith(f"{feature}_") for feature in requested)
                            permutation_rows = [row for row in permutation_rows
                                if (not includes or matches_importance(row["feature"], includes))
                                and not matches_importance(row["feature"], excludes)][:importance_top_k]
                        if permutation_rows:
                            importance_key = f"permutation_importance_{model_key}"
                            table_name, figure_name = f"{importance_key}.csv", f"{importance_key}.png"
                            table = pd.DataFrame(permutation_rows)
                            table.to_csv(out_dir / table_name, index=False)
                            import matplotlib
                            matplotlib.use("Agg")
                            import matplotlib.pyplot as plt
                            view = table.head(importance_top_k).iloc[::-1]
                            fig, ax = plt.subplots(figsize=(9, max(4, len(view) * .28)))
                            ax.barh(view["feature"], view["importance"], color="#8b6cc8")
                            ax.set_xlabel("Diminuzione C-index dopo permutazione")
                            ax.set_title(f"Importanza permutation · {model_name} · T={landmark}")
                            fig.tight_layout(); fig.savefig(out_dir / figure_name, dpi=140, bbox_inches="tight"); plt.close(fig)
                            results["importance"].append({"model": model_name, "landmark": landmark,
                                "source": "Permutation · Δ C-index test",
                                "method": "permutation", "features": permutation_rows,
                                "image": figure_name, "table": table_name})
                            results["artifacts"].extend([
                                {"name": f"Importanza permutation {model_name} T={landmark}", "path": figure_name, "type": "image"},
                                {"name": f"Tabella permutation {model_name} T={landmark}", "path": table_name, "type": "csv"},
                            ])
                    except Exception as analysis_error:
                        db.append_log(run_id, f"Importanza permutation {model_name} T={landmark} non disponibile: {type(analysis_error).__name__}: {analysis_error}", "warning")

                if model_name != "Survival SVM" and subgroup_enabled and subgroup_group in Xte_raw.columns and landmark < subgroup_horizon:
                    residual_horizon = subgroup_horizon - landmark
                    try:
                        predicted_risk = 1.0 - _survival_matrix(model, Xte, np.asarray([residual_horizon]))[:, 0]
                        group_rows = subgroup_survival_summary(yte["event"], yte["time"], predicted_risk,
                            Xte_raw[subgroup_group], residual_horizon,
                            min_rows=subgroup_min_rows, min_events=subgroup_min_events,
                            numeric_bins=subgroup_numeric_bins,
                            included_levels=subgroup_included_levels,
                            excluded_levels=subgroup_excluded_levels)
                        results["subgroups"].extend({"model": model_name, "landmark": landmark,
                                                     "group_column": subgroup_group, **item} for item in group_rows)
                    except Exception as analysis_error:
                        db.append_log(run_id, f"Analisi sottogruppi {model_name} T={landmark} non disponibile: {type(analysis_error).__name__}: {analysis_error}", "warning")

                if model_name != "Survival SVM" and dose_response_enabled and landmark < dose_horizon:
                    try:
                        residual_horizon = dose_horizon - landmark
                        predicted_risk = 1.0 - _survival_matrix(model, Xte, np.asarray([residual_horizon]))[:, 0]
                        for exposure in dose_features:
                            dose_rows = dose_response_summary(yte["event"], yte["time"], predicted_risk,
                                Xte_raw[exposure], residual_horizon, bins=dose_bins,
                                min_rows=dose_min_rows, min_events=dose_min_events)
                            results["dose_response"].extend({"model": model_name, "landmark": landmark,
                                "feature": exposure, **item} for item in dose_rows)
                    except Exception as analysis_error:
                        db.append_log(run_id, f"Dose-response {model_name} T={landmark} non disponibile: {type(analysis_error).__name__}: {analysis_error}", "warning")

                if model_name != "Survival SVM" and clinical_synergy_enabled and synergy_exposures and synergy_modifiers and landmark < synergy_horizon:
                    try:
                        residual_horizon = synergy_horizon - landmark
                        predicted_risk = 1.0 - _survival_matrix(model, Xte, np.asarray([residual_horizon]))[:, 0]
                        synergy_rows = clinical_exposure_risk_summary(
                            yte["event"], predicted_risk, Xte_raw, Xte_raw,
                            synergy_exposures, synergy_modifiers,
                            min_rows=synergy_min_rows, bins=synergy_bins,
                            included_levels=synergy_included_levels,
                            excluded_levels=synergy_excluded_levels,
                            include_joint_profile=synergy_include_joint)
                        results["clinical_synergy"].extend(
                            {"model": model_name, "landmark": landmark,
                             "horizon_absolute": synergy_horizon, **item} for item in synergy_rows)
                    except Exception as analysis_error:
                        db.append_log(run_id, f"Matrice clinica/esposizione {model_name} T={landmark} non disponibile: {type(analysis_error).__name__}: {analysis_error}", "warning")

                if model_name != "Survival SVM" and joint_exposure_enabled and len(joint_exposures) >= 2 and landmark < joint_horizon:
                    try:
                        relative_horizon = joint_horizon - landmark
                        joint_risk = 1.0 - _survival_matrix(model, Xte, np.asarray([relative_horizon]))[:, 0]
                        associations, joint_cells, joint_points = joint_exposure_summary(
                            yte["event"], yte["time"], joint_risk, Xte_raw, joint_exposures,
                            joint_group, relative_horizon, bins=joint_bins,
                            min_rows=joint_min_rows, min_events=joint_min_events,
                            seed=seed + landmark)
                        results["joint_exposure_associations"].extend(
                            {"model": model_name, "landmark": landmark, "horizon_absolute": joint_horizon, **row}
                            for row in associations)
                        results["joint_exposure_cells"].extend(
                            {"model": model_name, "landmark": landmark, "horizon_absolute": joint_horizon, **row}
                            for row in joint_cells)
                        results["joint_exposure_points"].extend(
                            {"model": model_name, "landmark": landmark, "horizon_absolute": joint_horizon, **row}
                            for row in joint_points)
                        if not associations:
                            db.append_log(run_id, f"Esposizioni congiunte {model_name} T={landmark}: nessuna coppia ha dati numerici validi sufficienti.", "warning")
                    except Exception as analysis_error:
                        db.append_log(run_id, f"Esposizioni congiunte {model_name} T={landmark} non disponibili: {type(analysis_error).__name__}: {analysis_error}", "warning")

                if model_name != "Survival SVM" and partial_dependence_enabled and pdp_exposures and pdp_modifiers and landmark < pdp_horizon:
                    try:
                        residual_horizon = pdp_horizon - landmark
                        predict_risk = lambda raw: 1.0 - _survival_matrix(
                            model, preprocessor.transform(raw), np.asarray([residual_horizon]))[:, 0]
                        pdp_rows = partial_dependence_surface(Xte_raw, pdp_exposures,
                            pdp_modifiers, predict_risk, seed + landmark,
                            grid_size=pdp_grid_size, min_group=pdp_min_group)
                        results["partial_dependence"].extend({"model": model_name,
                            "landmark": landmark, "horizon_absolute": pdp_horizon, **item}
                            for item in pdp_rows)
                        if not pdp_rows:
                            db.append_log(run_id, f"PDP {model_name} T={landmark}: nessun gruppo ha raggiunto {pdp_min_group} osservazioni valide.", "warning")
                    except Exception as analysis_error:
                        db.append_log(run_id, f"PDP {model_name} T={landmark} non disponibile: {type(analysis_error).__name__}: {analysis_error}", "warning")

                if model_name != "Survival SVM" and multidimensional_profile_enabled and landmark < profile_horizon:
                    try:
                        profile_features = profile_features_selected
                        predicted_risk = 1.0 - _survival_matrix(model, Xte,
                            np.asarray([profile_horizon - landmark]))[:, 0]
                        rows_profile = multidimensional_profile(Xte_raw, predicted_risk, profile_features,
                            risk_groups=profile_risk_groups, max_rows=profile_max_rows)
                        results["multidimensional_profile"].extend({"model": model_name,
                            "landmark": landmark, "horizon_absolute": profile_horizon, **item}
                            for item in rows_profile)
                    except Exception as analysis_error:
                        db.append_log(run_id, f"Profilo multidimensionale {model_name} T={landmark} non disponibile: {type(analysis_error).__name__}: {analysis_error}", "warning")

                if model_name != "Survival SVM" and spatial_map_enabled and map_latitude and map_longitude and landmark < map_horizon:
                    try:
                        spatial_metrics, spatial_metric_metadata = {}, {}
                        if model_name == "Cox PH" and rap_enabled:
                            try:
                                rap_metrics, rap_metadata = _spatial_rap_metrics(
                                    model, preprocessor, Xtr_raw, Xte_raw, rap_age_column, rap_features)
                                spatial_metrics.update(rap_metrics)
                                spatial_metric_metadata.update(rap_metadata)
                                if not rap_metrics and map_params.get("map_metric") == "rap":
                                    db.append_log(run_id, f"Layer RAP territoriale Cox PH T={landmark} non disponibile: coefficienti o feature non compatibili.", "warning")
                            except Exception as metric_error:
                                db.append_log(run_id, f"Layer RAP territoriale Cox PH T={landmark} non disponibile: {type(metric_error).__name__}: {metric_error}", "warning")
                        if model_name == "XGBoost Cox" and map_shap_features:
                            try:
                                shap_metrics, shap_metadata = _spatial_shap_metrics(
                                    model, Xte, map_shap_features, preprocessor=preprocessor,
                                    seed=seed + landmark)
                                spatial_metrics.update(shap_metrics)
                                spatial_metric_metadata.update(shap_metadata)
                                if not shap_metrics:
                                    db.append_log(run_id, f"Layer SHAP territoriale XGBoost T={landmark} non disponibile per le feature selezionate.", "warning")
                            except Exception as metric_error:
                                db.append_log(run_id, f"Layer SHAP territoriale XGBoost T={landmark} non disponibile: {type(metric_error).__name__}: {metric_error}", "warning")
                        map_result = _spatial_risk_map(model, preprocessor, Xte_raw,
                            map_latitude, map_longitude, map_horizon - landmark,
                            model_name, landmark, out_dir, model_key,
                            exposure_columns=[column for column in map_context_columns
                                if column and column != map_ses and column not in {map_latitude, map_longitude}]
                                or [column for column in cfg.get("feature_roles", {}).get("pollutants", [])
                                    if column in Xte_raw.columns and column not in {map_latitude, map_longitude}][:10],
                            ses_column=map_ses,
                            area_column=map_area if map_area in Xte_raw.columns and map_area not in {map_latitude, map_longitude} else None,
                            spatial_metrics=spatial_metrics,
                            spatial_metric_metadata=spatial_metric_metadata)
                        if map_result:
                            results["spatial_maps"].append(map_result)
                            results["artifacts"].extend([
                                {"name": f"Mappa rischio {model_name} T={landmark}", "path": map_result["image"], "type": "image"},
                                {"name": f"Punti rischio {model_name} T={landmark}", "path": map_result["table"], "type": "csv"},
                            ])
                        else:
                            db.append_log(run_id, f"Mappa spaziale {model_name} T={landmark}: coordinate valide insufficienti.", "warning")
                    except Exception as analysis_error:
                        db.append_log(run_id, f"Mappa spaziale {model_name} T={landmark} non disponibile: {type(analysis_error).__name__}: {analysis_error}", "warning")

                if model_name != "Survival SVM" and exposure_scenario_enabled and scenario_exposures and landmark < scenario_horizon:
                    try:
                        results["scenarios"].extend(_exposure_scenario_rows(
                            model, preprocessor, Xte_raw, scenario_exposures, scenario_horizon - landmark,
                            scenario_change, scenario_targets, model_name, landmark, seed + landmark,
                            plausible_limits=scenario_limits))
                    except Exception as analysis_error:
                        db.append_log(run_id, f"Scenario esposizione {model_name} T={landmark} non disponibile: {type(analysis_error).__name__}: {analysis_error}", "warning")
                del model

            if age_baseline_enabled:
                if age_column not in Xtr.columns:
                    db.append_log(run_id, f"Benchmark solo età saltato: feature numerica '{age_column}' non disponibile dopo la codifica.", "warning")
                else:
                    try:
                        age_model = _make_model("Cox PH", seed, {"alpha": 0.01})
                        age_model.fit(Xtr[[age_column]], ytr)
                        age_risk = np.asarray(age_model.predict(Xte[[age_column]]), dtype=float)
                        age_cindex = _cindex(yte["event"], yte["time"], age_risk)
                        age_low, age_high = _bootstrap_ci(yte["event"], yte["time"], age_risk, reps, seed + landmark + 991) if bootstrap_enabled else (float("nan"), float("nan"))
                        age_name = "Age-only Cox PH"
                        model_predictions[age_name] = age_risk
                        results["metrics"].append({"model": age_name, "mode": "Benchmark solo età", "landmark": landmark,
                            "n_train": int(len(tr_idx)), "n_test": int(len(te_idx)), "events_test": int(yte["event"].sum()),
                            "c_index": age_cindex, "ci_low": age_low if np.isfinite(age_low) else None,
                            "ci_high": age_high if np.isfinite(age_high) else None})
                    except Exception as analysis_error:
                        db.append_log(run_id, f"Benchmark solo età T={landmark} non disponibile: {type(analysis_error).__name__}: {analysis_error}", "warning")

            if (rap_enabled and "Cox PH" in model_names and rap_age_column in Xtr.columns
                    and landmark < analysis_horizon and (models_dir / f"cox_t{landmark}.joblib").is_file()):
                cox_path = models_dir / f"cox_t{landmark}.joblib"
                try:
                    fitted = joblib.load(cox_path)
                    cox_model, fitted_preprocessor = fitted["model"], fitted["preprocessor"]
                    coefficient_map = dict(zip(Xtr.columns, np.asarray(cox_model.coef_, dtype=float)))
                    scales = getattr(fitted_preprocessor, "scale_factors_", {})
                    beta_age = coefficient_map.get(rap_age_column, 0.0) / scales.get(rap_age_column, 1.0)
                    if abs(beta_age) < 1e-12:
                        raise ValueError("il coefficiente Cox dell'età è nullo o non stimabile")
                    for feature in rap_features:
                        beta = coefficient_map.get(feature)
                        if beta is None:
                            continue
                        beta_raw = beta / scales.get(feature, 1.0)
                        exposure_increment = float(rap_increments.get(feature, rap_increment))
                        results["rap"].append({"model": "Cox PH", "landmark": landmark, "exposure": feature,
                            "exposure_increment": exposure_increment,
                            "exposure_unit": str(rap_units.get(feature) or "unità raw della feature"),
                            "age_column": rap_age_column,
                            "risk_advancement_period": float(beta_raw * exposure_increment / beta_age),
                            "interpretation": "equivalenza di rischio PH, non effetto causale"})
                except Exception as analysis_error:
                    db.append_log(run_id, f"RAP Cox T={landmark} non disponibile: {type(analysis_error).__name__}: {analysis_error}", "warning")

            if model_comparison_enabled and len(model_predictions) > 1:
                toward_reference = cfg.get("reference_preset") == "smc_toward"
                comparisons = paired_c_index_comparisons(yte["event"], yte["time"], model_predictions,
                    comparison_reps, 42 if toward_reference else seed + landmark + 313,
                    method="toward_source" if toward_reference else "paired_default")
                results["model_comparisons"].extend({"landmark": landmark, **row} for row in comparisons)
        if not results["metrics"]:
            raise ValueError("Nessun modello completato. Verifica numerosità, landmark e configurazione.")
        if results["bootstrap_distributions"]:
            bootstrap_table = pd.DataFrame(results["bootstrap_distributions"])
            bootstrap_table.to_csv(out_dir / "cindex_bootstrap_distributions.csv", index=False)
            results["artifacts"].append({"name": "Distribuzioni bootstrap del C-index",
                "path": "cindex_bootstrap_distributions.csv", "type": "csv"})
        joblib.dump(counterfactual_sets, out_dir / "counterfactual_data.joblib", compress=3)
        _write_brier_artifacts(results, out_dir)
        _write_cindex_comparison_artifacts(results["model_comparisons"], out_dir, results)
        _write_cox_hr_forest(results["cox_hazard_ratios"], out_dir, results)
        for key, name in (("model_comparisons", "Confronto appaiato modelli"),
                          ("subgroups", "Rischio descrittivo per sottogruppo"),
                          ("dose_response", "Dose-response descrittiva"),
                          ("clinical_synergy", "Rischio predetto per esposizione e profilo clinico"),
                          ("joint_exposure_cells", "Distribuzione congiunta e rischio predetto tra esposizioni"),
                          ("partial_dependence", "PDP stratificata per esposizione e profilo"),
                          ("shap_by_group", "Importanza SHAP per gruppo"),
                          ("multidimensional_profile", "Profilo multidimensionale per rischio"),
                          ("psm", "Propensity score matching"),
                          ("scenarios", "Scenari predittivi esposizione"),
                          ("rap", "Risk Advancement Period Cox"),
                          ("cox_hazard_ratios", "Hazard ratio Cox")):
            if results[key]:
                filename = f"{key}.csv"
                pd.DataFrame(results[key]).to_csv(out_dir / filename, index=False)
                if key != "model_comparisons":
                    results["artifacts"].append({"name": name, "path": filename, "type": "csv"})
        for key, filename, label in (("kaplan_meier_curves", "kaplan_meier_curves.csv", "Curve Kaplan–Meier per gruppo"),
                                     ("subgroup_risk_table", "subgroup_risk_table.csv", "Tabella soggetti a rischio per gruppo")):
            if results[key]:
                pd.DataFrame(results[key]).to_csv(out_dir / filename, index=False)
                results["artifacts"].append({"name": label, "path": filename, "type": "csv"})
        for key, filename, label in (("joint_exposure_associations", "joint_exposure_associations.csv", "Associazione osservata tra esposizioni"),
                                     ("joint_exposure_points", "joint_exposure_points_sample.csv", "Campione per grafici delle esposizioni congiunte")):
            if results[key]:
                pd.DataFrame(results[key]).to_csv(out_dir / filename, index=False)
                results["artifacts"].append({"name": label, "path": filename, "type": "csv"})
        if results["time_dependent_auc"]:
            pd.DataFrame(results["time_dependent_auc"]).to_csv(out_dir / "time_dependent_auc.csv", index=False)
            results["artifacts"].append({"name": "AUC time-dependent", "path": "time_dependent_auc.csv", "type": "csv"})
        pd.DataFrame(results["metrics"]).to_csv(out_dir / "metrics.csv", index=False)
        results["artifacts"].append({"name": "Metriche CSV", "path": "metrics.csv", "type": "csv"})
        results["configuration"] = cfg
        results["dataset_name"] = run["dataset"]["name"]
        configured_instances = cfg.get("analysis_instances", {})
        run_flags = cfg.get("analysis_flags", {})
        configured_modes = set(cfg.get("modes", []))
        def selected_for_run(module: str, enabled: bool) -> bool:
            if not enabled:
                return False
            if module == "baseline_models":
                return "baseline" in configured_modes
            if module == "landmark_models":
                return "landmark" in configured_modes
            flags = CATALOG_FLAGS.get(module, ())
            return any(run_flags.get(flag, False) for flag in flags) if flags else True
        results["analysis_provenance"] = [
            {"instance_id": item.get("id"), "module": item.get("base_module"),
             "enabled": bool(item.get("enabled", True)),
             "selected_for_run": selected_for_run(item.get("base_module"), bool(item.get("enabled", True))),
             "schema_version": item.get("schema_version", 1),
             "params": configured_instances.get(item.get("base_module"), {}),
             "formula": item.get("formula") if item.get("base_module") == "custom_map_index" else None}
            for item in cfg.get("analysis_catalog", [])
        ]
        results["provenance"] = {
            "dataset_sha256": run["dataset"].get("profile", {}).get("sha256"),
            "preset": cfg.get("reference_preset"),
            "seed": seed,
            "test_size": test_size,
            "time_unit": cfg.get("time_unit", "unità temporali"),
            "split_strategy": ("grouped_subject" if subject_id_column else "stratified_rows"),
            "subject_id_column": subject_id_column,
            "models": model_names,
            "landmarks": landmark_values,
            "counterfactual_profiles_saved": bool(counterfactual_sets),
        }
        results["artifacts"].append({"name": "Risultati completi JSON", "path": "results.json", "type": "json"})
        non_finite_paths: list[str] = []
        results = _json_safe(results, non_finite_paths=non_finite_paths)
        safe_config = _json_safe(cfg)
        if non_finite_paths:
            db.append_log(run_id,
                          "Valori numerici non definiti salvati come null: "
                          + ", ".join(non_finite_paths[:20]), "warning")
        (out_dir / "results.json").write_text(json.dumps(results, indent=2, allow_nan=False), encoding="utf-8")
        (out_dir / "manifest.json").write_text(json.dumps({
            "run_id": run_id, "dataset_name": run["dataset"]["name"],
            "provenance": results["provenance"], "configuration": safe_config,
            "artifacts": results["artifacts"]}, indent=2, allow_nan=False), encoding="utf-8")
        db.update_run(run_id, status="completed", stage="Completata", progress=100,
                      results_json=results, error=None)
        db.append_log(run_id, "Pipeline completata; artefatti salvati nel volume persistente.")
    except Exception as exc:
        message = f"{type(exc).__name__}: {exc}"
        db.append_log(run_id, message, "error")
        db.append_log(run_id, traceback.format_exc()[-5000:], "debug")
        db.update_run(run_id, status="failed", stage="Errore", error=message)
