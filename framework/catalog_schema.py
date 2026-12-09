"""Per-module controls that are applied to a run before validation."""
import math

FIELDS = {
    "cohort_profile": [("display_metrics", "Indicatori mostrati", "cohort_metrics"), ("precision", "Decimali", "precision")],
    "cohort_descriptives": [("features", "Feature da descrivere", "feature_multi"), ("excluded_features", "Escludi da questa tabella", "feature_multi"), ("max_rows", "Righe mostrate", "count"), ("precision", "Decimali", "precision"), ("show_missing", "Mostra conteggio missing", "boolean"), ("show_missing_pct", "Mostra percentuale missing", "boolean"), ("show_numeric_stats", "Mostra statistiche numeriche", "boolean")],
    "baseline_models": [], "landmark_models": [],
    "c_index_bootstrap": [("bootstrap_reps", "Repliche bootstrap", "integer")],
    "paired_model_comparison": [("bootstrap_reps", "Repliche bootstrap appaiato", "integer")],
    "age_baseline": [("age_column", "Feature età", "numeric")],
    "time_dependent_auc": [("evaluation_horizons", "Orizzonti (separati da virgola)", "numbers")],
    "brier_calibration": [("evaluation_horizons", "Orizzonti (separati da virgola)", "numbers"), ("calibration_bins", "Gruppi di calibrazione", "integer_small")],
    "feature_importance": [("method", "Metodo di importanza", "importance_method"), ("permutation_repeats", "Permutazioni per feature", "count"), ("permutation_max_rows", "Massimo righe per permutation", "count"), ("top_k", "Feature mostrate", "count"), ("included_features", "Feature incluse", "feature_multi"), ("excluded_features", "Escludi dalla vista", "feature_multi")],
    "shap": [("top_k", "Feature nel riepilogo SHAP", "count"), ("features", "Feature selezionabili", "feature_multi"), ("dependence_feature", "Feature dependence predefinita", "numeric"), ("color_feature", "Feature colore predefinita", "numeric")],
    "shap_by_group": [("group_column", "Gruppo per SHAP", "feature"), ("features", "Feature confrontate", "feature_multi"), ("included_levels", "Livelli inclusi (separati da virgola)", "text"), ("excluded_levels", "Livelli esclusi (separati da virgola)", "text"), ("top_k", "Feature confrontate", "count")],
    "partial_dependence": [("scenario_features", "Esposizioni", "numeric_multi"), ("clinical_features", "Modificatori", "feature_multi"), ("horizon", "Orizzonte assoluto", "number"), ("grid_size", "Punti della curva", "integer_small"), ("min_group", "N minimo per gruppo", "integer_small")],
    "multidimensional_profile": [("features", "Feature numeriche aggiuntive", "numeric_multi"), ("excluded_features", "Escludi dal profilo", "numeric_multi"), ("scenario_features", "Esposizioni", "numeric_multi"), ("clinical_features", "Variabili cliniche / SES numeriche", "numeric_multi"), ("horizon", "Orizzonte assoluto", "number"), ("risk_groups", "Gruppi di rischio", "integer_small"), ("max_rows", "Massimo profili campionati", "count")],
    "correlation": [("correlation_features", "Variabili numeriche incluse", "numeric_multi"), ("excluded_features", "Escludi da questa matrice", "numeric_multi"), ("correlation_method", "Metodo di correlazione", "correlation_method"), ("heatmap_shape", "Forma heatmap", "choice"), ("show_diagonal", "Mostra diagonale", "boolean"), ("show_coefficients", "Mostra coefficienti nelle celle", "boolean"), ("threshold_abs", "Soglia minima |correlazione|", "threshold"), ("variable_order", "Ordine variabili", "correlation_order")],
    "subgroups": [("group_column", "Variabile di gruppo", "feature"), ("included_levels", "Livelli inclusi (separati da virgola)", "text"), ("excluded_levels", "Livelli esclusi (separati da virgola)", "text"), ("horizon", "Orizzonte assoluto", "number"), ("min_rows", "N minimo per gruppo", "integer_small"), ("min_events", "Eventi minimi per gruppo", "integer_small"), ("numeric_bins", "Classi per gruppo numerico", "integer_small")],
    "dose_response": [("scenario_features", "Esposizioni", "numeric_multi"), ("excluded_features", "Escludi esposizioni", "numeric_multi"), ("horizon", "Orizzonte assoluto", "number"), ("bins", "Quantili esposizione", "integer_small"), ("min_rows", "N minimo per quantile", "integer_small"), ("min_events", "Eventi minimi per quantile", "integer_small")],
    "clinical_synergy": [("scenario_features", "Esposizioni", "numeric_multi"), ("clinical_features", "Profili clinici / SES", "feature_multi"), ("included_levels", "Livelli inclusi (separati da virgola)", "text"), ("excluded_levels", "Livelli esclusi (separati da virgola)", "text"), ("include_joint_profile", "Includi anche profilo congiunto", "boolean"), ("horizon", "Orizzonte assoluto", "number"), ("bins", "Quantili esposizione", "integer_small"), ("min_rows", "N minimo per cella", "integer_small")],
    "joint_exposure_analysis": [("scenario_features", "Esposizioni numeriche (2–6)", "numeric_multi"), ("group_column", "Confronta per sottogruppo (facoltativo)", "feature"), ("horizon", "Orizzonte assoluto", "number"), ("bins", "Quantili per esposizione", "integer_small"), ("min_rows", "N minimo per cella", "integer_small"), ("min_events", "Eventi minimi per rischio osservato", "integer_small")],
    "exposure_scenarios": [("scenario_features", "Esposizioni", "numeric_multi"), ("scenario_increase_pct", "Variazione %", "number"), ("scenario_targets", "Valori obiettivo JSON per esposizione", "json"), ("plausible_limits", "Limiti plausibili JSON per esposizione", "json"), ("horizon", "Orizzonte", "number")],
    "interactive_counterfactual": [("scenario_features", "Variabili modificabili", "numeric_multi")],
    "dice_counterfactual": [("scenario_features", "Variabili modificabili", "numeric_multi"), ("target_risk", "Rischio obiettivo iniziale", "probability"), ("total_cfs", "Alternative richieste", "count"), ("direction", "Direzione", "direction")],
    "cox_hazard_ratios": [("bootstrap_reps", "Repliche bootstrap HR (preset generici)", "integer"), ("features", "Feature da mostrare", "feature_multi"), ("top_k", "Coefficienti mostrati", "count"), ("feature_order", "Ordine coefficienti", "feature_order")],
    "risk_advancement_period": [("age_column", "Feature età", "numeric"), ("scenario_features", "Esposizioni", "numeric_multi"), ("rap_increment", "Incremento predefinito", "number"), ("rap_increments", "Incrementi per esposizione JSON", "json"), ("rap_units", "Unità per esposizione JSON", "json")],
    "spatial_map": [("latitude_column", "Latitudine / Y", "numeric"), ("longitude_column", "Longitudine / X", "numeric"), ("coordinate_crs", "CRS (AUTO o EPSG:...)", "text"), ("area_column", "Zona / area (facoltativa)", "feature"), ("scenario_features", "Esposizioni da mostrare", "numeric_multi"), ("shap_features", "Feature SHAP territoriali · XGBoost", "feature_multi"), ("resolution", "Risoluzione griglia", "grid_resolution"), ("min_cell_n", "N minimo per cella", "count"), ("horizon", "Orizzonte di rischio", "number"), ("map_metric", "Layer iniziale", "map_metric")],
    "spatial_hotspots": [("spatial_ses_column", "Indicatore SES", "numeric"), ("hotspot_quantile", "Quantile hotspot", "quantile")],
    "custom_map_index": [],
    "propensity_matching": [("treatment_column", "Trattamento", "column"), ("treatment_value", "Valore trattato", "text"), ("psm_confounders", "Confondenti", "column_multi"), ("psm_caliper", "Caliper (DS)", "number"), ("horizon", "Orizzonte assoluto", "number"), ("bootstrap_reps", "Repliche bootstrap", "integer"), ("seed", "Seed bootstrap PSM", "seed")],
}

