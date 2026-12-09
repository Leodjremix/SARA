"""Reusable post-training analyses shared by the SMC paper pipelines."""
from __future__ import annotations

from itertools import combinations

import numpy as np
import pandas as pd


def c_index(event, duration, risk) -> float:
    from sksurv.metrics import concordance_index_censored

    return float(concordance_index_censored(
        np.asarray(event, dtype=bool), np.asarray(duration, dtype=float), np.asarray(risk, dtype=float)
    )[0])


def paired_c_index_comparisons(event, duration, predictions: dict[str, np.ndarray],
                               bootstrap_reps: int, seed: int,
                               method: str = "paired_default") -> list[dict]:
    """Paired bootstrap of held-out C-index differences using identical rows.

    ``toward_source`` reproduces the Toward script's legacy MT19937 draw
    sequence and decision rule: one shared test resample per replicate, skip
    draws with at most five events, and call superiority when the percentile
    95% interval for XGBoost minus Cox excludes zero.
    """
    event = np.asarray(event, dtype=bool)
    duration = np.asarray(duration, dtype=float)
    if method == "toward_source":
        names = list(predictions)
        if len(names) < 2:
            return []
        risk = {name: np.asarray(predictions[name], dtype=float).reshape(-1) for name in names}
        if any(len(values) != len(event) for values in risk.values()) or len(duration) != len(event):
            raise ValueError("Etichette e predizioni devono avere lo stesso numero di record.")
        rng = np.random.RandomState(int(seed))
        paired: dict[tuple[str, str], list[float]] = {
            pair: [] for pair in combinations(names, 2)
        }
        for _ in range(max(20, int(bootstrap_reps))):
            indices = rng.randint(0, len(event), len(event))
            event_boot = event[indices]
            if int(event_boot.sum()) <= 5:
                continue
            try:
                scores = {
                    name: c_index(event_boot, duration[indices], values[indices])
                    for name, values in risk.items()
                }
            except Exception:
                continue
            for first, second in paired:
                paired[(first, second)].append(scores[first] - scores[second])

        rows = []
        for (first, second), differences in paired.items():
            if not differences:
                continue
            values = np.asarray(differences, dtype=float)
            low, high = (float(value) for value in np.quantile(values, [0.025, 0.975]))
            is_xgb_cox = "xgboost" in first.lower() and "cox" in second.lower()
            excludes_zero = low > 0 or high < 0
            rows.append({
                "model_a": first, "model_b": second,
                "delta_c_index": c_index(event, duration, risk[first]) - c_index(event, duration, risk[second]),
                "ci_low": low, "ci_high": high,
                "bootstrap_p_value": None,
                "bootstrap_mean_delta_c_index": float(values.mean()),
                "probability_a_better": float(np.mean(values > 0)),
                "bootstrap_valid": int(len(values)),
                "bootstrap_differences": values.tolist(),
                "method": "toward_source_bootstrap",
                "significance_method": "paper_percentile_ci_excludes_zero" if is_xgb_cox else "descriptive_percentile_ci",
                "significant_by_ci": bool(excludes_zero) if is_xgb_cox else None,
            })
        return rows
    if method != "paired_default":
        raise ValueError(f"Metodo bootstrap appaiato non riconosciuto: {method}")
    names = sorted(predictions)
    if len(names) < 2:
        return []
    rng = np.random.default_rng(seed)
    rows = []
    for first, second in combinations(names, 2):
        risk_first = np.asarray(predictions[first], dtype=float)
        risk_second = np.asarray(predictions[second], dtype=float)
        point = c_index(event, duration, risk_first) - c_index(event, duration, risk_second)
        differences = []
        for _ in range(max(20, int(bootstrap_reps))):
            indices = rng.integers(0, len(event), len(event))
            if event[indices].sum() < 2 or (~event[indices]).sum() < 2:
                continue
            try:
                differences.append(c_index(event[indices], duration[indices], risk_first[indices])
                                   - c_index(event[indices], duration[indices], risk_second[indices]))
            except (ValueError, ZeroDivisionError):
                continue
        if not differences:
            continue
        low, high = np.quantile(differences, [0.025, 0.975])
        p_boot = min(1.0, 2 * min(float(np.mean(np.asarray(differences) <= 0)),
                                  float(np.mean(np.asarray(differences) >= 0))))
        rows.append({
            "model_a": first, "model_b": second,
            "delta_c_index": float(point), "ci_low": float(low), "ci_high": float(high),
            "bootstrap_p_value": float(p_boot), "probability_a_better": float(np.mean(np.asarray(differences) > 0)),
            "bootstrap_valid": int(len(differences)),
        })
    return rows


def permutation_c_index_importance(model, X: pd.DataFrame, event, duration,
                                   repeats: int = 3, seed: int = 42,
                                   max_rows: int = 1500) -> list[dict]:
    """Held-out decrease in C-index after permuting each feature."""
    if X.empty or not len(X.columns):
        return []
    event = np.asarray(event, dtype=bool)
    duration = np.asarray(duration, dtype=float)
    if len(X) > max_rows:
        selected = np.random.default_rng(seed).choice(len(X), max_rows, replace=False)
        X = X.iloc[np.sort(selected)].copy()
        event, duration = event[selected], duration[selected]
    base = c_index(event, duration, model.predict(X))
    rng = np.random.default_rng(seed)
    rows = []
    for column in X.columns:
        drops = []
        for _ in range(max(1, int(repeats))):
            shuffled = X.copy()
            shuffled[column] = rng.permutation(shuffled[column].to_numpy())
            try:
                drops.append(base - c_index(event, duration, model.predict(shuffled)))
            except (ValueError, ZeroDivisionError):
                continue
        if drops:
            rows.append({"feature": str(column), "importance": float(np.mean(drops)),
                         "ci_low": float(np.quantile(drops, 0.025)),
                         "ci_high": float(np.quantile(drops, 0.975)),
                         "source": "Permutation · Δ C-index test"})
    return sorted(rows, key=lambda row: row["importance"], reverse=True)


