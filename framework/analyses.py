"""Analysis capability registry exposed by the UI and run manifest."""

ANALYSES = [
    {"id": "cohort_profile", "label": "Profilo e qualità della coorte", "paper": "Condiviso", "status": "ready"},
    {"id": "cohort_descriptives", "label": "Descrittive e missing per feature", "paper": "Condiviso", "status": "ready"},
    {"id": "baseline_models", "label": "Modelli di sopravvivenza a T=0", "paper": "Conf_IEEE_SMC_Toward", "status": "ready"},
    {"id": "landmark_models", "label": "Analisi a landmark", "paper": "SMC_2026_MORTALITY", "status": "ready"},
    {"id": "c_index_bootstrap", "label": "C-index e intervallo bootstrap", "paper": "SMC_2026_MORTALITY", "status": "ready"},
    {"id": "paired_model_comparison", "label": "Confronto appaiato dei modelli", "paper": "Entrambi", "status": "ready"},
    {"id": "age_baseline", "label": "Benchmark Cox con la sola età", "paper": "Entrambi", "status": "ready", "requires": ["feature numerica età inclusa nel modello"]},
    {"id": "time_dependent_auc", "label": "AUC time-dependent", "paper": "Condiviso", "status": "ready"},
    {"id": "brier_calibration", "label": "Brier score e calibrazione survival", "paper": "SMC_2026_MORTALITY", "status": "ready"},
    {"id": "feature_importance", "label": "Importanza globale delle feature", "paper": "Entrambi", "status": "ready"},
    {"id": "shap", "label": "SHAP summary e dipendenza", "paper": "Entrambi", "status": "ready", "requires": ["modello XGBoost Cox"]},
    {"id": "shap_by_group", "label": "SHAP per gruppo", "paper": "Framework", "status": "ready"},
    {"id": "partial_dependence", "label": "Dipendenza parziale esposizione e profilo", "paper": "Framework", "status": "ready"},
    {"id": "multidimensional_profile", "label": "Profilo multidimensionale", "paper": "Framework", "status": "ready"},
    {"id": "correlation", "label": "Correlazioni tra feature numeriche", "paper": "SMC_2026_MORTALITY", "status": "ready"},
    {"id": "subgroups", "label": "Rischio KM e predetto per sottogruppi", "paper": "SMC_2026_MORTALITY", "status": "ready"},
    {"id": "dose_response", "label": "Dose-response per quantili di esposizione", "paper": "SMC_2026_MORTALITY", "status": "ready"},
    {"id": "clinical_synergy", "label": "Matrice di rischio per esposizione e profilo clinico/SES", "paper": "Conf_IEEE_SMC_Toward", "status": "ready", "requires": ["esposizione numerica e variabili cliniche o socioeconomiche selezionate"]},
    {"id": "joint_exposure_analysis", "label": "Esposizioni congiunte: associazione e rischio predetto", "paper": "Framework", "status": "conditional", "requires": ["almeno due esposizioni numeriche", "almeno un modello con curve survival"]},
    {"id": "exposure_scenarios", "label": "Scenari predittivi di esposizione", "paper": "Entrambi", "status": "ready"},
    {"id": "interactive_counterfactual", "label": "Simulatore controfattuale con slider", "paper": "Framework", "status": "ready", "requires": ["run completato con un modello salvato"]},
    {"id": "dice_counterfactual", "label": "Suggerimenti controfattuali DiCE", "paper": "Framework", "status": "conditional", "requires": ["run completato", "almeno una feature selezionata da variare"]},
    {"id": "cox_hazard_ratios", "label": "Hazard ratio Cox e intervalli bootstrap", "paper": "Entrambi", "status": "ready"},
    {"id": "risk_advancement_period", "label": "Risk Advancement Period", "paper": "Entrambi", "status": "ready"},
    {"id": "spatial_map", "label": "Mappa di rischio predetto basata su coordinate", "paper": "Conf_IEEE_SMC_Toward", "status": "ready", "requires": ["latitudine e longitudine numeriche"]},
    {"id": "spatial_hotspots", "label": "Hotspot del rischio territoriale", "paper": "Conf_IEEE_SMC_Toward", "status": "conditional", "requires": ["mappa del rischio attiva", "celle aggregate"]},
    {"id": "custom_map_index", "label": "Indice cartografico personalizzato", "paper": "Framework", "status": "conditional", "requires": ["mappa attiva", "formula su colonne numeriche disponibili"]},
    {"id": "propensity_matching", "label": "PSM 1:1, bilanciamento e contrasto KM esplorativo", "paper": "SMC_2026_MORTALITY", "status": "ready", "requires": ["trattamento binario", "confondenti pre-trattamento", "overlap e assunzioni causali"]},
]

