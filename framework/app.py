from __future__ import annotations

import json
import hashlib
import math
import re
import os
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import joblib
import numpy as np
import pandas as pd
from flask import Flask, abort, jsonify, render_template, request, send_from_directory
from werkzeug.utils import secure_filename

from . import db
from .analyses import ANALYSES
from .catalog_schema import CATEGORY as CATALOG_CATEGORY, DEFAULTS as CATALOG_DEFAULTS, FIELDS as CATALOG_FIELDS, FLAGS as CATALOG_FLAGS, MODULE_META as CATALOG_META, validate_params as validate_catalog_params
from .formula_engine import evaluate_formula, validate_formula
from .mapping import suggest_semantic_mapping
from .paper_figures import PAPER_FIGURES
from .counterfactual import (SurvivalRiskRegressor, assess_joint_support, candidate_metadata,
                             joint_support_profile,
                             load_model as load_counterfactual_model,
                             read_counterfactual_data, simulate as simulate_counterfactual)
from .presets import get_preset, get_presets, get_reference_dataset
from .data import SUPPORTED, column_values, profile_dataset, read_dataset, suggested_roles
from .settings import DATASETS, MAX_UPLOAD_MB, REFERENCE_DIR, RUNS, STORAGE, ensure_storage


MODEL_PARAM_SCHEMA = {
    "XGBoost Cox": {
        "n_estimators": (250, int, 50, 1000), "learning_rate": (0.05, float, 0.001, 0.3),
        "max_depth": (5, int, 2, 12), "min_child_weight": (2, int, 1, 20),
        "subsample": (0.8, float, 0.5, 1.0), "colsample_bytree": (0.8, float, 0.5, 1.0),
    },
    "Random Survival Forest": {
        "n_estimators": (150, int, 50, 500), "min_samples_split": (10, int, 2, 50),
        "min_samples_leaf": (15, int, 1, 50),
    },
    "Survival SVM": {"max_iter": (1000, int, 100, 5000), "tol": (1e-5, float, 1e-8, 0.1)},
    "Cox PH": {
        # alpha regularizes the scikit-survival predictor; the lifelines
        # penalizers configure the separately reported Toward Table II fit.
        "alpha": (0.01, float, 0.0, 10.0),
        "penalizer": (0.1, float, 0.0, 10.0),
        "fallback_penalizer": (0.5, float, 0.0, 10.0),
    },
}


def normalize_model_params(raw: object) -> dict:
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ValueError("I parametri dei modelli devono essere un oggetto.")
    normalized = {}
    for model, schema in MODEL_PARAM_SCHEMA.items():
        supplied = raw.get(model, {})
        if not isinstance(supplied, dict):
            raise ValueError(f"I parametri di {model} non sono validi.")
        normalized[model] = {}
        for key, (default, kind, minimum, maximum) in schema.items():
            value = supplied.get(key, default)
            if isinstance(value, bool):
                raise ValueError(f"Parametro {model}.{key} non valido.")
            try:
                number = float(value)
            except (TypeError, ValueError):
                raise ValueError(f"Parametro {model}.{key} non numerico.") from None
            if not math.isfinite(number) or number < minimum or number > maximum:
                raise ValueError(f"Parametro {model}.{key} fuori intervallo ({minimum}–{maximum}).")
            if kind is int and not number.is_integer():
                raise ValueError(f"Parametro {model}.{key} deve essere intero.")
            normalized[model][key] = kind(number)
    return normalized


def normalize_analysis_options(raw: object, available: set[str], features: list[str],
                               numeric_features: set[str], time_col: str, event_col: str) -> dict:
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ValueError("Le opzioni avanzate di analisi devono essere un oggetto.")
    age_column = raw.get("age_column") or None
    if age_column is not None and age_column not in features:
        raise ValueError("La feature di età deve essere selezionata fra le variabili del modello.")
    if age_column is not None and age_column not in numeric_features:
        raise ValueError("La feature di età deve essere numerica.")
    group_column = raw.get("group_column") or None
    if group_column is not None and group_column not in features:
        raise ValueError("La variabile di gruppo deve essere selezionata fra le feature.")

    subject_id_column = raw.get("subject_id_column") or None
    if subject_id_column is not None and subject_id_column not in available:
        raise ValueError("La colonna identificativo soggetto non è presente nel dataset.")
    if subject_id_column in {time_col, event_col} or subject_id_column in features:
        raise ValueError("L'identificativo soggetto non può essere durata, evento o feature del modello.")

    latitude_column = raw.get("latitude_column") or None
    longitude_column = raw.get("longitude_column") or None
    for coordinate in (latitude_column, longitude_column):
        if coordinate is not None and coordinate not in available:
            raise ValueError("Le colonne delle coordinate non sono presenti nel dataset.")
        if coordinate is not None and coordinate not in numeric_features:
            raise ValueError("Le coordinate della mappa devono essere numeriche.")
    coordinate_crs = str(raw.get("coordinate_crs") or "auto").strip().upper()
    if coordinate_crs != "AUTO" and not re.fullmatch(r"EPSG:\d{4,6}", coordinate_crs):
        raise ValueError("Il CRS deve essere Auto-detect oppure un codice EPSG, ad esempio EPSG:32632.")

    treatment_column = raw.get("treatment_column") or None
    if treatment_column is not None and treatment_column not in available:
        raise ValueError("La variabile trattamento non è presente nel dataset.")
    spatial_ses_column = raw.get("spatial_ses_column") or None
    if spatial_ses_column is not None and spatial_ses_column not in features:
        raise ValueError("La feature SES per la mappa deve essere selezionata fra le feature del modello.")
    if spatial_ses_column is not None and spatial_ses_column not in numeric_features:
        raise ValueError("La feature SES per gli hotspot deve essere numerica.")
    treatment_value = str(raw.get("treatment_value") or "").strip()
    psm_confounders = raw.get("psm_confounders") or []
    if not isinstance(psm_confounders, list) or any(not isinstance(item, str) for item in psm_confounders):
        raise ValueError("I confondenti PSM devono essere una lista di colonne.")
    psm_confounders = list(dict.fromkeys(psm_confounders))
    if any(item not in available for item in psm_confounders):
        raise ValueError("Una o più colonne confondenti PSM non sono presenti nel dataset.")
    try:
        psm_caliper = float(raw.get("psm_caliper", 0.2))
    except (TypeError, ValueError):
        raise ValueError("Il caliper PSM deve essere numerico.") from None
    if not math.isfinite(psm_caliper) or not 0.05 <= psm_caliper <= 1:
        raise ValueError("Il caliper PSM deve essere compreso fra 0,05 e 1 deviazioni standard.")

    scenario_features = raw.get("scenario_features") or []
    if not isinstance(scenario_features, list) or any(not isinstance(item, str) for item in scenario_features):
        raise ValueError("Le feature scenario devono essere una lista di colonne.")
    scenario_features = list(dict.fromkeys(scenario_features))
    if any(item not in features or item not in numeric_features for item in scenario_features):
        raise ValueError("Le feature scenario devono essere feature numeriche selezionate nel modello.")
    correlation_features = raw.get("correlation_features") or []
    if not isinstance(correlation_features, list) or any(not isinstance(item, str) for item in correlation_features):
        raise ValueError("Le feature di correlazione devono essere una lista di colonne.")
    correlation_features = list(dict.fromkeys(correlation_features))
    if any(item not in available or item not in numeric_features or item in {time_col, event_col, subject_id_column}
           for item in correlation_features):
        raise ValueError("Le correlazioni accettano solo feature numeriche disponibili, escluse durata, evento e ID soggetto.")
    if len(correlation_features) > 50:
        raise ValueError("Seleziona al massimo 50 feature per mantenere leggibile e veloce la matrice di correlazione.")
    if not correlation_features:
        correlation_features = [item for item in features if item in numeric_features][:50]
    clinical_features = raw.get("clinical_features") or []
    if not isinstance(clinical_features, list) or any(not isinstance(item, str) for item in clinical_features):
        raise ValueError("Le variabili cliniche devono essere una lista di colonne selezionate.")
    clinical_features = list(dict.fromkeys(clinical_features))
    if any(item not in features for item in clinical_features):
        raise ValueError("Le variabili cliniche devono essere selezionate fra le feature del modello.")

    try:
        increase_pct = float(raw.get("scenario_increase_pct", 15))
        horizon = float(raw.get("horizon", 1825))
        rap_increment = float(raw.get("rap_increment", 5))
    except (TypeError, ValueError):
        raise ValueError("Orizzonte, variazione scenario e incremento RAP devono essere numerici.") from None
    if not math.isfinite(increase_pct) or not -90 <= increase_pct <= 1000:
        raise ValueError("La variazione scenario deve essere compresa fra -90% e 1000%.")
    if not math.isfinite(horizon) or horizon <= 0:
        raise ValueError("L'orizzonte delle analisi deve essere positivo e finito.")
    if not math.isfinite(rap_increment) or not 0 < rap_increment <= 10000:
        raise ValueError("L'incremento RAP deve essere positivo e minore o uguale a 10000.")

    raw_targets = raw.get("scenario_targets") or {}
    if not isinstance(raw_targets, dict):
        raise ValueError("I target dello scenario devono essere un oggetto JSON per colonna.")
    targets = {}
    for column, value in raw_targets.items():
        if column not in scenario_features:
            raise ValueError(f"Il target scenario per {column} richiede la selezione della feature.")
        try:
            number = float(value)
        except (TypeError, ValueError):
            raise ValueError(f"Il target scenario per {column} deve essere numerico.") from None
        if not math.isfinite(number):
            raise ValueError(f"Il target scenario per {column} deve essere finito.")
        targets[column] = number
    map_metric = raw.get("map_metric", "risk")
    if map_metric not in {"risk", "ses", "exposure", "custom", "rap", "shap"}:
        raise ValueError("Indice di mappa non riconosciuto.")
    hotspot_quantile = float(raw.get("hotspot_quantile", .9))
    if not math.isfinite(hotspot_quantile) or not .5 <= hotspot_quantile <= .99:
        raise ValueError("Quantile hotspot non valido.")
    return {"age_column": age_column, "group_column": group_column,
            "subject_id_column": subject_id_column,
            "scenario_features": scenario_features, "clinical_features": clinical_features,
            "correlation_features": correlation_features,
            "scenario_increase_pct": increase_pct,
            "scenario_targets": targets, "horizon": horizon, "rap_increment": rap_increment,
            "latitude_column": latitude_column, "longitude_column": longitude_column,
            "coordinate_crs": coordinate_crs, "spatial_ses_column": spatial_ses_column,
            "treatment_column": treatment_column, "treatment_value": treatment_value,
            "psm_confounders": psm_confounders, "psm_caliper": psm_caliper,
            "map_metric": map_metric, "hotspot_quantile": hotspot_quantile}