def shap_relative_importance_bootstrap(shap_values, feature_names: list[str],
                                       bootstrap_reps: int = 300, seed: int = 42,
                                       top_k: int = 20) -> list[dict]:
    """Relative mean-absolute SHAP importance with row-bootstrap percentile CIs.

    The denominator intentionally stays fixed at the sum of the point-estimate
    importances. This matches the Toward paper script, which converts each
    bootstrap endpoint to a percentage of the point-estimate total.
    """
    values = np.asarray(shap_values, dtype=float)
    if values.ndim == 3 and values.shape[-1] == 1:
        values = values[..., 0]
    if values.ndim != 2:
        raise ValueError(f"SHAP deve essere una matrice 2D; ricevuta forma {values.shape}.")
    if values.shape[1] != len(feature_names):
        raise ValueError("Il numero di colonne SHAP non corrisponde alle feature.")
    if values.shape[0] < 2 or values.shape[1] < 1:
        raise ValueError("Servono almeno due righe e una feature per il bootstrap SHAP.")
    if not np.isfinite(values).all():
        raise ValueError("La matrice SHAP contiene valori non finiti.")

    absolute = np.abs(values)
    point = absolute.mean(axis=0)
    total = float(point.sum())
    if not np.isfinite(total) or total <= 0:
        raise ValueError("La somma dell'importanza SHAP puntuale deve essere positiva.")

    repetitions = max(1, int(bootstrap_reps))
    rng = np.random.RandomState(int(seed))
    boot = np.empty((repetitions, values.shape[1]), dtype=float)
    for iteration in range(repetitions):
        indices = rng.randint(0, values.shape[0], values.shape[0])
        boot[iteration] = absolute[indices].mean(axis=0)
    low, high = np.quantile(boot, [0.025, 0.975], axis=0)

    rows = [{
        "feature": str(feature_names[index]),
        "relative_shap_importance_pct": float(point[index] / total * 100),
        "ci_low_pct": float(low[index] / total * 100),
        "ci_high_pct": float(high[index] / total * 100),
        "absolute_mean_shap": float(point[index]),
        "n_cohort": int(values.shape[0]),
        "bootstrap_reps": repetitions,
        "bootstrap_seed": int(seed),
        "method": "mean_abs_shap_row_bootstrap_fixed_point_total",
    } for index in range(values.shape[1])]
    rows.sort(key=lambda row: row["relative_shap_importance_pct"], reverse=True)
    return rows[:max(1, int(top_k))]