FLAGS = {
    "c_index_bootstrap": ("bootstrap_ci",), "paired_model_comparison": ("model_comparison",),
    "time_dependent_auc": ("time_dependent_auc",), "brier_calibration": ("brier_calibration",),
    "feature_importance": ("feature_importance",), "shap": ("shap",), "correlation": ("feature_correlation",),
    "shap_by_group": ("shap_by_group",), "partial_dependence": ("partial_dependence",),
    "multidimensional_profile": ("multidimensional_profile",),
    "subgroups": ("subgroup",), "dose_response": ("dose_response",),
    "clinical_synergy": ("clinical_synergy",), "exposure_scenarios": ("exposure_scenario",),
    "joint_exposure_analysis": ("joint_exposure_analysis",),
    "age_baseline": ("age_baseline",),
    "cox_hazard_ratios": ("cox_hazard_ratios",),
    "risk_advancement_period": ("risk_advancement_period",),
    "spatial_map": ("spatial_risk_map",), "spatial_hotspots": ("spatial_hotspots",),
    "propensity_matching": ("propensity_score_matching",),
    "custom_map_index": ("custom_map_index",),
    "cohort_descriptives": ("cohort_descriptives",),
    "interactive_counterfactual": ("interactive_counterfactual",),
    "dice_counterfactual": ("dice_counterfactual",),
}