ANALYSIS_DETAILS = {
    "cohort_profile": ("Conta soggetti, eventi, censurati e durata osservata; descrive la coorte dopo il preprocessing.", []),
    "cohort_descriptives": ("Calcola missing, cardinalità e statistiche per le feature scelte. Le colonne non scelte non entrano in questa tabella.", ["coorte preprocessata", "feature selezionate"]),
    "baseline_models": ("Addestra i modelli survival sull'intera coorte a T=0 e valuta le predizioni sul test set.", ["durata", "evento binario", "feature e almeno un modello"]),
    "landmark_models": ("Riaddestra modelli su coorti eleggibili ai tempi landmark selezionati.", ["durata", "evento", "landmark e numerosità sufficiente"]),
    "c_index_bootstrap": ("Riporta il C-index sul test set e l'intervallo percentile bootstrap al 95%.", ["predizioni del modello", "eventi e follow-up nel test set"]),
    "paired_model_comparison": ("Confronta i C-index dei modelli sugli stessi soggetti con bootstrap appaiato.", ["almeno due modelli completati"]),
    "age_baseline": ("Addestra un Cox PH con la sola feature età per il confronto di riferimento.", ["feature età numerica inclusa nel modello", "Cox PH"]),
    "time_dependent_auc": ("Calcola l'AUC cumulativa dipendente dal tempo agli orizzonti scelti.", ["predizioni", "train/test con eventi e censura"]),
    "brier_calibration": ("Calcola Brier IPCW e calibrazione osservata rispetto al rischio previsto.", ["curve survival predette", "orizzonti compatibili col follow-up"]),
    "feature_importance": ("Stima importanza globale con il metodo automatico del modello oppure permutation Δ C-index; l'opzione entrambe conserva i due risultati se disponibili.", ["modello completato"]),
    "shap": ("Calcola valori SHAP per il modello XGBoost e abilita i grafici summary e dependence.", ["XGBoost Cox", "modello e dati del run disponibili"]),
    "shap_by_group": ("Confronta l'importanza SHAP aggregata tra i livelli del gruppo scelto.", ["SHAP attivo", "gruppo selezionato e presente nel modello"]),
    "partial_dependence": ("Mostra come varia il rischio predetto al variare delle esposizioni, stratificando per profilo.", ["esposizioni numeriche", "modificatori selezionati", "modello salvato"]),
    "multidimensional_profile": ("Confronta le distribuzioni delle feature tra gruppi di rischio predetto.", ["almeno tre feature numeriche", "modello salvato"]),
    "correlation": ("Calcola matrici Pearson e Spearman e i conteggi delle coppie valide sulle colonne scelte.", ["almeno due colonne numeriche", "esclude durata ed evento"]),
    "subgroups": ("Calcola curve Kaplan–Meier, tabella a rischio e rischio osservato/predetto per gruppo.", ["variabile gruppo", "numerosità ed eventi minimi"]),
    "dose_response": ("Divide le esposizioni in quantili e confronta rischio KM osservato e previsto.", ["esposizioni numeriche", "follow-up compatibile"]),
    "clinical_synergy": ("Riepiloga il rischio predetto per quantile di esposizione e livello clinico/SES.", ["esposizioni", "profili clinici/SES", "celle sufficienti"]),
    "joint_exposure_analysis": ("Confronta l'associazione osservata fra coppie di esposizioni con il rischio medio predetto dal modello nelle celle congiunte.", ["almeno due esposizioni numeriche selezionate", "modello con curve survival", "celle con numerosità sufficiente"]),
    "exposure_scenarios": ("Modifica le esposizioni nel test set e confronta predizioni prima e dopo.", ["feature numeriche nel modello", "orizzonte predittivo"]),
    "interactive_counterfactual": ("Apre slider post-run per cambiare valori di un profilo e ricalcolare la curva survival.", ["run completato", "modello salvato"]),
    "dice_counterfactual": ("Cerca alternative vicine ai dati osservati che raggiungano un rischio obiettivo.", ["run completato", "DiCE installato", "feature modificabili"]),
    "cox_hazard_ratios": ("Stima hazard ratio Cox e intervalli bootstrap dei coefficienti.", ["modello Cox PH"]),
    "risk_advancement_period": ("Traduce l'incremento di esposizione in anni equivalenti d'età usando i coefficienti Cox.", ["Cox PH", "età ed esposizioni numeriche nel modello"]),
    "spatial_map": ("Geolocalizza il rischio previsto e aggrega esposizioni e indicatori su una griglia mappata.", ["coordinate numeriche", "CRS valido", "modello completato"]),
    "spatial_hotspots": ("Evidenzia le celle sopra il quantile configurato di rischio previsto; l'indicatore SES è un layer contestuale facoltativo.", ["mappa del rischio attiva", "celle aggregate"]),
    "custom_map_index": ("Valuta una formula sicura sulle colonne numeriche e aggrega l'indice sulle celle della mappa.", ["mappa attiva", "formula valida", "variabili disponibili nel dataset"]),
    "propensity_matching": ("Esegue matching 1:1 sul propensity score e riporta bilanciamento e contrasto KM descrittivo.", ["trattamento binario", "confondenti", "overlap"]),
}

for _analysis in ANALYSES:
    _description, _requirements = ANALYSIS_DETAILS.get(_analysis["id"], ("Modulo analitico del framework.", []))
    _analysis["description"] = _description
    if _requirements:
        _analysis["requires"] = _requirements