def subgroup_survival_summary(event, duration, predicted_risk, group_values: pd.Series,
                              horizon: float, min_rows: int = 30, min_events: int = 5,
                              numeric_bins: int = 5, included_levels: list[str] | None = None,
                              excluded_levels: list[str] | None = None) -> list[dict]:
    """Observed Kaplan–Meier risk and predicted risk by group; descriptive only."""
    from sksurv.nonparametric import kaplan_meier_estimator

    event = np.asarray(event, dtype=bool)
    duration = np.asarray(duration, dtype=float)
    predicted_risk = np.asarray(predicted_risk, dtype=float)
    groups = group_values.reset_index(drop=True)
    if pd.api.types.is_numeric_dtype(groups) and groups.nunique(dropna=True) > 12:
        groups = pd.qcut(groups, q=min(int(numeric_bins), max(2, len(groups) // min_rows)), duplicates="drop")
    groups = groups.astype("string").fillna("__missing__").astype(str)
    include, exclude = set(included_levels or []), set(excluded_levels or [])
    rows = []
    for group in sorted(groups.unique()):
        if (include and group not in include) or group in exclude:
            continue
        mask = (groups == group).to_numpy()
        n, events = int(mask.sum()), int(event[mask].sum())
        if n < min_rows or events < min_events:
            continue
        km_times, km_survival = kaplan_meier_estimator(event[mask], duration[mask])
        index = int(np.searchsorted(km_times, horizon, side="right") - 1)
        observed = float(1.0 - km_survival[index]) if index >= 0 else 0.0
        try:
            concordance = c_index(event[mask], duration[mask], predicted_risk[mask])
        except (ValueError, ZeroDivisionError):
            concordance = None
        rows.append({"group": str(group), "n": n, "events": events,
                     "predicted_risk": float(np.mean(predicted_risk[mask])),
                     "observed_risk_km": observed, "c_index": concordance,
                     "horizon": float(horizon)})
    return rows


def kaplan_meier_group_curves(event, duration, group_values: pd.Series,
                              horizon: float, min_rows: int = 30,
                              min_events: int = 5, max_points: int = 250,
                              numeric_bins: int = 5, included_levels: list[str] | None = None,
                              excluded_levels: list[str] | None = None) -> tuple[list[dict], list[dict]]:
    """Compact interactive KM curves and risk tables for test-set groups."""
    from sksurv.nonparametric import kaplan_meier_estimator

    event = np.asarray(event, dtype=bool)
    duration = np.asarray(duration, dtype=float)
    groups = group_values.reset_index(drop=True)
    if pd.api.types.is_numeric_dtype(groups) and groups.nunique(dropna=True) > 12:
        groups = pd.qcut(groups, q=min(int(numeric_bins), max(2, len(groups) // min_rows)),
                          duplicates="drop").astype("string")
    groups = groups.astype("string").fillna("__missing__").astype(str)
    include, exclude = set(included_levels or []), set(excluded_levels or [])
    curve_rows, risk_rows = [], []
    risk_times = np.linspace(0.0, float(horizon), 5)
    for group in sorted(groups.unique()):
        if (include and group not in include) or group in exclude:
            continue
        mask = (groups == group).to_numpy()
        n, events = int(mask.sum()), int(event[mask].sum())
        if n < min_rows or events < min_events:
            continue
        km_times, km_survival = kaplan_meier_estimator(event[mask], duration[mask])
        curve_times = np.unique(np.concatenate(([0.0], km_times[km_times < horizon], [float(horizon)])))
        if len(curve_times) > max_points:
            keep = np.linspace(0, len(curve_times) - 1, max(2, int(max_points))).astype(int)
            curve_times = curve_times[np.unique(keep)]
        indices = np.searchsorted(km_times, curve_times, side="right") - 1
        survival = np.where(indices >= 0, km_survival[np.maximum(indices, 0)], 1.0)
        for time, value in zip(curve_times, survival):
            curve_rows.append({"group": group, "time": float(time),
                               "survival": float(value), "n": n, "events": events})
        group_duration = duration[mask]
        group_event = event[mask]
        for time in risk_times:
            risk_rows.append({"group": group, "time": float(time),
                              "n_at_risk": int(np.sum(group_duration >= time)),
                              "events": int(np.sum(group_event & (group_duration <= time))),
                              "n": n})
    return curve_rows, risk_rows


def dose_response_summary(event, duration, predicted_risk, exposure: pd.Series,
                          horizon: float, bins: int = 5,
                          min_rows: int = 20, min_events: int = 3) -> list[dict]:
    """Descriptive exposure quantiles with KM risk and held-out predicted risk."""
    from sksurv.nonparametric import kaplan_meier_estimator

    values = pd.to_numeric(exposure, errors="coerce").reset_index(drop=True)
    event = np.asarray(event, dtype=bool)
    duration = np.asarray(duration, dtype=float)
    predicted_risk = np.asarray(predicted_risk, dtype=float)
    valid = values.notna().to_numpy()
    if valid.sum() < min_rows:
        return []
    try:
        codes = pd.qcut(values[valid], q=min(bins, values[valid].nunique()), labels=False,
                        duplicates="drop").to_numpy()
    except ValueError:
        return []
    positions = np.flatnonzero(valid)
    rows = []
    for code in sorted(np.unique(codes)):
        selected = np.zeros(len(values), dtype=bool)
        selected[positions] = codes == code
        n, event_count = int(selected.sum()), int(event[selected].sum())
        if n < min_rows or event_count < min_events:
            continue
        km_times, km_survival = kaplan_meier_estimator(event[selected], duration[selected])
        index = int(np.searchsorted(km_times, horizon, side="right") - 1)
        observed_risk = float(1 - km_survival[index]) if index >= 0 else 0.0
        rows.append({"exposure_bin": f"Q{int(code) + 1}", "n": n, "events": event_count,
                     "exposure_mean": float(values.to_numpy()[selected].mean()),
                     "exposure_min": float(values.to_numpy()[selected].min()),
                     "exposure_max": float(values.to_numpy()[selected].max()),
                     "predicted_risk": float(predicted_risk[selected].mean()),
                     "observed_risk_km": observed_risk, "horizon": float(horizon)})
    return rows


def _modifier_category(values: pd.Series) -> pd.Series:
    values = values.reset_index(drop=True)
    numeric = pd.to_numeric(values, errors="coerce")
    if numeric.notna().sum() == values.notna().sum() and numeric.nunique(dropna=True) > 12:
        try:
            codes = pd.qcut(numeric, q=3, labels=False, duplicates="drop")
            unique = sorted(codes.dropna().unique().astype(int))
            labels = ["Basso", "Alto"] if len(unique) == 2 else ["Basso", "Medio", "Alto"]
            return codes.map(dict(zip(unique, labels))).astype("string")
        except ValueError:
            pass
    return values.astype("string")


def joint_exposure_summary(event, duration, predicted_risk, frame: pd.DataFrame,
                          exposure_columns: list[str], group_column: str | None,
                          horizon: float, bins: int = 3, min_rows: int = 15,
                          min_events: int = 3, max_points_per_pair: int = 160,
                          seed: int = 42) -> tuple[list[dict], list[dict], list[dict]]:
    """Describe observed exposure association and held-out predicted joint risk.

    Returns pair/group Spearman associations, binned joint-risk cells, and a
    bounded sample for the interactive scatter plot. Observed association and
    model-predicted risk are deliberately separate outputs.
    """
    from sksurv.nonparametric import kaplan_meier_estimator

    selected = list(dict.fromkeys(column for column in exposure_columns if column in frame.columns))
    if len(selected) < 2:
        return [], [], []
    selected = selected[:6]
    data = frame.reset_index(drop=True).copy()
    event = np.asarray(event, dtype=bool)
    duration = np.asarray(duration, dtype=float)
    predicted_risk = np.asarray(predicted_risk, dtype=float)
    if not (len(data) == len(event) == len(duration) == len(predicted_risk)):
        raise ValueError("Le righe delle esposizioni non corrispondono a eventi, durata e predizioni.")
    has_group = bool(group_column and group_column in data.columns)
    groups = (_modifier_category(data[group_column]).fillna("__Mancante__").astype(str)
              if has_group else pd.Series("Tutti i gruppi", index=data.index))
    if groups.nunique() > 12:
        common = set(groups.value_counts().head(11).index)
        groups = groups.where(groups.isin(common), "Altri gruppi")

    associations, cells, points = [], [], []
    pair_number = 0
    for index, exposure_x in enumerate(selected):
        x = pd.to_numeric(data[exposure_x], errors="coerce")
        for exposure_y in selected[index + 1:]:
            y = pd.to_numeric(data[exposure_y], errors="coerce")
            valid = (x.notna() & y.notna() & np.isfinite(predicted_risk)
                     & np.isfinite(duration) & (duration > 0))
            if int(valid.sum()) < min_rows or x[valid].nunique() < 2 or y[valid].nunique() < 2:
                continue
            try:
                x_codes = pd.qcut(x[valid], q=min(int(bins), int(x[valid].nunique())),
                                  labels=False, duplicates="drop")
                y_codes = pd.qcut(y[valid], q=min(int(bins), int(y[valid].nunique())),
                                  labels=False, duplicates="drop")
            except ValueError:
                continue
            positions = np.flatnonzero(valid.to_numpy())
            x_bins = pd.Series(index=data.index, dtype="object")
            y_bins = pd.Series(index=data.index, dtype="object")
            x_bins.iloc[positions] = [f"Q{int(code) + 1}" for code in x_codes]
            y_bins.iloc[positions] = [f"Q{int(code) + 1}" for code in y_codes]
            pair_groups = groups[valid].astype(str)
            contexts = [("Tutti i gruppi", "all", valid)]
            if has_group:
                contexts.extend((group, "subgroup", valid & groups.astype(str).eq(group))
                                for group in sorted(pair_groups.unique(), key=lambda value: value.casefold()))
            for group, group_scope, group_mask in contexts:
                n_pair = int(group_mask.sum())
                rho = float(x[group_mask].corr(y[group_mask], method="spearman")) if n_pair >= 3 else None
                associations.append({"exposure_x": exposure_x, "exposure_y": exposure_y,
                    "group": group, "group_scope": group_scope, "n": n_pair, "spearman_rho": rho,
                    "interpretation": "associazione osservata; non è l'interazione predetta dal modello"})
                observed_pairs = sorted(set(zip(x_bins[group_mask], y_bins[group_mask])))
                for x_bin, y_bin in observed_pairs:
                    cell = group_mask & x_bins.eq(x_bin) & y_bins.eq(y_bin)
                    cell_n = int(cell.sum())
                    event_n = int(event[cell.to_numpy()].sum())
                    predicted = float(predicted_risk[cell.to_numpy()].mean()) if cell_n >= min_rows else None
                    observed = None
                    if cell_n >= min_rows and event_n >= min_events:
                        km_times, km_survival = kaplan_meier_estimator(event[cell.to_numpy()], duration[cell.to_numpy()])
                        km_index = int(np.searchsorted(km_times, horizon, side="right") - 1)
                        observed = float(1 - km_survival[km_index]) if km_index >= 0 else 0.0
                    cells.append({"exposure_x": exposure_x, "exposure_y": exposure_y,
                        "group": group, "group_scope": group_scope,
                        "x_bin": str(x_bin), "y_bin": str(y_bin),
                        "x_mean": float(x[cell].mean()), "y_mean": float(y[cell].mean()),
                        "n": cell_n, "events": event_n, "predicted_risk": predicted,
                        "observed_risk_km": observed, "horizon": float(horizon),
                        "cell_supported": bool(cell_n >= min_rows),
                        "observed_supported": bool(cell_n >= min_rows and event_n >= min_events)})

            for point_group, point_scope, point_mask in contexts:
                pair_frame = data.loc[point_mask, [exposure_x, exposure_y]].copy()
                pair_frame["group"] = point_group
                pair_frame["predicted_risk"] = predicted_risk[point_mask.to_numpy()]
                pair_frame["event"] = event[point_mask.to_numpy()].astype(int)
                pair_frame["pair_n"] = int(point_mask.sum())
                pair_frame = pair_frame.sample(n=min(int(max_points_per_pair), len(pair_frame)),
                                               random_state=int(seed) + pair_number)
                points.extend({"exposure_x": exposure_x, "exposure_y": exposure_y,
                    "x": float(row[exposure_x]), "y": float(row[exposure_y]),
                    "group": str(row["group"]), "group_scope": point_scope,
                    "predicted_risk": float(row["predicted_risk"]),
                    "event": int(row["event"]), "pair_n": int(row["pair_n"])}
                    for _, row in pair_frame.iterrows())
            pair_number += 1
    return associations, cells, points


def _modifier_profiles(frame: pd.DataFrame, columns: list[str], include_joint: bool = True,
                       min_joint_rows: int = 15) -> list[tuple[str, pd.Series]]:
    profiles = [(column, _modifier_category(frame[column])) for column in columns if column in frame]
    available = [column for column in columns if column in frame]
    if include_joint and len(available) >= 2:
        components = pd.DataFrame({column: _modifier_category(frame[column]) for column in available})
        joint = components.fillna("__missing__").astype("string").agg(" × ".join, axis=1)
        counts = joint.value_counts()
        common = set(counts[counts >= int(min_joint_rows)].head(12).index)
        joint = joint.where(joint.isin(common), "Altri profili")
        profiles.append((" × ".join(available), joint))
    return profiles


def clinical_exposure_risk_summary(event, predicted_risk, exposure_frame: pd.DataFrame,
                                   clinical_frame: pd.DataFrame, exposure_columns: list[str],
                                   clinical_columns: list[str], min_rows: int = 15,
                                   bins: int = 3, included_levels: list[str] | None = None,
                                   excluded_levels: list[str] | None = None,
                                   include_joint_profile: bool = True) -> list[dict]:
    """Held-out predicted risk by exposure tertile and selected/joint profile."""
    event = np.asarray(event, dtype=bool)
    predicted_risk = np.asarray(predicted_risk, dtype=float)
    profiles = _modifier_profiles(clinical_frame, clinical_columns,
        include_joint=include_joint_profile, min_joint_rows=min_rows)
    include, exclude = set(included_levels or []), set(excluded_levels or [])
    rows = []
    for exposure in exposure_columns:
        if exposure not in exposure_frame:
            continue
        values = pd.to_numeric(exposure_frame[exposure], errors="coerce").reset_index(drop=True)
        valid_values = values.notna().to_numpy() & np.isfinite(predicted_risk)
        if valid_values.sum() < min_rows or values[valid_values].nunique() < 2:
            continue
        try:
            codes = pd.qcut(values[valid_values], q=min(bins, values[valid_values].nunique()),
                            labels=False, duplicates="drop").to_numpy()
        except ValueError:
            continue
        positions = np.flatnonzero(valid_values)
        unique_codes = sorted(np.unique(codes))
        if len(unique_codes) < 2:
            continue
        bin_names = (["Basso", "Alto"] if len(unique_codes) == 2 else
                     ["Basso", "Medio", "Alto"] if len(unique_codes) == 3 else
                     [f"Q{int(code) + 1}" for code in unique_codes])
        labels = {int(code): label for code, label in zip(unique_codes, bin_names)}
        for clinical, clinical_values in profiles:
            valid = valid_values & clinical_values.notna().to_numpy()
            if valid.sum() < min_rows:
                continue
            levels = sorted(clinical_values[valid].astype(str).unique())
            for level in levels:
                if (include and level not in include) or level in exclude:
                    continue
                clinical_mask = valid & clinical_values.astype("string").eq(level).fillna(False).to_numpy()
                for code in sorted(np.unique(codes)):
                    selected = np.zeros(len(values), dtype=bool)
                    selected[positions] = codes == code
                    selected &= clinical_mask
                    n = int(selected.sum())
                    if n < min_rows:
                        continue
                    rows.append({"exposure": exposure, "exposure_bin": labels[int(code)],
                                 "exposure_mean": float(values.to_numpy()[selected].mean()),
                                 "clinical_feature": clinical, "clinical_level": level,
                                 "predicted_risk": float(np.mean(predicted_risk[selected])),
                                 "n": n, "events": int(event[selected].sum())})
    return rows


def partial_dependence_surface(frame: pd.DataFrame, exposures: list[str], modifiers: list[str],
                               predict_risk, seed: int = 42, max_rows: int = 600,
                               grid_size: int = 9, min_group: int = 10) -> list[dict]:
    """Stratified partial dependence for an exposure across clinical/SES groups."""
    if frame.empty:
        return []
    sample = frame.sample(n=min(int(max_rows), len(frame)), random_state=seed).copy()
    rows: list[dict] = []
    for exposure in exposures:
        if exposure not in sample.columns:
            continue
        exposure_values = pd.to_numeric(sample[exposure], errors="coerce")
        valid_exposure = exposure_values.notna()
        if int(valid_exposure.sum()) < 10:
            continue
        grid = np.unique(np.nanquantile(exposure_values[valid_exposure], np.linspace(.05, .95, grid_size)))
        if len(grid) < 2:
            continue
        for modifier, modifier_values in _modifier_profiles(sample, modifiers):
            if modifier == exposure or (" × " in modifier and exposure in modifier.split(" × ")):
                continue
            groups = modifier_values.fillna("__missing__").astype(str)
            for group in sorted(groups.unique()):
                selected = (groups == group).to_numpy() & valid_exposure.to_numpy()
                if int(selected.sum()) < int(min_group):
                    continue
                subset = sample.loc[selected].copy()
                for quantile, value in enumerate(grid, start=1):
                    scenario = subset.copy()
                    scenario[exposure] = float(value)
                    risk = np.asarray(predict_risk(scenario), dtype=float)
                    risk = risk[np.isfinite(risk)]
                    if not len(risk):
                        continue
                    rows.append({"exposure": exposure, "modifier": modifier,
                        "modifier_level": str(group), "exposure_value": float(value),
                        "exposure_quantile": int(quantile), "predicted_risk": float(np.mean(risk)),
                        "n": int(len(risk)), "method": "PDP stratificata sul test set"})
    return rows


def multidimensional_profile(frame: pd.DataFrame, predicted_risk: np.ndarray,
                             features: list[str], max_rows: int = 2000,
                             risk_groups: int = 3) -> list[dict]:
    """Standardized numeric feature profile across predicted-risk tertiles."""
    columns = [column for column in features if column in frame.columns
               and pd.api.types.is_numeric_dtype(frame[column])]
    if len(columns) < 3 or frame.empty:
        return []
    risk_values = np.asarray(predicted_risk, dtype=float)
    if len(frame) > max_rows:
        indices = np.linspace(0, len(frame) - 1, max_rows).astype(int)
        frame = frame.iloc[indices].copy()
        risk_values = risk_values[indices]
    values = frame[columns].apply(pd.to_numeric, errors="coerce")
    means = values.mean()
    scales = values.std(ddof=0).replace(0, np.nan).fillna(1.0)
    standardized = (values - means) / scales
    try:
        risk_codes = pd.qcut(pd.Series(risk_values, index=frame.index), q=int(risk_groups),
                             labels=False, duplicates="drop")
    except ValueError:
        return []
    labels = ({0: "Rischio basso", 1: "Rischio medio", 2: "Rischio alto"} if int(risk_groups) == 3
              else {i: f"Gruppo rischio {i + 1}" for i in range(int(risk_groups))})
    rows = []
    for code in sorted(risk_codes.dropna().unique().astype(int)):
        selected = risk_codes == code
        n = int(selected.sum())
        for column in columns:
            observed = values.loc[selected, column].dropna()
            scaled = standardized.loc[selected, column].dropna()
            if len(observed):
                rows.append({"risk_group": labels.get(code, f"Gruppo {code + 1}"),
                    "feature": column, "n": n, "mean": float(observed.mean()),
                    "median": float(observed.median()),
                    "standardized_mean": float(scaled.mean()) if len(scaled) else 0.0})
    return rows


def propensity_score_survival_match(frame: pd.DataFrame, treatment_column: str,
                                   treated_value: str, confounders: list[str],
                                   time_column: str, event_column: str,
                                   horizon: float, bootstrap_reps: int = 200,
                                   seed: int = 42, caliper_sd: float = 0.2) -> dict:
    """Exploratory 1:1 nearest-logit matching and KM risk contrast.

    This estimates a matched-sample association. It does not control unmeasured
    confounding and must not be presented as causal without design justification.
    """
    from sklearn.compose import ColumnTransformer
    from sklearn.impute import SimpleImputer
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import Pipeline
    from sklearn.preprocessing import OneHotEncoder, StandardScaler
    from sksurv.nonparametric import kaplan_meier_estimator

    if not confounders:
        raise ValueError("Seleziona almeno un confondente pre-trattamento.")
    required = [treatment_column, time_column, event_column, *confounders]
    missing = [column for column in required if column not in frame.columns]
    if missing:
        raise ValueError("Colonne PSM non trovate: " + ", ".join(missing))
    treatment_values = frame[treatment_column].dropna().astype("string").str.strip().str.casefold().unique()
    def normalize_level(value):
        text = str(value).strip().casefold()
        try:
            number = float(text)
            if np.isfinite(number):
                return format(number, ".15g")
        except (TypeError, ValueError):
            pass
        return text
    treated_key = normalize_level(treated_value)
    if len(treatment_values) != 2:
        raise ValueError(f"La variabile trattamento deve essere binaria; trovati {len(treatment_values)} valori.")
    valid_treatment = frame[treatment_column].notna().to_numpy()
    treatment_series = frame.loc[valid_treatment, treatment_column].map(normalize_level).eq(treated_key)
    treatment = treatment_series.to_numpy(dtype=int)
    if treatment.sum() == 0 or treatment.sum() == len(treatment):
        raise ValueError(f"Il valore trattato '{treated_value}' non identifica un gruppo presente con un controllo.")
    X = frame.loc[valid_treatment, confounders].copy().reset_index(drop=True)
    duration = pd.to_numeric(frame.loc[valid_treatment, time_column], errors="coerce").to_numpy(dtype=float)
    event = pd.to_numeric(frame.loc[valid_treatment, event_column], errors="coerce").eq(1).to_numpy(dtype=bool)
    valid_outcome = np.isfinite(duration) & (duration > 0) & np.isfinite(event.astype(float))
    if not valid_outcome.all():
        X, treatment, duration, event = X.loc[valid_outcome].reset_index(drop=True), treatment[valid_outcome], duration[valid_outcome], event[valid_outcome]
    if min(int(treatment.sum()), int((treatment == 0).sum())) < 10:
        raise ValueError("PSM richiede almeno 10 osservazioni in ciascun gruppo.")

    numeric = [column for column in X.columns if pd.api.types.is_numeric_dtype(X[column])]
    categorical = [column for column in X.columns if column not in numeric]
    transformers = []
    if numeric:
        transformers.append(("numeric", Pipeline([("imputer", SimpleImputer(strategy="median")),
                                                    ("scale", StandardScaler())]), numeric))
    if categorical:
        transformers.append(("categorical", Pipeline([("imputer", SimpleImputer(strategy="constant", fill_value="__missing__")),
                                                        ("onehot", OneHotEncoder(handle_unknown="ignore", sparse_output=False))]), categorical))
    design = ColumnTransformer(transformers, remainder="drop").fit_transform(X)
    design = np.asarray(design, dtype=float)
    if not np.isfinite(design).all():
        raise ValueError("I confondenti contengono valori non numerici non gestibili dal PSM.")
    propensity = LogisticRegression(max_iter=1000, solver="lbfgs").fit(design, treatment).predict_proba(design)[:, 1]
    logits = np.log(np.clip(propensity, 1e-6, 1 - 1e-6) / np.clip(1 - propensity, 1e-6, 1))
    caliper = float(caliper_sd) * float(np.std(logits, ddof=1))
    if not np.isfinite(caliper) or caliper <= 0:
        raise ValueError("Il propensity score non presenta variabilità sufficiente per il matching.")

    treated_indices = np.flatnonzero(treatment == 1)
    control_indices = np.flatnonzero(treatment == 0)
    # Keep only each treated subject's ten nearest caliper-compatible controls;
    # this avoids allocating a treated-by-control distance matrix on large cohorts.
    sorted_controls = control_indices[np.argsort(logits[control_indices])]
    sorted_control_logits = logits[sorted_controls]
    candidates = []
    for treated_idx in treated_indices:
        insertion = int(np.searchsorted(sorted_control_logits, logits[treated_idx]))
        left, right = insertion - 1, insertion
        nearest = []
        while len(nearest) < 10 and (left >= 0 or right < len(sorted_controls)):
            left_distance = abs(float(logits[treated_idx] - sorted_control_logits[left])) if left >= 0 else float("inf")
            right_distance = abs(float(logits[treated_idx] - sorted_control_logits[right])) if right < len(sorted_controls) else float("inf")
            if min(left_distance, right_distance) > caliper:
                break
            if left_distance <= right_distance:
                nearest.append((left_distance, int(sorted_controls[left])))
                left -= 1
            else:
                nearest.append((right_distance, int(sorted_controls[right])))
                right += 1
        candidates.extend((distance, int(treated_idx), control_idx) for distance, control_idx in nearest)
    candidates.sort(key=lambda item: item[0])
    used_treated, used_control, pairs = set(), set(), []
    for distance, treated_idx, control_idx in candidates:
        if treated_idx not in used_treated and control_idx not in used_control:
            used_treated.add(treated_idx); used_control.add(control_idx)
            pairs.append((treated_idx, control_idx, distance))
    if len(pairs) < 10:
        raise ValueError(f"Solo {len(pairs)} coppie rispettano il caliper; verifica overlap o amplia il caliper.")
    treated_match = np.asarray([pair[0] for pair in pairs], dtype=int)
    control_match = np.asarray([pair[1] for pair in pairs], dtype=int)

    def max_smd(indices_t, indices_c):
        values_t, values_c = design[indices_t], design[indices_c]
        mean_t, mean_c = values_t.mean(axis=0), values_c.mean(axis=0)
        var_t, var_c = values_t.var(axis=0, ddof=1), values_c.var(axis=0, ddof=1)
        denom = np.sqrt((var_t + var_c) / 2)
        smd = np.divide(mean_t - mean_c, denom, out=np.zeros_like(mean_t), where=denom > 1e-12)
        return float(np.max(np.abs(smd)))

    def km_risk(indices):
        km_times, km_survival = kaplan_meier_estimator(event[indices], duration[indices])
        index = int(np.searchsorted(km_times, horizon, side="right") - 1)
        return float(1 - km_survival[index]) if index >= 0 else 0.0

    risk_treated = km_risk(treated_match)
    risk_control = km_risk(control_match)
    differences = []
    rng = np.random.default_rng(seed)
    repetitions = max(20, min(500, int(bootstrap_reps)))
    for _ in range(repetitions):
        selected_pairs = rng.integers(0, len(pairs), len(pairs))
        sample_treated = treated_match[selected_pairs]
        sample_control = control_match[selected_pairs]
        try:
            differences.append(km_risk(sample_treated) - km_risk(sample_control))
        except (ValueError, ZeroDivisionError):
            continue
    if len(differences) < max(10, repetitions // 5):
        raise ValueError(f"bootstrap PSM valido insufficiente ({len(differences)}/{repetitions})")
    ci_low, ci_high = np.quantile(differences, [.025, .975])
    smd_before = max_smd(treated_indices, control_indices)
    smd_after = max_smd(treated_match, control_match)
    return {"treatment_column": treatment_column, "treated_value": str(treated_value),
            "control_value": next((str(value) for value in frame[treatment_column].dropna().unique()
                                    if normalize_level(value) != treated_key), ""),
            "confounders": list(confounders), "horizon": float(horizon),
            "pairs": int(len(pairs)), "treated_available": int(treatment.sum()),
            "controls_available": int((treatment == 0).sum()),
            "excluded_missing_treatment": int(len(frame) - int(valid_treatment.sum())),
            "treated_risk_km": risk_treated, "control_risk_km": risk_control,
            "risk_difference": float(risk_treated - risk_control),
            "risk_difference_ci_low": float(ci_low), "risk_difference_ci_high": float(ci_high),
            "caliper_logit": caliper, "mean_abs_logit_distance": float(np.mean([p[2] for p in pairs])),
            "max_abs_smd_before": smd_before, "max_abs_smd_after": smd_after,
            "balance_reference_met": bool(smd_after < 0.1),
            "bootstrap_valid": int(len(differences)),
            "interpretation": "contrasto associativo in coorte appaiata; non identifica da solo un effetto causale"}


def cohort_descriptives(frame: pd.DataFrame, time_col: str, event_col: str,
                        features: list[str]) -> pd.DataFrame:
    """Compact Table-1 style description for the analyzed cohort."""
    rows = []
    for column in [time_col, event_col, *features]:
        if column not in frame.columns:
            continue
        values = frame[column]
        numeric = pd.to_numeric(values, errors="coerce")
        is_numeric = pd.api.types.is_numeric_dtype(values) or numeric.notna().sum() == values.notna().sum()
        row = {"feature": column, "dtype": str(values.dtype), "n": int(values.notna().sum()),
               "missing": int(values.isna().sum()),
               "missing_pct": float(values.isna().mean() * 100) if len(values) else 0.0,
               "unique": int(values.nunique(dropna=True))}
        if is_numeric:
            row["summary_type"] = "numeric"
            if numeric.notna().any():
                row.update({"mean": float(numeric.mean()),
                            "median": float(numeric.median()),
                            "q25": float(numeric.quantile(.25)),
                            "q75": float(numeric.quantile(.75))})
            if numeric.notna().sum() > 1:
                row["std"] = float(numeric.std())
        else:
            row["summary_type"] = "categorical"
            counts = values.dropna().astype(str).value_counts()
            if not counts.empty:
                row.update({"top_value": str(counts.index[0]), "top_value_count": int(counts.iloc[0])})
        rows.append(row)
    return pd.DataFrame(rows)


def bootstrap_cox_hazard_ratios(X_train: pd.DataFrame, y_train: np.ndarray, alpha: float,
                                repetitions: int, seed: int, max_repetitions: int = 500) -> list[dict]:
    """Cox PH coefficient HRs with training-bootstrap percentile intervals."""
    from sksurv.linear_model import CoxPHSurvivalAnalysis

    model = CoxPHSurvivalAnalysis(alpha=alpha).fit(X_train, y_train)
    point = np.asarray(model.coef_, dtype=float)
    rng = np.random.default_rng(seed)
    samples = []
    n_boot = min(max(20, int(repetitions)), max_repetitions)
    for _ in range(n_boot):
        indices = rng.integers(0, len(X_train), len(X_train))
        try:
            fitted = CoxPHSurvivalAnalysis(alpha=alpha).fit(X_train.iloc[indices], y_train[indices])
            values = np.asarray(fitted.coef_, dtype=float)
            if len(values) == len(point) and np.isfinite(values).all():
                samples.append(values)
        except Exception:
            continue
    if len(samples) < max(10, n_boot // 3):
        raise ValueError(f"bootstrap Cox valido insufficiente ({len(samples)}/{n_boot})")
    boot = np.asarray(samples)
    rows = []
    for index, feature in enumerate(X_train.columns):
        low, high = np.quantile(boot[:, index], [.025, .975])
        probability_positive = float(np.mean(boot[:, index] > 0))
        p_boot = min(1.0, 2 * min(probability_positive, 1 - probability_positive))
        rows.append({"feature": str(feature), "coefficient": float(point[index]),
                     "hazard_ratio": float(np.exp(np.clip(point[index], -50, 50))),
                     "hr_ci_low": float(np.exp(np.clip(low, -50, 50))),
                     "hr_ci_high": float(np.exp(np.clip(high, -50, 50))),
                     "p_value": p_boot, "p_value_method": "Bootstrap two-sided",
                     "bootstrap_p_value": p_boot, "ci_method": "Bootstrap percentile 95%",
                     "bootstrap_valid": len(samples),
                     "source": "Cox PH · bootstrap sul training"})
    return rows


def lifelines_cox_hazard_ratios(X_train: pd.DataFrame, y_train: np.ndarray,
                                penalizer: float = 0.1,
                                fallback_penalizer: float = 0.5) -> tuple[list[dict], dict]:
    """Fit the Toward paper's penalized Cox table with lifelines.

    Returns the fitted HR, Wald interval and p-value, plus an audit describing
    whether the source-script convergence fallback was needed.
    """
    from lifelines import CoxPHFitter

    if X_train.empty:
        raise ValueError("Cox PH richiede almeno una riga di training.")
    if not np.isfinite(X_train.to_numpy(dtype=float)).all():
        raise ValueError("Cox PH ha ricevuto feature non finite dopo il preprocessing.")

    duration_col = "__cox_duration__"
    event_col = "__cox_event__"
    data = X_train.copy()
    while duration_col in data.columns or event_col in data.columns:
        duration_col = "_" + duration_col
        event_col = "_" + event_col
    data[duration_col] = np.asarray(y_train["time"], dtype=float)
    data[event_col] = np.asarray(y_train["event"], dtype=bool).astype(int)

    used_penalizer = float(penalizer)
    fallback_used = False
    try:
        fitted = CoxPHFitter(penalizer=used_penalizer).fit(
            data, duration_col=duration_col, event_col=event_col)
    except Exception as primary_error:
        used_penalizer = float(fallback_penalizer)
        fallback_used = True
        try:
            fitted = CoxPHFitter(penalizer=used_penalizer).fit(
                data, duration_col=duration_col, event_col=event_col)
        except Exception as fallback_error:
            raise RuntimeError(
                "Cox PH lifelines non converge con penalizer "
                f"{penalizer:g} né con fallback {fallback_penalizer:g}: "
                f"{type(fallback_error).__name__}: {fallback_error}"
            ) from primary_error

    summary = fitted.summary
    rows = []
    for feature in X_train.columns:
        if feature not in summary.index:
            continue
        row = summary.loc[feature]
        coefficient = float(row["coef"])
        rows.append({
            "feature": str(feature),
            "coefficient": coefficient,
            "hazard_ratio": float(row["exp(coef)"]),
            "hr_ci_low": float(row["exp(coef) lower 95%"]),
            "hr_ci_high": float(row["exp(coef) upper 95%"]),
            "p_value": float(row["p"]),
            "p_value_method": "Wald test (lifelines)",
            "ci_method": "Wald 95% (lifelines)",
            "penalizer": used_penalizer,
            "penalizer_fallback_used": fallback_used,
            "source": "Toward · lifelines CoxPHFitter",
        })
    if len(rows) != len(X_train.columns):
        missing = [str(column) for column in X_train.columns if str(column) not in summary.index]
        raise ValueError("Il riepilogo Cox lifelines non contiene tutte le feature: " + ", ".join(missing))
    return rows, {"penalizer": used_penalizer, "primary_penalizer": float(penalizer),
                  "fallback_penalizer": float(fallback_penalizer), "fallback_used": fallback_used,
                  "features": len(rows), "n_train": int(len(X_train)),
                  "events_train": int(np.asarray(y_train["event"], dtype=bool).sum()),
                  "ci_method": "Wald 95%", "p_value_method": "Wald test"}
