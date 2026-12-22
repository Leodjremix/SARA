from __future__ import annotations


DISEASE_TIMES = [
    {"name": "Diabetes_baseline", "flag": ["flag_diabete", "flag_Diabetes"], "time": "tempo_diagnosi_diabete"},
    {"name": "Hypertension_baseline", "flag": ["flag_ipertensione", "flag_Hypertension"], "time": "tempo_diagnosi_ipertensione"},
    {"name": "Dyslipidemic_baseline", "flag": ["flag_dislipidemici", "flag_Dyslipidemic"], "time": "tempo_diagnosi_dislipidemici"},
    {"name": "Chronic_insufficiency_baseline", "flag": ["flag_ins_cronica", "flag_Chronic_insufficiency"], "time": "tempo_diagnosi_ins_cronica"},
    {"name": "Obese_baseline", "flag": ["flag_obesi", "flag_Obese"], "time": "tempo_diagnosi_obesi"},
    {"name": "Atrial_fibrillation_baseline", "flag": ["flag_fibrillazione_atriale", "flag_Atrial_fibrillation"], "time": "tempo_diagnosi_fibrillazione_atriale"},
]

REFERENCE_DATASETS = {}


PRESETS = [
    {
        "id": "smc_mortality_2026",
        "name": "SMC 2026 — Explainable Environmental Mortality Analysis",
        "replication_status": "compared_with_deviations",
        "replication_note": "Configurazione metodologica di riferimento.",
        "cohort_definition": "Adulti, età ≥18 inclusa. Nel dataset canonico il filtro è già incorporato; il codice sorgente non filtra age.",
        "cohort_filters": [{"column_candidates": ["age", "Age", "AGE", "eta", "età", "age_years", "age_at_baseline"],
                            "operator": "gte", "value": 18}],
        "replication_report": "CONFRONTO_REPLICA_MORTALITY.md",
        "script": "landmark_combined_update_final.py",
        "dataset": None,
        "expected_sha256": None,
        "script_sha256": "a6e6c299b47f897e674974f947076b436e026f6205c4d36a2a00fd1565b2ab8e",
        "time_candidates": ["time"], "event_candidates": ["event"], "event_value": "1",
        "feature_aliases": ["age", "Age", "MEAN_INCOME_16_23", "Mean_Income_16_23",
            "MEAN_TAX_INCOME_16_23", "Mean_Tax_Income_16_23",
            "Percentuale_Invalidita", "Invalidity_perc", "SESSO", "Sex", "PM25_expo_mean",
            "No2_expo_mean", "PM10_expo_mean"],
        "feature_patterns": ["livistrfam", "den_asc", "zone"],
        "models": ["XGBoost Cox", "Random Survival Forest", "Cox PH"],
        "modes": ["baseline", "landmark"], "landmarks": [365, 1095, 1825],
        "seed": 42, "test_size": 0.25, "bootstrap_reps": 200,
        "model_params": {"XGBoost Cox": {"n_estimators": 300, "learning_rate": 0.05, "max_depth": 5,
            "min_child_weight": 2, "subsample": 0.8, "colsample_bytree": 0.8},
            "Random Survival Forest": {"n_estimators": 100, "min_samples_split": 15, "min_samples_leaf": 10},
            "Cox PH": {"alpha": 0.1},
        },
        "analysis_flags": {
            "bootstrap_ci": True, "model_comparison": True,
            "feature_importance": True, "shap": True,
            "brier_calibration": True, "feature_correlation": True,
            "subgroup": True, "exposure_scenario": True,
            "time_dependent_auc": False, "age_baseline": False,
            "dose_response": False, "clinical_synergy": False,
            "partial_dependence": False, "shap_by_group": False,
            "multidimensional_profile": False, "propensity_score_matching": False,
            "spatial_risk_map": False, "spatial_hotspots": False,
            "risk_advancement_period": False, "cox_hazard_ratios": False,
        },
        "temporal_features": DISEASE_TIMES,
        "notes": "Configurazione metodologica di riferimento.",
    },
    {
        "id": "smc_toward",
        "name": "SMC 2026 — Toward a Situation-Aware Cyber-Physical-Social System",
        "replication_status": "compared_with_deviations",
        "replication_note": "Configurazione metodologica di riferimento.",
        "replication_report": "CONFRONTO_REPLICA_TOWARD.md",
        "script": "smc_salerno_agg_luglio.py",
        "dataset": None,
        "expected_sha256": None,
        "script_sha256": "4c80edbe864ffeb557a019c26eb0dc7720c15332b314a55212ceb9d11a2c0e2f",
        "time_candidates": ["time"], "event_candidates": ["event"], "event_value": "1",
        "feature_aliases": ["age", "Age", "MEAN_INCOME_16_23", "Mean_Income_16_23",
            "MEAN_TAX_INCOME_16_23", "Mean_Tax_Income_16_23",
            "Percentuale_Invalidita", "Invalidity_perc", "SESSO", "Sex", "PM25_expo_mean",
            "No2_expo_mean", "PM10_expo_mean"],
        "feature_patterns": ["livistrfam", "den_asc", "zone"],
        "feature_exclude_patterns": ["livistrfam"],
        "reference_feature_transforms": [{
            "kind": "quantile_score_dummies",
            "source_candidates": ["MEAN_INCOME_16_23", "Mean_Income_16_23",
                "MEAN_TAX_INCOME_16_23", "Mean_Tax_Income_16_23"],
            "source_must_be_selected": True,
            "rank_method": "first",
            "quantiles": 3,
            "score_name": "SES_Score",
            "score_labels": [1, 2, 3],
            "category_labels": ["Low", "Middle", "High"],
            "category_prefix": "SES",
            "drop_source_from_model": True,
        }],
        "models": ["XGBoost Cox", "Random Survival Forest", "Survival SVM", "Cox PH"],
        "modes": ["baseline"], "landmarks": [], "seed": 42, "test_size": 0.25,
        "bootstrap_reps": 300,
        "model_params": {"XGBoost Cox": {"n_estimators": 300, "learning_rate": 0.05, "max_depth": 5,
            "min_child_weight": 2, "subsample": 0.8, "colsample_bytree": 0.8},
            "Random Survival Forest": {"n_estimators": 100, "min_samples_split": 10, "min_samples_leaf": 15},
            "Survival SVM": {"max_iter": 1000, "tol": 1e-5},
            "Cox PH": {"alpha": 0.1, "penalizer": 0.1, "fallback_penalizer": 0.5},
        },
        "analysis_flags": {
            "bootstrap_ci": True, "model_comparison": True,
            "feature_importance": True, "shap": True,
            "cox_hazard_ratios": True,
            "brier_calibration": False, "time_dependent_auc": False,
            "feature_correlation": False, "age_baseline": False,
            "subgroup": False, "dose_response": False,
            "clinical_synergy": False, "partial_dependence": False,
            "shap_by_group": False, "multidimensional_profile": False,
            "propensity_score_matching": False, "spatial_risk_map": True,
            "spatial_hotspots": False, "exposure_scenario": False,
            "risk_advancement_period": False,
        },
        "temporal_features": DISEASE_TIMES,
        "notes": "Configurazione metodologica di riferimento.",
    },
]


def get_presets() -> list[dict]:
    return PRESETS


def get_preset(preset_id: str) -> dict | None:
    return next((item for item in PRESETS if item["id"] == preset_id), None)


def get_reference_dataset(name: str) -> dict | None:
    return REFERENCE_DATASETS.get(name)
