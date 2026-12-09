from __future__ import annotations

import math
from pathlib import Path

import joblib
import numpy as np
import pandas as pd


MODEL_KEYS = {"XGBoost Cox": "xgb", "Random Survival Forest": "rsf", "Cox PH": "cox"}


def _native(value):
    if pd.isna(value):
        return None
    if hasattr(value, "item"):
        value = value.item()
    if isinstance(value, (np.floating, float)) and not math.isfinite(float(value)):
        return None
    return value


def read_counterfactual_data(run_dir: Path, landmark: int) -> dict:
    path = run_dir / "counterfactual_data.joblib"
    if not path.is_file():
        raise FileNotFoundError("Questo run non contiene esempi per gli scenari. Completa un nuovo run per abilitarli.")
    data = joblib.load(path)
    selected = data.get(str(landmark))
    if not selected:
        raise ValueError("Non ci sono dati di scenario per il landmark selezionato.")
    return selected


def load_model(run_dir: Path, model: str, landmark: int) -> dict:
    if model not in MODEL_KEYS:
        raise ValueError("Modello non supportato per lo scenario.")
    key = f"{MODEL_KEYS[model]}_t{landmark}"
    path = (run_dir / "models" / f"{key}.joblib").resolve()
    if not path.is_relative_to(run_dir.resolve()) or not path.is_file():
        raise FileNotFoundError("Il modello selezionato non è stato trovato in questo run.")
    payload = joblib.load(path)
    if payload.get("model_name") != model:
        raise ValueError("Il file del modello non corrisponde alla selezione.")
    return payload


def survival_probabilities(payload: dict, frame: pd.DataFrame, times: np.ndarray) -> np.ndarray:
    transformed = payload["preprocessor"].transform(frame)
    transformed = transformed.reindex(columns=payload["features"])
    model = payload["model"]
    if hasattr(model, "predict_survival_probability"):
        result = model.predict_survival_probability(transformed, times)
    else:
        functions = model.predict_survival_function(transformed)
        result = np.asarray([function(times) for function in functions], dtype=float)
    return np.clip(np.asarray(result, dtype=float).reshape(len(frame), len(times)), 0.0, 1.0)


def candidate_metadata(data: dict) -> dict:
    reference: pd.DataFrame = data["reference"]
    candidates: pd.DataFrame = data["candidates"]
    features = []
    for column in reference.columns:
        values = reference[column].dropna()
        if pd.api.types.is_numeric_dtype(values):
            numeric = pd.to_numeric(values, errors="coerce").dropna()
            if numeric.empty:
                continue
            low, high = float(numeric.min()), float(numeric.max())
            q1, q99 = np.quantile(numeric, [0.01, 0.99])
            step = (high - low) / 100 if high > low else 1.0
            features.append({"name": column, "kind": "numeric", "min": low, "max": high,
                             "display_min": float(q1), "display_max": float(q99), "step": step})
        else:
            categories = values.astype("string").drop_duplicates().tolist()[:50]
            features.append({"name": column, "kind": "categorical", "values": categories})
    summaries = []
    for index, row in candidates.iterrows():
        summaries.append({"id": int(index), "label": f"Profilo {index + 1}",
                           "features": {column: _native(value) for column, value in row.items()}})
    return {"features": features, "candidates": summaries}