def normalize_preprocessing(raw: object, available: set[str], numeric_columns: set[str],
                            time_col: str, event_col: str, row_count: int) -> dict:
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ValueError("Le opzioni di preprocessing devono essere un oggetto.")
    enum_values = {
        "numeric_imputation": {"none", "median", "mean", "constant", "drop"},
        "categorical_imputation": {"none", "most_frequent", "constant", "drop"},
        "categorical_encoding": {"none", "onehot", "ordinal"},
        "scaling": {"none", "standard", "minmax", "robust"},
    }
    normalized = {}
    defaults = {"numeric_imputation": "none", "categorical_imputation": "none",
                "categorical_encoding": "none", "scaling": "none"}
    for key, choices in enum_values.items():
        value = raw.get(key, defaults[key])
        if not isinstance(value, str) or value not in choices:
            raise ValueError(f"Opzione preprocessing {key} non valida.")
        normalized[key] = value

    rule_options = {
        "numeric_imputation": ({"none", "median", "mean", "constant", "drop"}, numeric_columns),
        "categorical_imputation": ({"none", "most_frequent", "constant", "drop"}, available - numeric_columns),
        "categorical_encoding": ({"none", "onehot", "ordinal"}, available - numeric_columns),
        "scaling": ({"none", "standard", "minmax", "robust"}, numeric_columns),
    }
    supplied_rules = raw.get("column_rules")
    if supplied_rules is not None and not isinstance(supplied_rules, dict):
        raise ValueError("Le regole di preprocessing per colonna devono essere un oggetto.")
    column_rules = {}
    for key, (choices, type_columns) in rule_options.items():
        legacy_columns = type_columns - {time_col, event_col}
        if supplied_rules is None:
            method = normalized[key]
            columns = sorted(legacy_columns) if method != "none" else []
        else:
            rule = supplied_rules.get(key, {})
            if not isinstance(rule, dict):
                raise ValueError(f"La regola {key} deve contenere metodo e colonne.")
            method = rule.get("method", "none")
            columns = rule.get("columns", [])
            if not isinstance(columns, list) or any(not isinstance(column, str) for column in columns):
                raise ValueError(f"Le colonne per {key} devono essere una lista di nomi.")
            columns = list(dict.fromkeys(columns))
        if method not in choices:
            raise ValueError(f"Metodo non valido per {key}.")
        invalid = [column for column in columns if column not in available]
        if invalid:
            raise ValueError(f"Colonne non trovate per {key}: " + ", ".join(invalid))
        wrong_type = [column for column in columns if column not in type_columns]
        if wrong_type:
            expected = "numeriche" if key in {"numeric_imputation", "scaling"} else "categoriche"
            raise ValueError(f"{key} richiede colonne {expected}: " + ", ".join(wrong_type))
        if time_col in columns or event_col in columns:
            raise ValueError("Durata ed evento non possono essere trasformati come feature del modello.")
        if method == "none":
            columns = []
        column_rules[key] = {"method": method, "columns": columns}
    normalized["column_rules"] = column_rules
    try:
        normalized["numeric_constant"] = float(raw.get("numeric_constant", 0.0))
    except (TypeError, ValueError):
        raise ValueError("Il valore di imputazione numerica deve essere un numero.") from None
    if not math.isfinite(normalized["numeric_constant"]):
        raise ValueError("Il valore di imputazione numerica deve essere finito.")
    normalized["categorical_constant"] = str(raw.get("categorical_constant", "__missing__"))[:100]

    def string_list(value: object, label: str) -> list[str]:
        if value is None:
            return []
        if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
            raise ValueError(f"{label} deve essere una lista di colonne.")
        return list(dict.fromkeys(value))

    excluded = string_list(raw.get("excluded_features"), "Le feature da escludere")
    invalid = [column for column in excluded if column not in available]
    if invalid:
        raise ValueError("Feature da escludere non trovate: " + ", ".join(invalid))
    normalized["excluded_features"] = excluded

    raw_filters = raw.get("row_filters") or []
    if not isinstance(raw_filters, list) or len(raw_filters) > 20:
        raise ValueError("I criteri di coorte devono essere una lista con massimo 20 condizioni.")
    allowed_filter_operators = {"eq", "ne", "gt", "gte", "lt", "lte", "is_null", "not_null"}
    normalized_filters = []
    for index, item in enumerate(raw_filters, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"Il criterio di coorte {index} non è valido.")
        column = item.get("column")
        operator = item.get("operator")
        if not isinstance(column, str) or column not in available:
            raise ValueError(f"Seleziona una colonna valida nel criterio di coorte {index}.")
        if operator not in allowed_filter_operators:
            raise ValueError(f"Operatore non valido nel criterio di coorte {index}.")
        numeric = column in numeric_columns
        if operator in {"gt", "gte", "lt", "lte"} and not numeric:
            raise ValueError(f"Il criterio {operator} richiede una colonna numerica ({column}).")
        if operator in {"is_null", "not_null"}:
            value = None
        else:
            raw_value = item.get("value")
            if raw_value is None or not str(raw_value).strip():
                raise ValueError(f"Inserisci un valore nel criterio di coorte {index}.")
            if numeric:
                try:
                    value = float(raw_value)
                except (TypeError, ValueError):
                    raise ValueError(f"Il criterio per {column} richiede un valore numerico.") from None
                if not math.isfinite(value):
                    raise ValueError(f"Il valore del criterio per {column} deve essere finito.")
            else:
                value = str(raw_value).strip()
                if len(value) > 500:
                    raise ValueError(f"Il valore del criterio per {column} supera 500 caratteri.")
        normalized_filters.append({"column": column, "operator": operator,
                                   "value": value, "numeric": numeric})
    normalized["row_filters"] = normalized_filters

    raw_maps = raw.get("value_maps") or {}
    if not isinstance(raw_maps, dict):
        raise ValueError("La mappatura dei valori deve essere un oggetto JSON per colonna.")
    value_maps = {}
    for column, mapping in raw_maps.items():
        if column not in available:
            raise ValueError(f"Colonna della mappatura non trovata: {column}.")
        if not isinstance(mapping, dict) or len(mapping) > 1000:
            raise ValueError(f"La mappatura per {column} deve essere un oggetto con massimo 1000 valori.")
        if any(isinstance(value, (dict, list)) for value in mapping.values()):
            raise ValueError(f"I valori mappati per {column} devono essere scalari.")
        value_maps[column] = mapping
    normalized["value_maps"] = value_maps

    aggregation = raw.get("aggregation") or {}
    if not isinstance(aggregation, dict):
        raise ValueError("La configurazione di aggregazione non è valida.")
    group_by = string_list(aggregation.get("group_by"), "Le colonne di raggruppamento")
    invalid = [column for column in group_by if column not in available]
    if invalid:
        raise ValueError("Colonne di raggruppamento non trovate: " + ", ".join(invalid))
    if time_col in group_by or event_col in group_by:
        raise ValueError("Durata ed evento non possono essere usati come colonne di raggruppamento.")
    allowed_aggregations = {
        "numeric": {"mean", "median", "sum", "min", "max"},
        "categorical": {"first", "most_frequent"},
        "time": {"first", "min", "max"},
        "event": {"first", "min", "max"},
    }
    aggregation_config = {"group_by": group_by}
    for key, choices in allowed_aggregations.items():
        value = aggregation.get(key, {"numeric": "mean", "categorical": "first", "time": "max", "event": "max"}[key])
        if not isinstance(value, str) or value not in choices:
            raise ValueError(f"Metodo di aggregazione {key} non valido.")
        aggregation_config[key] = value
    normalized["aggregation"] = aggregation_config

    sampling = raw.get("sampling") or {}
    if not isinstance(sampling, dict):
        raise ValueError("La configurazione della sotto-coorte non è valida.")
    sample_rows = sampling.get("rows")
    if sample_rows in (None, ""):
        sample_rows = None
    else:
        try:
            numeric_rows = float(sample_rows)
        except (TypeError, ValueError):
            raise ValueError("Il numero di righe della sotto-coorte deve essere intero.") from None
        if not numeric_rows.is_integer() or numeric_rows < 20:
            raise ValueError("La sotto-coorte deve contenere almeno 20 righe intere.")
        sample_rows = int(numeric_rows)
        if sample_rows > row_count:
            raise ValueError(f"La sotto-coorte richiesta supera le {row_count:,} righe del dataset.")
    stratify_by = string_list(sampling.get("stratify_by"), "Le variabili di stratificazione")
    invalid = [column for column in stratify_by if column not in available]
    if invalid:
        raise ValueError("Variabili di stratificazione non trovate: " + ", ".join(invalid))
    stratified = sampling.get("stratified", bool(stratify_by))
    if not isinstance(stratified, bool):
        raise ValueError("L'opzione di stratificazione deve essere booleana.")
    if sample_rows is None:
        stratified = False
        stratify_by = []
    elif stratified and not stratify_by:
        raise ValueError("Seleziona almeno una variabile per il campionamento stratificato.")
    if not stratified:
        stratify_by = []
    try:
        numeric_bins = int(sampling.get("numeric_bins", 5))
    except (TypeError, ValueError):
        raise ValueError("I quantili di stratificazione devono essere un numero intero.") from None
    if not 2 <= numeric_bins <= 20:
        raise ValueError("I quantili di stratificazione devono essere compresi fra 2 e 20.")
    normalized["sampling"] = {"rows": sample_rows, "stratified": stratified, "stratify_by": stratify_by,
                              "numeric_bins": numeric_bins}
    return normalized