CATEGORY = {
    "spatial_map": "territorio", "spatial_hotspots": "territorio", "custom_map_index": "territorio",
    "age_baseline": "prestazioni", "feature_importance": "spiegabilita", "shap": "spiegabilita",
    "cox_hazard_ratios": "spiegabilita", "risk_advancement_period": "spiegabilita", "correlation": "spiegabilita",
    "exposure_scenarios": "scenari", "interactive_counterfactual": "scenari", "dice_counterfactual": "scenari",
    "propensity_matching": "scenari", "subgroups": "coorte", "dose_response": "coorte",
    "clinical_synergy": "coorte",
    "joint_exposure_analysis": "coorte",
}

DEFAULTS = {
    "cohort_profile": {"display_metrics": ["events", "censored", "event_rate", "duration_median"], "precision": 2},
    "cohort_descriptives": {"max_rows": 100, "precision": 2, "show_missing": True,
                            "show_missing_pct": False, "show_numeric_stats": True},
    "clinical_synergy": {"include_joint_profile": True},
    "joint_exposure_analysis": {"bins": 3, "min_rows": 15, "min_events": 3},
    "feature_importance": {"method": "automatic", "permutation_repeats": 3, "permutation_max_rows": 1500},
    "correlation": {"show_diagonal": True, "show_coefficients": False,
                    "heatmap_shape": "full", "correlation_method": "pearson",
                    "variable_order": "dataset", "threshold_abs": 0},
}