def joint_support_profile(reference: pd.DataFrame, mutable_features: list[str] | None = None,
                         max_rows: int = 800, max_features: int = 80,
                         seed: int = 42) -> dict:
    """Fit a mixed-type local-support check using leave-one-out 5-NN distances.

    Distances use a Gower-style mean: numeric differences are scaled to each
    training feature's 5th–95th percentile range and categorical mismatches
    contribute one. The 95th percentile of training 5-NN distances is the
    conservative support boundary. This is a plausibility diagnostic, not a
    causal or physical constraint.
    """
    if reference.empty or len(reference.columns) < 2:
        return {"available": False, "reason": "Servono almeno due feature nel training."}

    mutable = [str(column) for column in (mutable_features or []) if column in reference.columns]
    columns = list(reference.columns)
    if len(columns) > max_features:
        # Preserve all explicitly mutable fields, then choose high-variation
        # fields so that the joint check stays bounded on wide datasets.
        ranked = []
        for column in columns:
            values = reference[column].dropna()
            variation = int(values.nunique())
            if pd.api.types.is_numeric_dtype(values):
                numeric = pd.to_numeric(values, errors="coerce").dropna()
                variation = float(numeric.quantile(.95) - numeric.quantile(.05)) if len(numeric) else 0.0
            ranked.append((variation, column))
        ranked.sort(reverse=True)
        retained = list(dict.fromkeys([*mutable, *(column for _, column in ranked)]))[:max_features]
        columns = [column for column in reference.columns if column in retained]

    sample = reference[columns].sample(n=min(max_rows, len(reference)), random_state=seed).reset_index(drop=True)
    numeric = {column: pd.api.types.is_numeric_dtype(sample[column]) for column in columns}
    schema = {}
    for column in columns:
        values = sample[column]
        if numeric[column]:
            converted = pd.to_numeric(values, errors="coerce")
            fill = float(converted.median()) if converted.notna().any() else 0.0
            low, high = converted.quantile([.05, .95]).to_numpy(dtype=float) if converted.notna().any() else (0.0, 1.0)
            scale = float(high - low)
            if not math.isfinite(scale) or scale <= 1e-12:
                scale = float(converted.max() - converted.min()) if converted.notna().any() else 1.0
            schema[column] = {"numeric": True, "fill": fill, "scale": max(scale, 1.0 if not math.isfinite(scale) else 1e-12)}
            sample[column] = converted.fillna(fill).astype(float)
        else:
            mode = values.dropna().astype("string").mode()
            fill = str(mode.iloc[0]) if not mode.empty else "__missing__"
            sample[column] = values.astype("string").fillna(fill).astype(str)
            schema[column] = {"numeric": False, "fill": fill}

    distances = _mixed_feature_distances(sample, sample, schema)
    np.fill_diagonal(distances, np.inf)
    neighbor_count = min(5, len(sample) - 1)
    if neighbor_count < 1:
        return {"available": False, "reason": "Il training ha meno di due profili distinti."}
    kth = np.partition(distances, neighbor_count - 1, axis=1)[:, neighbor_count - 1]
    finite = kth[np.isfinite(kth)]
    if not len(finite):
        return {"available": False, "reason": "Non è stato possibile stimare il supporto congiunto."}
    return {"available": True, "reference": sample, "schema": schema,
            "threshold": float(np.quantile(finite, .95)), "neighbor_count": int(neighbor_count),
            "features": columns, "reference_rows": int(len(sample)),
            "threshold_percentile": 95}


def _mixed_feature_distances(left: pd.DataFrame, right: pd.DataFrame, schema: dict) -> np.ndarray:
    """Return bounded mean Gower-style distances for two mixed-type frames."""
    distances = np.zeros((len(left), len(right)), dtype=float)
    used = 0
    for column, details in schema.items():
        if column not in left or column not in right:
            continue
        if details["numeric"]:
            left_values = pd.to_numeric(left[column], errors="coerce").fillna(details["fill"]).to_numpy(dtype=float)
            right_values = pd.to_numeric(right[column], errors="coerce").fillna(details["fill"]).to_numpy(dtype=float)
            difference = np.abs(left_values[:, None] - right_values[None, :]) / float(details["scale"])
            distances += np.clip(difference, 0.0, 1.0)
        else:
            left_values = left[column].astype("string").fillna(details["fill"]).astype(str).to_numpy()
            right_values = right[column].astype("string").fillna(details["fill"]).astype(str).to_numpy()
            distances += (left_values[:, None] != right_values[None, :]).astype(float)
        used += 1
    if not used:
        return np.full((len(left), len(right)), np.nan, dtype=float)
    return distances / used


def assess_joint_support(profile: dict, candidates: pd.DataFrame) -> list[dict]:
    """Score each candidate against the fitted training support profile."""
    if not profile.get("available"):
        return [{"available": False, "reason": profile.get("reason", "Supporto non disponibile.")}
                for _ in range(len(candidates))]
    reference = profile["reference"]
    columns = profile["features"]
    scored = candidates.reindex(columns=columns)
    distances = _mixed_feature_distances(scored, reference, profile["schema"])
    neighbor_count = min(int(profile.get("neighbor_count", 1)), distances.shape[1])
    kth_neighbor = np.partition(distances, neighbor_count - 1, axis=1)[:, neighbor_count - 1]
    threshold = float(profile["threshold"])
    return [{"available": True, "distance": float(distance), "threshold": threshold,
             "supported": bool(distance <= threshold + 1e-12),
             "reference_rows": int(profile["reference_rows"]),
             "threshold_percentile": int(profile["threshold_percentile"]),
             "neighbor_count": int(profile["neighbor_count"]),
             "features_checked": len(columns)} for distance in kth_neighbor]