def create_app() -> Flask:
    ensure_storage()
    db.init_db()
    app = Flask(__name__, template_folder="templates", static_folder="static")
    app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_MB * 1024 * 1024

    app.config["TRUSTED_HOSTS"] = os.environ.get("SARA_TRUSTED_HOSTS", "localhost,127.0.0.1").split(",")

    @app.before_request
    def check_write_origin():
        if request.method not in {"POST", "PUT", "PATCH", "DELETE"}:
            return
        origin = request.headers.get("Origin")
        if request.headers.get("Sec-Fetch-Site") == "cross-site":
            abort(403)
        if origin:
            parsed = urlsplit(origin)
            if parsed.scheme != request.scheme or parsed.netloc != request.host:
                abort(403)

    def public_dataset(item: dict) -> dict:
        return {k: v for k, v in item.items() if k != "path"}

    def register_dataset_file(target: Path, name: str):
        dataset_id = target.name.split("_", 1)[0]
        try:
            df = read_dataset(target)
            profile = profile_dataset(df)
            profile["roles"] = suggested_roles(profile["columns"])
            checksum = hashlib.sha256()
            with target.open("rb") as source:
                for block in iter(lambda: source.read(1024 * 1024), b""):
                    checksum.update(block)
            profile["sha256"] = checksum.hexdigest()
            profile["original_name"] = name
        except Exception as exc:
            target.unlink(missing_ok=True)
            app.logger.warning("Dataset parsing failed: %s", type(exc).__name__)
            return jsonify({"error": "Impossibile leggere il dataset. Controlla formato e contenuto del file."}), 400
        db.add_dataset(dataset_id, name, str(target), profile)
        return jsonify(public_dataset(db.get_dataset(dataset_id))), 201

    @app.get("/")
    def index():
        return render_template("index.html", max_upload_mb=MAX_UPLOAD_MB, online_map_tiles=os.environ.get("SARA_ONLINE_MAP_TILES") == "1")

    @app.get("/api/health")
    def health():
        return jsonify({"status": "ok"})

    def _default_catalog_items() -> list[dict]:
        return [{"id": item["id"], "name": item["label"], "base_module": item["id"],
                 "category": CATALOG_CATEGORY.get(item["id"], "prestazioni"), "is_builtin": True,
                 "description": item.get("description", f"Modulo standard ({item.get('paper', 'Framework')})."),
                 "required_roles": item.get("requires", []), "formula": {"enabled": False, "expression": "", "output_label": ""},
                 "params": {},
                 "enabled": item["id"] != "custom_map_index"}
                for item in ANALYSES]

    db.seed_analysis_definitions(_default_catalog_items())

    @app.get("/api/analyses")
    def analyses():
        return jsonify(ANALYSES)

    @app.post("/api/datasets/<dataset_id>/suggest-mapping")
    def dataset_suggest_mapping(dataset_id: str):
        dataset = db.get_dataset(dataset_id)
        if not dataset:
            abort(404)
        return jsonify(suggest_semantic_mapping(dataset.get("profile", {})))

    @app.put("/api/datasets/<dataset_id>/roles")
    def dataset_roles(dataset_id: str):
        dataset = db.get_dataset(dataset_id)
        if not dataset:
            abort(404)
        roles = (request.get_json(silent=True) or {}).get("roles")
        allowed_roles = {"pollutants", "socioeconomic", "clinical", "geography", "additional"}
        columns = {item["name"] for item in dataset["profile"]["columns"]}
        if not isinstance(roles, dict) or set(roles) != allowed_roles:
            return jsonify({"error": "Specifica tutti i gruppi semantici del dataset."}), 400
        if any(not isinstance(values, list) or any(not isinstance(value, str) for value in values)
               for values in roles.values()):
            return jsonify({"error": "Ogni gruppo deve contenere una lista di colonne."}), 400
        assigned = [value for values in roles.values() for value in values]
        if len(assigned) != len(columns) or set(assigned) != columns:
            return jsonify({"error": "Associa ciascuna colonna esattamente a un gruppo."}), 400
        profile = dataset["profile"]
        profile["roles"] = roles
        db.update_dataset_profile(dataset_id, profile)
        return jsonify(public_dataset(db.get_dataset(dataset_id)))

    @app.route("/api/analysis-catalog", methods=["GET", "POST"])
    def analysis_catalog():
        if request.method == "GET":
            recent = db.list_runs(1)
            last_run = db.get_run(recent[0]["id"]) if recent else None

            def last_analysis_state(module: str) -> dict:
                if not last_run:
                    return {"label": "Nessun run", "detail": "L'esecuzione più recente apparirà qui."}
                if last_run.get("status") != "completed":
                    return {"label": last_run.get("status", "in corso"),
                            "detail": last_run.get("error") or last_run.get("stage") or "Esecuzione non completata."}
                config = last_run.get("config", {})
                snapshot = config.get("analysis_catalog", [])
                entry = next((row for row in snapshot if row.get("base_module") == module), {})
                if entry and not entry.get("enabled", True):
                    return {"label": "Esclusa nel run", "detail": "La scheda era disattivata quando è stato creato questo run."}
                flags = config.get("analysis_flags", {})
                flag = next(iter(CATALOG_FLAGS.get(module, ())), None)
                if flag and not flags.get(flag, False):
                    return {"label": "Non eseguita", "detail": "Il calcolo non era selezionato nella configurazione di questo run."}
                results = last_run.get("results", {})
                output_keys = {
                    "cohort_profile": "cohort", "cohort_descriptives": "cohort_descriptives",
                    "baseline_models": "metrics", "landmark_models": "metrics", "c_index_bootstrap": "metrics",
                    "paired_model_comparison": "model_comparisons", "age_baseline": "metrics",
                    "time_dependent_auc": "time_dependent_auc", "brier_calibration": "brier",
                    "feature_importance": "importance", "shap": "shap", "shap_by_group": "shap_by_group",
                    "partial_dependence": "partial_dependence", "multidimensional_profile": "multidimensional_profile",
                    "correlation": "correlations", "subgroups": "subgroups", "dose_response": "dose_response",
                    "clinical_synergy": "clinical_synergy", "exposure_scenarios": "scenarios",
                    "joint_exposure_analysis": "joint_exposure_cells",
                    "cox_hazard_ratios": "cox_hazard_ratios", "risk_advancement_period": "rap",
                    "spatial_map": "spatial_maps", "spatial_hotspots": "spatial_maps",
                    "propensity_matching": "psm",
                }
                if module in {"interactive_counterfactual", "dice_counterfactual"}:
                    return {"label": "Disponibile post-run", "detail": "Il modulo si apre sui modelli salvati in questa esecuzione."}
                if module == "custom_map_index":
                    return {"label": "Layer disponibile" if flags.get("custom_map_index") else "Non configurato",
                            "detail": "Formula salvata nello snapshot; il layer viene aggregato quando si apre la mappa."}
                key = output_keys.get(module)
                output = results.get(key) if key else None
                if module == "age_baseline":
                    output = [row for row in (output or []) if row.get("model") == "Age-only Cox PH"]
                elif module == "baseline_models":
                    output = [row for row in (output or []) if int(row.get("landmark", -1)) == 0]
                elif module == "landmark_models":
                    output = [row for row in (output or []) if int(row.get("landmark", 0)) > 0]
                elif module == "c_index_bootstrap":
                    output = [row for row in (output or []) if row.get("ci_low") is not None]
                if module == "cohort_profile" and output and output.get("n"):
                    return {"label": "Completata", "detail": f"Coorte descritta: {output['n']} righe."}
                if output:
                    return {"label": "Completata", "detail": "Output presente nel run più recente."}
                return {"label": "Non prodotta", "detail": "Prerequisiti o dati insufficienti; controlla il log del run."}

            return jsonify([{**{key: value for key, value in item.items() if key != "thresholds"}, "fields": CATALOG_FIELDS.get(item["base_module"], []),
                             "defaults": CATALOG_DEFAULTS.get(item["base_module"], {}),
                             "module_meta": CATALOG_META.get(item["base_module"], {}),
                             "flags": list(CATALOG_FLAGS.get(item["base_module"], ())),
                             "required_roles": item.get("required_roles", []),
                             "enabled": item.get("enabled", True),
                             "last_run": last_analysis_state(item["base_module"]),
                             "switchable": item["base_module"] in CATALOG_FLAGS}
                            for item in db.list_analysis_definitions()])
        body = request.get_json(silent=True) or {}
        name = str(body.get("name", "")).strip()[:100]
        base_module = str(body.get("base_module", "spatial_map")).strip()
        if not name:
            return jsonify({"error": "Specifica un nome per la variante di analisi."}), 400
        if base_module not in CATALOG_FIELDS or base_module not in CATALOG_FLAGS:
            return jsonify({"error": "Modulo base sconosciuto o non duplicabile nel catalogo."}), 400
        formula = body.get("formula") or {}
        if base_module != "custom_map_index" and formula.get("enabled"):
            return jsonify({"error": "La formula è disponibile solo nella scheda Indice cartografico personalizzato."}), 400
        dataset_for_catalog = db.get_dataset(str(body.get("dataset_id") or "")) if body.get("dataset_id") else None
        try:
            catalog_params = validate_catalog_params(base_module, body.get("params") or {},
                dataset_for_catalog["profile"]["columns"] if dataset_for_catalog else [])
        except (TypeError, ValueError) as exc:
            return jsonify({"error": str(exc)}), 400
        if formula.get("enabled"):
            try:
                allowed_formula_vars = ({c["name"] for c in dataset_for_catalog["profile"]["columns"] if c.get("numeric")} | {"risk"}) if dataset_for_catalog else None
                info = validate_formula(formula["expression"], allowed_formula_vars)
                if info.get("missing_variables"):
                    raise ValueError("Variabili formula non numeriche o non presenti: " + ", ".join(info["missing_variables"]))
                formula["variables"] = info["variables"]
            except ValueError as exc:
                return jsonify({"error": str(exc)}), 400
        definition = {
            "id": f"custom_{uuid.uuid4().hex[:10]}",
            "name": name, "base_module": base_module, "category": CATALOG_CATEGORY.get(base_module, "prestazioni"), "is_builtin": False,
            "description": str(body.get("description", "")).strip()[:400],
            "required_roles": list(body.get("required_roles") or []),
            "formula": {"enabled": bool(formula.get("enabled")), "expression": str(formula.get("expression", "")).strip(),
                        "output_label": str(formula.get("output_label") or name)[:60],
                        "variables": list(formula.get("variables") or [])},
            "params": catalog_params, "enabled": bool(body.get("enabled", False)), "schema_version": 5,
        }
        return jsonify(db.upsert_analysis_definition(definition)), 201

    @app.route("/api/analysis-catalog/<analysis_id>", methods=["PUT", "DELETE"])
    def analysis_catalog_item(analysis_id: str):
        existing = db.get_analysis_definition(analysis_id)
        if not existing:
            abort(404)
        if request.method == "DELETE":
            if not db.delete_analysis_definition(analysis_id):
                return jsonify({"error": "I moduli built-in non possono essere eliminati; puoi duplicarli."}), 400
            return jsonify({"deleted": analysis_id})
        body = request.get_json(silent=True) or {}
        dataset_for_catalog = db.get_dataset(str(body.get("dataset_id") or "")) if body.get("dataset_id") else None
        try:
            catalog_params = validate_catalog_params(existing["base_module"], body.get("params", existing.get("params") or {}),
                dataset_for_catalog["profile"]["columns"] if dataset_for_catalog else [])
        except (TypeError, ValueError) as exc:
            return jsonify({"error": str(exc)}), 400
        formula = body.get("formula", existing.get("formula") or {})
        if existing["base_module"] != "custom_map_index" and formula.get("enabled"):
            return jsonify({"error": "La formula è disponibile solo nella scheda Indice cartografico personalizzato."}), 400
        if formula.get("enabled"):
            try:
                formula_dataset = dataset_for_catalog
                allowed_formula_vars = ({c["name"] for c in formula_dataset["profile"]["columns"] if c.get("numeric")} | {"risk"}) if formula_dataset else None
                info = validate_formula(formula["expression"], allowed_formula_vars)
                if info.get("missing_variables"):
                    raise ValueError("Variabili formula non numeriche o non presenti: " + ", ".join(info["missing_variables"]))
                formula["variables"] = info["variables"]
            except ValueError as exc:
                return jsonify({"error": str(exc)}), 400
        updated = {**existing,
                   "name": str(body.get("name", existing["name"])).strip()[:100] or existing["name"],
                   "description": str(body.get("description", existing.get("description", ""))).strip()[:400],
                   "category": CATALOG_CATEGORY.get(existing["base_module"], "prestazioni"),
                   "formula": formula,
                   "params": catalog_params,
                   "enabled": bool(body.get("enabled", existing.get("enabled", True)))}
        updated.pop("thresholds", None)
        return jsonify(db.upsert_analysis_definition(updated))

    @app.post("/api/analysis-catalog/validate-formula")
    def validate_catalog_formula():
        body = request.get_json(silent=True) or {}
        try:
            res = validate_formula(body.get("expression", ""), body.get("available_variables"))
            return jsonify(res)
        except ValueError as exc:
            return jsonify({"valid": False, "error": str(exc)}), 400

    @app.get("/api/paper-figures")
    def paper_figures():
        return jsonify(PAPER_FIGURES)

    @app.get("/api/presets")
    def presets():
        return jsonify(get_presets())

    def _custom_presets_path() -> Path:
        return STORAGE / "custom_presets.json"

    def _read_custom_presets() -> list[dict]:
        path = _custom_presets_path()
        if not path.is_file():
            return []
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except (OSError, json.JSONDecodeError):
            return []

    def _write_custom_presets(items: list[dict]) -> None:
        path = _custom_presets_path()
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)

    @app.route("/api/custom-presets", methods=["GET", "POST"])
    def custom_presets():
        items = _read_custom_presets()
        if request.method == "GET":
            return jsonify(items)
        body = request.get_json(silent=True) or {}
        name = str(body.get("name", "")).strip()[:80]
        config = body.get("config")
        if not name or not isinstance(config, dict):
            return jsonify({"error": "Specifica un nome valido e una configurazione."}), 400
        record = {"id": uuid.uuid4().hex[:10], "name": name,
                  "created_at": datetime.now(timezone.utc).isoformat(), "config": config}
        items = [item for item in items if item.get("name") != name] + [record]
        _write_custom_presets(items[-50:])
        return jsonify(record), 201

    @app.delete("/api/custom-presets/<preset_id>")
    def delete_custom_preset(preset_id: str):
        items = _read_custom_presets()
        updated = [item for item in items if item.get("id") != preset_id]
        if len(updated) == len(items):
            abort(404)
        _write_custom_presets(updated)
        return jsonify({"deleted": preset_id})

    @app.get("/api/datasets")
    def datasets():
        return jsonify([public_dataset(item) for item in db.list_datasets()])

    @app.get("/api/reference-datasets")
    def reference_datasets():
        if not REFERENCE_DIR.is_dir():
            return jsonify([])
        items = [{"name": path.name, "size_mb": round(path.stat().st_size / 1024**2, 1),
                  **(get_reference_dataset(path.name) or {})}
                 for path in sorted(REFERENCE_DIR.iterdir())
                 if path.is_file() and not path.name.startswith("~$") and path.suffix.lower() in SUPPORTED]
        return jsonify(items)

    @app.post("/api/datasets/from-reference")
    def add_reference_dataset():
        body = request.get_json(silent=True) or {}
        name = str(body.get("filename", ""))
        if not name or Path(name).name != name or secure_filename(name) != name:
            return jsonify({"error": "Seleziona un file di riferimento valido."}), 400
        source = (REFERENCE_DIR / name).resolve()
        if source.parent != REFERENCE_DIR.resolve() or not source.is_file() or source.suffix.lower() not in SUPPORTED:
            abort(404)
        dataset_id = uuid.uuid4().hex[:12]
        target = DATASETS / f"{dataset_id}_{secure_filename(name)}"
        shutil.copyfile(source, target)
        return register_dataset_file(target, name)

    @app.post("/api/datasets")
    def upload_dataset():
        uploaded = request.files.get("file")
        if not uploaded or not uploaded.filename:
            return jsonify({"error": "Seleziona un file."}), 400
        name = secure_filename(uploaded.filename)
        suffix = Path(name).suffix.lower()
        if suffix not in SUPPORTED:
            return jsonify({"error": "Formato non supportato. Usa CSV, XLSX o Parquet."}), 400
        dataset_id = uuid.uuid4().hex[:12]
        target = DATASETS / f"{dataset_id}_{name}"
        uploaded.save(target)
        return register_dataset_file(target, name)

    @app.get("/api/datasets/<dataset_id>/values")
    def dataset_column_values(dataset_id: str):
        dataset = db.get_dataset(dataset_id)
        if not dataset:
            abort(404)
        column = request.args.get("column", "")
        if column not in {item["name"] for item in dataset["profile"]["columns"]}:
            return jsonify({"error": "Colonna non trovata."}), 404
        try:
            values = column_values(read_dataset(dataset["path"]), column)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify({"values": values})

    @app.get("/api/runs")
    def runs():
        if request.args.get("summary") == "1":
            return jsonify(db.list_run_progress())
        return jsonify(db.list_runs())

    @app.post("/api/runs")
    def start_run():
        payload = request.get_json(silent=True) or {}
        dataset_id = str(payload.get("dataset_id", ""))
        dataset = db.get_dataset(dataset_id)
        if not dataset:
            return jsonify({"error": "Dataset non trovato."}), 404
        cfg = payload.get("config") or {}
        preset_id = cfg.get("reference_preset") or None
        preset = get_preset(preset_id) if preset_id else None
        if preset_id and not preset:
            return jsonify({"error": "Preset di riferimento non riconosciuto."}), 400
        cfg["reference_preset"] = preset_id
        cfg["temporal_features"] = preset.get("temporal_features", []) if preset else []
        cfg["reference_feature_transforms"] = preset.get("reference_feature_transforms", []) if preset else []
        cfg["reference_feature_exclude_patterns"] = preset.get("feature_exclude_patterns", []) if preset else []
        if preset:
            # Presets provide deterministic analysis defaults. Explicit choices from
            # the configuration UI override them, so optional analyses stay opt-in.
            requested_flags = cfg.get("analysis_flags") or {}
            cfg["analysis_flags"] = {**preset.get("analysis_flags", {}), **requested_flags}
            if cfg.get("bootstrap_reps") is None and preset.get("bootstrap_reps") is not None:
                cfg["bootstrap_reps"] = int(preset["bootstrap_reps"])
            dataset_hash = dataset.get("profile", {}).get("sha256")
            cfg["preset_metadata"] = {
                "name": preset["name"], "source_script": preset["script"],
                "source_script_sha256": preset["script_sha256"],
                "replication_status": preset.get("replication_status", "reference_configured_unverified"),
                "replication_note": preset.get("replication_note", "Equivalenza numerica non ancora verificata."),
                "replication_report": preset.get("replication_report"),
                "cohort_definition": preset.get("cohort_definition"),
                "expected_dataset": preset["dataset"],
                "expected_dataset_sha256": preset["expected_sha256"],
                "dataset_sha256": dataset_hash,
                "dataset_fingerprint_matches": dataset_hash == preset["expected_sha256"],
            }
        time_col, event_col = cfg.get("time_col"), cfg.get("event_col")
        features = list(dict.fromkeys(cfg.get("features") or []))
        if not time_col or not event_col or time_col == event_col:
            return jsonify({"error": "Seleziona colonne distinte per durata ed evento."}), 400
        if not features:
            return jsonify({"error": "Seleziona almeno una variabile esplicativa."}), 400
        if time_col in features or event_col in features:
            return jsonify({"error": "Durata ed evento non possono essere anche feature."}), 400
        available = {c["name"] for c in dataset["profile"]["columns"]}
        invalid = [c for c in [time_col, event_col, *features] if c not in available]
        if invalid:
            return jsonify({"error": "Colonne non presenti: " + ", ".join(invalid)}), 400
        dataset_roles = dataset["profile"].get("roles") or suggested_roles(dataset["profile"]["columns"])
        cfg["feature_roles"] = {role: [column for column in names if column in features]
                                for role, names in dataset_roles.items()}
        catalog_snapshot = []
        analysis_instances = {}
        catalog_flags = dict(cfg.get("analysis_flags") or {})
        catalog_options = dict(cfg.get("analysis_options") or {})
        definitions = db.list_analysis_definitions()
        enabled_types = {}
        for definition in definitions:
            if definition.get("enabled", True):
                enabled_types.setdefault(definition["base_module"], []).append(definition["name"])
        conflicts = [f"{module}: {', '.join(names)}" for module, names in enabled_types.items() if len(names) > 1]
        if conflicts:
            return jsonify({"error": "È attiva più di una scheda per lo stesso tipo; disattiva i duplicati prima del run. " + " · ".join(conflicts)}), 400
        for definition in definitions:
            module = definition["base_module"]
            enabled = bool(definition.get("enabled", True))
            if not definition["is_builtin"] and not enabled:
                continue
            try:
                params = validate_catalog_params(module, definition.get("params") or {}, dataset["profile"]["columns"])
            except (TypeError, ValueError) as exc:
                return jsonify({"error": f"Catalogo · {definition['name']}: {exc}"}), 400
            formula = definition.get("formula") or {}
            if module == "custom_map_index" and enabled and formula.get("enabled"):
                try:
                    allowed_formula_vars = {c["name"] for c in dataset["profile"]["columns"] if c.get("numeric")} | {"risk"}
                    formula_info = validate_formula(str(formula.get("expression") or ""), allowed_formula_vars)
                    if formula_info.get("missing_variables"):
                        raise ValueError("Variabili formula non numeriche o non presenti: " + ", ".join(formula_info["missing_variables"]))
                    formula = {**formula, "enabled": True, "variables": formula_info["variables"]}
                except ValueError as exc:
                    return jsonify({"error": f"Catalogo · indice cartografico: {exc}"}), 400
            catalog_snapshot.append({"id": definition["id"], "base_module": module, "enabled": enabled,
                                     "params": params, "formula": formula,
                                     "schema_version": int(definition.get("schema_version", 5)),
                                     "dataset_id": dataset_id})
            if enabled:
                # Keep each analysis configuration namespaced. Shared legacy options below
                # remain the defaults for runs created from the main configuration wizard.
                analysis_instances[module] = {**analysis_instances.get(module, {}), **params}
                if module == "custom_map_index" and formula.get("enabled"):
                    analysis_instances[module] = {"expression": formula["expression"],
                        "output_label": formula.get("output_label") or definition["name"],
                        "variables": formula.get("variables", [])}
            for flag in CATALOG_FLAGS.get(module, ()):
                if not enabled:
                    catalog_flags[flag] = False
                elif not definition["is_builtin"] or module in {"interactive_counterfactual", "dice_counterfactual"}:
                    catalog_flags[flag] = True
                if module == "custom_map_index":
                    catalog_flags[flag] = bool(enabled and formula.get("enabled"))
        for module, field, label in (
            ("exposure_scenarios", "scenario_targets", "target scenario"),
            ("exposure_scenarios", "plausible_limits", "limiti plausibili scenario"),
            ("risk_advancement_period", "rap_increments", "incrementi RAP"),
            ("risk_advancement_period", "rap_units", "unità RAP"),
        ):
            params = analysis_instances.get(module, {})
            raw_value = params.get(field)
            if isinstance(raw_value, str) and not raw_value.strip():
                params[field] = {}
            elif isinstance(raw_value, str):
                try:
                    parsed = json.loads(raw_value)
                except json.JSONDecodeError:
                    return jsonify({"error": f"Catalogo · {label}: inserisci un oggetto JSON valido."}), 400
                if not isinstance(parsed, dict):
                    return jsonify({"error": f"Catalogo · {label}: inserisci un oggetto JSON."}), 400
                if field == "plausible_limits":
                    normalized_limits = {}
                    for key, bounds in parsed.items():
                        if not isinstance(bounds, (list, tuple)) or len(bounds) != 2:
                            return jsonify({"error": f"Catalogo · {label}: per ogni esposizione indica [minimo, massimo]."}), 400
                        try:
                            low, high = (float(value) for value in bounds)
                        except (TypeError, ValueError):
                            return jsonify({"error": f"Catalogo · {label}: i limiti devono essere numerici."}), 400
                        if not math.isfinite(low) or not math.isfinite(high) or low > high:
                            return jsonify({"error": f"Catalogo · {label}: indica limiti finiti con minimo ≤ massimo."}), 400
                        normalized_limits[str(key)] = [low, high]
                    parsed = normalized_limits
                elif field == "rap_units":
                    parsed = {str(key): str(value).strip() for key, value in parsed.items() if str(value).strip()}
                else:
                    try:
                        parsed = {str(key): float(value) for key, value in parsed.items()}
                    except (TypeError, ValueError):
                        return jsonify({"error": f"Catalogo · {label}: tutti i valori devono essere numerici."}), 400
                    if any(not math.isfinite(value) or (field == "rap_increments" and value <= 0)
                           for value in parsed.values()):
                        return jsonify({"error": f"Catalogo · {label}: indica valori finiti e incrementi positivi."}), 400
                params[field] = parsed
        cfg["analysis_catalog"] = catalog_snapshot
        cfg["analysis_instances"] = analysis_instances
        cfg["analysis_flags"] = catalog_flags
        cfg["analysis_options"] = catalog_options
        try:
            numeric_columns = {column["name"] for column in dataset["profile"].get("columns", [])
                               if column.get("numeric")}
            preprocessing = normalize_preprocessing(cfg.get("preprocessing"), available, numeric_columns,
                                                    time_col, event_col, int(dataset["profile"].get("rows", 0)))
        except (TypeError, ValueError) as exc:
            return jsonify({"error": f"Configurazione preprocessing non valida: {exc}"}), 400
        excluded_features = set(preprocessing["excluded_features"])
        features = [column for column in features if column not in excluded_features]
        if not features:
            return jsonify({"error": "Tutte le feature selezionate sono state escluse dal training."}), 400
        col_profiles = {c["name"]: c for c in dataset["profile"]["columns"]}
        rules = preprocessing["column_rules"]
        not_null_filters = {rule["column"] for rule in preprocessing["row_filters"] if rule["operator"] == "not_null"}
        if not preprocessing["aggregation"]["group_by"]:
            missing_columns = []
            for column in features:
                profile = col_profiles.get(column, {})
                if profile.get("missing", 0) <= 0 or column in not_null_filters:
                    continue
                key = "numeric_imputation" if profile.get("numeric") else "categorical_imputation"
                rule = rules[key]
                if column not in rule["columns"] or rule["method"] == "none":
                    missing_columns.append(f"{column} ({profile.get('missing')})")
            if missing_columns:
                return jsonify({"error": "Valori mancanti non gestiti in: " + ", ".join(missing_columns[:8])
                                + ". Seleziona le colonne interessate e il metodo di gestione, oppure aggiungi il criterio 'non mancante'."}), 400
        raw_cat = [c for c in features if not col_profiles.get(c, {}).get("numeric")]
        unencoded = [c for c in raw_cat if c not in rules["categorical_encoding"]["columns"]
                     or rules["categorical_encoding"]["method"] == "none"]
        if unencoded:
            return jsonify({"error": "Codifica da scegliere per le colonne categoriche: " + ", ".join(unencoded[:8])
                            + ". Selezionale e scegli OneHotEncoder o OrdinalEncoder in 'Coorte e dati'."}), 400
        numeric_features = {c["name"] for c in dataset["profile"]["columns"] if c.get("numeric")}
        try:
            analysis_options = normalize_analysis_options(
                cfg.get("analysis_options"), available, features, numeric_features, time_col, event_col)
        except (TypeError, ValueError) as exc:
            return jsonify({"error": f"Configurazione analisi non valida: {exc}"}), 400
        for module, params in cfg.get("analysis_instances", {}).items():
            for key in ("scenario_features", "clinical_features", "features", "shap_features"):
                selected = params.get(key, [])
                if module == "cohort_descriptives":
                    invalid_description_columns = [column for column in selected
                        if column not in available or column in {time_col, event_col}]
                    if invalid_description_columns:
                        return jsonify({"error": "Descrittive: seleziona colonne presenti diverse da durata ed evento."}), 400
                    continue
                if module != "spatial_map" and any(column not in features for column in selected):
                    return jsonify({"error": f"Catalogo · {module}: {key} deve contenere solo feature incluse nel modello."}), 400
            corr_columns = params.get("correlation_features", [])
            corr_excluded = params.get("excluded_features", [])
            subject_id_for_correlation = (cfg.get("analysis_options") or {}).get("subject_id_column")
            if module == "correlation" and (any(c not in numeric_features or c in {time_col, event_col, subject_id_for_correlation} for c in corr_columns + corr_excluded)):
                return jsonify({"error": "Catalogo · correlazioni: seleziona solo colonne numeriche diverse da durata, evento e ID soggetto."}), 400
            group_key = "group_column" if module in {"subgroups", "shap_by_group"} else None
            if group_key and params.get(group_key) and params[group_key] not in features:
                return jsonify({"error": f"Catalogo · {module}: il gruppo deve essere una feature del modello."}), 400
            if module in {"age_baseline", "risk_advancement_period"} and params.get("age_column") and params["age_column"] not in features:
                return jsonify({"error": f"Catalogo · {module}: la feature età deve essere inclusa nel modello."}), 400
            if module == "shap" and any(params.get(key) and params[key] not in features
                                         for key in ("dependence_feature", "color_feature")):
                return jsonify({"error": "Catalogo · SHAP: feature dependence e colore devono essere incluse nel modello."}), 400
            if module == "spatial_hotspots" and params.get("spatial_ses_column") and params["spatial_ses_column"] not in numeric_features:
                return jsonify({"error": "Catalogo · hotspot: l'indicatore SES deve essere una colonna numerica del dataset."}), 400
            subject_id_for_catalog = (cfg.get("analysis_options") or {}).get("subject_id_column")
            protected_roles = {column for column in (time_col, event_col, subject_id_for_catalog) if column}
            if module == "spatial_hotspots" and params.get("spatial_ses_column") and params["spatial_ses_column"] in protected_roles:
                return jsonify({"error": "Catalogo · hotspot: scegli un indicatore numerico diverso da durata, evento e ID soggetto."}), 400
            if module == "joint_exposure_analysis":
                selected_exposures = params.get("scenario_features") or analysis_options["scenario_features"]
                if cfg.get("analysis_flags", {}).get("joint_exposure_analysis") and not 2 <= len(selected_exposures or []) <= 6:
                    return jsonify({"error": "Catalogo · esposizioni congiunte: seleziona da 2 a 6 esposizioni numeriche."}), 400
                group = params.get("group_column")
                if group and group in protected_roles:
                    return jsonify({"error": "Catalogo · esposizioni congiunte: il sottogruppo non può essere durata, evento o ID soggetto."}), 400
            if module == "spatial_map" and any(params.get(key) and params[key] in protected_roles for key in ("latitude_column", "longitude_column")):
                return jsonify({"error": "Catalogo · mappa: le coordinate non possono essere durata, evento o ID soggetto."}), 400
            if module == "spatial_map":
                area_column = params.get("area_column")
                if area_column and area_column in protected_roles:
                    return jsonify({"error": "Catalogo · mappa: la zona non può essere durata, evento o ID soggetto."}), 400
                if any(column not in features for column in params.get("shap_features", [])):
                    return jsonify({"error": "Catalogo · mappa: le feature SHAP devono essere selezionate nel modello."}), 400
                if params.get("shap_features") and "XGBoost Cox" not in cfg.get("models", []):
                    return jsonify({"error": "Catalogo · mappa: i layer SHAP territoriali richiedono XGBoost Cox."}), 400
        models = [x for x in cfg.get("models", []) if x in {"XGBoost Cox", "Random Survival Forest", "Survival SVM", "Cox PH"}]
        modes = [x for x in cfg.get("modes", []) if x in {"baseline", "landmark"}]
        if not models or not modes:
            return jsonify({"error": "Seleziona almeno un modello e una modalità."}), 400
        try:
            cfg["test_size"] = min(.4, max(.15, float(cfg.get("test_size", .25))))
            cfg["seed"] = int(cfg.get("seed", 42))
            cfg["time_unit"] = str(cfg.get("time_unit") or "unità temporali").strip()[:40]
            cfg["bootstrap_reps"] = min(500, max(20, int(cfg.get("bootstrap_reps", 100))))
            cfg["models"], cfg["modes"], cfg["features"] = models, modes, features
            cfg["preprocessing"] = preprocessing
            raw_flags = cfg.get("analysis_flags") or {}
            if not isinstance(raw_flags, dict):
                raise ValueError("Le opzioni delle analisi devono essere un oggetto.")
            flags = {}
            flag_defaults = {
                "bootstrap_ci": True, "feature_importance": True, "shap": False,
                "cohort_descriptives": True, "interactive_counterfactual": True,
                "dice_counterfactual": True, "custom_map_index": False,
                "brier_calibration": False, "time_dependent_auc": False,
                "model_comparison": True,
                "age_baseline": bool(analysis_options["age_column"]), "subgroup": False,
                "dose_response": False,
                "clinical_synergy": False,
                "joint_exposure_analysis": False,
                "partial_dependence": False,
                "shap_by_group": False,
                "multidimensional_profile": False,
                "propensity_score_matching": False,
                "spatial_risk_map": False,
                "spatial_hotspots": False,
                "exposure_scenario": False, "risk_advancement_period": False,
                "feature_correlation": len(analysis_options["correlation_features"]) >= 2,
                "cox_hazard_ratios": False,
            }
            for key, default in flag_defaults.items():
                value = raw_flags.get(key, default)
                if not isinstance(value, bool):
                    raise ValueError(f"L'opzione {key} deve essere booleana.")
                flags[key] = value
            catalog_options_by_module = cfg.get("analysis_instances", {})
            corr_params = catalog_options_by_module.get("correlation", {})
            selected_corr = corr_params.get("correlation_features", analysis_options["correlation_features"])
            excluded_corr = set(corr_params.get("excluded_features", []))
            selected_corr = [col for col in selected_corr if col not in excluded_corr]
            subgroup_params = catalog_options_by_module.get("subgroups", {})
            subgroup_group = subgroup_params.get("group_column", analysis_options["group_column"])
            dose_params = catalog_options_by_module.get("dose_response", {})
            dose_exposures = dose_params.get("scenario_features", analysis_options["scenario_features"])
            synergy_params = catalog_options_by_module.get("clinical_synergy", {})
            synergy_exposures = synergy_params.get("scenario_features", analysis_options["scenario_features"])
            synergy_profiles = synergy_params.get("clinical_features", analysis_options["clinical_features"])
            pdp_params = catalog_options_by_module.get("partial_dependence", {})
            pdp_exposures = pdp_params.get("scenario_features", analysis_options["scenario_features"])
            pdp_profiles = pdp_params.get("clinical_features", analysis_options["clinical_features"])
            profile_params = catalog_options_by_module.get("multidimensional_profile", {})
            profile_numeric = (profile_params.get("features", [])
                               + profile_params.get("scenario_features", analysis_options["scenario_features"])
                               + profile_params.get("clinical_features", analysis_options["clinical_features"]))
            profile_numeric = [column for column in profile_numeric
                               if column not in set(profile_params.get("excluded_features", []))]
            psm_params = catalog_options_by_module.get("propensity_matching", {})
            psm_treatment = psm_params.get("treatment_column", analysis_options["treatment_column"])
            psm_confounders = psm_params.get("psm_confounders", analysis_options["psm_confounders"])
            map_params = catalog_options_by_module.get("spatial_map", {})
            map_lat = map_params.get("latitude_column", analysis_options["latitude_column"])
            map_lon = map_params.get("longitude_column", analysis_options["longitude_column"])
            shap_group = catalog_options_by_module.get("shap_by_group", {}).get("group_column", analysis_options["group_column"])
            age_feature = catalog_options_by_module.get("age_baseline", {}).get("age_column", analysis_options["age_column"])
            rap_params = catalog_options_by_module.get("risk_advancement_period", {})
            rap_age = rap_params.get("age_column", analysis_options["age_column"])
            rap_exposures = rap_params.get("scenario_features", analysis_options["scenario_features"])
            scenario_exposures = catalog_options_by_module.get("exposure_scenarios", {}).get("scenario_features", analysis_options["scenario_features"])
            scenario_target_values = catalog_options_by_module.get("exposure_scenarios", {}).get("scenario_targets", analysis_options["scenario_targets"])
            rap_increment_values = rap_params.get("rap_increments", {})
            rap_unit_values = rap_params.get("rap_units", {})
            if "XGBoost Cox" not in models:
                flags["shap"] = False
            if flags["feature_correlation"] and len(selected_corr) < 2:
                raise ValueError("Per le correlazioni seleziona almeno due feature numeriche.")
            if flags["feature_correlation"] and len(selected_corr) > 50:
                raise ValueError("La matrice di correlazione supporta al massimo 50 variabili.")
            if flags["age_baseline"] and not age_feature:
                raise ValueError("Per il benchmark solo età seleziona una feature numerica di età.")
            if flags["subgroup"] and not subgroup_group:
                raise ValueError("Per l'analisi per sottogruppi seleziona una feature di raggruppamento.")
            if flags["dose_response"] and not dose_exposures:
                raise ValueError("Per la dose-response seleziona almeno una feature numerica di esposizione.")
            if flags["clinical_synergy"]:
                if not synergy_exposures:
                    raise ValueError("Per la matrice clinica seleziona almeno un'esposizione numerica.")
                if not synergy_profiles:
                    raise ValueError("Per la matrice clinica seleziona almeno una variabile clinica o demografica.")
            if flags["partial_dependence"]:
                if not pdp_exposures or not pdp_profiles:
                    raise ValueError("Per la PDP seleziona esposizioni e modificatori clinici o SES.")
            if flags["shap_by_group"]:
                if not flags["shap"] or not shap_group:
                    raise ValueError("SHAP per gruppo richiede SHAP XGBoost attivo e una variabile di gruppo selezionata.")
            if flags["multidimensional_profile"]:
                numeric_profile = set(profile_numeric) & numeric_features
                if len(numeric_profile) < 3:
                    raise ValueError("Il profilo multidimensionale richiede almeno tre feature numeriche tra esposizioni e variabili cliniche.")
            if flags["propensity_score_matching"]:
                treatment_value = psm_params.get("treatment_value", analysis_options["treatment_value"])
                if not psm_treatment or not treatment_value:
                    raise ValueError("Per il PSM seleziona la variabile trattamento e inserisci il valore trattato.")
                if not psm_confounders:
                    raise ValueError("Per il PSM seleziona almeno un confondente pre-trattamento.")
                protected_psm_columns = {time_col, event_col, analysis_options.get("subject_id_column")}
                if psm_treatment in protected_psm_columns:
                    raise ValueError("La variabile trattamento non può essere durata, evento o ID soggetto.")
                if psm_treatment in psm_confounders:
                    raise ValueError("La variabile trattamento non può essere inclusa tra i confondenti.")
                if any(column in {time_col, event_col, psm_treatment, analysis_options.get("subject_id_column")}
                       for column in psm_confounders):
                    raise ValueError("Durata, evento, ID soggetto e trattamento non possono essere confondenti.")
            if flags["spatial_risk_map"]:
                if not map_lat or not map_lon:
                    raise ValueError("Per la mappa seleziona latitudine e longitudine numeriche.")
                if map_lat == map_lon:
                    raise ValueError("Latitudine e longitudine devono essere colonne diverse.")
                if map_params.get("map_metric") == "custom" and not flags["custom_map_index"]:
                    raise ValueError("Il layer custom richiede una formula attiva nella scheda Indice cartografico personalizzato.")
                if map_params.get("map_metric") == "rap" and not flags["risk_advancement_period"]:
                    raise ValueError("Il layer RAP richiede l'analisi Risk Advancement Period attiva e Cox PH.")
                if map_params.get("map_metric") == "shap" and not map_params.get("shap_features"):
                    raise ValueError("Il layer SHAP richiede almeno una feature selezionata nella scheda Mappa.")
            spatial_ses = catalog_options_by_module.get("spatial_hotspots", {}).get("spatial_ses_column", analysis_options["spatial_ses_column"])
            if flags["custom_map_index"] and not flags["spatial_risk_map"]:
                raise ValueError("L'Indice cartografico personalizzato richiede la mappa del rischio attiva.")
            if flags["spatial_hotspots"]:
                if not flags["spatial_risk_map"]:
                    raise ValueError("Gli hotspot territoriali richiedono la mappa del rischio attiva.")
            if flags["exposure_scenario"] and not scenario_exposures:
                raise ValueError("Per gli scenari seleziona almeno una feature numerica di esposizione.")
            if flags["exposure_scenario"] and any(column not in scenario_exposures for column in scenario_target_values):
                raise ValueError("I target dello scenario devono riferirsi soltanto alle esposizioni selezionate nella scheda.")
            plausible_limits = catalog_options_by_module.get("exposure_scenarios", {}).get("plausible_limits", {})
            if flags["exposure_scenario"] and any(column not in scenario_exposures for column in plausible_limits):
                raise ValueError("I limiti plausibili possono riferirsi soltanto alle esposizioni selezionate nella scheda.")
            if flags["risk_advancement_period"]:
                if "Cox PH" not in models:
                    raise ValueError("Per il Risk Advancement Period seleziona anche il modello Cox PH.")
                if not rap_age or not rap_exposures:
                    raise ValueError("Per il Risk Advancement Period seleziona età e feature numeriche di esposizione.")
                if any(column not in rap_exposures for column in [*rap_increment_values, *rap_unit_values]):
                    raise ValueError("Incrementi e unità RAP possono riferirsi solo alle esposizioni selezionate nella scheda.")
            if flags["cox_hazard_ratios"] and "Cox PH" not in models:
                raise ValueError("Per gli hazard ratio seleziona il modello Cox PH.")
            cfg["analysis_flags"] = flags
            cfg["analysis_options"] = analysis_options
            cfg["model_params"] = normalize_model_params(cfg.get("model_params"))
            raw_horizons = cfg.get("evaluation_horizons", [365, 1095, 1825])
            if not isinstance(raw_horizons, list):
                raise ValueError("Gli orizzonti di valutazione devono essere una lista.")
            horizons = sorted(set(float(value) for value in raw_horizons))
            if (flags["brier_calibration"] or flags["time_dependent_auc"]) and (
                    not horizons or any(not math.isfinite(value) or value <= 0 for value in horizons)):
                raise ValueError("Per Brier/AUC inserisci almeno un orizzonte positivo e finito.")
            cfg["evaluation_horizons"] = horizons
            if "landmark" in modes:
                raw = cfg.get("landmarks", [0, 365, 1095, 1825])
                cfg["landmarks"] = sorted(set(int(x) for x in raw))
                if not cfg["landmarks"] or cfg["landmarks"][0] < 0:
                    raise ValueError("I landmark devono essere interi non negativi.")
            run_id = uuid.uuid4().hex[:12]
        except (TypeError, ValueError) as exc:
            return jsonify({"error": f"Configurazione non valida: {exc}"}), 400
        db.create_run(run_id, dataset_id, cfg)
        return jsonify(db.get_run(run_id)), 202

    @app.get("/api/runs/<run_id>")
    def run_detail(run_id: str):
        run = db.get_run(run_id)
        if not run:
            abort(404)
        return jsonify(run)

    @app.post("/api/runs/<run_id>/cancel")
    def cancel_run(run_id: str):
        if not re.fullmatch(r"[a-f0-9]{12}", run_id):
            abort(404)
        run = db.get_run(run_id)
        if not run:
            abort(404)
        if run["status"] not in {"queued", "running", "cancelling"}:
            return jsonify({"error": "L'esecuzione è già terminata e non può essere arrestata."}), 409
        run = db.request_cancel(run_id)
        if run["status"] not in {"cancelling", "cancelled"}:
            return jsonify({"error": "L'esecuzione è terminata prima che l'arresto potesse essere applicato."}), 409
        return jsonify(run), 202 if run["status"] == "cancelling" else 200

    @app.delete("/api/runs/<run_id>")
    def delete_run(run_id: str):
        if not re.fullmatch(r"[a-f0-9]{12}", run_id):
            abort(404)
        run = db.get_run(run_id)
        if not run:
            abort(404)
        if run["status"] in {"queued", "running", "cancelling"}:
            return jsonify({"error": "Arresta prima l'esecuzione; potrai eliminarla quando risulterà interrotta."}), 409
        run_dir = (RUNS / run_id).resolve()
        if run_dir.parent != RUNS.resolve():
            abort(404)
        if not db.delete_run(run_id):
            return jsonify({"error": "L'esecuzione è attiva o è già stata eliminata."}), 409
        shutil.rmtree(run_dir, ignore_errors=True)
        return jsonify({"deleted": run_id})

    @app.get("/api/runs/<run_id>/artifacts/<path:filename>")
    def artifact(run_id: str, filename: str):
        if not re.fullmatch(r"[a-f0-9]{12}", run_id):
            abort(404)
        run_dir = (RUNS / run_id).resolve()
        path = (run_dir / filename).resolve()
        if not run_dir.is_relative_to(RUNS.resolve()) or not path.is_relative_to(run_dir) or not path.is_file():
            abort(404)
        relative = path.relative_to(run_dir)
        if relative.parts[0] == "shap_cache" or path.name == "counterfactual_data.joblib":
            abort(404)
        suffix = path.suffix.lower()
        if suffix not in {".csv", ".joblib", ".json", ".png", ".jpg", ".jpeg", ".pdf", ".txt"}:
            abort(404)
        response = send_from_directory(path.parent, path.name, as_attachment=suffix not in {".png", ".jpg", ".jpeg"})
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.get("/api/runs/<run_id>/map-data/<int:map_index>")
    def run_map_data(run_id: str, map_index: int):
        if not re.fullmatch(r"[a-f0-9]{12}", run_id):
            abort(404)
        run = db.get_run(run_id)
        maps = (run or {}).get("results", {}).get("spatial_maps", [])
        if not run or map_index >= len(maps):
            abort(404)
        map_item = maps[map_index]
        run_dir = (RUNS / run_id).resolve()
        path = (run_dir / map_item.get("table", "")).resolve()
        if not path.is_relative_to(run_dir) or not path.is_file():
            abort(404)
        try:
            try:
                spatial_options = run["config"].get("analysis_instances", {}).get("spatial_map", {})
                resolution = int(request.args.get("resolution", str(spatial_options.get("resolution", 500))))
            except ValueError:
                return jsonify({"error": "Risoluzione della mappa non valida."}), 400
            if resolution not in {500, 1000, 5000}:
                return jsonify({"error": "Scegli una risoluzione di 500 m, 1 km o 5 km."}), 400
            map_options = run["config"].get("analysis_options", {})
            spatial_options = run["config"].get("analysis_instances", {}).get("spatial_map", {})
            hotspot_options = run["config"].get("analysis_instances", {}).get("spatial_hotspots", {})
            try:
                raw_min_n = float(request.args.get("min_n", str(spatial_options.get("min_cell_n", 1))))
                if not math.isfinite(raw_min_n) or int(raw_min_n) != raw_min_n:
                    raise ValueError("La soglia deve essere un intero finito.")
                min_n = max(1, min(1000, int(raw_min_n)))
            except ValueError:
                return jsonify({"error": "Soglia minima celle non valida."}), 400
            frame = pd.read_csv(path)
            frame = enrich_map_features(run, run_dir, map_index, frame)
            lat = pd.to_numeric(frame["latitude"], errors="coerce")
            lon = pd.to_numeric(frame["longitude"], errors="coerce")
            risk = pd.to_numeric(frame["predicted_risk"], errors="coerce")
            valid = lat.notna() & lon.notna() & risk.notna()
            frame, lat, lon, risk = frame.loc[valid].copy(), lat[valid], lon[valid], risk[valid]
            if frame.empty:
                return jsonify({"error": "La mappa non contiene coordinate valide."}), 422
            requested_crs = str(spatial_options.get("coordinate_crs") or map_options.get("coordinate_crs", "AUTO"))
            projected = bool(lat.abs().quantile(.5) > 90 or lon.abs().quantile(.5) > 180)
            source_crs = ("EPSG:32632" if projected else "EPSG:4326") if requested_crs == "AUTO" else requested_crs
            from pyproj import CRS, Transformer
            source_definition = CRS.from_user_input(source_crs)
            converted = source_definition.to_epsg() != 4326
            if converted:
                transformer = Transformer.from_crs(source_definition, "EPSG:4326", always_xy=True)
                lon_values, lat_values = transformer.transform(lon.to_numpy(), lat.to_numpy())
                lon, lat = pd.Series(lon_values, index=frame.index), pd.Series(lat_values, index=frame.index)
            valid_geo = lat.between(-90, 90) & lon.between(-180, 180)
            frame, lat, lon, risk = frame.loc[valid_geo], lat[valid_geo], lon[valid_geo], risk[valid_geo]
            total = len(frame)
            if total == 0:
                return jsonify({"error": "Le coordinate non rientrano in WGS84 dopo la conversione. Verifica il CRS della sorgente."}), 422
            from pyproj import Transformer
            mean_lon, mean_lat = float(lon.mean()), float(lat.mean())
            zone = min(60, max(1, math.floor((mean_lon + 180) / 6) + 1))
            target_crs = f"EPSG:{32600 + zone if mean_lat >= 0 else 32700 + zone}"
            to_projected = Transformer.from_crs("EPSG:4326", target_crs, always_xy=True)
            to_geographic = Transformer.from_crs(target_crs, "EPSG:4326", always_xy=True)
            east, north = to_projected.transform(lon.to_numpy(), lat.to_numpy())
            frame = frame.copy()
            frame["_risk"] = np.clip(risk.to_numpy(dtype=float), 0, 1)
            frame["_grid_east"] = (np.floor(np.asarray(east) / resolution) * resolution).astype("int64")
            frame["_grid_north"] = (np.floor(np.asarray(north) / resolution) * resolution).astype("int64")
            group_keys = ["_grid_east", "_grid_north"]
            exposure_columns = [column for column in frame.columns if str(column).startswith("exposure::")]
            ses_columns = [column for column in frame.columns if str(column).startswith("ses::")]
            custom_formula_cfg = run["config"].get("analysis_instances", {}).get("custom_map_index", {})
            custom_formula = str(custom_formula_cfg.get("expression") or "") if run["config"].get("analysis_flags", {}).get("custom_map_index") else ""
            if request.args.get("formula") and request.args.get("formula") != custom_formula:
                return jsonify({"error": "La formula deve essere configurata e salvata nella scheda Indice cartografico personalizzato prima del run."}), 422
            if spatial_options.get("map_metric") == "custom" and not custom_formula:
                return jsonify({"error": "Attiva e configura la scheda Indice cartografico personalizzato per usare questo layer."}), 422
            custom_label = str(custom_formula_cfg.get("output_label") or "Indice custom").strip()[:60]
            if custom_formula:
                clean_frame = frame.rename(columns={c: c.removeprefix("exposure::").removeprefix("ses::") for c in exposure_columns + ses_columns})
                clean_frame["risk"] = frame["_risk"]
                custom_values = pd.to_numeric(evaluate_formula(custom_formula, clean_frame), errors="coerce")
                custom_values = custom_values.replace([np.inf, -np.inf], np.nan)
                if not custom_values.notna().any():
                    return jsonify({"error": "La formula non produce valori finiti sulle osservazioni mappate."}), 422
                frame["_custom_index"] = custom_values.to_numpy(dtype=float)
            aggregations = {"_risk": "mean", **{column: "mean" for column in exposure_columns + ses_columns}}
            if "_custom_index" in frame.columns:
                aggregations["_custom_index"] = "mean"
            rap_columns = [column for column in frame.columns if str(column).startswith("rap::")]
            shap_columns = [column for column in frame.columns if str(column).startswith("shap::")]
            metric_columns = rap_columns + shap_columns
            aggregations.update({column: "mean" for column in metric_columns})
            grouped = frame.groupby(group_keys, sort=False).agg(aggregations)
            grouped["n"] = frame.groupby(group_keys, sort=False)["_risk"].size()
            metric_counts = (frame.groupby(group_keys, sort=False)[metric_columns].count()
                             if metric_columns else None)
            total_cells = len(grouped)
            grouped = grouped[grouped["n"] >= min_n]
            suppressed_cells = int(total_cells - len(grouped))
            if grouped.empty:
                return jsonify({"error": f"Nessuna cella raggiunge almeno {min_n} osservazioni. Riduci la soglia N min."}), 422
            hotspots_enabled = bool(run["config"].get("analysis_flags", {}).get("spatial_hotspots", False))
            hotspot_quantile = float(hotspot_options.get("hotspot_quantile", .9)) if hotspots_enabled else None
            hotspot_threshold = float(grouped["_risk"].quantile(hotspot_quantile)) if hotspots_enabled else None
            grouped["_hotspot"] = grouped["_risk"] >= hotspot_threshold if hotspots_enabled else False
            if "area" in frame.columns:
                grouped["area"] = frame.groupby(group_keys, sort=False)["area"].agg(
                    lambda values: values.dropna().mode().iloc[0] if not values.dropna().mode().empty else "")
            center_east = grouped.index.get_level_values(0).to_numpy(dtype=float) + resolution / 2
            center_north = grouped.index.get_level_values(1).to_numpy(dtype=float) + resolution / 2
            center_lon, center_lat = to_geographic.transform(center_east, center_north)
            points = []
            for index, (_, row) in enumerate(grouped.iterrows()):
                exposures = {column.removeprefix("exposure::"): float(row[column])
                             for column in exposure_columns if pd.notna(row[column])}
                ses = {column.removeprefix("ses::"): float(row[column])
                       for column in ses_columns if pd.notna(row[column])}
                rap = {column.removeprefix("rap::"): float(row[column])
                       for column in rap_columns if pd.notna(row[column])}
                shap = {column.removeprefix("shap::"): float(row[column])
                        for column in shap_columns if pd.notna(row[column])}
                metric_n = {}
                if metric_counts is not None:
                    counts = metric_counts.loc[row.name]
                    metric_n = {column: int(counts[column]) for column in metric_columns}
                area = row["area"] if "area" in row.index and pd.notna(row["area"]) else ""
                point_obj = {"lat": float(center_lat[index]), "lon": float(center_lon[index]),
                    "risk": float(np.clip(row["_risk"], 0, 1)), "n": int(row["n"]),
                    "area": str(area), "exposures": exposures, "ses": ses,
                    "rap": rap, "shap": shap, "metric_n": metric_n,
                    "hotspot": bool(row["_hotspot"])}
                if "_custom_index" in row.index and pd.notna(row["_custom_index"]):
                    point_obj["custom_index"] = float(row["_custom_index"])
                points.append(point_obj)
            return jsonify({"points": points, "count": total, "cells": len(points),
                            "resolution": resolution, "min_n": min_n, "suppressed_cells": suppressed_cells,
                            "source_crs": source_crs, "converted": converted,
                            "hotspot_threshold": hotspot_threshold,
                            "hotspot_quantile": hotspot_quantile,
                            "hotspots_enabled": hotspots_enabled,
                            "custom_index_label": custom_label if custom_formula else None,
                            "metric_metadata": map_item.get("metric_metadata", {}),
                            "default_metric": spatial_options.get("map_metric", "risk"),
                            "model": map_item.get("model"), "landmark": map_item.get("landmark"),
                            "horizon": map_item.get("horizon_absolute")})
        except (KeyError, ValueError, OSError, ImportError) as exc:
            return jsonify({"error": f"Impossibile preparare la mappa: {type(exc).__name__}: {exc}"}), 422

    def enrich_map_features(run: dict, run_dir: Path, map_index: int, map_frame: pd.DataFrame) -> pd.DataFrame:
        map_item = run.get("results", {}).get("spatial_maps", [])[map_index]
        if map_item.get("context_included") or any(str(column).startswith(("exposure::", "ses::")) for column in map_frame.columns) or "area" in map_frame:
            return map_frame
        cache = run_dir / f"map_data_cache_{map_index}.csv"
        if cache.is_file():
            return pd.read_csv(cache)
        try:
            from .pipeline import _split_indices
            from .preprocessing import apply_row_preprocessing
            dataset = db.get_dataset(run["dataset_id"])
            cfg = run["config"]
            if not dataset or not Path(dataset["path"]).is_file():
                return map_frame
            df = read_dataset(dataset["path"])
            df, _, _ = apply_row_preprocessing(df, cfg.get("preprocessing", {}), cfg["time_col"],
                cfg["event_col"], cfg.get("event_value"), cfg["features"], int(cfg.get("seed", 42)))
            duration_all = pd.to_numeric(df[cfg["time_col"]], errors="coerce")
            events_all = pd.to_numeric(df[cfg["event_col"]], errors="coerce").astype(int)
            df = df.assign(__event__=events_all)
            landmark = int(run["results"]["spatial_maps"][map_index]["landmark"])
            eligible = df[duration_all > landmark].copy() if landmark > 0 else df.copy()
            events = eligible["__event__"].astype(int)
            subject_col = cfg.get("analysis_options", {}).get("subject_id_column")
            groups = eligible[subject_col] if subject_col in eligible.columns else None
            _, test_indices, _ = _split_indices(events, float(cfg.get("test_size", .25)),
                int(cfg.get("seed", 42)), groups)
            raw = eligible[cfg["features"]].iloc[test_indices].copy()
            options = cfg.get("analysis_options", {})
            for coordinate in (options.get("latitude_column"), options.get("longitude_column")):
                if coordinate and coordinate not in raw and coordinate in eligible:
                    raw[coordinate] = eligible.iloc[test_indices][coordinate].to_numpy()
            coordinates = pd.DataFrame({
                "latitude": pd.to_numeric(raw[options.get("latitude_column")], errors="coerce"),
                "longitude": pd.to_numeric(raw[options.get("longitude_column")], errors="coerce"),
            }, index=raw.index)
            valid = coordinates.notna().all(axis=1)
            raw = raw.loc[valid]
            if len(raw) != len(map_frame):
                return map_frame
            enriched = map_frame.copy()
            pollutant_columns = [column for column in cfg.get("feature_roles", {}).get("pollutants", [])
                if column in raw.columns and column not in {options.get("latitude_column"), options.get("longitude_column")}][:10]
            for column in pollutant_columns:
                enriched[f"exposure::{column}"] = pd.to_numeric(raw[column], errors="coerce").to_numpy()
            area_columns = [column for column in raw.columns if str(column).casefold().startswith("den_asc_")]
            if area_columns:
                area_values = raw[area_columns].apply(pd.to_numeric, errors="coerce").fillna(0)
                area_names = [re.sub(r"^den_asc_", "", str(column), flags=re.IGNORECASE).replace("_", " ")
                              for column in area_columns]
                values = area_values.to_numpy()
                indices = values.argmax(axis=1)
                enriched["area"] = [area_names[index] if values[row, index] > 0 else ""
                                     for row, index in enumerate(indices)]
            elif "DEN_ASC" in raw:
                enriched["area"] = raw["DEN_ASC"].astype("string").fillna("").to_numpy()
            if len(enriched.columns) > len(map_frame.columns):
                enriched.to_csv(cache, index=False)
                return enriched
        except Exception:
            return map_frame
        return map_frame

    @app.get("/api/runs/<run_id>/scenario/options")
    def scenario_options(run_id: str):
        if not re.fullmatch(r"[a-f0-9]{12}", run_id):
            abort(404)
        run = db.get_run(run_id)
        if not run or run.get("status") != "completed":
            abort(404)
        run_flags = run.get("config", {}).get("analysis_flags", {})
        if not (run_flags.get("interactive_counterfactual") or run_flags.get("dice_counterfactual")):
            abort(404)
        try:
            landmark = int(request.args.get("landmark", "0"))
            model_name = request.args.get("model", "")
            run_dir = (RUNS / run_id).resolve()
            data = read_counterfactual_data(run_dir, landmark)
            model_payload = load_counterfactual_model(run_dir, model_name, landmark)
            metadata = candidate_metadata(data)
            instances = run.get("config", {}).get("analysis_instances", {})
            slider_allowed = instances.get("interactive_counterfactual", {}).get("scenario_features", [])
            dice_allowed = instances.get("dice_counterfactual", {}).get("scenario_features", [])
            all_features = metadata.get("features", [])
            metadata["features"] = ([feature for feature in metadata.get("features", []) if feature.get("name") in slider_allowed]
                                     if run_flags.get("interactive_counterfactual") and slider_allowed else
                                     metadata.get("features", []) if run_flags.get("interactive_counterfactual") else [])
            metadata["dice_features"] = ([feature for feature in all_features if feature.get("name") in dice_allowed]
                                          if dice_allowed else [feature for feature in all_features
                                                               if feature.get("kind") == "numeric"])
            return jsonify({"model": model_name, "landmark": landmark,
                            "max_horizon": model_payload.get("max_followup"), **metadata})
        except (TypeError, ValueError, OSError, KeyError) as exc:
            return jsonify({"error": str(exc)}), 422

    @app.post("/api/runs/<run_id>/scenario/predict")
    def scenario_predict(run_id: str):
        if not re.fullmatch(r"[a-f0-9]{12}", run_id):
            abort(404)
        run = db.get_run(run_id)
        if not run or run.get("status") != "completed":
            abort(404)
        if not run.get("config", {}).get("analysis_flags", {}).get("interactive_counterfactual"):
            abort(404)
        body = request.get_json(silent=True) or {}
        try:
            model_name = str(body.get("model", ""))
            landmark = int(body.get("landmark", 0))
            candidate_id = int(body.get("candidate_id", -1))
            horizon = float(body.get("horizon", 1825))
            run_dir = (RUNS / run_id).resolve()
            saved = read_counterfactual_data(run_dir, landmark)
            candidates = saved["candidates"]
            if candidate_id < 0 or candidate_id >= len(candidates):
                raise ValueError("Seleziona un profilo disponibile.")
            model_payload = load_counterfactual_model(run_dir, model_name, landmark)
            instances = run.get("config", {}).get("analysis_instances", {})
            slider_allowed = set(instances.get("interactive_counterfactual", {}).get("scenario_features", []))
            dice_params = instances.get("dice_counterfactual", {})
            configured_dice = dice_params.get("scenario_features", [])
            dice_allowed = set(configured_dice or [
                column for column in saved["reference"].columns
                if pd.api.types.is_numeric_dtype(saved["reference"][column])
            ])
            allowed = slider_allowed | dice_allowed if slider_allowed else set(saved["reference"].columns)
            if any(column not in allowed for column in body.get("changes", {})):
                raise ValueError("Lo scenario contiene variabili non abilitate nel registro.")
            result = simulate_counterfactual(model_payload, candidates.iloc[candidate_id], saved["reference"],
                                             body.get("changes", {}), horizon)
            return jsonify(result)
        except (TypeError, ValueError, OSError, KeyError) as exc:
            return jsonify({"error": str(exc)}), 422

    @app.route("/api/runs/<run_id>/scenario/saved", methods=["GET", "POST"])
    def saved_scenarios(run_id: str):
        if not re.fullmatch(r"[a-f0-9]{12}", run_id):
            abort(404)
        run = db.get_run(run_id)
        if not run or run.get("status") != "completed":
            abort(404)
        if not run.get("config", {}).get("analysis_flags", {}).get("interactive_counterfactual"):
            abort(404)
        run_dir = (RUNS / run_id).resolve()
        if run_dir.parent != RUNS.resolve():
            abort(404)
        path = run_dir / "saved_scenarios.json"
        try:
            scenarios = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else []
            if not isinstance(scenarios, list):
                scenarios = []
            if request.method == "GET":
                return jsonify({"scenarios": scenarios})
            body = request.get_json(silent=True) or {}
            if not isinstance(body, dict):
                raise ValueError("I parametri dello scenario non sono validi.")
            model_name = str(body.get("model", ""))
            landmark = int(body.get("landmark", 0))
            candidate_id = int(body.get("candidate_id", -1))
            horizon = float(body.get("horizon", 0))
            changes = body.get("changes", {})
            if not isinstance(changes, dict) or len(changes) > 100:
                raise ValueError("Seleziona al massimo 100 feature da modificare.")
            saved = read_counterfactual_data(run_dir, landmark)
            candidates = saved["candidates"]
            if candidate_id < 0 or candidate_id >= len(candidates):
                raise ValueError("Seleziona un profilo disponibile.")
            model_payload = load_counterfactual_model(run_dir, model_name, landmark)
            result = simulate_counterfactual(model_payload, candidates.iloc[candidate_id],
                saved["reference"], changes, horizon)
            record = {"saved_at": datetime.now(timezone.utc).isoformat(),
                "label": str(body.get("label") or model_name)[:120], "model": model_name,
                "landmark": landmark, "horizon": horizon, "candidate_id": candidate_id,
                "baseline_risk": result["baseline_risk"], "scenario_risk": result["scenario_risk"],
                "risk_difference": result["risk_difference"], "changes": changes,
                "scenario_values": {column: result["values"].get(column) for column in changes},
                "times": result["times"], "baseline_survival": result["baseline_survival"],
                "scenario_survival": result["scenario_survival"]}
            scenarios.append(record)
            scenarios = scenarios[-100:]
            temporary = path.with_suffix(".json.tmp")
            temporary.write_text(json.dumps(scenarios, ensure_ascii=False, allow_nan=False, indent=2), encoding="utf-8")
            temporary.replace(path)
            return jsonify({"scenario": record, "scenarios": scenarios})
        except (TypeError, ValueError, OSError, KeyError) as exc:
            return jsonify({"error": f"Scenario non salvato: {exc}"}), 422

    @app.post("/api/runs/<run_id>/scenario/dice")
    def scenario_dice(run_id: str):
        if not re.fullmatch(r"[a-f0-9]{12}", run_id):
            abort(404)
        run = db.get_run(run_id)
        if not run or run.get("status") != "completed":
            abort(404)
        if not run.get("config", {}).get("analysis_flags", {}).get("dice_counterfactual"):
            abort(404)
        body = request.get_json(silent=True) or {}
        try:
            import dice_ml
        except ImportError:
            return jsonify({"error": "DiCE non è installato. Ricostruisci l'immagine Docker aggiornata."}), 503
        try:
            model_name = str(body.get("model", ""))
            landmark = int(body.get("landmark", 0))
            candidate_id = int(body.get("candidate_id", -1))
            horizon = float(body.get("horizon", 1825))
            target_risk = float(body.get("target_risk", 0.1))
            direction = str(body.get("direction", "lower"))
            dice_params = run.get("config", {}).get("analysis_instances", {}).get("dice_counterfactual", {})
            target_risk = float(body.get("target_risk", dice_params.get("target_risk", target_risk)))
            direction = str(body.get("direction", dice_params.get("direction", direction)))
            total_cfs = max(1, min(10, int(body.get("total_cfs", dice_params.get("total_cfs", 4)))))
            if not 0 < target_risk < 1 or direction not in {"lower", "higher"}:
                raise ValueError("Imposta un rischio obiettivo fra 0 e 1 e una direzione valida.")
            run_dir = (RUNS / run_id).resolve()
            saved = read_counterfactual_data(run_dir, landmark)
            reference, candidates = saved["reference"].copy(), saved["candidates"]
            if candidate_id < 0 or candidate_id >= len(candidates):
                raise ValueError("Seleziona un profilo disponibile.")
            query = candidates.iloc[[candidate_id]].copy()
            model_payload = load_counterfactual_model(run_dir, model_name, landmark)
            adapter = SurvivalRiskRegressor(model_payload, horizon, reference=reference)
            baseline_risk = float(adapter.predict(query)[0])
            if direction == "lower" and baseline_risk <= target_risk:
                return jsonify({"counterfactuals": [], "message": f"Il profilo ha già un rischio ({baseline_risk:.1%}) inferiore o uguale al target ({target_risk:.1%})."})
            if direction == "higher" and baseline_risk >= target_risk:
                return jsonify({"counterfactuals": [], "message": f"Il profilo ha già un rischio ({baseline_risk:.1%}) superiore o uguale al target ({target_risk:.1%})."})
            numeric = [column for column in reference.columns
                       if pd.api.types.is_numeric_dtype(reference[column])]
            configured_mutable = dice_params.get("scenario_features") or []
            mutable = list(dict.fromkeys(str(column) for column in (body.get("features_to_vary") or configured_mutable or numeric)))
            if configured_mutable and any(column not in configured_mutable for column in mutable):
                raise ValueError("Le variabili richieste non sono abilitate nella scheda DiCE.")
            if not mutable or any(column not in reference.columns for column in mutable):
                raise ValueError("Seleziona feature esistenti da modificare.")
            training = adapter._sanitize(reference)
            support_profile = joint_support_profile(training, mutable)
            training["__risk__"] = adapter.predict(training)
            clean_query = adapter._sanitize(query)
            data_interface = dice_ml.Data(dataframe=training, continuous_features=numeric,
                                          outcome_name="__risk__")
            model_interface = dice_ml.Model(model=adapter, backend="sklearn", model_type="regressor")
            explainer = dice_ml.Dice(data_interface, model_interface, method="random")
            desired = [0.0, target_risk] if direction == "lower" else [target_risk, 1.0]
            try:
                explanation = explainer.generate_counterfactuals(
                    clean_query, total_CFs=total_cfs, desired_range=desired, features_to_vary=mutable,
                    sample_size=min(1000, max(200, len(training))), verbose=False)
            except Exception as dice_exc:
                if "No counterfactuals found" in str(dice_exc) or "UserConfigValidationException" in type(dice_exc).__name__:
                    return jsonify({"counterfactuals": [], "message": "DiCE non ha trovato alternative compatibili entro i limiti osservati del training. Prova ad ampliare le feature modificabili o il rischio obiettivo."})
                raise
            counterfactuals = explanation.cf_examples_list[0].final_cfs_df
            if counterfactuals is None or counterfactuals.empty:
                return jsonify({"counterfactuals": [], "message": "DiCE non ha trovato alternative per il target selezionato."})
            counterfactuals = counterfactuals.drop(columns=["__risk__"], errors="ignore")
            actual_risks = adapter.predict(counterfactuals)
            support_scores = assess_joint_support(support_profile, counterfactuals)
            verified = []
            rejected_unsupported = 0
            for index, (_, row) in enumerate(counterfactuals.iterrows()):
                risk = float(actual_risks[index])
                reaches_goal = risk <= target_risk if direction == "lower" else risk >= target_risk
                if reaches_goal:
                    changes = {column: row[column].item() if hasattr(row[column], "item") else row[column]
                               for column in mutable if str(row[column]) != str(clean_query.iloc[0][column])}
                    support = support_scores[index]
                    if support.get("available") and not support.get("supported"):
                        rejected_unsupported += 1
                        continue
                    values = {column: row[column].item() if hasattr(row[column], "item") else row[column]
                              for column in reference.columns}
                    verified.append({"id": len(verified), "risk": risk, "changes": changes,
                                     "features": values,
                                     "train_distance": round(float(support["distance"]), 4) if support.get("available") else None,
                                     "joint_support": support,
                                     "changed_feature_count": len(changes),
                                     "changed_features": list(changes)})
            if verified:
                message = (f"{rejected_unsupported} alternativa/e scartata/e perché la combinazione di feature è fuori dal supporto osservato del training."
                           if rejected_unsupported else "")
            elif rejected_unsupported:
                message = (f"DiCE ha trovato {rejected_unsupported} alternativa/e che raggiungevano il rischio obiettivo, "
                           "ma tutte sono state scartate perché la combinazione di feature è fuori dal supporto osservato del training.")
            else:
                message = "Le alternative non hanno raggiunto il target quando rivalutate dal modello survival."
            diagnostics = {"available": bool(support_profile.get("available")),
                "reason": support_profile.get("reason"),
                "reference_rows": support_profile.get("reference_rows"),
                "features_checked": len(support_profile.get("features", [])),
                "threshold": support_profile.get("threshold"),
                "threshold_percentile": support_profile.get("threshold_percentile"),
                "neighbor_count": support_profile.get("neighbor_count"),
                "rejected_unsupported": rejected_unsupported}
            return jsonify({"counterfactuals": verified, "message": message,
                            "plausibility": diagnostics})
        except Exception as exc:
            return jsonify({"error": f"Generazione DiCE non riuscita: {type(exc).__name__}: {exc}"}), 422

    def explain_payload(run_id: str, landmark: int):
        run = db.get_run(run_id)
        if not run or run.get("status") != "completed" or not run.get("config", {}).get("analysis_flags", {}).get("shap"):
            abort(404)
        run_dir = (RUNS / run_id).resolve()
        model_path = (run_dir / "models" / f"xgb_t{landmark}.joblib").resolve()
        if not model_path.is_relative_to(run_dir) or not model_path.is_file():
            abort(404)
        payload = joblib.load(model_path)
        if payload.get("model_name") != "XGBoost Cox":
            abort(404)
        return run_dir, payload

    def configured_shap_features(run: dict, encoded_features: list[str]) -> list[str]:
        params = run.get("config", {}).get("analysis_instances", {}).get("shap", {})
        requested = params.get("features", [])
        if not requested:
            return encoded_features
        return [name for name in encoded_features if any(
            name == raw or name.startswith(f"{raw}=") or name.startswith(f"{raw}_") for raw in requested)]

    @app.get("/api/runs/<run_id>/explain/features")
    def explain_features(run_id: str):
        if not re.fullmatch(r"[a-f0-9]{12}", run_id):
            abort(404)
        try:
            landmark = int(request.args.get("landmark", "0"))
        except ValueError:
            return jsonify({"error": "Landmark non valido."}), 400
        _, payload = explain_payload(run_id, landmark)
        run = db.get_run(run_id)
        return jsonify({"features": configured_shap_features(run, payload.get("features", []))})

    @app.get("/api/runs/<run_id>/explain/beeswarm")
    def explain_beeswarm(run_id: str):
        if not re.fullmatch(r"[a-f0-9]{12}", run_id):
            abort(404)
        run = db.get_run(run_id)
        if not run or run.get("status") != "completed":
            abort(404)
        try:
            landmark = int(request.args.get("landmark", "0"))
            run = db.get_run(run_id)
            if not run or run.get("status") != "completed":
                abort(404)
            default_top_k = int(run.get("config", {}).get("analysis_instances", {}).get("shap", {}).get("top_k", 20))
            top_k = max(1, min(100, int(request.args.get("top", str(default_top_k)))))
        except ValueError:
            return jsonify({"error": "Parametri beeswarm non validi."}), 400
        run_dir, _ = explain_payload(run_id, landmark)
        cache_path = run_dir / "shap_cache" / f"xgb_t{landmark}_n250.joblib"
        if not cache_path.is_file():
            return jsonify({"error": "Cache SHAP non ancora disponibile per questo landmark."}), 404
        explanation = joblib.load(cache_path)
        feature_names = list(explanation.get("features", []))
        values = np.asarray(explanation.get("values", []), dtype=float)
        shap_vals = np.asarray(explanation.get("shap", []), dtype=float)
        if not feature_names or shap_vals.ndim != 2 or not len(shap_vals):
            return jsonify({"error": "Dati SHAP non validi."}), 422
        configured_features = set(configured_shap_features(run, feature_names))
        order = [int(index) for index in np.argsort(np.abs(shap_vals).mean(axis=0))[::-1]
                 if feature_names[index] in configured_features][:min(top_k, len(feature_names))]
        rows = []
        for idx in order:
            s = shap_vals[:, idx]
            v = values[:, idx]
            valid = np.isfinite(s) & np.isfinite(v)
            if not valid.any():
                continue
            s_ok, v_ok = s[valid], v[valid]
            vmin, vmax = float(np.nanpercentile(v_ok, 2)), float(np.nanpercentile(v_ok, 98))
            norm = np.clip((v_ok - vmin) / (vmax - vmin), 0.0, 1.0) if vmax > vmin else np.full_like(v_ok, 0.5)
            rows.append({"feature": str(feature_names[idx]), "mean_abs": float(np.mean(np.abs(s_ok))),
                         "shap": s_ok.tolist(), "value": v_ok.tolist(), "norm": norm.tolist()})
        return jsonify({"landmark": landmark, "n": int(len(shap_vals)), "features": rows})

    @app.get("/api/runs/<run_id>/explain")
    def explain_feature(run_id: str):
        if not re.fullmatch(r"[a-f0-9]{12}", run_id):
            abort(404)
        run = db.get_run(run_id)
        if not run or run.get("status") != "completed":
            abort(404)
        try:
            landmark = int(request.args.get("landmark", "0"))
        except ValueError:
            return jsonify({"error": "Landmark non valido."}), 400
        feature = request.args.get("feature", "")
        color_feature = request.args.get("color", "")
        try:
            run_dir, payload = explain_payload(run_id, landmark)
            feature_names = configured_shap_features(run, list(payload.get("features", [])))
            if feature not in feature_names:
                return jsonify({"error": "La variabile scelta non appartiene al modello di questo landmark."}), 400
            if color_feature and color_feature not in feature_names:
                return jsonify({"error": "La variabile colore non appartiene al modello di questo landmark."}), 400
            sample_limit = 250
            cache_path = run_dir / "shap_cache" / f"xgb_t{landmark}_n{sample_limit}.joblib"
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            if cache_path.is_file():
                explanation = joblib.load(cache_path)
            else:
                from .data import read_dataset
                from .pipeline import _split_indices
                from .preprocessing import apply_row_preprocessing
                dataset = db.get_dataset(run["dataset_id"])
                if not dataset or not Path(dataset["path"]).is_file():
                    return jsonify({"error": "Il dataset originale non è disponibile per ricalcolare SHAP."}), 409
                cfg = run["config"]
                df = read_dataset(dataset["path"])
                df, _, _ = apply_row_preprocessing(df, cfg.get("preprocessing", {}), cfg["time_col"],
                    cfg["event_col"], cfg.get("event_value"), cfg["features"], int(cfg.get("seed", 42)))
                duration_all = pd.to_numeric(df[cfg["time_col"]], errors="coerce")
                event_all = pd.to_numeric(df[cfg["event_col"]], errors="coerce").astype(int)
                df = df.assign(__event__=event_all)
                eligible = df[duration_all > landmark].copy() if landmark > 0 else df.copy()
                events = eligible["__event__"].astype(int)
                subject_column = cfg.get("analysis_options", {}).get("subject_id_column")
                groups = eligible[subject_column] if subject_column in eligible.columns else None
                _, test_indices, _ = _split_indices(events, float(cfg.get("test_size", .25)),
                    int(cfg.get("seed", 42)), groups)
                raw_test = eligible[cfg["features"]].iloc[test_indices]
                transformed = payload["preprocessor"].transform(raw_test).reindex(columns=feature_names)
                sample = transformed.sample(n=min(sample_limit, len(transformed)), random_state=42)
                import shap
                shap_values = np.asarray(
                    shap.TreeExplainer(payload["model"].model).shap_values(sample, check_additivity=False),
                    dtype=float,
                )
                if shap_values.ndim == 3:
                    shap_values = shap_values[..., 0]
                explanation = {"features": feature_names,
                    "values": sample.to_numpy(dtype=float), "shap": shap_values}
                joblib.dump(explanation, cache_path, compress=3)
            feature_index = explanation["features"].index(feature)
            x_values = np.asarray(explanation["values"][:, feature_index], dtype=float)
            shap_values = np.asarray(explanation["shap"][:, feature_index], dtype=float)
            color_values = None
            if color_feature:
                color_index = explanation["features"].index(color_feature)
                color_values = np.asarray(explanation["values"][:, color_index], dtype=float)
            valid = np.isfinite(x_values) & np.isfinite(shap_values)
            if color_values is not None:
                valid &= np.isfinite(color_values)
            return jsonify({"feature": feature, "x": x_values[valid].tolist(),
                            "shap": shap_values[valid].tolist(),
                            "color": color_values[valid].tolist() if color_values is not None else [],
                            "color_feature": color_feature, "n": int(valid.sum())})
        except (KeyError, ValueError, OSError, ImportError) as exc:
            return jsonify({"error": f"Ricalcolo SHAP non riuscito: {type(exc).__name__}: {exc}"}), 422

    @app.errorhandler(413)
    def too_large(_error):
        return jsonify({"error": f"File oltre il limite di {MAX_UPLOAD_MB} MB."}), 413

    return app


app = create_app()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=False, threaded=True)