MODULE_META = {
    "cohort_profile": {"phase": "post_run", "output": "cohort.json e indicatori sintetici", "impact": "Cambia gli indicatori mostrati nei risultati del prossimo run; non ricalcola i modelli."},
    "cohort_descriptives": {"phase": "run", "output": "cohort_descriptives.csv e tabella", "impact": "Ricalcola la tabella descrittiva; non riaddestra i modelli."},
    "baseline_models": {"phase": "training", "output": "metriche e modelli a T=0", "impact": "Modelli, feature, split e iperparametri si impostano in Configurazione; richiede un nuovo training."},
    "landmark_models": {"phase": "training", "output": "metriche e modelli per landmark", "impact": "Landmark, modelli, feature, split e iperparametri si impostano in Configurazione; richiede un nuovo training."},
    "c_index_bootstrap": {"phase": "run", "output": "C-index e intervalli bootstrap", "impact": "Ricalcola gli intervalli; il C-index puntuale resta parte delle metriche base."},
    "paired_model_comparison": {"phase": "run", "output": "differenze appaiate dei C-index", "impact": "Ricalcola il bootstrap appaiato."},
    "age_baseline": {"phase": "training", "output": "Cox PH con sola età", "impact": "Addestra un modello di riferimento; richiede nuovo training."},
    "time_dependent_auc": {"phase": "run", "output": "AUC cumulativa agli orizzonti selezionati", "impact": "Ricalcola la metrica agli orizzonti indicati."},
    "brier_calibration": {"phase": "run", "output": "Brier IPCW e calibrazione", "impact": "Ricalcola Brier e bin di calibrazione."},
    "feature_importance": {"phase": "run", "output": "tabella e grafico di importanza globale", "impact": "Scegli importanza automatica per modello o permutation Δ C-index; se scegli entrambe, conserva anche SHAP/gain o coefficienti quando disponibili. Le permutazioni sono limitate da ripetizioni e campione massimo."},
    "shap": {"phase": "run", "output": "summary e dipendenze SHAP", "impact": "Richiede XGBoost Cox; ricalcola la spiegazione."},
    "shap_by_group": {"phase": "run", "output": "importanza SHAP per livello", "impact": "Richiede SHAP e una colonna di gruppo; ricalcola i riepiloghi."},
    "partial_dependence": {"phase": "run", "output": "curve PDP stratificate", "impact": "Ricalcola la griglia di rischio simulato."},
    "multidimensional_profile": {"phase": "run", "output": "profili standardizzati per rischio", "impact": "Ricalcola i profili e i gruppi di rischio."},
    "correlation": {"phase": "run", "output": "matrici Pearson/Spearman, CSV, PNG e heatmap", "impact": "Le colonne richiedono un nuovo run; metodo e forma possono essere cambiati nella vista."},
    "subgroups": {"phase": "run", "output": "curve Kaplan–Meier, tabella a rischio e rischio per gruppo", "impact": "Ricalcola i gruppi e i riepiloghi."},
    "dose_response": {"phase": "run", "output": "rischio osservato e predetto per quantile", "impact": "Ricalcola i quantili di esposizione."},
    "clinical_synergy": {"phase": "run", "output": "rischio per esposizione e profilo", "impact": "Ricalcola le celle del profilo congiunto."},
    "joint_exposure_analysis": {"phase": "run", "output": "associazioni osservate, distribuzioni congiunte e rischio predetto per coppie di esposizioni", "impact": "Ricalcola le correlazioni di coppia e i riepiloghi del test set; non applica vincoli fisici automatici e non stima effetti causali."},
    "exposure_scenarios": {"phase": "run", "output": "confronto rischio baseline/scenario", "impact": "Ricalcola predizioni e IC; interpretazione predittiva, non causale."},
    "interactive_counterfactual": {"phase": "post_run", "output": "curve survival aggiornate dagli slider", "impact": "Ricalcola la predizione del profilo selezionato; non riaddestra."},
    "dice_counterfactual": {"phase": "post_run", "output": "alternative controfattuali DiCE", "impact": "Cerca alternative sul modello del run; richiede DiCE installato."},
    "cox_hazard_ratios": {"phase": "run", "output": "HR, intervalli e forest plot", "impact": "Nei preset generici ricalcola bootstrap sul training; Toward usa lifelines con penalizer 0.1 e IC/p-value di Wald, con fallback 0.5."},
    "risk_advancement_period": {"phase": "run", "output": "anni equivalenti d'età per esposizione", "impact": "Ricalcola il RAP con coefficienti Cox e incrementi specifici."},
    "spatial_map": {"phase": "post_run", "output": "mappa Leaflet e layer territoriali", "impact": "Coordinate, orizzonte e layer richiedono un nuovo run; risoluzione e N minimo sono regolabili nella mappa."},
    "spatial_hotspots": {"phase": "post_run", "output": "celle sopra il quantile di rischio", "impact": "Il quantile viene applicato quando si apre la mappa."},
    "custom_map_index": {"phase": "post_run", "output": "layer cartografico calcolato da formula", "impact": "Valuta la formula sulle celle della mappa del run."},
    "propensity_matching": {"phase": "run", "output": "matching, bilanciamento e contrasto KM", "impact": "Ricalcola propensity score, coppie e bootstrap."},
}