def simulate(payload: dict, candidate: pd.Series, reference: pd.DataFrame,
             changes: dict, horizon: float) -> dict:
    if not math.isfinite(horizon) or horizon <= 0:
        raise ValueError("L'orizzonte dello scenario deve essere positivo.")
    max_followup = payload.get("max_followup")
    if max_followup is not None and horizon > float(max_followup):
        raise ValueError(f"L'orizzonte supera il follow-up massimo del modello ({float(max_followup):g}).")
    if changes is None:
        changes = {}
    if not isinstance(changes, dict):
        raise ValueError("Le variazioni devono essere specificate per nome feature.")
    row = candidate.to_frame().T.copy()
    for column, value in changes.items():
        if column not in row.columns or column not in reference.columns:
            raise ValueError(f"La variabile '{column}' non appartiene al modello.")
        train_values = reference[column].dropna()
        if pd.api.types.is_numeric_dtype(train_values):
            try:
                number = float(value)
            except (TypeError, ValueError):
                raise ValueError(f"Il valore di '{column}' deve essere numerico.") from None
            low, high = float(pd.to_numeric(train_values).min()), float(pd.to_numeric(train_values).max())
            if not math.isfinite(number) or number < low or number > high:
                raise ValueError(f"'{column}' deve restare fra {low:g} e {high:g}.")
            row.loc[:, column] = number
        else:
            levels = set(train_values.astype("string"))
            if str(value) not in levels:
                raise ValueError(f"Il valore scelto per '{column}' non è presente nel training set.")
            row.loc[:, column] = value

    times = np.linspace(0.0, horizon, 60)
    baseline = survival_probabilities(payload, candidate.to_frame().T, times)[0]
    updated = survival_probabilities(payload, row, times)[0]
    base_risk = float(1.0 - baseline[-1])
    scenario_risk = float(1.0 - updated[-1])
    return {"times": times.tolist(), "baseline_survival": baseline.tolist(),
            "scenario_survival": updated.tolist(), "baseline_risk": base_risk,
            "scenario_risk": scenario_risk, "risk_difference": scenario_risk - base_risk,
            "values": {column: _native(value) for column, value in row.iloc[0].items()}}


class SurvivalRiskRegressor:
    """Small sklearn-compatible adapter that exposes survival risk at one horizon to DiCE."""

    def __init__(self, payload: dict, horizon: float, reference: pd.DataFrame | None = None):
        self.payload = payload
        self.horizon = float(horizon)
        self.reference = reference
        self._fill_values: dict[str, object] = {}
        self._numeric_cols: set[str] = set()
        if reference is not None:
            for col in reference.columns:
                if pd.api.types.is_numeric_dtype(reference[col]):
                    self._numeric_cols.add(col)
                    med = pd.to_numeric(reference[col], errors="coerce").median()
                    self._fill_values[col] = float(med) if pd.notna(med) else 0.0
                else:
                    mode = reference[col].dropna().mode()
                    self._fill_values[col] = str(mode.iloc[0]) if not mode.empty else "__missing__"

    def _sanitize(self, frame: pd.DataFrame) -> pd.DataFrame:
        clean = frame.copy()
        if self.reference is not None:
            for col in self.reference.columns:
                if col not in clean.columns:
                    clean[col] = self._fill_values[col]
                elif col in self._numeric_cols:
                    clean[col] = pd.to_numeric(clean[col], errors="coerce").fillna(self._fill_values[col]).astype(float)
                else:
                    clean[col] = clean[col].fillna(self._fill_values[col]).astype(str)
            clean = clean[list(self.reference.columns)]
        return clean

    def predict(self, frame: pd.DataFrame) -> np.ndarray:
        clean = self._sanitize(frame)
        times = np.asarray([self.horizon], dtype=float)
        survival = survival_probabilities(self.payload, clean, times)
        return 1.0 - survival[:, 0]