def validate_params(module: str, params: object, columns: list[dict]) -> dict:
    if module not in FIELDS or not isinstance(params, dict):
        raise ValueError("Modulo o parametri non validi.")
    schema = {key: kind for key, _, kind in FIELDS[module]}
    available = {c["name"] for c in columns}
    numeric = {c["name"] for c in columns if c.get("numeric")}
    result = {}
    for key, value in params.items():
        if key not in schema:
            raise ValueError(f"Parametro {key} non previsto per {module}.")
        kind = schema[key]
        if kind.endswith("_multi"):
            if not isinstance(value, list) or any(not isinstance(v, str) for v in value):
                raise ValueError(f"{key}: seleziona una lista di colonne.")
            allowed = numeric if kind == "numeric_multi" else available
            if allowed and any(v not in allowed for v in value):
                raise ValueError(f"{key}: colonna non disponibile o non numerica.")
            if module == "correlation" and key == "correlation_features" and len(value) > 50:
                raise ValueError("La matrice di correlazione supporta al massimo 50 variabili.")
            if module == "joint_exposure_analysis" and key == "scenario_features" and len(value) > 6:
                raise ValueError("L'analisi congiunta supporta al massimo 6 esposizioni per run.")
        elif kind in {"numeric", "feature", "column"}:
            allowed = numeric if kind == "numeric" else available
            if value and allowed and value not in allowed:
                raise ValueError(f"{key}: colonna non disponibile o non numerica.")
        elif kind in {"text", "json"} and not isinstance(value, str):
            raise ValueError(f"{key}: inserisci un testo valido.")
        elif kind == "cohort_metrics":
            allowed_metrics = {"events", "censored", "event_rate", "duration_median"}
            if not isinstance(value, list) or any(item not in allowed_metrics for item in value):
                raise ValueError("Seleziona indicatori validi per il profilo coorte.")
        elif kind == "correlation_order" and value not in {"dataset", "alphabetical", "mean_abs"}:
            raise ValueError("Ordine delle variabili di correlazione non valido.")
        elif kind == "feature_order" and value not in {"importance", "alphabetical", "hazard_ratio"}:
            raise ValueError("Ordine delle feature non valido.")
        elif kind == "choice" and value not in {"full", "lower", "upper"}:
            raise ValueError("Forma heatmap non valida.")
        elif kind == "importance_method" and value not in {"automatic", "permutation", "both"}:
            raise ValueError("Metodo di importanza non valido.")
        elif kind == "correlation_method" and value not in {"pearson", "spearman"}:
            raise ValueError("Metodo di correlazione non valido.")
        elif kind == "direction" and value not in {"lower", "higher"}:
            raise ValueError("Direzione DiCE non valida.")
        elif kind == "boolean" and not isinstance(value, bool):
            raise ValueError(f"{key} deve essere vero/falso.")
        elif kind == "map_metric" and value not in {"risk", "ses", "exposure", "custom", "rap", "shap"}:
            raise ValueError("Indice mappa non riconosciuto.")
        elif kind == "grid_resolution":
            try:
                value = int(value)
            except (TypeError, ValueError):
                raise ValueError("Risoluzione griglia non valida.") from None
            if value not in {500, 1000, 5000}:
                raise ValueError("La risoluzione deve essere 500, 1000 o 5000 metri.")
        elif kind == "numbers":
            if not isinstance(value, list) or not value or any(not math.isfinite(float(v)) or float(v) <= 0 for v in value):
                raise ValueError(f"{key}: inserisci orizzonti positivi.")
        elif kind in {"number", "integer", "integer_small", "count", "quantile", "precision", "threshold", "seed"}:
            value = float(value)
            if not math.isfinite(value):
                raise ValueError(f"{key}: indica un numero finito.")
            if kind == "quantile" and not .5 <= value <= .99:
                raise ValueError("Il quantile hotspot deve essere fra 0,5 e 0,99.")
            if kind == "integer" and (value < 20 or int(value) != value):
                raise ValueError("Le repliche bootstrap devono essere un intero di almeno 20.")
            if kind == "integer" and value > 500:
                raise ValueError("Le repliche bootstrap non possono superare 500.")
            if kind == "integer_small" and (value < 2 or int(value) != value):
                raise ValueError(f"{key} deve essere un intero maggiore o uguale a 2.")
            if kind == "integer_small" and value > 100:
                raise ValueError(f"{key} non può superare 100.")
            if kind == "count" and (value < 1 or int(value) != value):
                raise ValueError(f"{key} deve essere un intero positivo.")
            if kind == "count" and value > 1000:
                raise ValueError(f"{key} non può superare 1000.")
            if kind == "precision" and (value < 0 or value > 6 or int(value) != value):
                raise ValueError("La precisione deve essere un intero fra 0 e 6.")
            if kind == "threshold" and not 0 <= value <= 1:
                raise ValueError("La soglia assoluta di correlazione deve essere fra 0 e 1.")
            if kind == "seed" and (value < 0 or value > 2_147_483_647 or int(value) != value):
                raise ValueError("Il seed deve essere un intero non negativo.")
            if kind in {"integer", "integer_small", "count", "precision", "seed"}:
                value = int(value)
            if key == "horizon" and value <= 0:
                raise ValueError("L'orizzonte deve essere positivo.")
            if key == "rap_increment" and value <= 0:
                raise ValueError("L'incremento RAP predefinito deve essere positivo.")
            if key == "psm_caliper" and not .05 <= value <= 1:
                raise ValueError("Il caliper deve essere compreso fra 0,05 e 1 DS.")
            if key == "scenario_increase_pct" and not -90 <= value <= 1000:
                raise ValueError("La variazione deve essere fra -90% e 1000%.")
        elif kind == "probability":
            value = float(value)
            if not math.isfinite(value) or not 0 < value < 1:
                raise ValueError("Il rischio obiettivo deve essere compreso fra 0 e 1.")
        result[key] = value
    return result
