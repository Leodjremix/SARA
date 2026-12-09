const state = { datasets: [], runs: [], modules: [], customPresets: [], cohortFilters: [], selectedDataset: null, activeRun: null, activeRunData: null, pollTimer: null };
const roleNames = { pollutants: "Inquinanti", socioeconomic: "Socioeconomiche", clinical: "Cliniche e demografiche", geography: "Geografiche", additional: "Altre variabili" };
const pageNames = { overview: "Panoramica", dataset: "Dataset", analyses: "Analisi", configure: "Configura analisi", runs: "Esecuzioni", results: "Risultati", settings: "Impostazioni" };
const $ = (selector, root=document) => root.querySelector(selector);
const $$ = (selector, root=document) => [...root.querySelectorAll(selector)];
const localeTag = () => window.VERAI18n?.localeTag || "it-IT";
const tr = text => window.VERAI18n?.translate(text) || text;
const esc = value => String(value ?? "").replace(/[&<>"']/g, ch => ({"&":"&amp;","<":"&lt;",">":"&gt;","\"":"&quot;","'":"&#39;"}[ch]));

async function api(url, options={}) {
  const response = await fetch(url, options);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || `Errore HTTP ${response.status}`);
  return data;
}
function toast(message, error=false) {
  const el = $("#toast"); el.textContent = message; el.classList.remove("hidden");
  el.style.background = error ? "#9d4039" : "#15394b";
  clearTimeout(el._timer); el._timer = setTimeout(() => el.classList.add("hidden"), 4000);
}
function go(view) {
  $$(".view").forEach(el => el.classList.toggle("active", el.id === `view-${view}`));
  $$(".nav-item").forEach(el => el.classList.toggle("active", el.dataset.view === view));
  $("#page-label").textContent = pageNames[view] || view;
  if (view === "configure") renderConfig({ preserveFeatures: true });
  if (view === "runs") { renderRuns(); pollRunList(); }
  if (view === "analyses") window.SMCExtensions?.loadCatalog?.();
}
function fmtDate(value) {
  if (!value) return "";
  const date = new Date(value); return Number.isNaN(+date) ? value : date.toLocaleString(localeTag(), {dateStyle:"short", timeStyle:"short"});
}
function statusLabel(status) { return tr(({queued:"In coda",running:"In esecuzione",cancelling:"Arresto…",cancelled:"Interrotta",completed:"Completata",failed:"Errore"})[status] || status); }
function countLabel(value, singular, plural = singular) {
  const count = Number(value || 0);
  return `${count.toLocaleString(localeTag())} ${tr(count === 1 ? singular : plural)}`;
}
function selectedDataset() { return state.datasets.find(d => d.id === state.selectedDataset) || state.datasets[0] || null; }

function applyModelParams(params={}) {
  const inputMap = {
    "XGBoost Cox": {n_estimators:"#xgb-n-estimators", learning_rate:"#xgb-learning-rate", max_depth:"#xgb-max-depth", min_child_weight:"#xgb-min-child-weight", subsample:"#xgb-subsample", colsample_bytree:"#xgb-colsample"},
    "Random Survival Forest": {n_estimators:"#rsf-n-estimators", min_samples_split:"#rsf-min-split", min_samples_leaf:"#rsf-min-leaf"},
    "Survival SVM": {max_iter:"#ssvm-max-iter", tol:"#ssvm-tol"},
    "Cox PH": {alpha:"#cox-alpha", penalizer:"#cox-penalizer", fallback_penalizer:"#cox-fallback-penalizer"},
  };
  Object.entries(inputMap).forEach(([model, fields]) => Object.entries(fields).forEach(([key, selector]) => {
    const value = params?.[model]?.[key];
    if (value != null && $(selector)) $(selector).value = value;
  }));
}

function renderCustomPresetOptions() {
  const select = $("#reference-preset");
  if (!select) return;
  const current = select.value;
  let group = $("optgroup[data-custom-presets]", select);
  if (group) group.remove();
  if (state.customPresets.length) {
    group = document.createElement("optgroup");
    group.label = "Preset personalizzati";
    group.dataset.customPresets = "1";
    group.innerHTML = state.customPresets.map(p => `<option data-no-translate value="custom:${esc(p.id)}">${esc(p.name)}</option>`).join("");
    select.append(group);
  }
  if ([...select.options].some(o => o.value === current)) select.value = current;
  $("#delete-custom-preset")?.classList.toggle("hidden", !select.value.startsWith("custom:"));
}
const cohortOperatorOptions = [
  ["eq", "uguale a"], ["ne", "diverso da"], ["gt", "maggiore di"], ["gte", "almeno"],
  ["lt", "minore di"], ["lte", "al massimo"], ["is_null", "mancante"], ["not_null", "presente"],
];
function readCohortFilters() {
  return $$("[data-cohort-filter-row]").map(row => ({
    column: $("[data-filter-column]", row)?.value || "",
    operator: $("[data-filter-operator]", row)?.value || "gte",
    value: $("[data-filter-value]", row)?.value ?? "",
  }));
}
function renderCohortFilters(columns = selectedDataset()?.profile.columns || []) {
  const host = $("#cohort-filter-list");
  if (!host) return;
  if (!state.cohortFilters.length) {
    host.innerHTML = `<p class="cohort-filter-empty">Nessun criterio attivo: userai tutte le righe eleggibili.</p>`;
    return;
  }
  const columnOptions = `<option value="">${tr("Seleziona colonna")}</option>${columns.map(column => `<option value="${esc(column.name)}">${esc(column.name)} · ${tr(column.numeric ? "Numerica" : "Categorica")}</option>`).join("")}`;
  host.innerHTML = state.cohortFilters.map((rule, index) => {
    const operatorOptions = cohortOperatorOptions.map(([value, label]) => `<option value="${value}" ${rule.operator === value ? "selected" : ""}>${label}</option>`).join("");
    const valueDisabled = ["is_null", "not_null"].includes(rule.operator);
    const value = valueDisabled ? "" : (rule.value ?? "");
    return `<div class="cohort-filter-row" data-cohort-filter-row><label>Variabile<select data-filter-column>${columnOptions}</select></label><label>Condizione<select data-filter-operator>${operatorOptions}</select></label><label>Valore<input data-filter-value type="text" value="${esc(value)}" placeholder="es. 18" ${valueDisabled ? "disabled" : ""}></label><button type="button" class="cohort-filter-remove" data-remove-cohort-filter="${index}" aria-label="Rimuovi criterio">Rimuovi</button></div>`;
  }).join("");
  $$("[data-cohort-filter-row]").forEach((row, index) => {
    const column = row.querySelector("[data-filter-column]");
    if (state.cohortFilters[index].column && columns.some(item => item.name === state.cohortFilters[index].column)) column.value = state.cohortFilters[index].column;
  });
}
function cohortFilterLabel(rule) {
  const operator = {eq:"=", ne:"≠", gt:">", gte:"≥", lt:"<", lte:"≤", is_null:"mancante", not_null:"presente"}[rule.operator] || rule.operator;
  return ["is_null", "not_null"].includes(rule.operator) ? `${rule.column} ${operator}` : `${rule.column} ${operator} ${rule.value}`;
}

async function applyCustomPreset(customId) {
  const notice = $("#preset-notice");
  const preset = state.customPresets.find(p => p.id === customId);
  const dataset = selectedDataset();
  if (!preset || !dataset) { notice.textContent = "Preset o dataset non disponibile."; notice.classList.remove("hidden"); return; }
  const c = preset.config || {};
  const cols = new Set((dataset.profile.columns || []).map(col => col.name));
  if (c.time_col && cols.has(c.time_col)) $("#time-column").value = c.time_col;
  if (c.event_col && cols.has(c.event_col)) { $("#event-column").value = c.event_col; await populateEventValues(); }
  if (c.event_value != null && $$("option", $("#event-value")).some(o => o.value === String(c.event_value))) $("#event-value").value = String(c.event_value);
  if (c.time_unit) $("#time-unit").value = c.time_unit;
  state.cohortFilters = Array.isArray(c.preprocessing?.row_filters)
    ? c.preprocessing.row_filters.map(rule => ({column: rule.column || "", operator: rule.operator || "gte", value: rule.value ?? ""})) : [];
  renderCohortFilters(dataset.profile.columns || []);
  if (Array.isArray(c.features)) {
    const wanted = new Set(c.features);
    $$('input[name="feature"]').forEach(i => { if (!i.disabled) i.checked = wanted.has(i.value); });
  }
  const prep = c.preprocessing || {};
  selectMultiValues("#excluded-features", prep.excluded_features || []);
  updateRoleTargetState();
  updateAnalysisOptionChoices(dataset.profile.columns || []);
  const rules = prep.column_rules || {};
  const methodDefaults = {
    numeric_imputation: prep.numeric_imputation || "none",
    categorical_imputation: prep.categorical_imputation || "none",
    categorical_encoding: prep.categorical_encoding || "none",
    scaling: prep.scaling || "none",
  };
  const selectedFeatures = c.features || [];
  const ruleFields = [
    ["numeric_imputation", "#numeric-imputation", "#numeric-imputation-columns", true],
    ["categorical_imputation", "#categorical-imputation", "#categorical-imputation-columns", false],
    ["categorical_encoding", "#categorical-encoding", "#categorical-encoding-columns", false],
    ["scaling", "#preprocessing-scaling", "#scaling-columns", true],
  ];
  ruleFields.forEach(([key, methodSelector, columnsSelector, numeric]) => {
    const rule = rules[key] || {};
    const method = rule.method || methodDefaults[key];
    $(methodSelector).value = method;
    const columns = Array.isArray(rule.columns) ? rule.columns : method !== "none"
      ? selectedFeatures.filter(name => Boolean(dataset.profile.columns.find(column => column.name === name)?.numeric) === numeric) : [];
    selectMultiValues(columnsSelector, columns);
  });
  $("#numeric-constant").value = prep.numeric_constant ?? 0;
  $("#categorical-constant").value = prep.categorical_constant ?? "__missing__";
  $("#value-mappings").value = JSON.stringify(prep.value_maps || {});
  renderValueMapRows(dataset.profile.columns || []);
  $("#sample-rows").value = prep.sampling?.rows || "";
  $("#sample-stratified").checked = Boolean(prep.sampling?.stratified);
  selectMultiValues("#sample-stratify", prep.sampling?.stratify_by || []);
  $("#sample-bins").value = prep.sampling?.numeric_bins || 5;
  $("#aggregation-enabled").checked = Boolean(prep.aggregation?.group_by?.length);
  selectMultiValues("#aggregation-groups", prep.aggregation?.group_by || []);
  if (prep.aggregation) {
    $("#aggregation-numeric").value = prep.aggregation.numeric || "mean";
    $("#aggregation-categorical").value = prep.aggregation.categorical || "first";
    $("#aggregation-time").value = prep.aggregation.time || "max";
    $("#aggregation-event").value = prep.aggregation.event || "max";
  }
  const analysisOptions = c.analysis_options || {};
  const optionFields = [
    ["age_column", "#analysis-age-column"], ["group_column", "#analysis-group-column"],
    ["subject_id_column", "#analysis-subject-id"], ["treatment_column", "#analysis-treatment-column"],
    ["latitude_column", "#analysis-latitude-column"], ["longitude_column", "#analysis-longitude-column"],
    ["spatial_ses_column", "#analysis-spatial-ses"], ["coordinate_crs", "#analysis-coordinate-crs"],
    ["treatment_value", "#analysis-treatment-value"], ["psm_caliper", "#analysis-psm-caliper"],
    ["horizon", "#analysis-horizon"], ["scenario_increase_pct", "#analysis-scenario-increase"],
    ["rap_increment", "#analysis-rap-increment"],
  ];
  optionFields.forEach(([key, selector]) => { if (analysisOptions[key] != null) $(selector).value = analysisOptions[key]; });
  selectMultiValues("#analysis-correlation-features", analysisOptions.correlation_features || []);
  selectMultiValues("#analysis-scenario-features", analysisOptions.scenario_features || []);
  selectMultiValues("#analysis-clinical-features", analysisOptions.clinical_features || []);
  selectMultiValues("#analysis-psm-confounders", analysisOptions.psm_confounders || []);
  $("#analysis-scenario-targets").value = JSON.stringify(analysisOptions.scenario_targets || {});
  renderScenarioTargetRows((dataset.profile.columns || []).filter(column => column.numeric && selectedFeatures.includes(column.name)));
  updateAggregationControls(); updateSamplingControls(); updateAnalysisOptionChoices(dataset.profile.columns || []);
  applyModelParams(c.model_params);
  if (Array.isArray(c.models)) $$('input[name="model"]').forEach(i => { i.checked = c.models.includes(i.value); });
  if (Array.isArray(c.modes)) { $("#mode-baseline").checked = c.modes.includes("baseline"); $("#mode-landmark").checked = c.modes.includes("landmark"); }
  if (Array.isArray(c.landmarks) && c.landmarks.length) $("#landmarks").value = c.landmarks.join(", ");
  if (c.test_size != null) $("#test-size").value = String(c.test_size);
  if (c.seed != null) $("#seed").value = c.seed;
  if (c.bootstrap_reps != null) $("#bootstrap-reps").value = c.bootstrap_reps;
  const f = c.analysis_flags || {};
  const flagMap = [["#analysis-bootstrap","bootstrap_ci"],["#analysis-model-comparison","model_comparison"],["#analysis-age-baseline","age_baseline"],["#analysis-importance","feature_importance"],["#analysis-shap","shap"],["#analysis-shap-by-group","shap_by_group"],["#analysis-brier","brier_calibration"],["#analysis-time-auc","time_dependent_auc"],["#analysis-correlation","feature_correlation"],["#analysis-cox-hr","cox_hazard_ratios"],["#analysis-subgroup","subgroup"],["#analysis-dose-response","dose_response"],["#analysis-joint-exposures","joint_exposure_analysis"],["#analysis-clinical-synergy","clinical_synergy"],["#analysis-partial-dependence","partial_dependence"],["#analysis-profile","multidimensional_profile"],["#analysis-psm","propensity_score_matching"],["#analysis-spatial-map","spatial_risk_map"],["#analysis-spatial-hotspots","spatial_hotspots"],["#analysis-scenario","exposure_scenario"],["#analysis-rap","risk_advancement_period"]];
  flagMap.forEach(([sel, key]) => { if (key in f && $(sel)) $(sel).checked = Boolean(f[key]); });
  syncAnalysisControls(); renderConfigSummary();
  notice.innerHTML = `Preset personalizzato <b>${esc(preset.name)}</b> applicato a ${esc(dataset.name)}.`;
  notice.classList.remove("hidden");
}
async function applyReferencePreset(presetId) {
  const notice = $("#preset-notice");
  $("#delete-custom-preset")?.classList.toggle("hidden", !String(presetId || "").startsWith("custom:"));
  if (!presetId) { notice.classList.add("hidden"); return; }
  if (String(presetId).startsWith("custom:")) { await applyCustomPreset(String(presetId).slice(7)); return; }
  if (presetId === "epidemiology") {
    applyEpidemiologyPreset();
    notice.textContent = tr("Cox PH e XGBoost già selezionati. Associa durata ed evento e scegli le feature. Nella fase Analisi, scegli una colonna di gruppo per i profili e le coordinate per le mappe.");
    notice.classList.remove("hidden");
    return;
  }
  const dataset = selectedDataset();
  if (!dataset) { notice.textContent = "Carica un dataset prima di applicare il preset."; notice.classList.remove("hidden"); return; }
  try {
    const presets = await api("/api/presets");
    const preset = presets.find(item => item.id === presetId);
    if (!preset) throw new Error("Preset non disponibile.");
    const columns = dataset.profile.columns || [];
    const byFoldedName = new Map(columns.map(column => [column.name.toLocaleLowerCase(), column.name]));
    const matchAlias = aliases => aliases.map(alias => byFoldedName.get(alias.toLocaleLowerCase())).find(Boolean) || "";
    const matches = new Set(preset.feature_aliases.map(alias => byFoldedName.get(alias.toLocaleLowerCase())).filter(Boolean));
    for (const pattern of preset.feature_patterns) {
      columns.filter(column => new RegExp(pattern, "i").test(column.name)).forEach(column => matches.add(column.name));
    }
    for (const pattern of preset.feature_exclude_patterns || []) {
      const exclude = new RegExp(pattern, "i");
      [...matches].filter(column => exclude.test(column)).forEach(column => matches.delete(column));
    }
    const time = matchAlias(preset.time_candidates);
    const event = matchAlias(preset.event_candidates);
    if (!time || !event) throw new Error("Il dataset non contiene le colonne durata ed evento previste dal preset. Associale manualmente.");
    $("#time-column").value = time;
    $("#event-column").value = event;
    await populateEventValues();
    const eventSelect = $("#event-value");
    const eventOption = $$("option", eventSelect).find(option => option.value === preset.event_value);
    if (eventOption) eventSelect.value = eventOption.value;
    $$('input[name="feature"]').forEach(input => { input.checked = matches.has(input.value); });
    updateRoleTargetState();
    updateAnalysisOptionChoices(columns);
    const categoricalPresetFeatures = columns.filter(column => matches.has(column.name) && !column.numeric).map(column => column.name);
    if (categoricalPresetFeatures.length) {
      $("#categorical-encoding").value = "onehot";
      selectMultiValues("#categorical-encoding-columns", categoricalPresetFeatures);
    }
    applyModelParams(preset.model_params);
    $$('input[name="model"]').forEach(input => { input.checked = preset.models.includes(input.value); });
    $("#mode-baseline").checked = preset.modes.includes("baseline");
    $("#mode-landmark").checked = preset.modes.includes("landmark");
    if (preset.landmarks.length) $("#landmarks").value = preset.landmarks.join(", ");
    $("#test-size").value = String(preset.test_size);
    $("#seed").value = preset.seed;
    if (preset.bootstrap_reps != null) $("#bootstrap-reps").value = preset.bootstrap_reps;
    const mappedAge = matchAlias(["age", "Age", "AGE", "eta", "età", "age_years", "age_at_baseline"]);
    if (mappedAge && $$("option", $("#analysis-age-column")).some(option => option.value === mappedAge)) $("#analysis-age-column").value = mappedAge;
    state.cohortFilters = (preset.cohort_filters || []).map(rule => ({
      column: matchAlias(rule.column_candidates || []), operator: rule.operator, value: rule.value,
    }));
    renderCohortFilters(columns);
    $("#evaluation-horizons").value = "365, 1095, 1825";
    const exposureOptions = $$("#analysis-scenario-features option");
    const exposureNames = new Set(dataset.profile.roles?.pollutants || []);
    const pollutantMatches = exposureOptions.filter(option => exposureNames.has(option.value)
      || /pm\s?2[._]?5|pm\s?10|no[_\s]?2|o3|ozone|so2|pollut|inquin|expos|aqi/i.test(option.value));
    exposureOptions.forEach(option => { option.selected = pollutantMatches.includes(option); });

    const areaPattern = /den_asc|zona|zone|quartier|district|comune|area|region|sezione/i;
    const groupSelect = $("#analysis-group-column");
    const preferredGroup = columns.find(column => matches.has(column.name) && areaPattern.test(column.name));
    if (preferredGroup && $$('option', groupSelect).some(option => option.value === preferredGroup.name)) {
      groupSelect.value = preferredGroup.name;
    }
    const correlationSelect = $("#analysis-correlation-features");
    const pollutionNames = new Set(pollutantMatches.map(option => option.value));
    $$('option', correlationSelect).forEach(option => { option.selected = pollutionNames.has(option.value); });

    const latitude = matchAlias(["latitude", "latitudine", "lat"])
      || columns.find(column => column.numeric && /(^|[_\s])(lat|latitude|latitudine)([_\s]|$)/i.test(column.name))?.name || "";
    const longitude = matchAlias(["longitude", "longitudine", "lon", "lng"])
      || columns.find(column => column.numeric && /(^|[_\s])(lon|lng|longitude|longitudine)([_\s]|$)/i.test(column.name))?.name || "";
    if (latitude && $$('option', $("#analysis-latitude-column")).some(option => option.value === latitude)) $("#analysis-latitude-column").value = latitude;
    if (longitude && $$('option', $("#analysis-longitude-column")).some(option => option.value === longitude)) $("#analysis-longitude-column").value = longitude;

    const requestedFlags = preset.analysis_flags || {};
    const presetFlagMap = [
      ["#analysis-bootstrap", "bootstrap_ci"], ["#analysis-model-comparison", "model_comparison"],
      ["#analysis-age-baseline", "age_baseline"], ["#analysis-importance", "feature_importance"],
      ["#analysis-shap", "shap"], ["#analysis-shap-by-group", "shap_by_group"],
      ["#analysis-brier", "brier_calibration"], ["#analysis-time-auc", "time_dependent_auc"],
      ["#analysis-correlation", "feature_correlation"], ["#analysis-cox-hr", "cox_hazard_ratios"],
      ["#analysis-subgroup", "subgroup"], ["#analysis-dose-response", "dose_response"],
      ["#analysis-joint-exposures", "joint_exposure_analysis"],
      ["#analysis-clinical-synergy", "clinical_synergy"], ["#analysis-partial-dependence", "partial_dependence"],
      ["#analysis-profile", "multidimensional_profile"], ["#analysis-psm", "propensity_score_matching"],
      ["#analysis-spatial-map", "spatial_risk_map"], ["#analysis-spatial-hotspots", "spatial_hotspots"],
      ["#analysis-scenario", "exposure_scenario"], ["#analysis-rap", "risk_advancement_period"],
    ];
    const effectiveFlags = {...requestedFlags};
    if (!groupSelect.value) effectiveFlags.subgroup = false;
    if (pollutionNames.size < 2) effectiveFlags.feature_correlation = false;
    if (!pollutantMatches.length) effectiveFlags.exposure_scenario = false;
    if (!preset.models.includes("XGBoost Cox")) effectiveFlags.shap = false;
    if (!preset.models.includes("Cox PH")) effectiveFlags.cox_hazard_ratios = false;
    if (!latitude || !longitude) effectiveFlags.spatial_risk_map = false;
    presetFlagMap.forEach(([selector, key]) => { $(selector).checked = effectiveFlags[key] === true; });
    syncAnalysisControls();
    renderConfigSummary();
    const fingerprint = dataset.profile.sha256 === preset.expected_sha256
      ? "Hash del dataset corrispondente al riferimento."
      : "Hash del dataset diverso dal file di riferimento. Il preset resta applicabile, ma il run non è una replica esatta del dataset originale.";
    const manualSetup = [
      state.cohortFilters.some(rule => !rule.column) && "associa la colonna età per applicare il criterio della coorte adulta",
      requestedFlags.subgroup && !effectiveFlags.subgroup && "scegli una variabile di area/gruppo per curve e stratificazione",
      requestedFlags.feature_correlation && !effectiveFlags.feature_correlation && "associa almeno due inquinanti per la correlazione",
      requestedFlags.exposure_scenario && !effectiveFlags.exposure_scenario && "associa le esposizioni numeriche per lo scenario",
      requestedFlags.spatial_risk_map && !effectiveFlags.spatial_risk_map && "associa latitudine e longitudine per la mappa",
    ].filter(Boolean);
    const replicationLabel = preset.replication_status === "compared_with_deviations"
      ? "RIFERIMENTO CONFRONTATO · SCOSTAMENTI DOCUMENTATI"
      : preset.replication_status === "replica_verified"
        ? "REPLICA VERIFICATA"
        : "RIFERIMENTO CONFIGURATO · REPLICA NUMERICA NON VERIFICATA";
    notice.innerHTML = `<div><b>${esc(preset.name)}</b> applicato a ${esc(dataset.name)}. ${esc(fingerprint)}</div><div class="replication-callout"><b>${esc(replicationLabel)}</b><span>${esc(preset.replication_note || "Il preset configura il riferimento; l'equivalenza numerica non è verificata.")}</span></div><div class="preset-note">${esc(preset.notes)} Gli approfondimenti supplementari partono disattivati e restano attivabili qui sotto. ${manualSetup.length ? `Da configurare per il dataset: ${esc(manualSetup.join("; "))}.` : "Controlla le associazioni prima di avviare."}</div>`;
    notice.classList.remove("hidden");
  } catch (error) {
    notice.textContent = error.message;
    notice.classList.remove("hidden");
  }
}

async function refreshAll() {
  try {
    const [datasets, runs, modules, references, customPresets] = await Promise.all([api("/api/datasets"), api("/api/runs"), api("/api/analyses"), api("/api/reference-datasets"), api("/api/custom-presets").catch(() => [])]);
    state.datasets = datasets; state.runs = runs; state.modules = modules; state.customPresets = customPresets || [];
    renderCustomPresetOptions();
    if (!datasets.some(d => d.id === state.selectedDataset)) state.selectedDataset = datasets[0]?.id || null;
    $("#stat-datasets").textContent = datasets.length;
    $("#stat-runs").textContent = runs.length;
    $("#stat-completed").textContent = runs.filter(r => r.status === "completed").length;
    $("#stat-modules").textContent = modules.filter(m => m.status === "ready").length;
    $("#nav-run-count").textContent = runs.length;
    renderOverview(); renderModules(modules); renderRecentRuns(); renderReferenceDatasets(references); renderDatasets(); renderConfig(); renderRuns();
    if (state.activeRun && $("#view-results").classList.contains("active")) await refreshActiveRun();
  } catch (error) { toast(error.message, true); }
}
function renderOverview() {
  const dataset = selectedDataset();
  const datasetCount = state.datasets.length;
  const primary = $("#overview-primary");
  if (primary) {
    primary.dataset.goto = datasetCount ? "configure" : "dataset";
    primary.innerHTML = `${tr(datasetCount ? "Configura un’analisi" : "Carica un dataset")} <span aria-hidden="true">↗</span>`;
  }

  const context = $("#overview-context");
  if (context) context.innerHTML = dataset
    ? `<span>${tr("Dataset selezionato")} · </span><span data-no-translate>${esc(dataset.name)}</span>`
    : tr("I tuoi file e risultati restano nel workspace locale.");

  const datasetName = $("#overview-dataset-name");
  const datasetMeta = $("#overview-dataset-meta");
  if (datasetName) datasetName.textContent = dataset?.name || "Nessun dataset selezionato";
  if (datasetMeta) datasetMeta.textContent = dataset
    ? `${countLabel(dataset.profile?.rows, "riga", "righe")} · ${countLabel(dataset.profile?.columns_count, "colonna", "colonne")} · ${tr("pronto per la configurazione")}`
    : tr("Carica un file per esplorarne colonne, tipi e valori mancanti.");
  const datasetLink = $("#overview-dataset-link");
  if (datasetLink) datasetLink.innerHTML = dataset
    ? `${tr("Gestisci i dataset")} <span aria-hidden="true">→</span>`
    : `${tr("Apri i dataset")} <span aria-hidden="true">→</span>`;

  const latest = state.runs[0];
  const runStatus = $("#overview-run-status");
  const runName = $("#overview-run-name");
  const runMeta = $("#overview-run-meta");
  const runScore = $("#overview-run-score");
  const openRunButton = $("#overview-open-run");
  if (!latest) {
    if (runStatus) { runStatus.textContent = tr("IN ATTESA"); runStatus.dataset.status = "empty"; }
    if (runName) runName.textContent = tr("Qui appariranno i tuoi risultati");
    if (runMeta) runMeta.textContent = tr("Configura una pipeline per confrontare i modelli e generare gli artefatti.");
    if (runScore) { runScore.textContent = ""; runScore.classList.add("hidden"); }
    if (openRunButton) { openRunButton.disabled = true; openRunButton.onclick = null; }
    return;
  }

  const runDataset = state.datasets.find(item => item.id === latest.dataset_id);
  const modelNames = latest.config?.models || [];
  const scores = (latest.results?.metrics || [])
    .filter(metric => metric.c_index != null && Number.isFinite(Number(metric.c_index)))
    .map(metric => Number(metric.c_index));
  const bestScore = scores.length ? Math.max(...scores) : null;
  if (runStatus) {
    runStatus.textContent = statusLabel(latest.status).toLocaleUpperCase(localeTag());
    runStatus.dataset.status = latest.status;
  }
  if (runName) runName.textContent = runDataset?.name || `Run ${latest.id}`;
  if (runMeta) runMeta.textContent = [
    `Run ${latest.id}`,
    fmtDate(latest.created_at),
    modelNames.join(" · ") || statusLabel(latest.status),
  ].filter(Boolean).join("  /  ");
  if (runScore) {
    runScore.textContent = bestScore == null ? "" : `${tr("Miglior C-index")} · ${bestScore.toFixed(3)}`;
    runScore.classList.toggle("hidden", bestScore == null);
  }
  if (openRunButton) {
    openRunButton.disabled = latest.status !== "completed";
    openRunButton.onclick = latest.status === "completed" ? () => openRun(latest.id) : null;
    openRunButton.innerHTML = latest.status === "completed"
      ? `${tr("Apri i risultati")} <span aria-hidden="true">→</span>`
      : `${tr("Apri le esecuzioni")} <span aria-hidden="true">→</span>`;
    if (latest.status !== "completed") openRunButton.onclick = () => go("runs");
  }
}
function renderModules(modules) {
  const visibleModules = modules.slice(0, 7);
  const hiddenCount = Math.max(0, modules.length - visibleModules.length);
  $("#module-list").innerHTML = visibleModules.map(m => {
    const conditional = m.status === "conditional";
    const planned = m.status === "planned";
    const title = m.requires?.length ? ` title="${esc(`${tr("Richiede:")} ${m.requires.map(requirement => tr(requirement)).join(", ")}`)}"` : "";
    const moduleStatus = tr(conditional ? "CONDIZIONALE" : planned ? "ROADMAP" : "ATTIVO");
    return `<div class="module-row"${title}><span class="module-bullet ${conditional || planned ? "planned" : ""}"></span><span>${esc(tr(m.label))}</span><span class="module-state ${conditional || planned ? "planned" : ""}">${moduleStatus}</span></div>`;
  }).join("") + (hiddenCount ? `<div class="module-more">+ ${hiddenCount} ${tr("altri moduli nel catalogo")}</div>` : "");
}
function renderRecentRuns() {
  const list = state.runs.slice(0, 5);
  $("#recent-runs").classList.toggle("empty-state", !list.length);
  $("#recent-runs").innerHTML = list.length ? list.map(r => {
    const best = r.results?.metrics?.length ? Math.max(...r.results.metrics.map(m => m.c_index || 0)) : null;
    return `<div class="recent-row" data-open-run="${esc(r.id)}"><span class="status-pill ${esc(r.status)}">${esc(statusLabel(r.status))}</span><div><b>Run ${esc(r.id)}</b><small>${esc(fmtDate(r.created_at))} · ${esc(tr(r.stage || ""))}</small></div><span class="run-score">${best ? best.toFixed(3) : ""}</span></div>`;
  }).join("") : tr("Nessuna esecuzione. Carica un dataset per iniziare.");
  $$("[data-open-run]", $("#recent-runs")).forEach(el => el.addEventListener("click", () => openRun(el.dataset.openRun)));
}
function renderDatasets() {
  const list = state.datasets;
  $("#dataset-count").textContent = list.length;
  const search = $("#dataset-search");
  if (search && search.dataset.bound !== "true") { search.addEventListener("input", renderDatasets); search.dataset.bound = "true"; }
  const query = (search?.value || "").trim().toLocaleLowerCase(localeTag());
  const visible = list.filter(d => !query || d.name.toLocaleLowerCase(localeTag()).includes(query));
  $("#dataset-list").classList.toggle("empty-state", !list.length || !visible.length);
  $("#dataset-list").innerHTML = visible.length ? visible.map(d => `<div class="dataset-row ${d.id === state.selectedDataset ? "selected" : ""}" data-dataset="${esc(d.id)}"><span class="dataset-file-icon" aria-hidden="true">▤</span><div class="dataset-meta"><b>${esc(d.name)}</b><small>${countLabel(d.profile?.rows, "riga", "righe")} · ${countLabel(d.profile?.columns_count, "colonna", "colonne")}</small></div><span class="arrow" aria-hidden="true">›</span></div>`).join("") : list.length ? tr("Nessun dataset corrisponde al filtro.") : tr("Carica il primo dataset per iniziare.");
  const currentStep = !list.length ? 0 : state.selectedDataset ? 2 : 1;
  $$(".dataset-flow span").forEach((step, index) => {
    step.classList.toggle("is-current", index === currentStep);
    step.classList.toggle("is-done", index < currentStep);
    if (index === currentStep) step.setAttribute("aria-current", "step"); else step.removeAttribute("aria-current");
  });
  $$("[data-dataset]", $("#dataset-list")).forEach(el => el.addEventListener("click", () => { state.selectedDataset = el.dataset.dataset; renderDatasets(); renderProfile(); renderConfig(); }));
  const profile = selectedDataset()?.profile;
  if (profile) renderProfile(); else { $("#profile-name").removeAttribute("data-no-translate"); $("#profile-name").textContent = tr("Seleziona un dataset"); $("#dataset-profile").textContent = tr("Il riepilogo del dataset apparirà qui."); }
}
function renderReferenceDatasets(items) {
  const select = $("#reference-dataset-select");
  const prior = select.value;
  select.innerHTML = items.length
    ? items.map(item => `<option data-no-translate value="${esc(item.name)}">${esc(item.name)} · ${Number(item.size_mb).toLocaleString(localeTag())} MB${item.purpose ? ` · ${esc(tr(item.purpose))}` : ""}</option>`).join("")
    : `<option value="">Nessun file supportato trovato nel percorso montato</option>`;
  if (items.some(item => item.name === prior)) select.value = prior;
  $("#reference-dataset-add").disabled = !items.length;
}
function renderProfile() {
  const dataset = selectedDataset(); if (!dataset) return;
  const profile = dataset.profile || {};
  $("#profile-name").textContent = dataset.name;
  $("#profile-name").setAttribute("data-no-translate", "");
  const maxMissing = Math.max(1, ...(profile.columns || []).map(c => c.missing_pct || 0));
  const rows = (profile.columns || []).map(c => {
    const role = Object.entries(profile.roles || {}).find(([, names]) => names.includes(c.name))?.[0] || "additional";
    const roleSelect = `<select class="dataset-role" data-column="${esc(c.name)}" aria-label="${esc(tr("Ruolo di"))} ${esc(c.name)}">${Object.entries(roleNames).map(([key, label]) => `<option value="${key}" ${key === role ? "selected" : ""}>${esc(tr(label))}</option>`).join("")}</select>`;
    return `<tr><td>${esc(c.name)}</td><td>${esc(c.dtype)}</td><td>${roleSelect}</td><td>${Number(c.missing).toLocaleString(localeTag())}</td><td class="bar-cell"><div class="mini-bar"><i style="width:${Math.min(100, c.missing_pct / maxMissing * 100)}%"></i></div><small>${c.missing_pct}%</small></td><td>${Number(c.unique).toLocaleString(localeTag())}</td></tr>`;
  }).join("");
  $("#dataset-profile").classList.remove("empty-state");
  $("#dataset-profile").innerHTML = `<div class="profile-top"><div class="profile-kpi"><b>${Number(profile.rows).toLocaleString(localeTag())}</b><small>${tr("righe")}</small></div><div class="profile-kpi"><b>${profile.columns_count}</b><small>${tr("variabili")}</small></div><div class="profile-kpi"><b>${profile.memory_mb} MB</b><small>${tr("memoria stimata")}</small></div></div><p class="inline-hint">${tr("Associa ogni colonna al suo ruolo: le esposizioni alimentano mappe e scenari, gli altri gruppi organizzano la selezione. Le scelte vengono salvate per questo dataset.")}</p><button type="button" class="button secondary" id="save-dataset-roles">${tr("Salva associazioni")}</button><div class="table-wrap"><table class="data-table"><thead><tr><th>${tr("Variabile")}</th><th>${tr("Tipo")}</th><th>${tr("Ruolo")}</th><th>Missing</th><th>${tr("Quota missing")}</th><th>${tr("Unici")}</th></tr></thead><tbody>${rows}</tbody></table></div>`;
  $("#save-dataset-roles").addEventListener("click", saveDatasetRoles);
}
async function saveDatasetRoles() {
  const dataset = selectedDataset(); if (!dataset) return;
  const roles = Object.fromEntries(Object.keys(roleNames).map(role => [role, []]));
  $$(".dataset-role", $("#dataset-profile")).forEach(select => roles[select.value].push(select.dataset.column));
  try {
    const saved = await api(`/api/datasets/${encodeURIComponent(dataset.id)}/roles`, {method: "PUT", headers: {"Content-Type": "application/json"}, body: JSON.stringify({roles})});
    const index = state.datasets.findIndex(item => item.id === dataset.id);
    state.datasets[index] = saved;
    renderProfile(); renderConfig(); toast("Associazioni salvate per il dataset.");
  } catch (error) { toast(error.message, true); }
}
function populateMultiSelect(selector, columns) {
  const select = $(selector);
  const selected = new Set($$("option:checked", select).map(option => option.value));
  select.innerHTML = columns.map(column => `<option value="${esc(column.name)}" ${selected.has(column.name) ? "selected" : ""}>${esc(column.name)} · ${tr(column.numeric ? "Numerica" : "Categorica")}</option>`).join("");
}
function selectMultiValues(selector, values = []) {
  const wanted = new Set(values || []);
  $$(`${selector} option`).forEach(option => { option.selected = wanted.has(option.value); });
}
function readValueMapRules() {
  const result = {};
  $$(".value-map-row", $("#value-map-rows")).forEach(row => {
    const column = $("[data-map-column]", row)?.value;
    const from = $("[data-map-from]", row)?.value;
    const to = $("[data-map-to]", row)?.value;
    if (!column || from === "" || to === "") return;
    result[column] ||= {};
    result[column][from] = to;
  });
  return result;
}
function syncValueMaps() {
  const field = $("#value-mappings");
  if (field) field.value = JSON.stringify(readValueMapRules());
}
function valueMapRowMarkup(columns, rule = {}) {
  const options = columns.map(column => `<option value="${esc(column.name)}" ${column.name === rule.column ? "selected" : ""}>${esc(column.name)} · ${tr(column.numeric ? "Numerica" : "Categorica")}</option>`).join("");
  return `<div class="value-map-row"><label>Colonna<select data-map-column>${options}</select></label><label>Valore attuale<input data-map-from value="${esc(rule.from ?? "")}" placeholder="es. M" maxlength="300"></label><span class="mapping-arrow" aria-hidden="true">→</span><label>Nuovo valore<input data-map-to value="${esc(rule.to ?? "")}" placeholder="es. 1" maxlength="300"></label><button type="button" class="icon-button" data-map-remove aria-label="Rimuovi regola">×</button></div>`;
}
function renderValueMapRows(columns) {
  const host = $("#value-map-rows");
  if (!host) return;
  let mappings = {};
  try { mappings = JSON.parse($("#value-mappings").value || "{}"); } catch {}
  const available = new Set(columns.map(column => column.name));
  const rows = Object.entries(mappings || {}).filter(([column]) => available.has(column)).flatMap(([column, values]) =>
    Object.entries(values || {}).map(([from, to]) => ({column, from, to})));
  host.innerHTML = rows.length ? rows.map(rule => valueMapRowMarkup(columns, rule)).join("")
    : `<p class="mapping-empty">Nessuna regola: i valori restano invariati.</p>`;
  syncValueMaps();
}
function updatePreprocessingColumnChoices(columns = selectedDataset()?.profile.columns || []) {
  const excluded = new Set($$("#excluded-features option:checked").map(option => option.value));
  const selected = new Set($$('input[name="feature"]:checked').map(input => input.value).filter(name => !excluded.has(name)));
  const features = columns.filter(column => selected.has(column.name));
  populateMultiSelect("#numeric-imputation-columns", features.filter(column => column.numeric));
  populateMultiSelect("#categorical-imputation-columns", features.filter(column => !column.numeric));
  populateMultiSelect("#categorical-encoding-columns", features.filter(column => !column.numeric));
  populateMultiSelect("#scaling-columns", features.filter(column => column.numeric));
}
function readScenarioTargetValues() {
  const result = {};
  $$(".scenario-target-row", $("#scenario-target-rows")).forEach(row => {
    const column = $("[data-scenario-column]", row)?.value;
    const rawValue = $("[data-scenario-value]", row)?.value;
    if (!column || rawValue === "" || !Number.isFinite(Number(rawValue))) return;
    result[column] = Number(rawValue);
  });
  return result;
}
function syncScenarioTargets() {
  const field = $("#analysis-scenario-targets");
  if (field) field.value = JSON.stringify(readScenarioTargetValues());
}
function scenarioTargetRowMarkup(columns, rule = {}) {
  const options = columns.map(column => `<option value="${esc(column.name)}" ${column.name === rule.column ? "selected" : ""}>${esc(column.name)}</option>`).join("");
  return `<div class="scenario-target-row"><label>Esposizione<select data-scenario-column>${options}</select></label><label>Valore desiderato<input data-scenario-value type="number" step="any" value="${esc(rule.value ?? "")}" placeholder="es. 5"></label><button type="button" class="icon-button" data-scenario-remove aria-label="Rimuovi valore manuale">×</button></div>`;
}
function renderScenarioTargetRows(columns) {
  const host = $("#scenario-target-rows");
  if (!host) return;
  let values = {};
  try { values = JSON.parse($("#analysis-scenario-targets").value || "{}"); } catch {}
  const allowed = new Set(columns.map(column => column.name));
  const rows = Object.entries(values || {}).filter(([column]) => allowed.has(column))
    .map(([column, value]) => ({column, value}));
  host.innerHTML = rows.length ? rows.map(rule => scenarioTargetRowMarkup(columns, rule)).join("")
    : `<p class="mapping-empty">Nessun valore manuale: usa la variazione percentuale.</p>`;
  syncScenarioTargets();
}
function updateAggregationControls() {
  const enabled = $("#aggregation-enabled").checked;
  $("#aggregation-groups").disabled = !enabled;
  ["#aggregation-numeric", "#aggregation-categorical", "#aggregation-time", "#aggregation-event"].forEach(selector => $(selector).disabled = !enabled);
  const targets = new Set([$("#time-column").value, $("#event-column").value]);
  $$("option", $("#aggregation-groups")).forEach(option => {
    if (targets.has(option.value)) option.selected = false;
    option.disabled = targets.has(option.value);
  });
}
function updateSamplingControls() {
  const stratified = $("#sample-stratified").checked;
  $("#sample-stratify").disabled = !stratified;
  $("#sample-bins").disabled = !stratified;
}
function updateAnalysisOptionChoices(columns) {
  const excluded = new Set($$("#excluded-features option:checked").map(option => option.value));
  const selected = new Set($$("input[name=feature]:checked").map(input => input.value).filter(name => !excluded.has(name)));
  const numeric = columns.filter(column => column.numeric && selected.has(column.name));
  const subjectSelect = $("#analysis-subject-id");
  const previousSubject = subjectSelect.value;
  const subjectChoices = columns.filter(column => !["#time-column", "#event-column"].some(id => $(id).value === column.name));
  subjectSelect.innerHTML = `<option value="">Nessuno · split per riga</option>${subjectChoices.map(column => `<option value="${esc(column.name)}">${esc(column.name)}</option>`).join("")}`;
  if (subjectChoices.some(column => column.name === previousSubject)) subjectSelect.value = previousSubject;
  else {
    const suggestedSubject = subjectChoices.find(column => /(^|[_\s])(id|subject|patient|person|record)([_\s]|$)/i.test(column.name));
    subjectSelect.value = suggestedSubject && !selected.has(suggestedSubject.name) ? suggestedSubject.name : "";
  }
  const correlationSelect = $("#analysis-correlation-features");
  const previousCorrelations = new Set($$("option:checked", correlationSelect).map(option => option.value));
  const numericChoices = columns.filter(column => column.numeric && !["#time-column", "#event-column"].some(id => $(id).value === column.name)
    && column.name !== subjectSelect.value);
  correlationSelect.innerHTML = numericChoices.map(column => `<option value="${esc(column.name)}" ${previousCorrelations.has(column.name) ? "selected" : ""}>${esc(column.name)}</option>`).join("");
  if (!previousCorrelations.size) {
    const defaults = numericChoices.filter(column => selected.has(column.name));
    (defaults.length >= 2 ? defaults : numericChoices).slice(0, 20).forEach(column => {
      const option = $$(`option`, correlationSelect).find(item => item.value === column.name);
      if (option) option.selected = true;
    });
  }
  const ageSelect = $("#analysis-age-column");
  const previousAge = ageSelect.value;
  ageSelect.innerHTML = `<option value="">Nessuna</option>${numeric.map(column => `<option value="${esc(column.name)}">${esc(column.name)}</option>`).join("")}`;
  if (numeric.some(column => column.name === previousAge)) ageSelect.value = previousAge;
  else {
    const suggestedAge = numeric.find(column => /(^|[_\s])age($|[_\s])|et[aà]/i.test(column.name));
    ageSelect.value = suggestedAge?.name || "";
    if (!ageSelect.value) $("#analysis-age-baseline").checked = false;
  }
  const groupSelect = $("#analysis-group-column");
  const previousGroup = groupSelect.value;
  groupSelect.innerHTML = `<option value="">${tr("Nessuna")}</option>${columns.filter(column => selected.has(column.name)).map(column => `<option value="${esc(column.name)}">${esc(column.name)} · ${tr(column.numeric ? "Numerica" : "Categorica")}</option>`).join("")}`;
  if (selected.has(previousGroup)) groupSelect.value = previousGroup;
  const exposureSelect = $("#analysis-scenario-features");
  const previousExposures = new Set($$("option:checked", exposureSelect).map(option => option.value));
  const exposureNames = new Set(selectedDataset()?.profile.roles?.pollutants || []);
  const exposureColumns = numeric;
  exposureSelect.innerHTML = exposureColumns.map(column => `<option value="${esc(column.name)}" ${previousExposures.has(column.name) ? "selected" : ""}>${esc(column.name)}</option>`).join("");
  if (!previousExposures.size) exposureColumns.forEach(column => {
    if (exposureNames.has(column.name)) {
      const option = $$("option", exposureSelect).find(item => item.value === column.name);
      if (option) option.selected = true;
    }
  });
  renderScenarioTargetRows(numeric.filter(column => selected.has(column.name)));
  const clinicalSelect = $("#analysis-clinical-features");
  const previousClinical = new Set($$("option:checked", clinicalSelect).map(option => option.value));
  const clinicalColumns = columns.filter(column => selected.has(column.name));
  clinicalSelect.innerHTML = clinicalColumns.map(column => `<option value="${esc(column.name)}" ${previousClinical.has(column.name) ? "selected" : ""}>${esc(column.name)} · ${tr(column.numeric ? "Numerica" : "Categorica")}</option>`).join("");
  const treatmentSelect = $("#analysis-treatment-column");
  const priorTreatment = treatmentSelect.value;
  treatmentSelect.innerHTML = `<option value="">${tr("Nessuna")}</option>${columns.map(column => `<option value="${esc(column.name)}">${esc(column.name)} · ${tr(column.numeric ? "Numerica" : "Categorica")}</option>`).join("")}`;
  if (columns.some(column => column.name === priorTreatment)) treatmentSelect.value = priorTreatment;
  const confounderSelect = $("#analysis-psm-confounders");
  const priorConfounders = new Set($$("option:checked", confounderSelect).map(option => option.value));
  confounderSelect.innerHTML = columns.map(column => `<option value="${esc(column.name)}" ${priorConfounders.has(column.name) ? "selected" : ""}>${esc(column.name)} · ${tr(column.numeric ? "Numerica" : "Categorica")}</option>`).join("");
  const treatmentProfile = columns.find(column => column.name === treatmentSelect.value);
  const psmValues = treatmentProfile?.values || [];
  $("#psm-treatment-values").textContent = psmValues.length
    ? `Valori disponibili: ${psmValues.map(value => String(value)).join(", ")}. Inserisci il gruppo trattato.`
    : "Inserisci il valore esatto del gruppo trattato; la variabile deve avere due livelli.";
  const numericOptions = `<option value="">Nessuna</option>${columns.filter(column => column.numeric).map(column => `<option value="${esc(column.name)}">${esc(column.name)}</option>`).join("")}`;
  const latitude = $("#analysis-latitude-column"), longitude = $("#analysis-longitude-column");
  const previousLatitude = latitude.value, previousLongitude = longitude.value;
  latitude.innerHTML = numericOptions; longitude.innerHTML = numericOptions;
  if (columns.some(column => column.numeric && column.name === previousLatitude)) latitude.value = previousLatitude;
  if (columns.some(column => column.numeric && column.name === previousLongitude)) longitude.value = previousLongitude;
  const sesSelect = $("#analysis-spatial-ses");
  const previousSes = sesSelect.value;
  sesSelect.innerHTML = `<option value="">Nessuna</option>${numeric.map(column => `<option value="${esc(column.name)}">${esc(column.name)}</option>`).join("")}`;
  if (numeric.some(column => column.name === previousSes)) sesSelect.value = previousSes;
  syncAnalysisControls();
}
function renderConfig({ preserveFeatures = false } = {}) {
  const checkedFeatures = new Set(preserveFeatures ? $$('input[name="feature"]:checked').map(input => input.value) : []);
  const dataset = selectedDataset();
  const selectDataset = $("#config-dataset");
  selectDataset.innerHTML = state.datasets.length ? state.datasets.map(d => `<option value="${esc(d.id)}" ${dataset?.id === d.id ? "selected" : ""}>${esc(d.name)}</option>`).join("") : `<option value="">Nessun dataset</option>`;
  if (!dataset) {
    ["#time-column", "#event-column", "#event-value"].forEach(s => $(s).innerHTML = `<option value="">—</option>`);
    $("#role-groups").innerHTML = ""; $("#config-cohort-hint").textContent = tr("Carica un dataset per vedere le colonne disponibili."); renderConfigSummary(); return;
  }
  const columns = dataset.profile.columns || [];
  ["#sample-stratify", "#excluded-features", "#aggregation-groups"].forEach(selector => populateMultiSelect(selector, columns));
  populateMultiSelect("#numeric-imputation-columns", columns.filter(column => column.numeric));
  populateMultiSelect("#categorical-imputation-columns", columns.filter(column => !column.numeric));
  populateMultiSelect("#categorical-encoding-columns", columns.filter(column => !column.numeric));
  populateMultiSelect("#scaling-columns", columns.filter(column => column.numeric));
  renderValueMapRows(columns);
  renderCohortFilters(columns);
  const options = columns.map(c => `<option value="${esc(c.name)}">${esc(c.name)} · ${tr(c.numeric ? "Numerica" : "Categorica")}</option>`).join("");
  const time = $("#time-column"), event = $("#event-column");
  const preserveTime = time.value, preserveEvent = event.value;
  time.innerHTML = `<option value="">${tr("Seleziona durata")}</option>${options}`;
  event.innerHTML = `<option value="">${tr("Seleziona evento")}</option>${options}`;
  time.value = columns.some(c => c.name === preserveTime) ? preserveTime : (dataset.profile.suggested_time || "");
  event.value = columns.some(c => c.name === preserveEvent) ? preserveEvent : (dataset.profile.suggested_event || "");
  populateEventValues();
  const roles = dataset.profile.roles || {};
  const roleKeys = Object.keys(roleNames);
  $("#role-groups").innerHTML = roleKeys.map(role => {
    const names = roles[role] || [];
    if (!names.length) return "";
    const items = names.map(name => {
      const col = columns.find(c => c.name === name);
      const excluded = [time.value, event.value].includes(name) || /(^id$|_id$|^id_|codicefiscale|patient.?id|subject.?id)/i.test(name);
      const recommended = !excluded && checkedFeatures.has(name);
      return `<label class="role-option"><input type="checkbox" name="feature" value="${esc(name)}" ${recommended ? "checked" : ""} ${excluded ? "disabled" : ""}><span title="${esc(name)}">${esc(name)}</span></label>`;
    }).join("");
    return `<div class="role-group"><h3>${esc(tr(roleNames[role]))} <span>(${names.length})</span></h3><div class="role-items">${items}</div></div>`;
  }).join("");
  updateRoleTargetState();
  updateAnalysisOptionChoices(columns);
  updateAggregationControls();
  updateSamplingControls();
  $("#config-cohort-hint").textContent = `${countLabel(dataset.profile.rows, "riga", "righe")} · ${countLabel(columns.length, "variabile", "variabili")}. ${tr("I campi temporali e di evento suggeriti vengono rilevati dal nome.")}`;
  renderConfigSummary();
}
function updateRoleTargetState() {
  const targets = [$("#time-column").value, $("#event-column").value];
  $$("input[name=feature]").forEach(el => {
    const isTarget = targets.includes(el.value);
    if (isTarget) el.checked = false;
    el.disabled = isTarget || /(^id$|_id$|^id_|codicefiscale|patient.?id|subject.?id)/i.test(el.value);
  });
  updatePreprocessingColumnChoices();
  renderConfigSummary();
}
async function populateEventValues() {
  const dataset = selectedDataset(); const col = $("#event-column").value; const select = $("#event-value");
  const eventProfile = (dataset?.profile.columns || []).find(item => item.name === col);
  const values = (eventProfile?.values || (col === dataset?.profile.suggested_event ? dataset?.profile.event_values : []) || []).map(v => String(v));
  let resolvedValues = values;
  if (col && dataset && !values.length) {
    select.innerHTML = `<option value="">${tr("Lettura valori…")}</option>`;
    try { resolvedValues = (await api(`/api/datasets/${encodeURIComponent(dataset.id)}/values?column=${encodeURIComponent(col)}`)).values.map(v => String(v)); }
    catch (error) { resolvedValues = []; if (error.message.includes("più di")) toast(error.message, true); }
  }
  const prior = select.value;
  select.innerHTML = resolvedValues.length ? resolvedValues.map(v => `<option value="${esc(v)}">${esc(v)}</option>`).join("") : `<option value="">${tr("Seleziona colonna evento")}</option>`;
  if (resolvedValues.includes(prior)) select.value = prior;
  else if (resolvedValues.length) select.value = resolvedValues[resolvedValues.length - 1];
  if (!col) select.innerHTML = `<option value="">${tr("Seleziona colonna evento")}</option>`;
  renderConfigSummary();
}
function getChosenModels() { return $$("input[name=model]:checked").map(x => x.value); }
function syncAnalysisControls() {
  const catalogControls = {
    bootstrap_ci: "#analysis-bootstrap", feature_importance: "#analysis-importance", shap: "#analysis-shap",
    brier_calibration: "#analysis-brier", time_dependent_auc: "#analysis-time-auc",
    model_comparison: "#analysis-model-comparison", age_baseline: "#analysis-age-baseline",
    subgroup: "#analysis-subgroup", dose_response: "#analysis-dose-response",
    joint_exposure_analysis: "#analysis-joint-exposures",
    clinical_synergy: "#analysis-clinical-synergy", partial_dependence: "#analysis-partial-dependence",
    shap_by_group: "#analysis-shap-by-group", multidimensional_profile: "#analysis-profile",
    propensity_score_matching: "#analysis-psm", spatial_risk_map: "#analysis-spatial-map",
    spatial_hotspots: "#analysis-spatial-hotspots", exposure_scenario: "#analysis-scenario",
    risk_advancement_period: "#analysis-rap", feature_correlation: "#analysis-correlation",
    cox_hazard_ratios: "#analysis-cox-hr"
  };
  Object.values(catalogControls).forEach(selector => {
    const control = $(selector);
    if (control.dataset.catalogLocked === "true")
      control.disabled = control.dataset.catalogWasDisabled === "true";
  });
  const bootstrapEnabled = $("#analysis-bootstrap").checked;
  const importanceEnabled = $("#analysis-importance").checked;
  const brierEnabled = $("#analysis-brier").checked;
  const aucEnabled = $("#analysis-time-auc").checked;
  const subgroupEnabled = $("#analysis-subgroup").checked && Boolean($("#analysis-group-column").value);
  const doseResponseEnabled = $("#analysis-dose-response").checked;
  const clinicalSynergyEnabled = $("#analysis-clinical-synergy").checked;
  const partialDependenceEnabled = $("#analysis-partial-dependence").checked;
  const multidimensionalProfileEnabled = $("#analysis-profile").checked;
  const psmEnabled = $("#analysis-psm").checked;
  const spatialMapEnabled = $("#analysis-spatial-map").checked;
  const spatialHotspotsEnabled = $("#analysis-spatial-hotspots").checked;
  const scenarioEnabled = $("#analysis-scenario").checked;
  const rapEnabled = $("#analysis-rap").checked;
  const hasCox = getChosenModels().includes("Cox PH");
  const shapEnabled = getChosenModels().includes("XGBoost Cox");
  $("#bootstrap-reps").disabled = !bootstrapEnabled;
  $("#analysis-shap").disabled = !shapEnabled;
  $("#analysis-shap").closest(".checkline").classList.toggle("is-disabled", !shapEnabled);
  $("#evaluation-horizons").disabled = !(brierEnabled || aucEnabled);
  const jointExposuresEnabled = $("#analysis-joint-exposures").checked;
  $("#analysis-scenario-features").disabled = !(scenarioEnabled || rapEnabled || doseResponseEnabled || jointExposuresEnabled || clinicalSynergyEnabled || partialDependenceEnabled || multidimensionalProfileEnabled);
  const clinicalFeaturesEnabled = clinicalSynergyEnabled || partialDependenceEnabled || multidimensionalProfileEnabled;
  $("#analysis-clinical-features").disabled = !clinicalFeaturesEnabled;
  $("#analysis-clinical-features").closest("label").classList.toggle("is-disabled", !clinicalFeaturesEnabled);
  $("#analysis-scenario-increase").disabled = !scenarioEnabled;
  $("#analysis-scenario-targets").disabled = !scenarioEnabled;
  $("#analysis-horizon").disabled = !(scenarioEnabled || subgroupEnabled || doseResponseEnabled || jointExposuresEnabled || clinicalSynergyEnabled || partialDependenceEnabled || multidimensionalProfileEnabled);
  $("#analysis-rap-increment").disabled = !rapEnabled;
  ["#analysis-treatment-column", "#analysis-treatment-value", "#analysis-psm-confounders", "#analysis-psm-caliper"].forEach(selector => {
    $(selector).disabled = !psmEnabled;
    $(selector).closest("label").classList.toggle("is-disabled", !psmEnabled);
  });
  ["#analysis-latitude-column", "#analysis-longitude-column", "#analysis-coordinate-crs", "#analysis-spatial-ses"].forEach(selector => {
    $(selector).disabled = !spatialMapEnabled;
    $(selector).closest("label").classList.toggle("is-disabled", !spatialMapEnabled);
  });
  $("#analysis-spatial-hotspots").disabled = !spatialMapEnabled;
  $("#analysis-spatial-hotspots").closest(".checkline").classList.toggle("is-disabled", $("#analysis-spatial-hotspots").disabled);
  if ($("#analysis-spatial-hotspots").disabled) $("#analysis-spatial-hotspots").checked = false;
  const numericCorrelationCount = $$("option:checked", $("#analysis-correlation-features")).length;
  const availableCorrelationCount = $$("option", $("#analysis-correlation-features")).length;
  // Keep the selector usable while the analysis is off so the user can choose
  // two or more variables before enabling the correlation module.
  $("#analysis-correlation-features").disabled = availableCorrelationCount < 2;
  $("#analysis-correlation-features").closest("label").classList.toggle("is-disabled", availableCorrelationCount < 2);
  $("#analysis-correlation").disabled = numericCorrelationCount < 2;
  if (numericCorrelationCount < 2 && $("#analysis-correlation").checked) $("#analysis-correlation").checked = false;
  const shapByGroup = $("#analysis-shap").checked && Boolean($("#analysis-group-column").value);
  $("#analysis-shap-by-group").disabled = !shapByGroup;
  $("#analysis-shap-by-group").closest(".checkline").classList.toggle("is-disabled", !shapByGroup);
  if (!shapByGroup) $("#analysis-shap-by-group").checked = false;
  const selectedTreatment = selectedDataset()?.profile.columns?.find(column => column.name === $("#analysis-treatment-column").value);
  const observedTreatmentValues = selectedTreatment?.values || [];
  $("#psm-treatment-values").textContent = observedTreatmentValues.length
    ? `Valori disponibili: ${observedTreatmentValues.map(value => String(value)).join(", ")}. Inserisci il gruppo trattato.`
    : "Inserisci il valore esatto del gruppo trattato; la variabile deve avere due livelli.";
  if (!hasCox) { $("#analysis-rap").checked = false; $("#analysis-cox-hr").checked = false; }
  $("#analysis-rap").disabled = !hasCox || !$("#analysis-age-column").value;
  $("#analysis-cox-hr").disabled = !hasCox;
  $("#analysis-scenario").disabled = !$$("#analysis-scenario-features option").length;
  $("#analysis-age-baseline").disabled = !$("#analysis-age-column").value;
  const availability = window.SMCCatalogAvailability || {};
  let catalogStateChanged = false;
  Object.entries(catalogControls).forEach(([flag, selector]) => {
    const control = $(selector);
    const enabled = availability[flag] !== false;
    if (!enabled && control.checked) { control.checked = false; catalogStateChanged = true; }
    if (!enabled) {
      if (control.dataset.catalogLocked !== "true") control.dataset.catalogWasDisabled = String(control.disabled);
      control.dataset.catalogLocked = "true";
      control.disabled = true;
    } else if (control.dataset.catalogLocked === "true") {
      delete control.dataset.catalogLocked;
      delete control.dataset.catalogWasDisabled;
    }
    control.closest(".checkline")?.classList.toggle("is-disabled", !enabled || control.disabled);
  });
  if (catalogStateChanged) { syncAnalysisControls(); return; }
}
function readModelParams() {
  const value = id => Number($(id).value);
  return {
    "XGBoost Cox": {n_estimators:value("#xgb-n-estimators"), learning_rate:value("#xgb-learning-rate"), max_depth:value("#xgb-max-depth"), min_child_weight:value("#xgb-min-child-weight"), subsample:value("#xgb-subsample"), colsample_bytree:value("#xgb-colsample")},
    "Random Survival Forest": {n_estimators:value("#rsf-n-estimators"), min_samples_split:value("#rsf-min-split"), min_samples_leaf:value("#rsf-min-leaf")},
    "Survival SVM": {max_iter:value("#ssvm-max-iter"), tol:value("#ssvm-tol")},
    "Cox PH": {alpha:value("#cox-alpha"), penalizer:value("#cox-penalizer"), fallback_penalizer:value("#cox-fallback-penalizer")},
  };
}
function missingFeatureRules(features) {
  const columns = selectedDataset()?.profile.columns || [];
  const selected = new Set(features);
  return [
    { type: "numeric", numeric: true, fallback: "median", label: "Feature numeriche da sistemare" },
    { type: "categorical", numeric: false, fallback: "most_frequent", label: "Feature categoriche da sistemare" },
  ].map(rule => {
    const method = $(`#${rule.type}-imputation`);
    const picker = $(`#${rule.type}-imputation-columns`);
    const covered = new Set(method.value === "none" ? [] : [...picker.selectedOptions].map(option => option.value));
    const missing = columns.filter(column =>
      selected.has(column.name) && Boolean(column.numeric) === rule.numeric &&
      Number(column.missing) > 0 && !covered.has(column.name)
    );
    return { ...rule, method, picker, missing };
  });
}

function selectedFeaturesForMissingCheck() {
  const excluded = new Set([...$("#excluded-features").selectedOptions].map(option => option.value));
  return $$('input[name="feature"]:checked').map(input => input.value).filter(name => !excluded.has(name));
}

function renderMissingRecommendation() {
  const rules = missingFeatureRules(selectedFeaturesForMissingCheck()).filter(rule => rule.missing.length);
  const panel = $("#missing-recommendation");
  panel.classList.toggle("hidden", !rules.length);
  if (!rules.length) return;
  const message = rules.map(rule =>
    `${tr(rule.label)}: ${rule.missing.map(column => `${column.name} (${column.missing})`).join(", ")}`
  ).join(" · ");
  $("#missing-recommendation-text").textContent = message;
  const hasManualDrop = rules.some(rule => rule.method.value === "drop");
  $("#apply-missing-recommendation").disabled = hasManualDrop;
  if (hasManualDrop) $("#missing-recommendation-text").textContent += ` · ${tr("La rimozione righe è già selezionata: scegli manualmente le colonne interessate.")}`;
}

$("#apply-missing-recommendation").addEventListener("click", () => {
  const rules = missingFeatureRules(selectedFeaturesForMissingCheck()).filter(rule => rule.missing.length);
  if (rules.some(rule => rule.method.value === "drop")) return;
  for (const rule of rules) {
    const useDefault = rule.method.value === "none" || !rule.picker.selectedOptions.length;
    const names = new Set(rule.missing.map(column => column.name));
    for (const option of rule.picker.options) {
      option.selected = names.has(option.value) || (!useDefault && option.selected);
      option.toggleAttribute("selected", option.selected);
    }
    if (useDefault) rule.method.value = rule.fallback;
  }
  $("#run-form-message").textContent = "";
  renderConfigSummary();
  toast(tr("Imputazione impostata per le colonne con valori mancanti."));
});
window.addEventListener("vera-language-changed", renderMissingRecommendation);

function renderConfigSummary() {
  renderMissingRecommendation();
  const ds = selectedDataset();
  const excluded = new Set($$("#excluded-features option:checked").map(option => option.value));
  const features = $$("input[name=feature]:checked").filter(input => !excluded.has(input.value)).length;
  const modes = [$("#mode-baseline").checked && "Baseline", $("#mode-landmark").checked && "Landmark"].filter(Boolean).join(" + ") || tr("Nessuna");
  const models = getChosenModels().join(", ") || tr("Nessuno");
  syncAnalysisControls();
    const analyses = [$("#analysis-bootstrap").checked && "IC bootstrap", $("#analysis-model-comparison").checked && "confronto modelli", $("#analysis-age-baseline").checked && "benchmark età", $("#analysis-importance").checked && "importanza", $("#analysis-shap").checked && getChosenModels().includes("XGBoost Cox") && "SHAP", $("#analysis-shap-by-group").checked && "SHAP per gruppo", $("#analysis-brier").checked && "Brier/calibrazione", $("#analysis-time-auc").checked && "AUC time-dependent", $("#analysis-correlation").checked && "correlazioni", $("#analysis-cox-hr").checked && "HR Cox", $("#analysis-subgroup").checked && "sottogruppi", $("#analysis-dose-response").checked && "dose-response", $("#analysis-joint-exposures").checked && "esposizioni congiunte", $("#analysis-clinical-synergy").checked && "matrice esposizione-clinica", $("#analysis-partial-dependence").checked && "PDP", $("#analysis-profile").checked && "profilo multidimensionale", $("#analysis-psm").checked && "PSM esplorativo", $("#analysis-spatial-map").checked && "mappa spaziale", $("#analysis-spatial-hotspots").checked && "hotspot di rischio", $("#analysis-scenario").checked && "scenari", $("#analysis-rap").checked && "RAP"].filter(Boolean).map(tr).join(", ") || tr("solo metriche base");
  const strata = $$("#sample-stratify option:checked").map(option => option.value);
  const sampledRows = $("#sample-rows").value ? `${Number($("#sample-rows").value).toLocaleString(localeTag())} ${tr("righe")} · ${$("#sample-stratified").checked ? strata.join(" + ") : tr("campione casuale")}` : tr("coorte completa");
  const operations = [];
  if (excluded.size) operations.push(`${excluded.size} ${tr("feature escluse")}`);
  const preprocessingRules = [
    ["numeric-imputation-columns", "numeric-imputation", "imputazione numerica"],
    ["categorical-imputation-columns", "categorical-imputation", "imputazione categorica"],
    ["categorical-encoding-columns", "categorical-encoding", "codifica categoriche"],
    ["scaling-columns", "preprocessing-scaling", "normalizzazione"],
  ];
  preprocessingRules.forEach(([columnsId, methodId, label]) => {
    const selected = $$("option:checked", $(`#${columnsId}`)).map(option => option.value);
    if (selected.length && $(`#${methodId}`).value !== "none") operations.push(`${tr(label)} (${selected.length} ${tr("colonne")})`);
  });
  if ($("#value-mappings").value.trim() && $("#value-mappings").value.trim() !== "{}") operations.push(tr("mappatura"));
  if ($("#aggregation-enabled").checked) operations.push(tr("aggregazione"));
  if ($( "#sample-rows").value) operations.push($( "#sample-stratified").checked ? tr("campionamento stratificato") : tr("campionamento casuale"));
  const allCohortFilters = readCohortFilters();
  const cohortFilters = allCohortFilters.filter(rule => rule.column);
  if (allCohortFilters.length) operations.push(cohortFilters.length === allCohortFilters.length
    ? `${tr("criteri coorte")}: ${cohortFilters.map(cohortFilterLabel).join(" AND ")}` : tr("criteri coorte da completare"));
  const preprocessing = operations.length ? operations.join(" · ") : `${tr("nessuna")} · ${tr("dataset invariato")}`;
  $("#config-summary").innerHTML = [["Dataset", ds?.name || "—"], ["Durata", $("#time-column").value || "—"], ["Evento", $("#event-column").value || "—"], ["Feature", `${features} ${tr("selezionate")}`], ["Sotto-coorte", sampledRows], ["Preprocessing", preprocessing], ["Modelli", models], ["Percorso", modes], ["Analisi opzionali", analyses]].map(([a,b]) => `<div class="summary-item"><span>${esc(tr(a))}</span><b>${esc(b)}</b></div>`).join("");
}
let runListRequestPending = false;
async function pollRunList() {
  const view = $("#view-runs");
  if (runListRequestPending || document.hidden || !view.classList.contains("active")) return;
  runListRequestPending = true;
  try {
    const runs = await api("/api/runs?summary=1");
    if (!view.classList.contains("active")) return;
    const signature = list => JSON.stringify(list.map(run =>
      [run.id, run.status, run.stage, run.progress, run.updated_at, run.error, run.logs?.length]
    ));
    if (signature(runs) === signature(state.runs)) return;
    state.runs = runs;
    const openLogs = new Set($$("#runs-list .run-logs[open]").map(log => log.closest(".run-card").dataset.runId));
    renderRuns();
    $$("#runs-list .run-logs").forEach(log => { log.open = openLogs.has(log.closest(".run-card").dataset.runId); });
    $("#stat-runs").textContent = runs.length;
    $("#stat-completed").textContent = runs.filter(run => run.status === "completed").length;
    $("#nav-run-count").textContent = runs.length;
    renderOverview();
    renderRecentRuns();
  } catch (error) {
    console.warn("Run list refresh failed", error);
  } finally {
    runListRequestPending = false;
  }
}
setInterval(pollRunList, 2500);
document.addEventListener("visibilitychange", pollRunList);

function renderRuns() {
  const list = state.runs;
  $("#runs-list").classList.toggle("empty-state", !list.length);
  $("#runs-list").innerHTML = list.length ? list.map(run => {
    const cfg = run.config || {}; const ds = state.datasets.find(d => d.id === run.dataset_id);
    const logs = (run.logs || []).slice(-8);
    const logPanel = logs.length ? `<details class="run-logs"><summary>${tr("Log recenti")} (${(run.logs || []).length})</summary><div class="run-log-lines">${logs.map(log => `<div class="log-${esc(log.level)}"><time>${esc(fmtDate(log.at))}</time> ${esc(log.message)}</div>`).join("")}</div></details>` : "";
    const active = ["queued", "running"].includes(run.status);
    const cancelAction = active ? `<button class="button danger" data-cancel-run="${esc(run.id)}">${tr("Interrompi")}</button>` : run.status === "cancelling" ? `<button class="button secondary" disabled>${tr("Arresto…")}</button>` : "";
    const deleteAction = !active && run.status !== "cancelling" ? `<button class="button secondary" data-delete-run="${esc(run.id)}" title="${tr("Elimina run e artefatti")}">${tr("Elimina")}</button>` : "";
    const replication = cfg.preset_metadata ? `<span>Preset: ${esc(cfg.preset_metadata.name)} · replica non verificata</span>` : "";
    return `<article class="run-card" data-run-id="${esc(run.id)}"><div><div class="run-title"><span class="status-pill ${esc(run.status)}">${esc(statusLabel(run.status))}</span><b>Run ${esc(run.id)}</b><small>${esc(fmtDate(run.created_at))}</small></div><div class="run-meta"><span>${tr("Dataset:")} <span data-no-translate>${esc(ds?.name || run.dataset_id)}</span></span>${replication}<span>${(cfg.models || []).map(esc).join(" · ")}</span><span>${(cfg.features || []).length} ${tr("feature")}</span><span>${cfg.preprocessing?.sampling?.rows ? `${countLabel(cfg.preprocessing.sampling.rows, "riga campionata", "righe campionate")}` : tr("coorte completa")}</span><span>${esc(tr(run.stage || ""))}${run.error ? ` · ${esc(run.error)}` : ""}</span></div><div class="progress-track"><i style="width:${Math.max(2, run.progress || 0)}%"></i></div>${logPanel}</div><div class="run-actions"><span class="run-progress-label">${run.progress || 0}%</span>${run.status === "completed" ? `<button class="button secondary" data-open-run="${esc(run.id)}">${tr("Risultati →")}</button>` : ""}${cancelAction}${deleteAction}</div></article>`;
  }).join("") : "Nessuna esecuzione presente.";
  $$ ("[data-open-run]", $("#runs-list")).forEach(el => el.addEventListener("click", () => openRun(el.dataset.openRun)));
  $$ ("[data-cancel-run]", $("#runs-list")).forEach(el => el.addEventListener("click", () => cancelRun(el.dataset.cancelRun)));
  $$ ("[data-delete-run]", $("#runs-list")).forEach(el => el.addEventListener("click", () => deleteRun(el.dataset.deleteRun)));
  window.VERAI18n?.localize?.($("#runs-list"));
}
async function cancelRun(runId) {
  if (!confirm(`${tr("Interrompere l'esecuzione")} ${runId}? ${tr("Il training attivo verrà terminato e gli artefatti parziali rimossi.")}`)) return;
  try {
    const run = await api(`/api/runs/${encodeURIComponent(runId)}/cancel`, {method:"POST"});
    toast(run.status === "cancelling" ? "Arresto richiesto; il worker sta terminando il training." : "Esecuzione annullata.");
    await refreshAll();
  } catch (error) { toast(error.message, true); }
}
async function deleteRun(runId) {
  if (!confirm(`${tr("Eliminare l'esecuzione")} ${runId}, ${tr("i risultati e tutti i suoi artefatti?")}`)) return;
  try {
    await api(`/api/runs/${encodeURIComponent(runId)}`, {method:"DELETE"});
    if (state.activeRun === runId) {
      if (state.pollTimer) clearInterval(state.pollTimer);
      state.pollTimer = null; state.activeRun = null; go("runs");
    }
    await refreshAll(); toast("Run e artefatti eliminati.");
  } catch (error) { toast(error.message, true); }
}
async function refreshActiveRun() {
  const runId = state.activeRun;
  if (!runId || !$("#view-results").classList.contains("active")) return;
  try {
    const run = await api(`/api/runs/${encodeURIComponent(runId)}`);
    if (state.activeRun !== runId || !$("#view-results").classList.contains("active")) return;
    state.activeRunData = run;
    const index = state.runs.findIndex(item => item.id === run.id);
    if (index >= 0) state.runs[index] = run; else state.runs.unshift(run);
    renderRuns(); renderRecentRuns();
    if (run.status === "completed") showResults(run);
    if (run.status === "failed") { showRunError(run); clearInterval(state.pollTimer); state.pollTimer = null; }
    if (run.status === "cancelled") { showRunCancelled(run); }
    if (["completed", "failed", "cancelled"].includes(run.status)) {
      clearInterval(state.pollTimer); state.pollTimer = null;
      $("#stat-completed").textContent = state.runs.filter(r => r.status === "completed").length;
    }
  } catch (error) { console.warn(error); }
}
async function openRun(runId) {
  state.activeRun = runId; go("results");
  const run = await api(`/api/runs/${encodeURIComponent(runId)}`);
  state.activeRunData = run;
  const runIndex = state.runs.findIndex(item => item.id === run.id);
  if (runIndex >= 0) state.runs[runIndex] = run; else state.runs.unshift(run);
  if (run.status === "completed") showResults(run);
  else if (run.status === "failed") showRunError(run);
  else if (run.status === "cancelled") showRunCancelled(run);
  else {
    $("#results-empty").classList.remove("hidden"); $("#results-empty").innerHTML = `<div class="empty-illustration">◷</div><h2>Pipeline in esecuzione</h2><p>${esc(run.stage)} · ${run.progress || 0}% completato. Puoi seguire i passaggi nella pagina Esecuzioni.</p><button class="button secondary" data-goto="runs">Vedi avanzamento</button>`;
    $("#results-content").classList.add("hidden");
    $("#results-empty [data-goto]").addEventListener("click", () => go("runs"));
  }
  if (["queued", "running", "cancelling"].includes(run.status)) startPolling();
}
function showRunError(run) {
  $("#results-empty").classList.remove("hidden"); $("#results-empty").innerHTML = `<div class="empty-illustration">!</div><h2>Esecuzione non completata</h2><p>${esc(run.error || "Errore nella pipeline")}</p><button class="button secondary" data-goto="runs">Apri log e stato</button>`;
  $("#results-content").classList.add("hidden");
  $("#results-empty [data-goto]").addEventListener("click", () => go("runs"));
}
function showRunCancelled(run) {
  $("#results-empty").classList.remove("hidden");
  $("#results-empty").innerHTML = `<div class="empty-illustration">Ⅱ</div><h2>Esecuzione interrotta</h2><p>La run ${esc(run.id)} è stata terminata. Puoi eliminarla dalla pagina Esecuzioni.</p><button class="button secondary" data-goto="runs">Apri le esecuzioni</button>`;
  $("#results-content").classList.add("hidden");
  $("#results-empty [data-goto]").addEventListener("click", () => go("runs"));
}
function artifactUrl(runId, path) { return `/api/runs/${encodeURIComponent(runId)}/artifacts/${path.split("/").map(encodeURIComponent).join("/")}`; }
function showResults(run) {
  const r = run.results || {}; const cohort = r.cohort || {}; const metrics = r.metrics || [];
  $("#results-empty").classList.add("hidden");
  const metricRows = metrics.map(m => `<tr><td>${esc(m.model)}</td><td>${m.landmark === 0 ? "T=0" : `${m.landmark}`}</td><td>${Number(m.n_test).toLocaleString(localeTag())}</td><td>${m.events_test}</td><td class="metric-score">${Number(m.c_index).toFixed(3)}</td><td>${m.bootstrap_mean == null ? "—" : Number(m.bootstrap_mean).toFixed(3)}</td><td>${m.ci_low == null ? "—" : `${Number(m.ci_low).toFixed(3)}–${Number(m.ci_high).toFixed(3)}`}</td></tr>`).join("");
  const best = metrics.length ? Math.max(...metrics.map(m => m.c_index || 0)) : null;
  const importanceEnabled = run.config?.analysis_flags?.feature_importance !== false;
  const shapEnabled = run.config?.analysis_flags?.shap !== false;
  const figures = importanceEnabled
    ? (r.importance || []).map((item, index) => {
        return `<article class="result-panel explanation-panel"><h2>${esc(item.model)} · T=${item.landmark}</h2><p>${esc(item.source)} · i grafici supportano zoom, hover e selezione dalla legenda.</p><div class="plotly-chart importance-chart" data-chart-items="${esc(JSON.stringify(item.features || []))}"></div></article>`;
      }).join("")
    : `<article class="result-panel"><h2>Importanza variabili</h2><p>Calcolo e visualizzazione disattivati nella configurazione di questa esecuzione.</p></article>`;
  const paperShapRows = r.shap_relative_importance || [];
  const paperShapPanel = paperShapRows.length
    ? `<article class="result-panel analytics-panel paper-shap-table-panel"><h2>Toward · Tabella III · Importanza SHAP relativa</h2><p>Media del valore SHAP assoluto sull’intera coorte eleggibile; IC percentile al 95% da bootstrap di riga. Il totale puntuale resta il denominatore per percentuali e limiti, come nello script di riferimento.</p><div id="chart-toward-shap-relative" class="plotly-chart"></div><div class="table-wrap"><table class="metric-table"><thead><tr><th>Feature</th><th>Importanza relativa</th><th>IC 95%</th><th>Media |SHAP|</th><th>N</th><th>Bootstrap</th></tr></thead><tbody>${paperShapRows.map(row => `<tr><td>${esc(row.feature)}</td><td>${Number(row.relative_shap_importance_pct).toFixed(2)}%</td><td>${Number(row.ci_low_pct).toFixed(2)}–${Number(row.ci_high_pct).toFixed(2)}%</td><td>${Number(row.absolute_mean_shap).toPrecision(4)}</td><td>${Number(row.n_cohort).toLocaleString(localeTag())}</td><td>${Number(row.bootstrap_reps)} · seed ${Number(row.bootstrap_seed)}</td></tr>`).join("")}</tbody></table></div></article>`
    : "";
  const downloadableFiles = (r.artifacts || []).filter(a => a.type !== "image");
  const files = downloadableFiles.length
    ? downloadableFiles.map(a => `<a class="artifact-link" href="${artifactUrl(run.id, a.path)}" download><span>${esc(a.name)}</span><span>↓</span></a>`).join("")
    : `<p class="muted">${tr("Nessun file scaricabile per questo run.")}</p>`;
  const possibleLeakage = (run.config?.features || []).filter(feature => /(death.*classification|cause.*death|cause.*mortality|death.*cause)/i.test(feature));
  const leakageNotice = possibleLeakage.length
    ? `<article class="result-panel result-warning"><div class="warning-mark">!</div><div><h2>Verifica possibile target leakage</h2><p>Il C-index massimo è ${best == null ? "—" : best.toFixed(3)} e il modello include feature potenzialmente successive all’esito: <b>${possibleLeakage.map(esc).join(", ")}</b>. Se queste classificazioni sono note solo dopo il decesso, anticipano direttamente l’evento e rendono la performance non utilizzabile come previsione. Escludile e rilancia il run; confronta poi la performance su una coorte o un periodo indipendente.</p></div></article>`
    : "";
  const presetMeta = run.config?.preset_metadata;
  const replicationTitle = presetMeta?.replication_status === "compared_with_deviations"
    ? "Preset del paper · confronto con scostamenti documentati"
    : presetMeta?.replication_status === "replica_verified"
      ? "Preset del paper · replica verificata"
      : "Preset del paper · replica numerica non verificata";
  const replicationNotice = presetMeta
    ? `<article class="result-panel result-warning"><div class="warning-mark">i</div><div><h2>${esc(replicationTitle)}</h2><p>${esc(presetMeta.name)} conserva hash/versione del dataset. ${esc(presetMeta.replication_note || "I risultati di questo run non sono certificati come riproduzione del paper.")} Riferimento documentale: ${esc(presetMeta.replication_report || "report di confronto non indicato")}.</p></div></article>`
    : "";
  $("#results-content").classList.remove("hidden");
  $("#results-content").innerHTML = `<div class="result-header"><div><div class="eyebrow">RISULTATI · RUN ${esc(run.id)}</div><h1 ${r.dataset_name ? "data-no-translate" : ""}>${esc(r.dataset_name || "Analisi survival").replace(/_/g, "_<wbr>")}</h1><p>Completata ${esc(fmtDate(run.updated_at))} · configurazione, metriche e artefatti conservati.</p></div><button class="button secondary" id="back-to-runs">← Esecuzioni</button></div><div class="result-kpis"><div class="result-kpi"><small>Coorte analizzata</small><b>${Number(cohort.n || 0).toLocaleString(localeTag())}</b></div><div class="result-kpi"><small>Eventi</small><b>${Number(cohort.events || 0).toLocaleString(localeTag())}</b></div><div class="result-kpi"><small>Censurati</small><b>${Number(cohort.censored || 0).toLocaleString(localeTag())}</b></div><div class="result-kpi"><small>Miglior C-index test</small><b>${best == null ? "—" : best.toFixed(3)}</b></div></div>${leakageNotice}${replicationNotice}<div class="result-split"><article class="result-panel"><h2>Modelli e discriminazione</h2><p>C-index sul test set, media e IC percentile bootstrap al 95%. Survival SVM fornisce uno score di rischio, senza probabilità survival.</p><div class="table-wrap"><table class="metric-table"><thead><tr><th>Modello</th><th>Landmark</th><th>N test</th><th>Eventi</th><th>C-index</th><th>Media bootstrap</th><th>IC 95%</th></tr></thead><tbody>${metricRows}</tbody></table></div>${r.bootstrap_distributions?.length ? `<h3>Distribuzioni bootstrap del C-index</h3><div id="chart-bootstrap-cindex" class="plotly-chart"></div>` : ""}</article><article class="result-panel"><h2>Profilo coorte</h2><p>Riepilogo degli esiti e della durata osservata.</p><div class="summary-list"><div class="summary-item"><span>Variabile durata</span><b>${esc(cohort.time_column)}</b></div><div class="summary-item"><span>Variabile evento</span><b>${esc(cohort.event_column)}</b></div><div class="summary-item"><span>Unità durata</span><b>${esc(cohort.time_unit || run.config?.time_unit || "unità temporali")}</b></div><div class="summary-item"><span>Proporzione evento</span><b>${(100*(cohort.event_rate||0)).toFixed(1)}%</b></div><div class="summary-item"><span>Mediana durata</span><b>${Number(cohort.duration_median||0).toLocaleString(localeTag(),{maximumFractionDigits:1})}</b></div></div></article></div><div class="result-split">${figures || `<article class="result-panel"><h2>Importanza variabili</h2><p>Non disponibile per i modelli o le dipendenze selezionate.</p></article>`}<article class="result-panel"><h2>Esporta risultati</h2><p>Metriche, profilo, modelli e artefatti generati da questo run.</p><div class="artifact-list">${files}</div></article></div>${paperShapPanel}<article class="result-panel" style="margin-top:13px"><h2>Configurazione riproducibile</h2><p>Opzioni usate per questa esecuzione.</p><pre class="config-json">${esc(JSON.stringify(run.config, null, 2))}</pre></article>`;
  const profilePanel = $$("#results-content .result-panel").find(panel => $("h2", panel)?.textContent === "Profilo coorte");
  if (profilePanel) {
    const displayMetrics = new Set(cohort.display_metrics || ["events", "censored", "event_rate", "duration_median"]);
    const precision = Math.max(0, Math.min(6, Number(cohort.precision ?? 1)));
    const rows = [["Variabile durata", cohort.time_column], ["Variabile evento", cohort.event_column],
      ["Unità durata", cohort.time_unit || run.config?.time_unit || "unità temporali"]];
    if (displayMetrics.has("events")) rows.push(["Eventi", Number(cohort.events || 0).toLocaleString(localeTag())]);
    if (displayMetrics.has("censored")) rows.push(["Censurati", Number(cohort.censored || 0).toLocaleString(localeTag())]);
    if (displayMetrics.has("event_rate")) rows.push(["Proporzione evento", `${(100 * (cohort.event_rate || 0)).toFixed(precision)}%`]);
    if (displayMetrics.has("duration_median")) rows.push(["Mediana durata", Number(cohort.duration_median || 0).toLocaleString(localeTag(), {maximumFractionDigits: precision})]);
    $(".summary-list", profilePanel).innerHTML = rows.map(([label, value]) => `<div class="summary-item"><span>${esc(label)}</span><b>${esc(value ?? "—")}</b></div>`).join("");
    const kpis = $$("#results-content .result-kpi");
    if (kpis[1]) kpis[1].classList.toggle("hidden", !displayMetrics.has("events"));
    if (kpis[2]) kpis[2].classList.toggle("hidden", !displayMetrics.has("censored"));
  }
  if (r.shap?.length && shapEnabled) {
    const shapPanels = r.shap.map((item, index) => {
      return `<article class="result-panel analytics-panel shap-analysis-panel"><h2>SHAP · ${esc(item.model)} · T=${item.landmark}</h2><p>Usa la vista interattiva per esplorare l’importanza e la dipendenza delle variabili. I grafici supportano zoom, hover e selezione dalla legenda.</p><div class="shap-widget" data-landmark="${Number(item.landmark)}"><h3>Beeswarm e dipendenza</h3><div class="plotly-chart shap-beeswarm-chart" id="shap-beeswarm-${index}"></div><div class="shap-controls"><label>Variabile<select class="shap-feature"><option value="">Caricamento variabili…</option></select></label><label>Colore<select class="shap-color"><option value="">Nessuna</option></select></label><button class="button secondary shap-update">Aggiorna SHAP</button></div><div class="plotly-chart shap-chart" id="shap-chart-${index}"></div><p class="shap-status" aria-live="polite">Seleziona una feature e, facoltativamente, una variabile colore.</p></div></article>`;
    }).join("");
    const configPanel = $("#results-content .config-json")?.closest(".result-panel");
    const holder = document.createElement("div"); holder.innerHTML = shapPanels;
    Array.from(holder.children).forEach(panel => $("#results-content").insertBefore(panel, configPanel || null));
  }
  if (r.brier?.length) {
    const rows = r.brier.map(item => `<tr><td>${esc(item.model)}</td><td>T=${item.landmark}</td><td>${Number(item.horizon).toLocaleString(localeTag())}</td><td>${Number(item.brier_score).toFixed(4)}</td><td>${Number(item.n_test).toLocaleString(localeTag())}</td></tr>`).join("");
    const integratedRows = (r.integrated_brier || []).map(item => `<tr><td>${esc(item.model)}</td><td>T=${item.landmark}</td><td>${Number(item.horizon_min).toLocaleString(localeTag())}–${Number(item.horizon_max).toLocaleString(localeTag())}</td><td>${Number(item.integrated_brier_score).toFixed(4)}</td><td>${Number(item.n_test).toLocaleString(localeTag())}</td></tr>`).join("");
    const hasIsotonicCalibration = (r.calibration || []).some(item => item.calibration_series === "isotonic_train_ipcw");
    const calibrationDescription = hasIsotonicCalibration
      ? "Il Brier score usa pesi IPCW. Per Mortality T=0 a 5 anni, l'isotonic calibrator è stimato solo sui dati di training, con pesi per censura; il test set viene usato per la valutazione e l'osservato è stimato via Kaplan–Meier."
      : "Il Brier score usa pesi IPCW; l'Integrated Brier riassume l'errore probabilistico sui soli orizzonti validi. La calibrazione osservata è stimata con Kaplan–Meier nei gruppi di rischio.";
    const distributionChart = hasIsotonicCalibration && r.calibration_distributions?.length
      ? `<div><h3>Distribuzione del rischio · prima/dopo</h3><div id="chart-isotonic-distribution" class="plotly-chart"></div></div>` : "";
    const calibrationRows = r.calibration || [];
    const calibrationModels = [...new Set(calibrationRows.map(item => item.model))].sort();
    const calibrationLandmarks = [...new Set(calibrationRows.map(item => Number(item.landmark)))].sort((a, b) => a - b);
    const calibrationHorizon = [...new Set(calibrationRows.filter(item => Number(item.landmark) === 0).map(item => Number(item.horizon)))].sort((a, b) => a - b).at(-1)
      ?? [...new Set(calibrationRows.map(item => Number(item.horizon)))].sort((a, b) => a - b).at(-1);
    const optionList = values => values.map(value => `<option value="${esc(value)}">${esc(value)}</option>`).join("");
    const panel = document.createElement("article"); panel.className = "result-panel analytics-panel";
    panel.innerHTML = `<h2>Brier score e calibrazione</h2><p>${calibrationDescription}</p>${integratedRows ? `<div class="table-wrap"><table class="metric-table"><thead><tr><th>Modello</th><th>Landmark</th><th>Intervallo</th><th>Integrated Brier ↓</th><th>N test</th></tr></thead><tbody>${integratedRows}</tbody></table></div>` : ""}<div class="plot-grid"><div><h3>Errore Brier per orizzonte</h3><div id="chart-brier" class="plotly-chart"></div></div><div><h3>Calibrazione osservata / predetta</h3><p class="muted">Riduci le serie con i filtri per leggere meglio curve e legenda.</p><div class="calibration-controls"><label>Modello<select id="calibration-model"><option value="all">Tutti i modelli</option>${optionList(calibrationModels)}</select></label><label>Landmark<select id="calibration-landmark">${optionList(calibrationLandmarks)}</select></label><label>Orizzonte<select id="calibration-horizon">${optionList([...new Set(calibrationRows.map(item => Number(item.horizon)))].sort((a, b) => a - b))}</select></label><label>Serie<select id="calibration-series"><option value="raw">Raw</option><option value="isotonic_train_ipcw">Isotonic</option><option value="both">Raw + isotonic</option></select></label></div><div id="chart-calibration" class="plotly-chart"></div></div>${distributionChart}</div><div class="table-wrap"><table class="metric-table"><thead><tr><th>Modello</th><th>Landmark</th><th>Orizzonte</th><th>Brier ↓</th><th>N test</th></tr></thead><tbody>${rows}</tbody></table></div>`;
    if (calibrationLandmarks.length) $("#calibration-landmark", panel).value = String(calibrationLandmarks.includes(0) ? 0 : calibrationLandmarks[0]);
    if (calibrationHorizon != null) $("#calibration-horizon", panel).value = String(calibrationHorizon);
    const configPanel = $("#results-content .config-json")?.closest(".result-panel");
    $("#results-content").insertBefore(panel, configPanel || null);
  }
  if (r.model_comparisons?.length) {
    const rows = r.model_comparisons.map(item => {
      const evidence = item.significance_method === "paper_percentile_ci_excludes_zero"
        ? (item.significant_by_ci ? "IC 95% esclude 0" : "IC 95% include 0")
        : item.significance_method ? "IC descrittivo" : `p bootstrap ${Number(item.bootstrap_p_value).toFixed(3)}`;
      return `<tr><td>${esc(item.model_a)} − ${esc(item.model_b)}</td><td>T=${item.landmark}</td><td>${Number(item.delta_c_index).toFixed(3)}</td><td>${Number(item.ci_low).toFixed(3)}–${Number(item.ci_high).toFixed(3)}</td><td>${esc(evidence)}</td><td>${Number(item.bootstrap_valid).toLocaleString(localeTag())}</td></tr>`;
    }).join("");
    const towardPaperPair = r.model_comparisons.find(item => item.method === "toward_source_bootstrap"
      && item.significance_method === "paper_percentile_ci_excludes_zero" && item.bootstrap_differences?.length);
    const towardPaperFigure = towardPaperPair
      ? `<section class="paper-bootstrap-figure"><h3>Fig. 2 · XGBoost − Cox</h3><p>Distribuzione dei ${towardPaperPair.bootstrap_valid} bootstrap appaiati. Il riferimento considera la superiorità supportata quando l’IC percentile al 95% non include zero. Media bootstrap Δ ${Number(towardPaperPair.bootstrap_mean_delta_c_index).toFixed(3)} · IC ${Number(towardPaperPair.ci_low).toFixed(3)}–${Number(towardPaperPair.ci_high).toFixed(3)}.</p><div id="chart-toward-bootstrap-difference" class="plotly-chart"></div></section>`
      : "";
    const panel = document.createElement("article"); panel.className = "result-panel analytics-panel";
    panel.innerHTML = `<h2>Confronto appaiato dei modelli</h2><p>Δ positivo indica un C-index più alto per il primo modello. Metodo e decisione statistica sono indicati per confronto.</p>${towardPaperFigure}<div id="chart-comparisons" class="plotly-chart"></div><div class="table-wrap"><table class="metric-table"><thead><tr><th>Confronto</th><th>Landmark</th><th>Δ C-index</th><th>IC 95%</th><th>Evidenza</th><th>Campioni validi</th></tr></thead><tbody>${rows}</tbody></table></div>`;
    const configPanel = $("#results-content .config-json")?.closest(".result-panel");
    $("#results-content").insertBefore(panel, configPanel || null);
  }
  if (r.time_dependent_auc?.length) {
    const rows = r.time_dependent_auc.map(item => `<tr><td>${esc(item.model)}</td><td>T=${item.landmark}</td><td>${Number(item.horizon).toLocaleString(localeTag())}</td><td>${Number(item.auc).toFixed(3)}</td><td>${Number(item.mean_auc).toFixed(3)}</td><td>${Number(item.n_test).toLocaleString(localeTag())}</td></tr>`).join("");
    const panel = document.createElement("article"); panel.className = "result-panel analytics-panel";
    panel.innerHTML = `<h2>AUC time-dependent</h2><p>AUC cumulativa con pesi per censura: misura la capacità di ordinare casi e controlli entro ciascun orizzonte. Non valuta la calibrazione assoluta.</p><div id="chart-auc" class="plotly-chart"></div><div class="table-wrap"><table class="metric-table"><thead><tr><th>Modello</th><th>Landmark</th><th>Orizzonte</th><th>AUC</th><th>Media AUC</th><th>N test</th></tr></thead><tbody>${rows}</tbody></table></div>`;
    const configPanel = $("#results-content .config-json")?.closest(".result-panel");
    $("#results-content").insertBefore(panel, configPanel || null);
  }
  if (r.dose_response?.length) {
    const rows = r.dose_response.map(item => `<tr><td>${esc(item.model)}</td><td>T=${item.landmark}</td><td>${esc(item.feature)}</td><td>${esc(item.exposure_bin)}</td><td>${Number(item.exposure_mean).toFixed(3)}</td><td>${item.n}</td><td>${item.events}</td><td>${(100 * item.predicted_risk).toFixed(1)}%</td><td>${(100 * item.observed_risk_km).toFixed(1)}%</td></tr>`).join("");
    const panel = document.createElement("article"); panel.className = "result-panel analytics-panel";
    const unique = key => [...new Set(r.dose_response.map(item => String(item[key])))];
    const select = (id, label, values) => `<label>${label}<select id="${id}">${values.map(value => `<option value="${esc(value)}">${esc(value)}</option>`).join("")}</select></label>`;
    panel.innerHTML = `<h2>Dose-response descrittiva</h2><p>Quantili dell’esposizione nel test set e rischio KM/predetto all’orizzonte. La selezione permette di cambiare feature senza rilanciare il training; l’andamento resta descrittivo e non stima un effetto causale.</p><div class="synergy-controls">${select("dose-model", "Modello", unique("model"))}${select("dose-landmark", "Landmark", unique("landmark"))}${select("dose-feature", "Esposizione", unique("feature"))}</div><div id="chart-dose-response" class="plotly-chart"></div><div class="table-wrap"><table class="metric-table"><thead><tr><th>Modello</th><th>Landmark</th><th>Esposizione</th><th>Quantile</th><th>Media esposizione</th><th>N</th><th>Eventi</th><th>Predetto</th><th>Osservato KM</th></tr></thead><tbody>${rows}</tbody></table></div>`;
    const configPanel = $("#results-content .config-json")?.closest(".result-panel");
    $("#results-content").insertBefore(panel, configPanel || null);
  }
  if (r.clinical_synergy?.length) {
    const synergy = r.clinical_synergy;
    const unique = key => [...new Set(synergy.map(item => String(item[key])))];
    const select = (id, label, values) => `<label>${label}<select id="${id}">${values.map(value => `<option value="${esc(value)}">${esc(value)}</option>`).join("")}</select></label>`;
    const csv = (r.artifacts || []).find(item => item.path === "clinical_synergy.csv");
    const panel = document.createElement("article"); panel.className = "result-panel analytics-panel";
    panel.innerHTML = `<h2>Matrice esposizione × profilo clinico o SES</h2><p>Rischio medio predetto nei gruppi del test set; ogni cella mostra numerosità ed eventi osservati. Le variabili continue sono riassunte per tertili. Le celle non stimabili restano vuote. È un confronto descrittivo, non una misura di sinergia causale.</p><div class="synergy-controls">${select("synergy-model", "Modello", unique("model"))}${select("synergy-landmark", "Landmark", unique("landmark"))}${select("synergy-exposure", "Esposizione", unique("exposure"))}${select("synergy-clinical", "Profilo / SES", unique("clinical_feature"))}</div><div id="chart-clinical-synergy" class="plotly-chart"></div>${csv ? `<a class="artifact-link" href="${artifactUrl(run.id, csv.path)}" download>Scarica dati della matrice ↓</a>` : ""}`;
    const configPanel = $("#results-content .config-json")?.closest(".result-panel");
    $("#results-content").insertBefore(panel, configPanel || null);
  }
  if (r.joint_exposure_cells?.length) {
    const associations = r.joint_exposure_associations || [];
    const exposures = [...new Set(associations.flatMap(item => [item.exposure_x, item.exposure_y]))].sort((a, b) => a.localeCompare(b, "it", {numeric: true}));
    const unique = key => [...new Set(r.joint_exposure_cells.map(item => String(item[key])))];
    const select = (id, label, values) => `<label>${label}<select id="${id}">${values.map(value => `<option value="${esc(value)}">${esc(value)}</option>`).join("")}</select></label>`;
    const associationsCsv = (r.artifacts || []).find(item => item.path === "joint_exposure_associations.csv");
    const cellsCsv = (r.artifacts || []).find(item => item.path === "joint_exposure_cells.csv");
    const pointsCsv = (r.artifacts || []).find(item => item.path === "joint_exposure_points_sample.csv");
    const hasPooledGroup = r.joint_exposure_cells.some(item => item.group_scope === "all");
    const groupNames = unique("group").filter(value => !(hasPooledGroup && value === "Tutti i gruppi"));
    const groupOptions = [
      ...(hasPooledGroup ? [{value: "all", label: "Tutti i gruppi"}] : []),
      ...groupNames.map(value => ({value: `subgroup::${value}`, label: value}))
    ];
    const selectOptions = (id, label, values) => `<label>${label}<select id="${id}">${values.map(item => typeof item === "object" ? `<option value="${esc(item.value)}">${esc(item.label)}</option>` : `<option value="${esc(item)}">${esc(item)}</option>`).join("")}</select></label>`;
    const panel = document.createElement("article"); panel.className = "result-panel analytics-panel joint-exposure-panel";
    const minRows = Number(run.config?.analysis_instances?.joint_exposure_analysis?.min_rows ?? 15);
    panel.innerHTML = `<h2>Esposizioni congiunte</h2><p>Il grafico a dispersione mostra i dati osservati e Spearman; la heatmap riporta il rischio medio previsto per quantili delle due esposizioni. Il rischio Kaplan–Meier compare solo con campione ed eventi sufficienti. Sono analisi descrittive/predittive, non causali: verifica unità e significato delle colonne.</p><div class="synergy-controls">${select("joint-exposure-model", "Modello", unique("model"))}${select("joint-exposure-landmark", "Landmark", unique("landmark"))}${select("joint-exposure-x", "Esposizione asse X", exposures)}${select("joint-exposure-y", "Esposizione asse Y", exposures)}${selectOptions("joint-exposure-group", "Coorte / sottogruppo", groupOptions)}</div><p id="joint-exposure-summary" class="muted"></p><div class="plot-grid"><div><h3>Distribuzione osservata · colore = rischio previsto</h3><div id="chart-joint-exposure-scatter" class="plotly-chart"></div></div><div><h3>Rischio previsto per quantili</h3><div id="chart-joint-exposure-risk" class="plotly-chart"></div></div></div><div class="artifact-list">${associationsCsv ? `<a class="artifact-link" href="${artifactUrl(run.id, associationsCsv.path)}" download>Associazioni osservate CSV ↓</a>` : ""}${cellsCsv ? `<a class="artifact-link" href="${artifactUrl(run.id, cellsCsv.path)}" download>Celle congiunte e rischio CSV ↓</a>` : ""}${pointsCsv ? `<a class="artifact-link" href="${artifactUrl(run.id, pointsCsv.path)}" download>Campione grafico CSV ↓</a>` : ""}</div>`;
    const configPanel = $("#results-content .config-json")?.closest(".result-panel");
    $("#results-content").insertBefore(panel, configPanel || null);
  }
  if (r.partial_dependence?.length) {
    const pdp = r.partial_dependence;
    const unique = key => [...new Set(pdp.map(item => String(item[key])))];
    const select = (id, label, values) => `<label>${label}<select id="${id}">${values.map(value => `<option value="${esc(value)}">${esc(value)}</option>`).join("")}</select></label>`;
    const csv = (r.artifacts || []).find(item => item.path === "partial_dependence.csv");
    const panel = document.createElement("article"); panel.className = "result-panel analytics-panel";
    panel.innerHTML = `<h2>Dipendenza parziale per esposizione e profilo</h2><p>Varia una feature sui valori osservati e calcola la media delle predizioni nel sottogruppo. È una descrizione del modello e può includere combinazioni marginali poco frequenti.</p><div class="synergy-controls">${select("pdp-model", "Modello", unique("model"))}${select("pdp-landmark", "Landmark", unique("landmark"))}${select("pdp-exposure", "Esposizione", unique("exposure"))}${select("pdp-modifier", "Modificatore", unique("modifier"))}</div><div id="chart-partial-dependence" class="plotly-chart"></div>${csv ? `<a class="artifact-link" href="${artifactUrl(run.id, csv.path)}" download>Scarica dati PDP ↓</a>` : ""}`;
    const configPanel = $("#results-content .config-json")?.closest(".result-panel");
    $("#results-content").insertBefore(panel, configPanel || null);
  }
  if (r.shap_by_group?.length) {
    const shapRows = r.shap_by_group;
    const unique = key => [...new Set(shapRows.map(item => String(item[key])))];
    const select = (id, label, values) => `<label>${label}<select id="${id}">${values.map(value => `<option value="${esc(value)}">${esc(value)}</option>`).join("")}</select></label>`;
    const csv = (r.artifacts || []).find(item => item.path === "shap_by_group.csv");
    const panel = document.createElement("article"); panel.className = "result-panel analytics-panel";
    panel.innerHTML = `<h2>SHAP per gruppo</h2><p>Importanza media assoluta del contributo SHAP nelle categorie selezionate. Il confronto è descrittivo e dipende dalla numerosità di ogni gruppo.</p><div class="synergy-controls">${select("shap-group-model", "Modello", unique("model"))}${select("shap-group-landmark", "Landmark", unique("landmark"))}</div><div id="chart-shap-by-group" class="plotly-chart"></div>${csv ? `<a class="artifact-link" href="${artifactUrl(run.id, csv.path)}" download>Scarica dati SHAP per gruppo ↓</a>` : ""}`;
    const configPanel = $("#results-content .config-json")?.closest(".result-panel");
    $("#results-content").insertBefore(panel, configPanel || null);
  }
  if (r.multidimensional_profile?.length) {
    const profile = r.multidimensional_profile;
    const unique = key => [...new Set(profile.map(item => String(item[key])))];
    const select = (id, label, values) => `<label>${label}<select id="${id}">${values.map(value => `<option value="${esc(value)}">${esc(value)}</option>`).join("")}</select></label>`;
    const csv = (r.artifacts || []).find(item => item.path === "multidimensional_profile.csv");
    const panel = document.createElement("article"); panel.className = "result-panel analytics-panel";
    panel.innerHTML = `<h2>Profilo multidimensionale</h2><p>Medie standardizzate delle feature numeriche selezionate, confrontate tra terzili di rischio previsto sul test set. Lo zero rappresenta la media dell’intero test set.</p><div class="synergy-controls">${select("profile-model", "Modello", unique("model"))}${select("profile-landmark", "Landmark", unique("landmark"))}</div><div id="chart-multidimensional-profile" class="plotly-chart"></div>${csv ? `<a class="artifact-link" href="${artifactUrl(run.id, csv.path)}" download>Scarica dati profilo ↓</a>` : ""}`;
    const configPanel = $("#results-content .config-json")?.closest(".result-panel");
    $("#results-content").insertBefore(panel, configPanel || null);
  }
  if (r.psm?.length) {
    const item = r.psm[0];
    const row = `<tr><td>${esc(item.treatment_column)} = ${esc(item.treated_value)}</td><td>${esc(item.control_value)}</td><td>${Number(item.pairs).toLocaleString(localeTag())}</td><td>${(100 * item.treated_risk_km).toFixed(2)}%</td><td>${(100 * item.control_risk_km).toFixed(2)}%</td><td>${(100 * item.risk_difference).toFixed(2)} pp</td><td>${(100 * item.risk_difference_ci_low).toFixed(2)}–${(100 * item.risk_difference_ci_high).toFixed(2)} pp</td><td>${Number(item.max_abs_smd_before).toFixed(3)} → ${Number(item.max_abs_smd_after).toFixed(3)}</td></tr>`;
    const panel = document.createElement("article"); panel.className = "result-panel analytics-panel";
    const balanceNote = item.balance_reference_met
      ? "Il riferimento descrittivo |SMD| max < 0,1 è rispettato dopo matching."
      : "Attenzione: resta sbilanciamento dopo matching (|SMD| max ≥ 0,1); non interpretare il contrasto senza rivedere caliper/confondenti.";
    panel.innerHTML = `<h2>Propensity score matching</h2><p>Matching 1:1 sul logit del propensity score. Il confronto è associativo nella coorte appaiata: non corregge confondimento non misurato e non va interpretato causalmente senza ipotesi e disegno adeguati. ${balanceNote}</p><div id="chart-psm" class="plotly-chart"></div><div class="table-wrap"><table class="metric-table"><thead><tr><th>Trattati</th><th>Controlli</th><th>Coppie</th><th>Rischio KM trattati</th><th>Rischio KM controlli</th><th>Δ rischio</th><th>IC bootstrap 95%</th><th>|SMD| max pre → post</th></tr></thead><tbody>${row}</tbody></table></div><p>Confondenti: ${item.confounders.map(esc).join(", ")}. Orizzonte: ${Number(item.horizon).toLocaleString(localeTag())} unità.</p>`;
    const configPanel = $("#results-content .config-json")?.closest(".result-panel");
    $("#results-content").insertBefore(panel, configPanel || null);
  }
  if (r.spatial_maps?.length) {
    const cards = r.spatial_maps.map((item, index) => `<article class="map-card"><div class="map-card-head"><div><h3>${esc(item.model)} · T=${item.landmark}</h3><p>${Number(item.n_coordinates).toLocaleString(localeTag())} ${tr("coordinate")} · ${tr("Orizzonte")} ${Number(item.horizon_absolute).toLocaleString(localeTag())}</p></div><div class="map-actions"><label class="map-variable">${tr("Variabile")}<select><option value="risk">${tr("Rischio predetto")}</option></select></label><label class="map-resolution">${tr("Griglia")}<select><option value="500">500 m</option><option value="1000">1 km</option><option value="5000">5 km</option></select></label><label class="map-min-n">${tr("N min")}<select><option value="1">≥ 1</option><option value="5">≥ 5</option><option value="10">≥ 10</option><option value="20">≥ 20</option><option value="50">≥ 50</option></select></label><a class="artifact-link map-download" href="${artifactUrl(run.id, item.table)}" download>CSV ↓</a></div></div><div class="leaflet-map" data-map-index="${index}" aria-label="${tr("Mappa interattiva con rischio, RAP e SHAP se disponibili")}"></div><div class="map-status" aria-live="polite">${tr("Aggregazione delle coordinate e caricamento celle…")}</div></article>`).join("");
    const panel = document.createElement("article"); panel.className = "result-panel analytics-panel";
    const datasetLabel = String(r.dataset_name || run.dataset?.name || "");
    const syntheticMapNotice = /synthetic|sintetic/i.test(datasetLabel)
      ? `<div class="map-data-notice"><strong>Coordinate sintetiche di test.</strong> La mappa verifica il rendering e non rappresenta una località reale né un risultato geografico del paper.</div>` : "";
    panel.innerHTML = `<h2>Mappa territoriale</h2><p>${esc(tr("OpenStreetMap basemap with a selectable aggregation grid. I layer disponibili includono rischio predetto, esposizioni, SES e, se configurati, RAP del Cox (anni equivalenti rispetto alla mediana del train) e contributi SHAP medi di XGBoost. RAP e SHAP descrivono il modello, non effetti causali; il tooltip indica quante osservazioni contribuiscono al layer nella cella. I contorni viola indicano le celle sopra il quantile hotspot configurato. Per dati proiettati il CRS viene convertito in WGS84."))}</p>${syntheticMapNotice}<div class="map-list">${cards}</div>`;
    const configPanel = $("#results-content .config-json")?.closest(".result-panel");
    $("#results-content").insertBefore(panel, configPanel || null);
  }
  if (r.subgroups?.length || r.kaplan_meier_curves?.length) {
    const rows = r.subgroups.map(item => `<tr><td>${esc(item.model)}</td><td>T=${item.landmark}</td><td>${esc(item.group_column)}</td><td>${esc(item.group)}</td><td>${Number(item.n).toLocaleString(localeTag())}</td><td>${item.events}</td><td>${(100 * item.predicted_risk).toFixed(1)}%</td><td>${(100 * item.observed_risk_km).toFixed(1)}%</td><td>${item.c_index == null ? "—" : Number(item.c_index).toFixed(3)}</td></tr>`).join("");
    const kmCurves = r.kaplan_meier_curves || [];
    const kmLandmarks = [...new Set(kmCurves.map(item => Number(item.landmark)))].sort((a, b) => a - b);
    const kmBlock = kmCurves.length ? `<div class="km-explorer"><div class="km-controls"><label>Landmark<select id="km-landmark">${kmLandmarks.map(value => `<option value="${value}">${value === 0 ? "Baseline · T=0" : `T=${value}`}</option>`).join("")}</select></label><span>Curve Kaplan–Meier sul test set</span></div><div id="chart-km-groups" class="plotly-chart"></div><h3>Soggetti a rischio</h3><div class="table-wrap"><table class="metric-table"><thead><tr><th>Gruppo</th><th>Tempo</th><th>N a rischio</th><th>Eventi osservati</th><th>N iniziale</th></tr></thead><tbody id="km-risk-rows"></tbody></table></div></div>` : "";
    const incidentBlock = r.subgroups?.length ? `<div class="km-explorer"><div class="km-controls"><div class="incident-controls"><label>Modello<select id="incident-model">${[...new Set(r.subgroups.map(item => item.model))].map(value => `<option>${esc(value)}</option>`).join("")}</select></label><label>Gruppo<select id="incident-group">${[...new Set(r.subgroups.map(item => item.group_column))].map(value => `<option>${esc(value)}</option>`).join("")}</select></label><label>Valore<select id="incident-metric"><option value="observed_risk_km">Rischio osservato KM</option><option value="predicted_risk">Rischio medio predetto</option></select></label></div><span>Confronto per landmark sul test set</span></div><div id="chart-incident-risk" class="plotly-chart"></div></div>` : "";
    const panel = document.createElement("article"); panel.className = "result-panel analytics-panel";
    panel.innerHTML = `<h2>Profilo di rischio per sottogruppi</h2><p>Stime descrittive sul test set: rischio Kaplan–Meier osservato e rischio medio predetto all'orizzonte selezionato.</p>${kmBlock}${incidentBlock}<div class="table-wrap"><table class="metric-table"><thead><tr><th>Modello</th><th>Landmark</th><th>Gruppo</th><th>Livello</th><th>N</th><th>Eventi</th><th>Predetto</th><th>Osservato KM</th><th>C-index</th></tr></thead><tbody>${rows}</tbody></table></div>`;
    const configPanel = $("#results-content .config-json")?.closest(".result-panel");
    $("#results-content").insertBefore(panel, configPanel || null);
  }
  if (r.scenarios?.length) {
    const rows = r.scenarios.map(item => `<tr><td>${esc(item.model)}</td><td>T=${item.landmark}</td><td>${esc(item.scenario)}${item.plausible_min != null ? `<small class="scenario-limit-note">Valore medio applicato ${Number(item.scenario_value_mean).toLocaleString(localeTag(), {maximumFractionDigits:3})} · limiti ${Number(item.plausible_min).toLocaleString(localeTag())}–${Number(item.plausible_max).toLocaleString(localeTag())}</small>` : ""}</td><td>${Number(item.horizon_absolute).toLocaleString(localeTag())}</td><td>${(100 * item.current_risk_mean).toFixed(2)}%</td><td>${(100 * item.scenario_risk_mean).toFixed(2)}%</td><td>${(100 * item.risk_difference).toFixed(2)} pp</td><td>${(100 * item.risk_difference_ci_low).toFixed(2)}–${(100 * item.risk_difference_ci_high).toFixed(2)} pp</td></tr>`).join("");
    const panel = document.createElement("article"); panel.className = "result-panel analytics-panel";
    panel.innerHTML = `<h2>Scenari predittivi di esposizione</h2><p>Confronto controfattuale nelle feature del modello, non una stima causale né dell'effetto di un intervento.</p><div id="chart-scenarios" class="plotly-chart"></div><div class="table-wrap"><table class="metric-table"><thead><tr><th>Modello</th><th>Landmark</th><th>Scenario</th><th>Orizzonte assoluto</th><th>Attuale</th><th>Scenario</th><th>Δ rischio</th><th>IC 95% appaiato</th></tr></thead><tbody>${rows}</tbody></table></div>`;
    const configPanel = $("#results-content .config-json")?.closest(".result-panel");
    $("#results-content").insertBefore(panel, configPanel || null);
  }
  if (r.rap?.length) {
    const rows = r.rap.map(item => `<tr><td>${esc(item.exposure)}</td><td>T=${item.landmark}</td><td>${Number(item.exposure_increment).toLocaleString(localeTag())}</td><td>${Number(item.risk_advancement_period).toFixed(2)}</td></tr>`).join("");
    const panel = document.createElement("article"); panel.className = "result-panel analytics-panel";
    panel.innerHTML = `<h2>Risk Advancement Period</h2><p>Anni equivalenti d'età per l'incremento di esposizione indicato, stimati dai coefficienti Cox. Interpretazione associativa sotto l'ipotesi PH.</p><div id="chart-rap" class="plotly-chart"></div><div class="table-wrap"><table class="metric-table"><thead><tr><th>Esposizione</th><th>Landmark</th><th>Incremento esposizione</th><th>Anni equivalenti</th></tr></thead><tbody>${rows}</tbody></table></div>`;
    const configPanel = $("#results-content .config-json")?.closest(".result-panel");
    $("#results-content").insertBefore(panel, configPanel || null);
  }
  if (r.cox_hazard_ratios?.length) {
    const ciMethod = r.cox_hazard_ratios[0].ci_method || "Bootstrap percentile 95%";
    const pMethod = r.cox_hazard_ratios[0].p_value_method || "Bootstrap two-sided";
    const pLabel = pMethod.toLowerCase().includes("wald") ? "p Wald" : "p bootstrap";
    const rows = r.cox_hazard_ratios.map(item => {
      const pValue = item.p_value ?? item.bootstrap_p_value;
      const pText = Number.isFinite(Number(pValue)) ? Number(pValue).toPrecision(3) : "n/d";
      return `<tr><td>${esc(item.feature)}</td><td>T=${item.landmark}</td><td>${Number(item.hazard_ratio).toFixed(3)}</td><td>${Number(item.hr_ci_low).toFixed(3)}–${Number(item.hr_ci_high).toFixed(3)}</td><td>${pText}</td></tr>`;
    }).join("");
    const panel = document.createElement("article"); panel.className = "result-panel analytics-panel";
    panel.innerHTML = `<h2>Hazard ratio Cox PH</h2><p>${esc(ciMethod)}; p-value ${esc(pMethod)}. HR per unità delle feature usate dal modello. La linea verticale indica HR=1.</p><div id="chart-cox-hr" class="plotly-chart"></div><div class="table-wrap"><table class="metric-table"><thead><tr><th>Feature</th><th>Landmark</th><th>HR</th><th>IC ${esc(ciMethod)}</th><th>${esc(pLabel)}</th></tr></thead><tbody>${rows}</tbody></table></div>`;
    const configPanel = $("#results-content .config-json")?.closest(".result-panel");
    $("#results-content").insertBefore(panel, configPanel || null);
  }
  const correlation = (r.artifacts || []).find(item => item.path === "feature_correlations.png");
  if (r.correlations?.columns?.length || correlation) {
    const panel = document.createElement("article"); panel.className = "result-panel analytics-panel";
    const methodOptions = r.correlations?.spearman ? `<option value="pearson">Pearson · lineare</option><option value="spearman">Spearman · ranghi</option>` : `<option value="pearson">Pearson · lineare</option>`;
    const corrFiles = (r.artifacts || []).filter(item => /^feature_correlations.*\.csv$/.test(item.path))
      .map(item => `<a class="artifact-link" href="${artifactUrl(run.id, item.path)}" download>${esc(item.name)} ↓</a>`).join("");
    panel.innerHTML = `<h2>Correlazioni tra feature numeriche</h2><p>Le correlazioni descrivono associazioni lineari (Pearson) o monotone (Spearman). Il numero di coppie valide nel tooltip varia in presenza di dati mancanti; questi controlli cambiano solo la vista del run salvato.</p><div class="correlation-controls"><label>Metodo<select id="correlation-method">${methodOptions}</select></label><label>Forma<select id="correlation-shape"><option value="full">Completa</option><option value="lower">Triangolo inferiore</option><option value="upper">Triangolo superiore</option></select></label><label>Soglia |r|<input id="correlation-threshold" type="number" min="0" max="1" step="0.05"></label><label class="checkline"><input id="correlation-diagonal" type="checkbox"><span>Diagonale</span></label><label class="checkline"><input id="correlation-labels" type="checkbox"><span>Valori nelle celle</span></label></div><div id="chart-correlations" class="plotly-chart"></div>${corrFiles ? `<div class="artifact-list" style="margin-top:10px">${corrFiles}</div>` : ""}`;
    const configPanel = $("#results-content .config-json")?.closest(".result-panel");
    $("#results-content").insertBefore(panel, configPanel || null);
  }
  if (r.cohort_descriptives?.length) {
    const descDisplay = r.cohort_descriptives_display || {};
    const precision = Math.max(0, Math.min(6, Number(descDisplay.precision ?? 3)));
    const showMissing = descDisplay.show_missing !== false;
    const showMissingPct = descDisplay.show_missing_pct === true;
    const showNumeric = descDisplay.show_numeric_stats !== false;
    const fmt = v => v == null ? "—" : Number(v).toLocaleString(localeTag(), {maximumFractionDigits: precision});
    const isCategorical = item => item.summary_type === "categorical" || item.top_value != null || /object|string|category|bool/i.test(String(item.dtype || ""));
    const summary = item => {
      if (isCategorical(item)) return item.top_value == null ? "Riepilogo categoriale non presente in questo run" : `Moda: ${item.top_value} (${Number(item.top_value_count || 0).toLocaleString(localeTag())})`;
      if (!showNumeric) return "—";
      const parts = [`media ${fmt(item.mean)}${item.std == null ? "" : ` ± ${fmt(item.std)}`}`, `mediana ${fmt(item.median)}`];
      if (item.q25 != null && item.q75 != null) parts.push(`IQR ${fmt(item.q25)}–${fmt(item.q75)}`);
      return parts.join(" · ");
    };
    const rows = r.cohort_descriptives.map(item => `<tr><td>${esc(item.feature)}</td><td>${isCategorical(item) ? "Categoriale" : "Numerica"}</td><td>${Number(item.n).toLocaleString(localeTag())}</td>${showMissing ? `<td>${Number(item.missing).toLocaleString(localeTag())}</td>` : ""}${showMissingPct ? `<td>${fmt(item.missing_pct ?? (item.n + item.missing ? 100 * item.missing / (item.n + item.missing) : 0))}%</td>` : ""}<td>${Number(item.unique).toLocaleString(localeTag())}</td><td>${esc(summary(item))}</td></tr>`).join("");
    const csv = (r.artifacts || []).find(item => item.path === "cohort_descriptives.csv");
    const panel = document.createElement("article"); panel.className = "result-panel analytics-panel";
    panel.innerHTML = `<h2>Descrittive della coorte</h2><p>Sintesi delle variabili usate nell’analisi (Table 1). Per le variabili numeriche mostriamo media, mediana e IQR; per quelle categoriali, la categoria più frequente.</p><div class="table-wrap"><table class="metric-table cohort-summary-table"><thead><tr><th>Variabile</th><th>Tipo</th><th>N validi</th>${showMissing ? "<th>Missing</th>" : ""}${showMissingPct ? "<th>Missing %</th>" : ""}<th>Valori unici</th><th>Sintesi</th></tr></thead><tbody>${rows}</tbody></table></div>${csv ? `<a class="artifact-link" style="margin-top:10px" href="${artifactUrl(run.id, csv.path)}" download>Scarica descrittive CSV ↓</a>` : ""}`;
    const configPanel = $("#results-content .config-json")?.closest(".result-panel");
    $("#results-content").insertBefore(panel, configPanel || null);
  }
  if (r.analysis_provenance?.length) {
    const catalog = new Map((run.config?.analysis_catalog || []).map(item => [item.id, item]));
    const entries = r.analysis_provenance.map((item, index) => {
      const definition = catalog.get(item.instance_id) || {};
      const params = Object.entries(item.params || {}).map(([key, value]) => `${key}: ${Array.isArray(value) ? value.join(", ") : typeof value === "object" ? JSON.stringify(value) : value}`).join(" · ");
      const runState = !item.enabled ? "Esclusa dal catalogo" : item.selected_for_run ? "Selezionata nel run" : "Disponibile, non selezionata";
      const stateClass = !item.enabled ? "excluded" : item.selected_for_run ? "selected" : "available";
      return `<tr><td class="audit-index" aria-label="Voce ${index + 1}">${String(index + 1).padStart(3, "0")}</td><td><strong class="audit-analysis-name">${esc(definition.name || item.module)}</strong><small class="audit-analysis-category">${esc(definition.category || "Modulo analitico")}</small></td><td><code class="audit-module-key">${esc(item.module)}</code></td><td><span class="audit-state ${stateClass}">${runState}</span></td><td><code class="audit-parameters">${esc(params || "Valori predefiniti del run")}</code></td></tr>`;
    }).join("");
    const panel = document.createElement("article"); panel.className = "result-panel analytics-panel audit-panel";
    panel.innerHTML = `<div class="audit-panel-heading"><span>REGISTRO RUN · ${esc(run.id)}</span><h2>Manifesto dell’esecuzione</h2><p>Moduli inclusi, stato al momento del run e parametri effettivamente salvati.</p></div><div class="table-wrap audit-table-wrap"><table class="metric-table audit-table" aria-label="Audit delle analisi e dei parametri del run"><thead><tr><th>#</th><th>Analisi</th><th>Chiave modulo</th><th>Stato</th><th>Configurazione salvata</th></tr></thead><tbody>${entries}</tbody></table></div>`;
    const configPanel = $("#results-content .config-json")?.closest(".result-panel");
    $("#results-content").insertBefore(panel, configPanel || null);
  }
  const runModels = new Set(metrics.map(item => item.model));
  const missingAnalyses = [];
  if (runModels.size < 2 || !r.model_comparisons?.length) missingAnalyses.push("confronto appaiato dei modelli non disponibile");
  if (!run.config?.analysis_flags?.age_baseline) missingAnalyses.push("benchmark Cox solo età non eseguito");
  if (!run.config?.analysis_flags?.brier_calibration) missingAnalyses.push("Brier score e calibrazione non eseguiti");
  if (!run.config?.analysis_flags?.time_dependent_auc) missingAnalyses.push("AUC time-dependent non eseguita");
  if (!run.config?.analysis_flags?.dose_response) missingAnalyses.push("dose-response non eseguita");
  if (run.config?.analysis_flags?.clinical_synergy && !r.clinical_synergy?.length) missingAnalyses.push("matrice esposizione × profilo clinico selezionata ma senza celle sufficienti");
  if (run.config?.analysis_flags?.partial_dependence && !r.partial_dependence?.length) missingAnalyses.push("PDP selezionata ma senza sottogruppi sufficienti");
  if (run.config?.analysis_flags?.shap_by_group && !r.shap_by_group?.length) missingAnalyses.push("SHAP per gruppo selezionato ma valori SHAP o gruppi sufficienti non disponibili");
  if (run.config?.analysis_flags?.multidimensional_profile && !r.multidimensional_profile?.length) missingAnalyses.push("profilo multidimensionale selezionato ma senza tre feature numeriche valide");
  if (run.config?.analysis_flags?.joint_exposure_analysis && !r.joint_exposure_cells?.length) missingAnalyses.push("esposizioni congiunte selezionate ma senza coppie/celle sufficienti");
  if (!run.config?.analysis_flags?.propensity_score_matching) missingAnalyses.push("PSM non eseguito (richiede trattamento e confondenti predefiniti)");
  if (!run.config?.analysis_flags?.spatial_risk_map) missingAnalyses.push("mappa spaziale non eseguita");
  if (run.config?.analysis_flags?.spatial_hotspots && !r.spatial_maps?.length) missingAnalyses.push("hotspot di rischio selezionati ma mappa non disponibile");
  if (!run.config?.analysis_flags?.feature_correlation) missingAnalyses.push("controllo di correlazione non eseguito");
  if (!run.config?.analysis_flags?.subgroup) missingAnalyses.push("analisi per sottogruppi non eseguita");
  if (!run.config?.analysis_flags?.exposure_scenario) missingAnalyses.push("scenari di esposizione non eseguiti");
  if (!run.config?.analysis_flags?.risk_advancement_period) missingAnalyses.push("Risk Advancement Period non eseguito");
  if (run.config?.analysis_flags?.brier_calibration && !r.brier?.length) missingAnalyses.push("Brier/calibrazione selezionati ma non disponibili agli orizzonti richiesti");
  if (run.config?.analysis_flags?.time_dependent_auc && !r.time_dependent_auc?.length) missingAnalyses.push("AUC time-dependent selezionata ma non disponibile agli orizzonti richiesti");
  if (run.config?.analysis_flags?.subgroup && !r.subgroups?.length) missingAnalyses.push("nessun sottogruppo ha raggiunto il minimo di numerosità/eventi");
  if (run.config?.analysis_flags?.dose_response && !r.dose_response?.length) missingAnalyses.push("dose-response selezionata ma senza quantili con numerosità/eventi sufficienti");
  if (run.config?.analysis_flags?.propensity_score_matching && !r.psm?.length) missingAnalyses.push("PSM selezionato ma non completato; consulta i log del run per la causa");
  if (run.config?.analysis_flags?.spatial_risk_map && !r.spatial_maps?.length) missingAnalyses.push("mappa selezionata ma senza almeno 10 coppie di coordinate valide");
  if (missingAnalyses.length) {
    const panel = document.createElement("article"); panel.className = "result-panel analytics-panel analysis-notice";
    panel.innerHTML = `<h2>Copertura delle analisi</h2><p>Questo run non include: ${missingAnalyses.map(esc).join("; ")}. Puoi abilitarle nella configurazione e rilanciare l'analisi. Il singolo split train/test non sostituisce una validazione esterna.</p>`;
    $("#results-content").append(panel);
  }
  if (run.config?.analysis_flags?.bootstrap_ci === false) $("#results-content .result-split .result-panel p").textContent = "C-index puntuale sul test set; intervallo bootstrap disattivato per questa esecuzione.";
  mountScenarioExplorer(run);
  organizeResultSections();
  renderInteractiveCharts(run);
  initializeShapWidgets(run);
  window.SMCRiskMapsInit = () => initializeRiskMaps(run);
  window.SMCExtensions?.enhanceResults?.(run);
  if (run.config?.presentation_profile === "epidemiology") mountEpidemiologyView();
  window.VERAI18n?.localize?.($("#results-content"));
  $("#back-to-runs").addEventListener("click", () => go("runs"));
}

function mountScenarioExplorer(run) {
  const interactiveEnabled = run.config?.analysis_flags?.interactive_counterfactual !== false;
  const diceEnabled = run.config?.analysis_flags?.dice_counterfactual !== false;
  if (!interactiveEnabled && !diceEnabled) return;
  const modelNames = ["XGBoost Cox", "Random Survival Forest", "Cox PH"];
  const pairs = new Set((run.results?.metrics || []).filter(item => modelNames.includes(item.model))
    .map(item => `${item.model}::${item.landmark}`));
  if (!pairs.size) {
    if (interactiveEnabled || diceEnabled) {
      const panel = document.createElement("article");
      panel.className = "result-panel analytics-panel scenario-explorer";
      panel.innerHTML = `<h2>Controfattuali e scenari</h2><p>Questo run contiene solo Survival SVM, che restituisce uno score di rischio. Per aggiornare curve e probabilità con gli slider o usare DiCE, aggiungi XGBoost Cox, Random Survival Forest o Cox PH.</p>`;
      $("#results-content").append(panel);
    }
    return;
  }
  const availableModels = [...new Set([...pairs].map(key => key.split("::")[0]))];
  const panel = document.createElement("article");
  panel.className = "result-panel analytics-panel scenario-explorer";
  panel.innerHTML = `<div class="scenario-heading"><div><span class="eyebrow">ESPLORAZIONE LOCALE</span><h2>${interactiveEnabled ? "Simulatore di scenari" : "Controfattuali DiCE"}</h2><p>${interactiveEnabled ? "Modifica un profilo del test set e osserva come cambia la predizione del modello selezionato." : "Seleziona un profilo e le feature modificabili per cercare alternative con il rischio obiettivo configurato."}</p></div><span class="scenario-live-dot">Modello già addestrato</span></div>
    <div class="scenario-selection"><label>Modello<select id="scenario-model">${availableModels.map(name => `<option value="${esc(name)}">${esc(tr(name))}</option>`).join("")}</select></label><label>Tempo landmark<select id="scenario-landmark"></select></label><label>Profilo di riferimento<select id="scenario-candidate"><option>Caricamento…</option></select></label><label>Orizzonte dal landmark<input id="scenario-horizon" type="number" min="1" step="1" value="1825"></label></div>
    <div class="scenario-body"><section class="scenario-controls"><div class="scenario-subhead"><div><h3>${interactiveEnabled ? "Variabili dello scenario" : "Variabili da modificare"}</h3><p>${interactiveEnabled ? "Attiva le variabili che vuoi modificare. I limiti derivano dal training." : "DiCE rispetta i limiti osservati e filtra le combinazioni lontane dai profili congiunti del training."}</p></div></div><details class="scenario-feature-picker" ${interactiveEnabled ? "" : "hidden"}><summary>Seleziona variabili per lo slider</summary><div id="scenario-feature-list" class="scenario-feature-list"></div></details><div id="scenario-sliders" class="scenario-sliders" ${interactiveEnabled ? "" : "hidden"}><p class="muted">Seleziona una o più feature per aggiungere slider.</p></div><details class="scenario-feature-picker" id="scenario-dice-feature-picker" ${diceEnabled ? "" : "hidden"}><summary>Seleziona feature modificabili con DiCE</summary><div id="dice-feature-list" class="scenario-feature-list"></div></details><div class="scenario-actions"><button class="button secondary" id="scenario-reset" ${interactiveEnabled ? "" : "hidden"}>Ripristina profilo</button><button class="button primary" id="scenario-dice" ${diceEnabled ? "" : "hidden"}>Suggerisci alternative con DiCE</button><button class="button secondary" id="scenario-save" ${interactiveEnabled ? "" : "hidden"}>Salva scenario</button></div><div id="scenario-dice-status" class="scenario-status" aria-live="polite" ${diceEnabled ? "" : "hidden"}></div><div id="scenario-dice-results" class="scenario-dice-results" ${diceEnabled ? "" : "hidden"}></div></section>
      <section class="scenario-output" ${interactiveEnabled ? "" : "hidden"}><div class="scenario-kpis"><div><small>Rischio iniziale</small><b id="scenario-base-risk">—</b></div><div><small>Rischio simulato</small><b id="scenario-new-risk">—</b></div><div><small>Variazione</small><b id="scenario-delta">—</b></div></div><div id="scenario-chart" class="plotly-chart"></div><p class="scenario-note">La variazione descrive l’output del modello per questi valori. Non stima l’effetto di un intervento reale.</p></section></div>`;
  $("#results-content").append(panel);
  if (!interactiveEnabled) {
    $(".scenario-output", panel).classList.add("hidden");
    $(".scenario-sliders", panel).classList.add("hidden");
    $(".scenario-feature-picker", panel).classList.add("hidden");
    $("#scenario-reset", panel).classList.add("hidden");
    $("#scenario-save", panel).classList.add("hidden");
  }
  if (!diceEnabled) {
    $("#scenario-dice-feature-picker", panel).classList.add("hidden");
    $("#scenario-dice", panel).classList.add("hidden");
    $("#scenario-dice-status", panel).classList.add("hidden");
    $("#scenario-dice-results", panel).classList.add("hidden");
  }

  const modelSelect = $("#scenario-model", panel);
  const landmarkSelect = $("#scenario-landmark", panel);
  const candidateSelect = $("#scenario-candidate", panel);
  const state = {metadata: null, initial: null, baseFeatures: [], request: 0, timer: null, lastResult: null};
  function updateLandmarks() {
    const selectedModel = modelSelect.value;
    const values = [...pairs].map(key => key.split("::"))
      .filter(([name]) => name === selectedModel).map(([, landmark]) => landmark);
    landmarkSelect.innerHTML = values.map(value => `<option value="${esc(value)}">${Number(value) === 0 ? "Baseline · T=0" : `Landmark T=${esc(value)}`}</option>`).join("");
  }
  async function loadOptions(saved = null) {
    const model = modelSelect.value, landmark = Number(landmarkSelect.value || 0);
    $("#scenario-sliders", panel).innerHTML = `<p class="muted">Caricamento profili e range osservati…</p>`;
    try {
      const query = new URLSearchParams({model, landmark: String(landmark)});
      const data = await api(`/api/runs/${encodeURIComponent(run.id)}/scenario/options?${query}`);
      state.metadata = data;
      state.baseFeatures = [...(data.features || [])];
      state.initial = data.candidates[0]?.features || {};
      const horizonInput = $("#scenario-horizon", panel);
      if (Number.isFinite(Number(data.max_horizon))) {
        horizonInput.max = data.max_horizon;
        if (Number(horizonInput.value) > Number(data.max_horizon)) horizonInput.value = Math.max(1, Math.floor(Number(data.max_horizon)));
      }
      candidateSelect.innerHTML = data.candidates.map(item => { const profileId = /^Profilo\s+(\d+)$/u.exec(item.label)?.[1]; const label = profileId ? `${tr("Profilo")} ${profileId}` : item.label; return `<option value="${item.id}">${esc(label)}</option>`; }).join("");
      if (saved && [...candidateSelect.options].some(option => option.value === String(saved.candidate_id))) {
        candidateSelect.value = String(saved.candidate_id);
        state.initial = data.candidates.find(item => item.id === saved.candidate_id).features;
        const changes = saved.scenario_values || saved.changes || {};
        const features = new Map(state.baseFeatures.map(feature => [feature.name, feature]));
        for (const feature of data.dice_features || []) {
          if (Object.hasOwn(changes, feature.name)) features.set(feature.name, feature);
        }
        data.features = [...features.values()];
        renderScenarioFeatures(panel, data.features, state.initial, changes, Object.keys(changes));
      } else {
        renderScenarioFeatures(panel, data.features, state.initial);
      }
      renderDiceFeatureChoices(panel, data.dice_features || [], run.config?.analysis_instances?.dice_counterfactual?.scenario_features || []);
      await calculate();
    } catch (error) {
      $("#scenario-sliders", panel).innerHTML = `<p class="scenario-error">${esc(error.message)}</p>`;
    }
  }
  function collectChanges() {
    const changes = {};
    $$("[data-scenario-control]", panel).forEach(control => {
      if (control.disabled) return;
      if (control.type === "range" || control.type === "number" || control.tagName === "SELECT") {
        const name = control.dataset.scenarioControl;
        if (name) changes[name] = control.type === "range" || control.type === "number" ? Number(control.value) : control.value;
      }
    });
    return changes;
  }
  async function calculate() {
    if (!interactiveEnabled || !state.metadata || !candidateSelect.value) return;
    const requestId = ++state.request;
    const body = {model: modelSelect.value, landmark: Number(landmarkSelect.value),
      candidate_id: Number(candidateSelect.value), horizon: Number($("#scenario-horizon", panel).value),
      changes: collectChanges()};
    try {
      const result = await api(`/api/runs/${encodeURIComponent(run.id)}/scenario/predict`, {
        method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)});
      if (requestId !== state.request) return;
      state.lastResult = result;
      $("#scenario-base-risk", panel).textContent = `${(100 * result.baseline_risk).toFixed(1)}%`;
      $("#scenario-new-risk", panel).textContent = `${(100 * result.scenario_risk).toFixed(1)}%`;
      const delta = 100 * result.risk_difference;
      $("#scenario-delta", panel).textContent = `${delta > 0 ? "+" : ""}${delta.toFixed(1)} pp`;
      $("#scenario-delta", panel).classList.toggle("scenario-increase", delta > 0);
      plotly($("#scenario-chart", panel), [
        {type: "scatter", mode: "lines", name: "Profilo iniziale", x: result.times, y: result.baseline_survival,
          line: {color: "#718794", dash: "dot"}, hovertemplate: "Tempo %{x:.0f}<br>Sopravvivenza %{y:.1%}<extra></extra>"},
        {type: "scatter", mode: "lines", name: "Scenario", x: result.times, y: result.scenario_survival,
          line: {color: "#186777", width: 3}, hovertemplate: "Tempo %{x:.0f}<br>Sopravvivenza %{y:.1%}<extra></extra>"}],
        chartLayout("Tempo dal landmark", "Sopravvivenza stimata", 330));
    } catch (error) {
      if (requestId === state.request) toast(error.message, true);
    }
  }
  function scheduleCalculate() { clearTimeout(state.timer); state.timer = setTimeout(calculate, 220); }
  updateLandmarks();
  modelSelect.addEventListener("change", () => { updateLandmarks(); loadOptions(); });
  landmarkSelect.addEventListener("change", loadOptions);
  candidateSelect.addEventListener("change", () => {
    state.initial = state.metadata?.candidates.find(item => item.id === Number(candidateSelect.value))?.features || {};
    if (state.metadata) state.metadata.features = [...state.baseFeatures];
    renderScenarioFeatures(panel, state.baseFeatures, state.initial);
    calculate();
  });
  $("#scenario-horizon", panel).addEventListener("input", scheduleCalculate);
  $("#scenario-feature-list", panel).addEventListener("change", event => {
    if (!event.target.matches("[data-scenario-toggle]")) return;
    renderScenarioControls(panel, state.metadata?.features || [], state.initial || {});
    scheduleCalculate();
  });
  $("#scenario-sliders", panel).addEventListener("input", event => {
    if (event.target.matches("input[type=range]")) {
      const number = $(`[data-number-for="${CSS.escape(event.target.dataset.scenarioControl)}"]`, panel);
      if (number) number.value = event.target.value;
    }
    scheduleCalculate();
  });
  $("#scenario-sliders", panel).addEventListener("change", scheduleCalculate);
  $("#scenario-reset", panel).addEventListener("click", () => {
    if (state.metadata) state.metadata.features = [...state.baseFeatures];
    renderScenarioFeatures(panel, state.baseFeatures, state.initial || {});
    $("#scenario-dice-results", panel).innerHTML = "";
    calculate();
  });
  $("#scenario-save", panel).addEventListener("click", async event => {
    const button = event.currentTarget;
    button.disabled = true;
    try {
      const saved = await api(`/api/runs/${encodeURIComponent(run.id)}/scenario/saved`, {
        method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify({model: modelSelect.value, landmark: Number(landmarkSelect.value),
          candidate_id: Number(candidateSelect.value), horizon: Number($("#scenario-horizon", panel).value),
          changes: collectChanges(), label: `${modelSelect.value} · T=${landmarkSelect.value}`})});
      toast("Scenario e predizioni salvati negli artefatti del run.");
      renderSavedScenarios(saved.scenarios || []);
    } catch (error) { toast(error.message, true); }
    finally { button.disabled = false; }
  });
  $("#scenario-dice", panel).addEventListener("click", async () => {
    const status = $("#scenario-dice-status", panel);
    const featuresToVary = $$("[data-dice-feature-toggle]:checked", panel).map(input => input.value);
    if (!featuresToVary.length) { status.textContent = "Scegli le feature da variare."; return; }
    status.textContent = "Ricerca di alternative compatibili…";
    try {
      const data = await api(`/api/runs/${encodeURIComponent(run.id)}/scenario/dice`, {
        method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify({model: modelSelect.value, landmark: Number(landmarkSelect.value),
          candidate_id: Number(candidateSelect.value), horizon: Number($("#scenario-horizon", panel).value),
          target_risk: Number($("#scenario-target-risk", panel)?.value || 10) / 100,
          direction: $("#scenario-direction", panel)?.value || "lower", total_cfs: Number($("#scenario-total-cfs", panel)?.value || 4), features_to_vary: featuresToVary})});
      const check = data.plausibility?.available
        ? `Supporto congiunto verificato su ${data.plausibility.features_checked} feature e ${data.plausibility.reference_rows} profili di training; soglia al ${data.plausibility.threshold_percentile}° percentile dei ${data.plausibility.neighbor_count} vicini più prossimi.`
        : (data.plausibility?.reason || "Controllo del supporto congiunto non disponibile.");
      status.textContent = [data.message || `${data.counterfactuals.length} alternative rivalutate dal modello.`, check].filter(Boolean).join(" ");
      const list = $("#scenario-dice-results", panel);
      list.innerHTML = (data.counterfactuals || []).map(item => {
        const changes = Object.entries(item.changes || {});
        const supportLabel = item.joint_support?.available ? "Nel supporto osservato" : "Supporto congiunto non valutabile";
        const distance = item.train_distance == null ? "" : ` · distanza Gower ${item.joint_support?.neighbor_count}-NN ${item.train_distance} (soglia ${Number(item.joint_support?.threshold).toFixed(4)})`;
        const changeNote = changes.length > 1
          ? `Modifica simultanea di ${changes.length} variabili: ${changes.map(([name]) => esc(name)).join(", ")}. Verifica unità e coerenza del profilo; è una proposta predittiva, non causale.`
          : changes.length === 1 ? `Modifica ${esc(changes[0][0])}; la proposta descrive la predizione del modello, non un effetto causale.`
            : "Nessuna variazione rispetto al profilo selezionato.";
        return `<article class="dice-card"><div><b>Rischio ${(100 * item.risk).toFixed(1)}% · ${supportLabel}${distance}</b><small>${changes.map(([name, value]) => `${esc(name)}: ${esc(value)}`).join(" · ") || "Nessuna modifica"}</small><small>${changeNote}</small></div>${interactiveEnabled ? `<button class="button secondary" data-dice-apply="${item.id}">Applica</button>` : ""}</article>`;
      }).join("");
      $$('[data-dice-apply]', list).forEach(button => button.addEventListener("click", () => {
        const selected = data.counterfactuals.find(item => item.id === Number(button.dataset.diceApply));
        if (!selected) return;
        const active = new Set($$("[data-scenario-toggle]:checked", panel).map(input => input.value));
        const diceFeatures = new Map((state.metadata?.dice_features || []).map(feature => [feature.name, feature]));
        const added = Object.keys(selected.changes || {}).map(name => diceFeatures.get(name)).filter(Boolean);
        const combined = new Map([...(state.baseFeatures || []), ...(state.metadata?.features || []), ...added]
          .map(feature => [feature.name, feature]));
        state.metadata.features = [...combined.values()];
        Object.keys(selected.changes || {}).forEach(name => active.add(name));
        renderScenarioFeatures(panel, state.metadata.features, state.initial || {}, selected.features, [...active]);
        $("#scenario-dice-status", panel).textContent = added.length
          ? "Profilo DiCE applicato: le feature aggiuntive sono state aggiunte temporaneamente agli slider."
          : "Profilo DiCE applicato al simulatore.";
        calculate();
      }));
    } catch (error) { status.textContent = error.message; }
  });
  $("#scenario-actions-placeholder", panel)?.remove();
  const target = document.createElement("div"); target.className = "scenario-dice-settings";
  const diceConfig = run.config?.analysis_instances?.dice_counterfactual || {};
  target.innerHTML = `<label>Rischio obiettivo<input id="scenario-target-risk" type="number" value="${Math.round((diceConfig.target_risk ?? .1) * 100)}" min="1" max="99" step="1">%</label><label>Direzione<select id="scenario-direction"><option value="lower" ${diceConfig.direction !== "higher" ? "selected" : ""}>Riduci il rischio</option><option value="higher" ${diceConfig.direction === "higher" ? "selected" : ""}>Aumenta il rischio</option></select></label><label>Alternative richieste<input id="scenario-total-cfs" type="number" min="1" max="10" step="1" value="${Number(diceConfig.total_cfs || 4)}"></label>`;
  if (diceEnabled) $("#scenario-dice", panel).before(target);
  const savedPanel = document.createElement("div"); savedPanel.className = "saved-scenarios";
  savedPanel.innerHTML = `<h3>Scenari salvati</h3><div id="scenario-saved-list"><p class="muted">Caricamento…</p></div>`;
  if (interactiveEnabled) $(".scenario-output", panel).append(savedPanel);
  function renderSavedScenarios(items) {
    const list = $("#scenario-saved-list", panel);
    if (!items.length) { list.innerHTML = `<p class="muted">Non hai ancora salvato scenari.</p>`; return; }
    list.innerHTML = items.slice().reverse().map((item, index) => `<div class="saved-scenario-row"><span><b>${esc(item.label || item.model)}</b><small>${esc(fmtDate(item.saved_at))} · rischio ${Number(item.baseline_risk).toLocaleString(localeTag(), {style:"percent", maximumFractionDigits:1})} → ${Number(item.scenario_risk).toLocaleString(localeTag(), {style:"percent", maximumFractionDigits:1})}</small></span>${Number.isInteger(item.candidate_id) ? `<button type="button" class="button secondary" data-restore-scenario="${index}">${tr("Ripristina scenario salvato")}</button>` : ""}<a class="artifact-link" href="${artifactUrl(run.id, "saved_scenarios.json")}" download>JSON ↓</a></div>`).join("");
    $$("[data-restore-scenario]", list).forEach(button => button.addEventListener("click", () => {
      const item = items[items.length - 1 - Number(button.dataset.restoreScenario)];
      modelSelect.value = item.model;
      updateLandmarks();
      landmarkSelect.value = String(item.landmark);
      $("#scenario-horizon", panel).value = item.horizon;
      loadOptions(item);
    }));

  }
  if (interactiveEnabled) {
    api(`/api/runs/${encodeURIComponent(run.id)}/scenario/saved`).then(data => renderSavedScenarios(data.scenarios || []))
      .catch(error => { $("#scenario-saved-list", panel).innerHTML = `<p class="scenario-error">${esc(error.message)}</p>`; });
  }
  loadOptions();
}

function renderDiceFeatureChoices(panel, features, configured) {
  const list = $("#dice-feature-list", panel);
  if (!list) return;
  const previous = new Set($$("[data-dice-feature-toggle]:checked", panel).map(input => input.value));
  const eligible = features.filter(item => item.kind === "numeric");
  list.innerHTML = eligible.map(item => {
    const selected = previous.size ? previous.has(item.name) : configured.length ? configured.includes(item.name) : true;
    return `<label class="scenario-feature-choice"><input type="checkbox" data-dice-feature-toggle value="${esc(item.name)}" ${selected ? "checked" : ""}><span>${esc(item.name)}</span><small>numerica</small></label>`;
  }).join("") || `<p class="muted">La scheda DiCE non ha feature numeriche disponibili.</p>`;
}

function renderScenarioFeatures(panel, features, initial, values=initial, activeFeatures=null) {
  const numeric = features.filter(item => item.kind === "numeric");
  const exposures = new Set(state.runs.find(run => run.id === state.activeRun)?.config?.feature_roles?.pollutants || []);
  const suggested = numeric.filter(item => exposures.has(item.name)).slice(0, 5);
  const defaults = new Set((suggested.length ? suggested : numeric.slice(0, 3)).map(item => item.name));
  const list = $("#scenario-feature-list", panel);
  const previous = new Set(activeFeatures || $$("[data-scenario-toggle]:checked", panel).map(input => input.value));
  list.innerHTML = features.map(item => {
    const checked = previous.size ? previous.has(item.name) : defaults.has(item.name);
    return `<label class="scenario-feature-choice"><input type="checkbox" data-scenario-toggle value="${esc(item.name)}" ${checked ? "checked" : ""}><span>${esc(item.name)}</span><small>${item.kind === "numeric" ? "numerica" : `${item.values.length} livelli`}</small></label>`;
  }).join("");
  renderScenarioControls(panel, features, values);
}
function renderScenarioControls(panel, features, values) {
  const active = new Set($$("[data-scenario-toggle]:checked", panel).map(input => input.value));
  const controls = features.filter(item => active.has(item.name)).map(item => {
    const value = values[item.name];
    if (item.kind === "numeric") {
      const current = Math.min(item.max, Math.max(item.min, Number(value ?? item.display_min)));
      const step = item.step > 0 ? item.step : 1;
      return `<label class="scenario-slider-row"><span>${esc(item.name)}</span><input type="range" min="${item.min}" max="${item.max}" step="${step}" value="${current}" data-scenario-control="${esc(item.name)}"><input type="number" min="${item.min}" max="${item.max}" step="${step}" value="${current}" data-number-for="${esc(item.name)}" data-scenario-control="${esc(item.name)}"></label>`;
    }
    return `<label class="scenario-slider-row"><span>${esc(item.name)}</span><select data-scenario-control="${esc(item.name)}">${item.values.map(level => `<option value="${esc(level)}" ${String(level) === String(value) ? "selected" : ""}>${esc(level)}</option>`).join("")}</select></label>`;
  });
  $("#scenario-sliders", panel).innerHTML = controls.length ? controls.join("") : `<p class="muted">Attiva una o più variabili per aggiungere slider o selettori.</p>`;
}

const resultGroupDefinitions = [
  ["performance", "Prestazioni", "Discriminazione, confronto dei modelli, Brier score e calibrazione."],
  ["explainability", "Spiegabilità", "Importanza globale, dipendenze SHAP, hazard ratio e correlazioni."],
  ["cohort", "Coorte e territorio", "Profilo della coorte, sottogruppi e distribuzione geografica del rischio."],
  ["scenarios", "Scenari e confronti", "Dose-response, matching e proiezioni descrittive delle esposizioni."],
  ["papers", "Figure dei paper", "Inventario dei pannelli originali e stato della relativa integrazione."],
  ["export", "Copertura, configurazione ed export", "Analisi non eseguite, impostazioni riproducibili e file del run."]
];
function resultGroupFor(title) {
  if (/Modelli e discriminazione|Brier score|Confronto appaiato|AUC time/i.test(title)) return "performance";
  if (/^XGBoost Cox · T=|Importanza variabili|SHAP|Cox PH|Hazard ratio|Correlazion/i.test(title)) return "explainability";
  if (/Profilo coorte|Descrittive della coorte|Profilo multidimensionale|Mappa del rischio|Mappa territoriale|sottogruppi/i.test(title)) return "cohort";
  if (/dose-response|Propensity score|Scenari predittivi|Risk Advancement|Simulatore di scenari|Matrice esposizione|Dipendenza parziale/i.test(title)) return "scenarios";
  if (/Figure dei paper/i.test(title)) return "papers";
  return "export";
}
function organizeResultSections() {
  const root = $("#results-content");
  const panels = $$(".result-panel", root).filter(panel => !panel.classList.contains("result-warning"));
  const groups = new Map();
  for (const [key, title, description] of resultGroupDefinitions) {
    const section = document.createElement("section");
    section.className = "results-group";
    section.id = `results-group-${key}`;
    section.innerHTML = `<div class="results-group-heading"><div><span>SEZIONE RISULTATI</span><h2>${title}</h2><p>${description}</p></div><a href="#view-results">Torna in alto ↑</a></div><div class="results-group-content"></div>`;
    groups.set(key, section);
  }
  panels.forEach(panel => {
    const title = $("h2", panel)?.textContent || "";
    const group = groups.get(resultGroupFor(title));
    $(".results-group-content", group).append(panel);
  });
  $$(".result-split", root).forEach(wrapper => wrapper.remove());
  const visibleGroups = [...groups.values()].filter(section => $(".results-group-content", section).children.length);
  if (!visibleGroups.length) return;
  const nav = document.createElement("nav");
  nav.className = "results-nav";
  nav.setAttribute("aria-label", "Sezioni dei risultati");
  nav.innerHTML = visibleGroups.map(section => `<a href="#${section.id}">${section.querySelector("h2").textContent}</a>`).join("");
  const warning = $(".result-warning", root);
  (warning || $(".result-kpis", root)).after(nav);
  let anchor = nav;
  visibleGroups.forEach(section => { anchor.after(section); anchor = section; });
}

function mountEpidemiologyView() {
  const root = $("#results-content");
  const groups = $$(".results-tab-pane", root);
  const primaryTitles = /^(Mappa territoriale|Profilo di rischio per sottogruppi|Brier score e calibrazione|Confronto appaiato|Importanza variabili|SHAP ·|Simulatore di scenari|Controfattuali DiCE)/i;
  const panels = $$(".results-tab-pane .result-panel", root);
  const technicalPanels = panels.filter(panel => !primaryTitles.test($("h2", panel)?.textContent || ""));
  if (technicalPanels.length === panels.length) return;

  const toggle = document.createElement("button");
  toggle.type = "button";
  toggle.className = "button secondary";
  $(".results-tabs-bar", root)?.before(toggle);

  const setFocused = focused => {
    toggle.textContent = tr(focused ? "Mostra tutti i risultati" : "Torna alla vista epidemiologica");
    technicalPanels.forEach(panel => panel.classList.toggle("hidden", focused));
    groups.forEach(group => {
      const empty = !$(".result-panel:not(.hidden)", group);
      const key = group.id.replace("results-pane-", "");
      $(`[data-tab-key="${key}"]`, root)?.classList.toggle("hidden", empty);
    });
    if ($(".results-tab-btn.active.hidden", root)) $(".results-tab-btn:not(.hidden)", root)?.click();
    window.dispatchEvent(new Event("resize"));
  };
  let focused = true;
  toggle.addEventListener("click", () => { focused = !focused; setFocused(focused); });
  setFocused(focused);
}

function chartLayout(xTitle, yTitle, height=360) {
  return {
    height, autosize: true, margin: {l: 64, r: 24, t: 22, b: 58},
    paper_bgcolor: "rgba(0,0,0,0)", plot_bgcolor: "rgba(0,0,0,0)",
    font: {family: "Manrope, Segoe UI, sans-serif", size: 11, color: "#4e6879"},
    xaxis: {title: tr(xTitle), gridcolor: "#edf1f3", zerolinecolor: "#bdcbd1", automargin: true},
    yaxis: {title: tr(yTitle), gridcolor: "#edf1f3", automargin: true},
    legend: {orientation: "h", y: -0.24, x: 0, font: {size: 10}},
    hoverlabel: {bgcolor: "#16384a", font: {color: "#fff"}}
  };
}
function riskGroupLabel(value) {
  if (window.VERAI18n?.locale !== "en") return value;
  return ({"Rischio basso": "Low risk", "Rischio medio": "Medium risk", "Rischio alto": "High risk"})[value] || value;
}
const chartColors = ["#186777", "#763300", "#718b87", "#a66c49", "#3a8790", "#995b5b", "#526a70"];
const plotConfig = {responsive: true, scrollZoom: true, displaylogo: false,
  modeBarButtonsToRemove: ["lasso2d", "select2d", "autoScale2d"]};
function plotly(container, traces, layout) {
  if (!container || !window.Plotly) {
    if (container) container.innerHTML = `<div class="chart-fallback">Grafico interattivo non disponibile: ricarica la pagina dopo aver verificato la connessione.</div>`;
    return;
  }
  const preserved = state.datasets.flatMap(dataset => (dataset.profile?.columns || []).map(column => column.name));
  const localizeLabels = (value, key = "") => {
    if (typeof value === "string") return ["title", "text", "hovertemplate"].includes(key)
      ? (window.VERAI18n?.translateChartText(value, preserved) || value) : value;
    if (Array.isArray(value)) return value.map(item => localizeLabels(item));
    if (value && typeof value === "object") return Object.fromEntries(Object.entries(value).map(([childKey, child]) => [childKey, localizeLabels(child, childKey)]));
    return value;
  };
  window.Plotly.newPlot(container, localizeLabels(traces), localizeLabels(layout), plotConfig);
}
function rowGroups(rows, keyFn) {
  const groups = new Map();
  (rows || []).forEach(row => {
    const key = keyFn(row);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(row);
  });
  return groups;
}
async function renderInteractiveCharts(run) {
  const r = run.results || {};
  $$(".importance-chart").forEach(container => {
    let values = [];
    try { values = JSON.parse(container.dataset.chartItems || "[]"); } catch (_) {}
    const rows = values.slice().sort((a, b) => Number(a.importance) - Number(b.importance));
    plotly(container, [{type: "bar", orientation: "h", x: rows.map(row => row.importance),
      y: rows.map(row => row.feature), marker: {color: "#186777"},
      customdata: rows.map(row => row.source), hovertemplate: "%{y}<br>Importanza: %{x:.4f}<br>%{customdata}<extra></extra>"}],
      {...chartLayout("Importanza media", "Feature", Math.max(310, rows.length * 22)), margin: {l: 195, r: 24, t: 18, b: 52}, showlegend: false});
  });
  if (r.shap_relative_importance?.length && $("#chart-toward-shap-relative")) {
    const rows = r.shap_relative_importance.slice().sort((a, b) =>
      Number(a.relative_shap_importance_pct) - Number(b.relative_shap_importance_pct));
    const point = rows.map(row => Number(row.relative_shap_importance_pct));
    const low = rows.map(row => Number(row.ci_low_pct));
    const high = rows.map(row => Number(row.ci_high_pct));
    const customdata = rows.map(row => [row.ci_low_pct, row.ci_high_pct, row.n_cohort, row.bootstrap_reps]);
    plotly($("#chart-toward-shap-relative"), [{type: "bar", orientation: "h",
      x: point, y: rows.map(row => row.feature), marker: {color: "#a15b3c"},
      error_x: {type: "data", symmetric: false,
        array: high.map((value, index) => Math.max(0, value - point[index])),
        arrayminus: point.map((value, index) => Math.max(0, value - low[index])),
        thickness: 1.5, width: 4, color: "#5c493f"},
      customdata, hovertemplate: "%{y}<br>Importanza relativa %{x:.2f}%<br>IC 95% %{customdata[0]:.2f}–%{customdata[1]:.2f}%<br>N=%{customdata[2]} · bootstrap=%{customdata[3]}<extra></extra>"}],
      {...chartLayout("Percentuale dell’importanza totale", "Feature", Math.max(340, rows.length * 25)),
        margin: {l: 205, r: 30, t: 20, b: 55}, showlegend: false,
        xaxis: {title: "Percentuale dell’importanza totale", gridcolor: "#edf1f3",
          zerolinecolor: "#bdcbd1", automargin: true, rangemode: "tozero"}});
  }
  const brier = rowGroups(r.brier, row => `${row.model} · T=${row.landmark}`);
  const brierTraces = [...brier].map(([name, rows], index) => {
    rows.sort((a, b) => a.horizon - b.horizon);
    return {type: "scatter", mode: "lines+markers", name, x: rows.map(row => row.horizon),
      y: rows.map(row => row.brier_score), line: {color: chartColors[index % chartColors.length]},
      customdata: rows.map(row => row.n_test), hovertemplate: `${name}<br>Orizzonte %{x}<br>Brier %{y:.4f}<br>N=%{customdata}<extra></extra>`};
  });
  plotly($("#chart-brier"), brierTraces, chartLayout("Orizzonte", "Brier score ↓", 330));
  if (r.clinical_synergy?.length && $("#chart-clinical-synergy")) {
    const controls = ["synergy-model", "synergy-landmark", "synergy-exposure", "synergy-clinical"].map(id => $(`#${id}`));
    const drawSynergy = () => {
      const [model, landmark, exposure, clinical] = controls.map(control => control.value);
      const rows = r.clinical_synergy.filter(item => String(item.model) === model
        && String(item.landmark) === landmark && item.exposure === exposure && item.clinical_feature === clinical);
      if (!rows.length) { $("#chart-clinical-synergy").innerHTML = `<div class="chart-fallback">Nessuna cella supera la numerosità minima per questa combinazione.</div>`; return; }
      const bins = ["Basso", "Medio", "Alto"].filter(value => rows.some(row => row.exposure_bin === value));
      const displayBins = bins.map(tr);
      const levels = [...new Set(rows.map(row => row.clinical_level))].sort((a, b) => a.localeCompare(b, "it", {numeric: true}));
      const lookup = new Map(rows.map(row => [`${row.clinical_level}::${row.exposure_bin}`, row]));
      const z = levels.map(level => bins.map(bin => lookup.get(`${level}::${bin}`)?.predicted_risk ?? null));
      const text = levels.map(level => bins.map(bin => {
        const row = lookup.get(`${level}::${bin}`);
        return row ? `${(100 * row.predicted_risk).toFixed(1)}%` : "";
      }));
      const customdata = levels.map(level => bins.map(bin => {
        const row = lookup.get(`${level}::${bin}`);
        return row ? [row.n, row.events, row.exposure_mean] : [0, 0, null];
      }));
      plotly($("#chart-clinical-synergy"), [{type: "heatmap", x: displayBins, y: levels, z, text, texttemplate: "%{text}",
        customdata, colorscale: [[0, "#f4ebe5"], [.5, "#b98060"], [1, "#763300"]], zmin: 0, zmax: 1,
        colorbar: {title: "Rischio"}, hovertemplate: `${clinical}=%{y}<br>Esposizione %{x}<br>Rischio previsto %{z:.1%}<br>N=%{customdata[0]} · eventi=%{customdata[1]}<br>Esposizione media=%{customdata[2]:.3f}<extra></extra>`}],
        {...chartLayout("Quantile di esposizione", clinical, Math.max(310, levels.length * 42)), margin: {l: 145, r: 34, t: 18, b: 56}});
    };
    controls.forEach(control => control.addEventListener("change", drawSynergy));
    drawSynergy();
  }
  if (r.joint_exposure_cells?.length && $("#chart-joint-exposure-risk")) {
    const controls = ["joint-exposure-model", "joint-exposure-landmark", "joint-exposure-x", "joint-exposure-y", "joint-exposure-group"].map(id => $(`#${id}`));
    const drawJointExposure = () => {
      const [model, landmark, exposureX, exposureY, groupChoice] = controls.map(control => control.value);
      const isGroup = item => groupChoice === "all"
        ? item.group_scope === "all"
        : item.group_scope !== "all" && (item.group_scope || "subgroup") === "subgroup"
          && item.group === groupChoice.replace(/^subgroup::/, "");
      let associations = r.joint_exposure_associations.filter(item => String(item.model) === model
        && String(item.landmark) === landmark && item.exposure_x === exposureX
        && item.exposure_y === exposureY && isGroup(item));
      let cells = r.joint_exposure_cells.filter(item => String(item.model) === model
        && String(item.landmark) === landmark && item.exposure_x === exposureX
        && item.exposure_y === exposureY && isGroup(item));
      let points = (r.joint_exposure_points || []).filter(item => String(item.model) === model
        && String(item.landmark) === landmark && item.exposure_x === exposureX
        && item.exposure_y === exposureY && isGroup(item));
      if (!associations.length) {
        associations = r.joint_exposure_associations.filter(item => String(item.model) === model
          && String(item.landmark) === landmark && item.exposure_x === exposureY
          && item.exposure_y === exposureX && isGroup(item));
        cells = r.joint_exposure_cells.filter(item => String(item.model) === model
          && String(item.landmark) === landmark && item.exposure_x === exposureY
          && item.exposure_y === exposureX && isGroup(item))
          .map(item => ({...item, x_bin: item.y_bin, y_bin: item.x_bin, x_mean: item.y_mean, y_mean: item.x_mean}));
        points = (r.joint_exposure_points || []).filter(item => String(item.model) === model
          && String(item.landmark) === landmark && item.exposure_x === exposureY
          && item.exposure_y === exposureX && isGroup(item))
          .map(item => ({...item, x: item.y, y: item.x}));
      }
      const association = associations[0];
      $("#joint-exposure-summary").textContent = association
        ? `Associazione osservata: Spearman ρ ${association.spearman_rho == null ? "non stimabile" : Number(association.spearman_rho).toFixed(3)} · N=${Number(association.n).toLocaleString(localeTag())}. Il colore indica il rischio previsto.`
        : "Nessuna associazione calcolabile per questa coppia: verifica i dati numerici validi e la numerosità.";
      if (points.length) {
        plotly($("#chart-joint-exposure-scatter"), [{type: "scattergl", mode: "markers", name: "Profili osservati",
          x: points.map(item => item.x), y: points.map(item => item.y),
          customdata: points.map(item => [item.predicted_risk, item.event, item.group, item.pair_n]),
          marker: {size: 7, opacity: .7, color: points.map(item => item.predicted_risk),
            cmin: 0, cmax: 1, colorscale: "Viridis", colorbar: {title: "Rischio<br>previsto"}},
          hovertemplate: `${esc(exposureX)}=%{x:.4g}<br>${esc(exposureY)}=%{y:.4g}<br>Rischio previsto %{customdata[0]:.1%}<br>Evento=%{customdata[1]} · gruppo=%{customdata[2]}<br>N coppia=%{customdata[3]}<extra></extra>`}],
          {...chartLayout(exposureX, exposureY, 360), showlegend: false});
      } else {
        $("#chart-joint-exposure-scatter").innerHTML = `<div class="chart-fallback">Nessun punto campionato per questa coppia.</div>`;
      }
      const supportedCells = cells.filter(item => item.cell_supported && item.predicted_risk != null);
      if (!supportedCells.length) {
        const maxCellN = Math.max(0, ...cells.map(item => Number(item.n || 0)));
        const pairN = Number(association?.n || 0);
        $("#chart-joint-exposure-risk").innerHTML = `<div class="chart-fallback joint-exposure-empty"><strong>Heatmap non stimabile con questi dati</strong><span>${cells.length ? `Nella cella più popolata ci sono ${maxCellN} righe; il minimo configurato è ${Number(run.config?.analysis_instances?.joint_exposure_analysis?.min_rows ?? 15)}.` : "Non ci sono celle valide per questa combinazione."} ${pairN ? `La coppia contiene ${pairN} righe valide.` : ""}</span><span>Prova “Tutti i gruppi”, usa meno quantili o riduci la soglia minima nelle opzioni dell’analisi.</span></div>`;
        return;
      }
      const orderBin = value => Number(String(value).replace(/^Q/, ""));
      const xBins = [...new Set(supportedCells.map(item => item.x_bin))].sort((a, b) => orderBin(a) - orderBin(b));
      const yBins = [...new Set(supportedCells.map(item => item.y_bin))].sort((a, b) => orderBin(a) - orderBin(b));
      const lookup = new Map(supportedCells.map(item => [`${item.x_bin}::${item.y_bin}`, item]));
      const z = yBins.map(yBin => xBins.map(xBin => lookup.get(`${xBin}::${yBin}`)?.predicted_risk ?? null));
      const text = yBins.map(yBin => xBins.map(xBin => {
        const risk = lookup.get(`${xBin}::${yBin}`)?.predicted_risk;
        return risk == null ? "" : `${(100 * risk).toFixed(1)}%`;
      }));
      const customdata = yBins.map(yBin => xBins.map(xBin => {
        const item = lookup.get(`${xBin}::${yBin}`);
        return item ? [item.n, item.events, item.observed_risk_km] : [0, 0, null];
      }));
      plotly($("#chart-joint-exposure-risk"), [{type: "heatmap", x: xBins, y: yBins, z, text, texttemplate: "%{text}",
        customdata, zmin: 0, zmax: 1, colorscale: [[0, "#f4ebe5"], [.5, "#b98060"], [1, "#763300"]],
        colorbar: {title: "Rischio"},
        hovertemplate: `${esc(exposureX)} %{x} × ${esc(exposureY)} %{y}<br>Rischio medio predetto %{z:.1%}<br>N=%{customdata[0]} · eventi=%{customdata[1]}<br>Rischio KM osservato=${"%{customdata[2]:.1%}"}<extra></extra>`}],
        {...chartLayout(`Quantili ${exposureX}`, `Quantili ${exposureY}`, 360), margin: {l: 95, r: 36, t: 20, b: 62}});
    };
    controls.forEach(control => control.addEventListener("change", drawJointExposure));
    drawJointExposure();
  }
  if (r.dose_response?.length && $("#chart-dose-response")) {
    const controls = ["dose-model", "dose-landmark", "dose-feature"].map(id => $(`#${id}`));
    const drawDose = () => {
      const [model, landmark, feature] = controls.map(control => control.value);
      const rows = r.dose_response.filter(item => String(item.model) === model
        && String(item.landmark) === landmark && item.feature === feature)
        .sort((a, b) => Number(a.exposure_mean) - Number(b.exposure_mean));
      const traces = [
        {type: "scatter", mode: "lines+markers", name: tr("Rischio previsto"),
          x: rows.map(item => item.exposure_mean), y: rows.map(item => item.predicted_risk),
          line: {color: "#186777"}, customdata: rows.map(item => [item.exposure_bin, item.n, item.events]),
          hovertemplate: `${feature} medio %{x:.4g}<br>Predetto %{y:.1%}<br>%{customdata[0]} · N=%{customdata[1]} · eventi=%{customdata[2]}<extra></extra>`},
        {type: "scatter", mode: "lines+markers", name: tr("Rischio osservato KM"),
          x: rows.map(item => item.exposure_mean), y: rows.map(item => item.observed_risk_km),
          line: {color: "#b7763b", dash: "dash"}, customdata: rows.map(item => [item.exposure_bin, item.n, item.events]),
          hovertemplate: `${feature} medio %{x:.4g}<br>KM %{y:.1%}<br>%{customdata[0]} · N=%{customdata[1]} · eventi=%{customdata[2]}<extra></extra>`}
      ];
      plotly($("#chart-dose-response"), traces, chartLayout(feature, "Rischio cumulativo", 350));
    };
    controls.forEach(control => control.addEventListener("change", drawDose));
    drawDose();
  }
  if (r.partial_dependence?.length && $("#chart-partial-dependence")) {
    const controls = ["pdp-model", "pdp-landmark", "pdp-exposure", "pdp-modifier"].map(id => $(`#${id}`));
    const drawPdp = () => {
      const [model, landmark, exposure, modifier] = controls.map(control => control.value);
      const rows = r.partial_dependence.filter(item => String(item.model) === model
        && String(item.landmark) === landmark && item.exposure === exposure && item.modifier === modifier);
      const grouped = rowGroups(rows, item => item.modifier_level);
      const traces = [...grouped].map(([group, values], index) => {
        values.sort((a, b) => a.exposure_value - b.exposure_value);
        return {type: "scatter", mode: "lines+markers", name: group,
          x: values.map(item => item.exposure_value), y: values.map(item => item.predicted_risk),
          line: {color: chartColors[index % chartColors.length]},
          customdata: values.map(item => item.n),
          hovertemplate: `${group}<br>${exposure}: %{x:.4g}<br>Rischio medio previsto: %{y:.1%}<br>N=%{customdata}<extra></extra>`};
      });
      plotly($("#chart-partial-dependence"), traces,
        chartLayout(exposure, "Rischio previsto", 380));
    };
    controls.forEach(control => control.addEventListener("change", drawPdp));
    drawPdp();
  }
  if (r.shap_by_group?.length && $("#chart-shap-by-group")) {
    const controls = [$("#shap-group-model"), $("#shap-group-landmark")];
    const drawShapGroups = () => {
      const [model, landmark] = controls.map(control => control.value);
      const rows = r.shap_by_group.filter(item => String(item.model) === model && String(item.landmark) === landmark);
      const groups = [...new Set(rows.map(item => item.group))].sort((a, b) => a.localeCompare(b, "it", {numeric: true}));
      const features = [...new Set(rows.map(item => item.feature))];
      const lookup = new Map(rows.map(item => [`${item.group}::${item.feature}`, item]));
      const z = groups.map(group => features.map(feature => lookup.get(`${group}::${feature}`)?.mean_abs_shap ?? null));
      const counts = groups.map(group => features.map(feature => lookup.get(`${group}::${feature}`)?.n ?? 0));
      plotly($("#chart-shap-by-group"), [{type: "heatmap", x: features, y: groups, z, customdata: counts,
        colorscale: "Viridis", colorbar: {title: "Mean |SHAP|"},
        hovertemplate: `${esc(rows[0]?.group_column || "Gruppo")}=%{y}<br>Feature %{x}<br>Mean |SHAP|=%{z:.4f}<br>N=%{customdata}<extra></extra>`}],
        {...chartLayout("Feature", rows[0]?.group_column || "Gruppo", Math.max(330, groups.length * 38)),
          margin: {l: 150, r: 35, t: 18, b: 145}, xaxis: {tickangle: -45, automargin: true}});
    };
    controls.forEach(control => control.addEventListener("change", drawShapGroups));
    drawShapGroups();
  }
  if (r.multidimensional_profile?.length && $("#chart-multidimensional-profile")) {
    const controls = [$("#profile-model"), $("#profile-landmark")];
    const drawProfile = () => {
      const [model, landmark] = controls.map(control => control.value);
      const rows = r.multidimensional_profile.filter(item => String(item.model) === model && String(item.landmark) === landmark);
      const groups = [...new Set(rows.map(item => item.risk_group))];
      const features = [...new Set(rows.map(item => item.feature))];
      const lookup = new Map(rows.map(item => [`${item.risk_group}::${item.feature}`, item]));
      const traces = groups.map((group, index) => ({type: "scatter", mode: "lines+markers", name: riskGroupLabel(group),
        x: features, y: features.map(feature => lookup.get(`${group}::${feature}`)?.standardized_mean ?? null),
        customdata: features.map(feature => lookup.get(`${group}::${feature}`)?.n ?? 0),
        line: {color: chartColors[index % chartColors.length]}, marker: {size: 8},
        hovertemplate: `${riskGroupLabel(group)}<br>%{x}<br>Media standardizzata %{y:.2f}<br>N=%{customdata}<extra></extra>`}));
      plotly($("#chart-multidimensional-profile"), traces,
        {...chartLayout("Feature", "Media standardizzata", 380), xaxis: {tickangle: -35, automargin: true}});
    };
    controls.forEach(control => control.addEventListener("change", drawProfile));
    drawProfile();
  }
  if (r.subgroups?.length && $("#chart-incident-risk")) {
    const controls = [$("#incident-model"), $("#incident-group"), $("#incident-metric")];
    const drawIncident = () => {
      const [model, groupColumn, metric] = controls.map(control => control.value);
      const rows = r.subgroups.filter(item => item.model === model && item.group_column === groupColumn);
      if (!rows.length) { $("#chart-incident-risk").innerHTML = `<div class="chart-fallback">Nessun gruppo ha raggiunto la numerosità minima per questa selezione.</div>`; return; }
      const landmarks = [...new Set(rows.map(item => Number(item.landmark)))].sort((a, b) => a - b);
      const groups = [...new Set(rows.map(item => item.group))].sort((a, b) => {
        const mean = value => rows.filter(row => row.group === value).reduce((sum, row) => sum + Number(row[metric] || 0), 0)
          / Math.max(1, rows.filter(row => row.group === value).length);
        return mean(b) - mean(a);
      });
      const lookup = new Map(rows.map(item => [`${item.group}::${item.landmark}`, item]));
      const z = groups.map(group => landmarks.map(landmark => lookup.get(`${group}::${landmark}`)?.[metric] ?? null));
      const text = groups.map(group => landmarks.map(landmark => {
        const row = lookup.get(`${group}::${landmark}`);
        return row ? `${(100 * row[metric]).toFixed(1)}%` : "";
      }));
      const customdata = groups.map(group => landmarks.map(landmark => {
        const row = lookup.get(`${group}::${landmark}`);
        return row ? [row.n, row.events, Number(row.landmark) + Number(row.horizon)] : [0, 0, null];
      }));
      const metricLabel = metric === "observed_risk_km" ? "Rischio cumulativo KM" : "Rischio medio predetto";
      plotly($("#chart-incident-risk"), [{type: "heatmap", x: landmarks.map(value => value === 0 ? "T=0" : `T=${value}`), y: groups, z, text,
        texttemplate: "%{text}", customdata, colorscale: "YlOrRd", zmin: 0, zmax: 1,
        colorbar: {title: "Rischio"}, hovertemplate: `${groupColumn}=%{y}<br>Landmark %{x}<br>${metricLabel} %{z:.1%}<br>N=%{customdata[0]} · eventi=%{customdata[1]}<br>Orizzonte assoluto=%{customdata[2]}<extra></extra>`}],
        {...chartLayout("Landmark", groupColumn, Math.max(310, groups.length * 36)), margin: {l: 190, r: 34, t: 18, b: 55}});
    };
    controls.forEach(control => control.addEventListener("change", drawIncident));
    drawIncident();
  }
  if (r.kaplan_meier_curves?.length && $("#km-landmark")) {
    const select = $("#km-landmark");
    const drawKm = () => {
      const landmark = Number(select.value);
      const curveGroups = rowGroups(r.kaplan_meier_curves.filter(row => Number(row.landmark) === landmark), row => row.group);
      const traces = [...curveGroups].map(([group, rows], index) => {
        rows.sort((a, b) => a.time - b.time);
        return {type: "scatter", mode: "lines", name: group, x: rows.map(row => row.time),
          y: rows.map(row => row.survival), line: {shape: "hv", color: chartColors[index % chartColors.length]},
          customdata: rows.map(row => [row.n, row.events]),
          hovertemplate: `${group}<br>Tempo %{x:.0f}<br>Sopravvivenza %{y:.1%}<br>N=%{customdata[0]} · eventi=%{customdata[1]}<extra></extra>`};
      });
      plotly($("#chart-km-groups"), traces, chartLayout("Tempo dal landmark", "Sopravvivenza", 350));
      const riskRows = (r.subgroup_risk_table || []).filter(row => Number(row.landmark) === landmark)
        .sort((a, b) => a.group.localeCompare(b.group) || a.time - b.time);
      $("#km-risk-rows").innerHTML = riskRows.map(row => `<tr><td>${esc(row.group)}</td><td>${Number(row.time).toLocaleString(localeTag())}</td><td>${Number(row.n_at_risk).toLocaleString(localeTag())}</td><td>${Number(row.events).toLocaleString(localeTag())}</td><td>${Number(row.n).toLocaleString(localeTag())}</td></tr>`).join("");
    };
    select.addEventListener("change", drawKm);
    drawKm();
  }
  const drawCalibration = () => {
    const calibrationModel = $("#calibration-model")?.value || "all";
    const calibrationLandmark = $("#calibration-landmark")?.value;
    const calibrationHorizon = $("#calibration-horizon")?.value;
    const calibrationSeries = $("#calibration-series")?.value || "raw";
    const selectedCalibration = (r.calibration || []).filter(row =>
      (calibrationModel === "all" || row.model === calibrationModel)
      && (calibrationLandmark == null || String(row.landmark) === calibrationLandmark)
      && (calibrationHorizon == null || String(row.horizon) === calibrationHorizon)
      && (calibrationSeries === "both" || row.calibration_series === (calibrationSeries === "isotonic_train_ipcw" ? "isotonic_train_ipcw" : "raw")));
    const calibration = rowGroups(selectedCalibration, row => `${row.model} · ${row.calibration_series === "isotonic_train_ipcw" ? "Isotonic" : "Raw"}`);
    const calibrationTraces = [{type: "scatter", mode: "lines", name: "Calibrazione ideale", x: [0, 1], y: [0, 1],
      line: {color: "#9aaab2", dash: "dash"}, hoverinfo: "skip"}, ...[...calibration].map(([name, rows], index) => {
      rows.sort((a, b) => a.risk_bin - b.risk_bin);
      return {type: "scatter", mode: "lines+markers", name, x: rows.map(row => row.predicted_risk),
        y: rows.map(row => row.observed_risk_km), line: {color: chartColors[index % chartColors.length]},
        customdata: rows.map(row => row.n), hovertemplate: `${name}<br>Predetto %{x:.1%}<br>Osservato %{y:.1%}<br>N=%{customdata}<extra></extra>`};
    })];
    plotly($("#chart-calibration"), calibrationTraces, chartLayout("Rischio predetto", "Rischio osservato KM", 330));
  };
  ["calibration-model", "calibration-landmark", "calibration-horizon", "calibration-series"].forEach(id => {
    const control = $(`#${id}`);
    if (control && !control.dataset.bound) { control.dataset.bound = "1"; control.addEventListener("change", drawCalibration); }
  });
  drawCalibration();
  if (r.calibration_distributions?.length && $("#chart-isotonic-distribution")) {
    const groups = rowGroups(r.calibration_distributions, row => `${row.model} · ${row.series === "isotonic_train_ipcw" ? "Isotonic" : "Raw"}`);
    const traces = [...groups].map(([name, rows], index) => {
      rows.sort((a, b) => a.bin - b.bin);
      return {type: "bar", name, x: rows.map(row => (row.bin_low + row.bin_high) / 2),
        y: rows.map(row => row.count), width: rows.map(row => row.bin_high - row.bin_low),
        marker: {color: chartColors[index % chartColors.length]}, opacity: .52,
        customdata: rows.map(row => [row.bin_low, row.bin_high, row.n_test]),
        hovertemplate: `${name}<br>Rischio %{customdata[0]:.2f}–%{customdata[1]:.2f}<br>N=%{y}<br>Campione=%{customdata[2]}<extra></extra>`};
    });
    plotly($("#chart-isotonic-distribution"), traces,
      {...chartLayout("Rischio predetto a 5 anni", "Numero di soggetti test", 330), barmode: "overlay"});
  }
  const comparisons = rowGroups(r.model_comparisons, row => `T=${row.landmark}`);
  const comparisonTraces = [...comparisons].map(([name, rows], index) => ({
    type: "scatter", mode: "markers", name, x: rows.map(row => row.delta_c_index),
    y: rows.map(row => `${row.model_a} − ${row.model_b}`),
    error_x: {type: "data", symmetric: false, array: rows.map(row => row.ci_high - row.delta_c_index),
      arrayminus: rows.map(row => row.delta_c_index - row.ci_low), visible: true, color: chartColors[index % chartColors.length]},
    marker: {size: 10, color: chartColors[index % chartColors.length]},
    customdata: rows.map(row => [row.ci_low, row.ci_high, row.significance_method === "paper_percentile_ci_excludes_zero"
      ? (row.significant_by_ci ? "IC 95% esclude zero" : "IC 95% include zero")
      : row.significance_method ? "IC descrittivo" : `p bootstrap ${Number(row.bootstrap_p_value).toFixed(3)}`]),
    hovertemplate: `${name}<br>Δ C-index %{x:.3f}<br>IC [%{customdata[0]:.3f}, %{customdata[1]:.3f}]<br>%{customdata[2]}<extra></extra>`
  }));
  const comparisonLayout = chartLayout("Δ C-index con IC 95%", "Confronto", Math.max(300, (r.model_comparisons || []).length * 46));
  comparisonLayout.shapes = [{type: "line", x0: 0, x1: 0, y0: 0, y1: 1, yref: "paper", line: {color: "#8498a2", dash: "dash"}}];
  plotly($("#chart-comparisons"), comparisonTraces, comparisonLayout);
  const towardPaperPair = r.model_comparisons.find(item => item.method === "toward_source_bootstrap"
    && item.significance_method === "paper_percentile_ci_excludes_zero" && item.bootstrap_differences?.length);
  if (towardPaperPair && $("#chart-toward-bootstrap-difference")) {
    const paperLayout = chartLayout("Δ C-index · XGBoost − Cox", "Frequenza", 350);
    paperLayout.bargap = 0.08;
    paperLayout.shapes = [
      {type: "line", x0: 0, x1: 0, y0: 0, y1: 1, yref: "paper", line: {color: "#bd4b48", dash: "dash", width: 2}},
      {type: "line", x0: towardPaperPair.ci_low, x1: towardPaperPair.ci_low, y0: 0, y1: 1, yref: "paper", line: {color: "#384c57", dash: "dot", width: 1.5}},
      {type: "line", x0: towardPaperPair.ci_high, x1: towardPaperPair.ci_high, y0: 0, y1: 1, yref: "paper", line: {color: "#384c57", dash: "dot", width: 1.5}},
    ];
    plotly($("#chart-toward-bootstrap-difference"), [{
      type: "histogram", x: towardPaperPair.bootstrap_differences,
      nbinsx: 30, marker: {color: "#7053a2", line: {color: "#ffffff", width: 0.5}},
      hovertemplate: "Δ C-index %{x:.4f}<br>Ripetizioni %{y}<extra></extra>",
    }], paperLayout);
  }
  if (r.bootstrap_distributions?.length && $("#chart-bootstrap-cindex")) {
    const bootGroups = rowGroups(r.bootstrap_distributions, row => `${row.model} · T=${row.landmark}`);
    const traces = [...bootGroups].map(([name, rows], index) => ({
      type: "violin", name, y: rows.map(row => row.c_index), box: {visible: true},
      meanline: {visible: true}, points: false, line: {color: chartColors[index % chartColors.length]},
      hovertemplate: `${name}<br>C-index %{y:.3f}<extra></extra>`,
    }));
    plotly($("#chart-bootstrap-cindex"), traces, {...chartLayout("Modello e landmark", "C-index bootstrap", 340), violinmode: "group"});
  }
  const auc = rowGroups(r.time_dependent_auc, row => `${row.model} · T=${row.landmark}`);
  const aucTraces = [...auc].map(([name, rows], index) => {
    rows.sort((a, b) => a.horizon - b.horizon);
    return {type: "scatter", mode: "lines+markers", name, x: rows.map(row => row.horizon),
      y: rows.map(row => row.auc), line: {color: chartColors[index % chartColors.length]},
      customdata: rows.map(row => row.n_test), hovertemplate: `${name}<br>Orizzonte %{x}<br>AUC %{y:.3f}<br>N=%{customdata}<extra></extra>`};
  });
  plotly($("#chart-auc"), aucTraces, chartLayout("Orizzonte", "AUC", 350));
  if (r.psm?.length && $("#chart-psm")) {
    const p = r.psm[0];
    plotly($("#chart-psm"), [
      {type: "bar", name: "Rischio KM", x: [`Trattati (${p.treated_value})`, `Controlli (${p.control_value})`],
        y: [p.treated_risk_km * 100, p.control_risk_km * 100], marker: {color: ["#186777", "#763300"]},
        hovertemplate: "%{x}<br>Rischio KM: %{y:.2f}%<extra></extra>"}
    ], {...chartLayout("Gruppo appaiato", "Rischio KM (%)", 280), showlegend: false});
  }
  if (r.scenarios?.length && $("#chart-scenarios")) {
    const scenGroups = rowGroups(r.scenarios, row => `${row.model} · T=${row.landmark}`);
    const scenTraces = [...scenGroups].map(([name, rows], index) => ({
      type: "scatter", mode: "markers", name,
      x: rows.map(row => row.risk_difference * 100),
      y: rows.map(row => row.scenario),
      error_x: {type: "data", symmetric: false,
        array: rows.map(row => (row.risk_difference_ci_high - row.risk_difference) * 100),
        arrayminus: rows.map(row => (row.risk_difference - row.risk_difference_ci_low) * 100),
        visible: true, color: chartColors[index % chartColors.length]},
      marker: {size: 9, color: chartColors[index % chartColors.length]},
      hovertemplate: `${name}<br>%{y}<br>Δ rischio %{x:+.2f} pp<extra></extra>`
    }));
    const scenLayout = chartLayout("Δ rischio (punti percentuali, IC 95%)", "Scenario", Math.max(280, r.scenarios.length * 36));
    scenLayout.shapes = [{type: "line", x0: 0, x1: 0, y0: 0, y1: 1, yref: "paper", line: {color: "#8498a2", dash: "dash"}}];
    plotly($("#chart-scenarios"), scenTraces, scenLayout);
  }
  if (r.rap?.length && $("#chart-rap")) {
    const rapGroups = rowGroups(r.rap, row => `T=${row.landmark}`);
    const rapTraces = [...rapGroups].map(([name, rows], index) => ({
      type: "bar", orientation: "h", name,
      x: rows.map(row => row.risk_advancement_period),
      y: rows.map(row => `${row.exposure} (+${row.exposure_increment})`),
      marker: {color: chartColors[index % chartColors.length]},
      hovertemplate: `${name}<br>%{y}<br>RAP: %{x:.2f} anni eq.<extra></extra>`
    }));
    plotly($("#chart-rap"), rapTraces, {...chartLayout("Anni equivalenti di età (RAP)", "Esposizione", Math.max(280, r.rap.length * 38)), barmode: "group"});
  }
  const hazardGroups = rowGroups(r.cox_hazard_ratios, row => `T=${row.landmark}`);
  const hazardPMethod = r.cox_hazard_ratios?.[0]?.p_value_method || "Bootstrap two-sided";
  const hazardTraces = [...hazardGroups].map(([name, rows], index) => ({
    type: "scatter", mode: "markers", name, x: rows.map(row => row.hazard_ratio),
    y: rows.map(row => row.feature),
    error_x: {type: "data", symmetric: false,
      array: rows.map(row => row.hr_ci_high - row.hazard_ratio),
      arrayminus: rows.map(row => row.hazard_ratio - row.hr_ci_low), visible: true,
      color: chartColors[index % chartColors.length]},
    marker: {size: 8, color: chartColors[index % chartColors.length]},
    customdata: rows.map(row => [row.hr_ci_low, row.hr_ci_high, row.p_value ?? row.bootstrap_p_value]),
    hovertemplate: `${name}<br>%{y}<br>HR %{x:.3f}<br>IC [%{customdata[0]:.3f}, %{customdata[1]:.3f}]<br>${hazardPMethod}: %{customdata[2]:.3g}<extra></extra>`
  }));
  const hazardLayout = chartLayout("Hazard ratio · scala log", "Feature", Math.max(330, (r.cox_hazard_ratios || []).length * 25));
  hazardLayout.xaxis.type = "log";
  hazardLayout.shapes = [{type: "line", x0: 1, x1: 1, y0: 0, y1: 1, yref: "paper", line: {color: "#8498a2", dash: "dash"}}];
  plotly($("#chart-cox-hr"), hazardTraces, hazardLayout);
  const drawCorrelation = (columns, labels, matrix, counts, method, showCoefficients=false) => {
    const metricLabel = method === "spearman" ? "Spearman ρ" : "Pearson r";
    const annotations = showCoefficients && columns.length <= 25
      ? matrix.flatMap((row, i) => row.map((value, j) => value == null || !Number.isFinite(Number(value)) ? null : ({
          x: columns[j], y: labels[i], text: Number(value).toFixed(2), showarrow: false,
          font: {size: Math.max(7, Math.min(10, 220 / columns.length)), color: Math.abs(Number(value)) > .55 ? "#fff" : "#263c4a"}
        }))).filter(Boolean) : [];
    plotly($("#chart-correlations"), [{type: "heatmap", x: columns, y: labels, z: matrix,
      customdata: counts, zmin: -1, zmax: 1, colorscale: "RdBu", reversescale: true,
      colorbar: {title: metricLabel},
      hovertemplate: `%{y} × %{x}<br>${metricLabel}=%{z:.3f}<br>Coppie valide N=%{customdata}<extra></extra>`}],
      {...chartLayout("Feature", "Feature", Math.max(400, columns.length * 20)), margin: {l: 190, r: 55, t: 20, b: 160}, xaxis: {tickangle: -55, automargin: true}, yaxis: {automargin: true}, annotations});
  };
  if (r.correlations?.columns?.length) {
    const methodSelect = $("#correlation-method");
    const shapeSelect = $("#correlation-shape");
    const thresholdInput = $("#correlation-threshold");
    const diagonalInput = $("#correlation-diagonal");
    const labelsInput = $("#correlation-labels");
    const configuredMethod = run.config?.analysis_instances?.correlation?.correlation_method;
    const correlationConfig = run.config?.analysis_instances?.correlation || {};
    if (configuredMethod && methodSelect) methodSelect.value = configuredMethod;
    if (shapeSelect) shapeSelect.value = correlationConfig.heatmap_shape || r.correlations.shape || "full";
    if (thresholdInput) thresholdInput.value = Number(correlationConfig.threshold_abs ?? r.correlations.threshold_abs ?? 0);
    if (diagonalInput) diagonalInput.checked = correlationConfig.show_diagonal ?? r.correlations.show_diagonal ?? true;
    if (labelsInput) labelsInput.checked = correlationConfig.show_coefficients ?? r.correlations.show_coefficients ?? false;
    const drawSelectedCorrelation = () => {
      const method = methodSelect?.value || correlationConfig.correlation_method || "pearson";
      const shape = shapeSelect?.value || correlationConfig.heatmap_shape || r.correlations.shape || "full";
      const showDiagonal = diagonalInput?.checked ?? correlationConfig.show_diagonal ?? r.correlations.show_diagonal ?? true;
      const threshold = Number(thresholdInput?.value ?? correlationConfig.threshold_abs ?? r.correlations.threshold_abs ?? 0);
      const showCoefficients = labelsInput?.checked ?? correlationConfig.show_coefficients ?? r.correlations.show_coefficients ?? false;
      const n = r.correlations.columns.length;
      const z = r.correlations[method].map((row, i) => row.map((value, j) => {
        if (!showDiagonal && i === j) return null;
        if (shape === "lower" && j > i) return null;
        if (shape === "upper" && j < i) return null;
        if (value != null && Number.isFinite(Number(value)) && Math.abs(Number(value)) < threshold) return null;
        return value;
      }));
      drawCorrelation(r.correlations.columns, r.correlations.columns, z, r.correlations.n, method, showCoefficients);
    };
    [methodSelect, shapeSelect, thresholdInput, diagonalInput, labelsInput].filter(Boolean)
      .forEach(control => control.addEventListener("input", drawSelectedCorrelation));
    drawSelectedCorrelation();
  } else {
    const correlationArtifact = (r.artifacts || []).find(item => item.path === "feature_correlations.csv");
    if (correlationArtifact) {
      try {
        const response = await fetch(artifactUrl(run.id, correlationArtifact.path));
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const table = parseCsv(await response.text());
        const labels = table.slice(1).map(row => row[0]);
        const columns = table[0].slice(1);
        const z = table.slice(1).map(row => row.slice(1).map(value => value === "" ? null : Number(value)));
        drawCorrelation(columns, labels, z, labels.map(() => columns.map(() => "N/D")), "pearson");
      } catch (error) { $("#chart-correlations").innerHTML = `<div class="chart-fallback">${esc(error.message)}</div>`; }
    }
  }
}

function parseCsv(text) {
  const rows = [];
  let row = [], value = "", quoted = false;
  for (let i = 0; i < text.length; i++) {
    const char = text[i];
    if (quoted && char === '"' && text[i + 1] === '"') { value += '"'; i++; }
    else if (char === '"') quoted = !quoted;
    else if (char === "," && !quoted) { row.push(value); value = ""; }
    else if ((char === "\n" || char === "\r") && !quoted) {
      if (char === "\r" && text[i + 1] === "\n") i++;
      row.push(value); rows.push(row); row = []; value = "";
    } else value += char;
  }
  if (value.length || row.length) { row.push(value); rows.push(row); }
  return rows.filter(item => item.length > 1 || item[0]);
}

const shapBrowserCache = new Map();
function initializeShapWidgets(run) {
  if (run.config?.analysis_flags?.shap === false) return;
  const shapConfig = run.config?.analysis_instances?.shap || {};
  $$(".shap-widget").forEach(async widget => {
    const landmark = Number(widget.dataset.landmark);
    const select = $(".shap-feature", widget);
    const colorSelect = $(".shap-color", widget);
    const button = $(".shap-update", widget);
    const status = $(".shap-status", widget);
    const chart = $(".shap-chart", widget);
    const beeswarmChart = $(".shap-beeswarm-chart", widget);
    if (beeswarmChart) {
      api(`/api/runs/${encodeURIComponent(run.id)}/explain/beeswarm?landmark=${landmark}&top=${encodeURIComponent(shapConfig.top_k || 20)}`).then(data => {
        const feats = (data.features || []).slice().reverse();
        if (!feats.length) { beeswarmChart.innerHTML = `<div class="chart-fallback">Nessun dato beeswarm disponibile.</div>`; return; }
        const xs = [], ys = [], colors = [], custom = [];
        feats.forEach((f, idx) => {
          f.shap.forEach((sv, j) => {
            const jitter = ((j * 37) % 100 / 100 - 0.5) * 0.44;
            xs.push(sv); ys.push(idx + jitter); colors.push(f.norm[j]); custom.push([f.feature, f.value[j], sv]);
          });
        });
        plotly(beeswarmChart, [{type: "scattergl", mode: "markers", x: xs, y: ys,
          marker: {size: 5, opacity: 0.72, color: colors, colorscale: "RdBu", reversescale: true,
            colorbar: {title: "Valore<br>feature", tickvals: [0, 1], ticktext: [tr("Basso"), tr("Alto")]}},
          customdata: custom, hovertemplate: "%{customdata[0]}<br>Valore: %{customdata[1]:.4g}<br>SHAP: %{customdata[2]:.4f}<extra></extra>"}],
          {...chartLayout("Valore SHAP (impatto sul log-risk)", "Feature", Math.max(340, feats.length * 26)),
            margin: {l: 195, r: 30, t: 16, b: 52}, showlegend: false,
            yaxis: {tickmode: "array", tickvals: feats.map((_, i) => i), ticktext: feats.map(f => f.feature), gridcolor: "#edf1f3", automargin: true},
            shapes: [{type: "line", x0: 0, x1: 0, y0: 0, y1: 1, yref: "paper", line: {color: "#8498a2", dash: "dash"}}]});
      }).catch(() => { beeswarmChart.innerHTML = `<div class="chart-fallback">Beeswarm interattivo non disponibile per questo run.</div>`; });
    }
    try {
      const {features} = await api(`/api/runs/${encodeURIComponent(run.id)}/explain/features?landmark=${landmark}`);
      select.innerHTML = features.map(feature => `<option value="${esc(feature)}">${esc(feature)}</option>`).join("");
      if (!features.length) throw new Error("Il modello non espone feature selezionabili.");
      if (shapConfig.dependence_feature && features.includes(shapConfig.dependence_feature)) select.value = shapConfig.dependence_feature;
      colorSelect.innerHTML = `<option value="">Colore = ${esc(select.value)}</option>`
        + features.filter(feature => feature !== select.value).map(feature => `<option value="${esc(feature)}">${esc(feature)}</option>`).join("");
      if (shapConfig.color_feature && features.includes(shapConfig.color_feature)) colorSelect.value = shapConfig.color_feature;
    } catch (error) {
      status.textContent = error.message;
      return;
    }
    const update = async () => {
      const feature = select.value;
      if (!feature) return;
      const colorFeature = colorSelect.value;
      button.disabled = true;
      status.textContent = "Calcolo SHAP su un campione del test set (massimo 250 casi)…";
      try {
        const key = `${run.id}:${landmark}:${feature}:${colorFeature}`;
        let values = shapBrowserCache.get(key);
        if (!values) {
          const query = new URLSearchParams({landmark: String(landmark), feature, color: colorFeature});
          values = await api(`/api/runs/${encodeURIComponent(run.id)}/explain?${query}`);
          shapBrowserCache.set(key, values);
        }
        const colorValues = values.color?.length ? values.color : values.x;
        const colorLabel = values.color_feature || feature;
        plotly(chart, [{type: "scatter", mode: "markers", name: feature, x: values.x, y: values.shap,
          marker: {size: 6, opacity: .72, color: colorValues, colorscale: "Viridis", showscale: true,
            colorbar: {title: colorLabel}},
          customdata: values.x.map((value, index) => [value, values.shap[index], colorValues[index]]),
          hovertemplate: `${feature}: %{customdata[0]:.4f}<br>Valore SHAP: %{customdata[1]:.4f}<br>${colorLabel}: %{customdata[2]:.4f}<extra></extra>`}],
          {...chartLayout(feature, "Valore SHAP · impatto sul log-risk", 380), showlegend: false,
            shapes: [{type: "line", x0: 0, x1: 1, xref: "paper", y0: 0, y1: 0, line: {color: "#8498a2", dash: "dash"}}]});
        status.textContent = `${values.n.toLocaleString(localeTag())} osservazioni del test set · campione usato in cache per questo modello.`;
      } catch (error) {
        status.textContent = error.message;
      } finally { button.disabled = false; }
    };
    button.addEventListener("click", update);
    select.addEventListener("change", () => {
      const prior = colorSelect.value;
      colorSelect.innerHTML = `<option value="">Colore = ${esc(select.value)}</option>`
        + [...select.options].map(option => option.value).filter(feature => feature !== select.value)
          .map(feature => `<option value="${esc(feature)}">${esc(feature)}</option>`).join("");
      if ([...colorSelect.options].some(option => option.value === prior)) colorSelect.value = prior;
      update();
    });
    colorSelect.addEventListener("change", update);
    update();
  });
}

function riskColor(value) {
  const stops = ["#3b0f70", "#8c2981", "#de4968", "#fe9f6d", "#fcfdbf"];
  const scaled = Math.max(0, Math.min(.999999, value)) * (stops.length - 1);
  const index = Math.floor(scaled), fraction = scaled - index;
  const a = stops[index].match(/[\da-f]{2}/gi).map(part => parseInt(part, 16));
  const b = stops[index + 1].match(/[\da-f]{2}/gi).map(part => parseInt(part, 16));
  return `rgb(${a.map((v, i) => Math.round(v + (b[i] - v) * fraction)).join(",")})`;
}
async function initializeRiskMaps(run) {
  if (!run.results?.spatial_maps?.length) return;
  const elements = $$(".leaflet-map").filter(element => !element._riskMap);
  if (!elements.length) { refreshRiskMapLayouts(); return; }
  if (!window.L) {
    elements.forEach(element => { element.nextElementSibling.textContent = tr("Libreria cartografica non raggiungibile: verifica la connessione e ricarica la pagina."); });
    return;
  }
  const entries = elements.map(element => {
    const status = element.nextElementSibling;
    const map = L.map(element, {preferCanvas: true, scrollWheelZoom: false});
    const base = document.body.dataset.onlineMapTiles === "1" ? L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
      maxZoom: 19, attribution: '<a href="https://www.openstreetmap.org/copyright">© OpenStreetMap</a> contributors'}).addTo(map) : null;
    const legend = L.control({position: "bottomright"});
    legend.onAdd = () => {
      const control = L.DomUtil.create("div", "risk-map-legend");
      control.innerHTML = `<strong>${tr("Rischio medio predetto")}</strong><i class="risk-gradient"></i><div><span class="risk-min">—</span><span class="risk-max">—</span></div><small>${tr("scala comune · cap P95")}</small>`;
      L.DomEvent.disableClickPropagation(control);
      return control;
    };
    legend.addTo(map);
    element._riskMap = map;
    return {element, status, map, base, legend,
      index: Number(element.dataset.mapIndex),
      resolution: $(".map-resolution select", element.closest(".map-card")),
      minN: $(".map-min-n select", element.closest(".map-card")),
      variable: $(".map-variable select", element.closest(".map-card")), currentData: null};
  });
  const fetchGrid = entry => {
    const query = new URLSearchParams({resolution: entry.resolution.value, min_n: entry.minN?.value || "1"});
    return api(`/api/runs/${encodeURIComponent(run.id)}/map-data/${entry.index}?${query}`);
  };
  const availableMapLayers = data => {
    const layers = [{key: "risk", label: tr("Rischio predetto")}];
    const exposureNames = [...new Set(data.points.flatMap(point => Object.keys(point.exposures || {})))].sort();
    const sesNames = [...new Set(data.points.flatMap(point => Object.keys(point.ses || {})))].sort();
    const rapNames = [...new Set(data.points.flatMap(point => Object.keys(point.rap || {})))].sort();
    const shapNames = [...new Set(data.points.flatMap(point => Object.keys(point.shap || {})))].sort();
    const metadata = data.metric_metadata || {};
    exposureNames.forEach(name => layers.push({key: `exposure::${name}`, label: `${tr("Esposizione")} · ${name}`}));
    sesNames.forEach(name => layers.push({key: `ses::${name}`, label: `SES · ${name}`}));
    rapNames.forEach(name => layers.push({key: `rap::${name}`, label: metadata[`rap::${name}`]?.label || `RAP · ${name}`, unit: metadata[`rap::${name}`]?.unit || tr("anni equivalenti")}));
    shapNames.forEach(name => layers.push({key: `shap::${name}`, label: metadata[`shap::${name}`]?.label || `SHAP · ${name}`, unit: metadata[`shap::${name}`]?.unit || tr("contributo al log-risk")}));
    if (data.points.some(point => Number.isFinite(Number(point.custom_index)))) layers.push({key: "custom", label: data.custom_index_label || "Indice personalizzato"});
    return layers;
  };
  entries.forEach(entry => {
    const mapOptions = run.config?.analysis_instances?.spatial_map || {};
    const hotOptions = run.config?.analysis_instances?.spatial_hotspots || {};
    if (mapOptions.resolution) entry.resolution.value = String(mapOptions.resolution);
    if (mapOptions.min_cell_n) entry.minN.value = String(mapOptions.min_cell_n);
    entry.resolution.disabled = true;
    entry.status.textContent = tr("Aggregazione delle coordinate e caricamento celle…");
  });
  const initial = await Promise.all(entries.map(async entry => {
    try { return {data: await fetchGrid(entry)}; }
    catch (error) { return {error}; }
  }));
  const risks = initial.flatMap(item => (item.data?.points || []).map(point => Number(point.risk)).filter(Number.isFinite));
  const sortedRisks = risks.sort((a, b) => a - b);
  const riskMin = sortedRisks.length ? sortedRisks[0] : 0;
  const riskCap = sortedRisks.length ? sortedRisks[Math.floor((sortedRisks.length - 1) * .95)] : 1;
  const riskSpan = Math.max(1e-9, riskCap - riskMin);
  const formatRisk = value => new Intl.NumberFormat(localeTag(), {style: "percent", maximumFractionDigits: 1}).format(value);
  entries.forEach((entry, index) => {
    const {data, error} = initial[index];
    entry.resolution.disabled = false;
    if (error) { entry.status.textContent = error.message; }
    else {
      entry.currentData = data;
      const availableLayers = availableMapLayers(data);
      entry.variable.innerHTML = availableLayers.map(layer => `<option value="${esc(layer.key)}">${esc(layer.label)}</option>`).join("");
      const requestedMetric = data.default_metric || "risk";
      const preferred = availableLayers.find(layer => layer.key === requestedMetric || layer.key.startsWith(`${requestedMetric}::`));
      if (preferred) entry.variable.value = preferred.key;
      entry.layers = availableLayers;
      drawGrid(entry, data);
      entry.variable.addEventListener("change", () => drawGrid(entry, entry.currentData));
    }
    const reloadGrid = async () => {
      entry.resolution.disabled = true; if (entry.minN) entry.minN.disabled = true;
      entry.status.textContent = tr("Aggiornamento della griglia…");
      try {
        entry.currentData = await fetchGrid(entry);
        const selectedLayer = entry.variable.value;
        const availableLayers = availableMapLayers(entry.currentData);
        entry.layers = availableLayers;
        entry.variable.innerHTML = availableLayers.map(layer => `<option value="${esc(layer.key)}">${esc(layer.label)}</option>`).join("");
        if (availableLayers.some(layer => layer.key === selectedLayer)) entry.variable.value = selectedLayer;
        drawGrid(entry, entry.currentData);
      }
      catch (mapError) { entry.status.textContent = mapError.message; }
      finally { entry.resolution.disabled = false; if (entry.minN) entry.minN.disabled = false; }
    };
    entry.resolution.addEventListener("change", reloadGrid);
    entry.minN?.addEventListener("change", reloadGrid);
  });
  function drawGrid(entry, data) {
    if (entry.map._riskLayer) entry.map.removeLayer(entry.map._riskLayer);
    const layer = L.featureGroup();
    const renderer = L.canvas({padding: .3});
    const variableKey = entry.variable.value || "risk";
    const variable = entry.layers?.find(item => item.key === variableKey) || {key: "risk", label: tr("Rischio predetto")};
    const valueFor = point => variable.key === "risk" ? Number(point.risk)
      : variable.key === "custom" ? Number(point.custom_index)
      : variable.key.startsWith("exposure::") ? Number(point.exposures?.[variable.key.slice(10)])
      : variable.key.startsWith("ses::") ? Number(point.ses?.[variable.key.slice(5)])
      : variable.key.startsWith("rap::") ? Number(point.rap?.[variable.key.slice(5)])
      : variable.key.startsWith("shap::") ? Number(point.shap?.[variable.key.slice(6)]) : NaN;
    const layerValues = data.points.map(valueFor).filter(Number.isFinite).sort((a, b) => a - b);
    const layerMin = variable.key === "risk" ? riskMin : (layerValues[0] ?? 0);
    const layerCap = variable.key === "risk" ? riskCap : (layerValues[Math.floor((layerValues.length - 1) * .95)] ?? 1);
    const layerSpan = Math.max(1e-9, layerCap - layerMin);
    const legendContainer = entry.legend.getContainer();
    if (legendContainer) {
      $("strong", legendContainer).textContent = variable.label;
      $(".risk-min", legendContainer).textContent = variable.key === "risk" ? formatRisk(layerMin) : layerMin.toPrecision(3);
      $(".risk-max", legendContainer).textContent = variable.key === "risk" ? `≥${formatRisk(layerCap)}` : `≥${layerCap.toPrecision(3)}`;
      $("small", legendContainer).textContent = `${variable.unit ? `${variable.unit} · ` : ""}${tr(variable.key === "risk" ? "scala comune · cap P95" : "scala locale · cap P95")}`;
    }
    data.points.forEach(point => {
      const value = valueFor(point);
      if (!Number.isFinite(value)) return;
      const normalized = Math.max(0, Math.min(1, (value - layerMin) / layerSpan));
      const marker = L.circleMarker([point.lat, point.lon], {renderer,
        radius: Math.min(15, 4 + Math.log2(point.n + 1) * 1.15),
        color: point.hotspot ? "#623d82" : "#fff", weight: point.hotspot ? 2 : .8,
        fillColor: riskColor(normalized), fillOpacity: .88});
      const exposureInfo = Object.entries(point.exposures || {}).map(([name, value]) => `<br>${esc(name)}: ${Number(value).toFixed(2)}`).join("");
      const sesInfo = Object.entries(point.ses || {}).map(([name, value]) => `<br>SES · ${esc(name)}: ${Number(value).toFixed(2)}`).join("");
      const areaInfo = point.area ? `<br>${tr("Zona prevalente")}: ${esc(point.area)}` : "";
      const metricKey = variable.key.startsWith("rap::") || variable.key.startsWith("shap::") ? variable.key : null;
      const metricN = metricKey ? Number(point.metric_n?.[metricKey]) : null;
      const metricNInfo = metricKey ? `<br>${tr("Osservazioni con layer disponibile")}: ${Number.isFinite(metricN) ? metricN : 0} di ${point.n}` : "";
      const hotspotInfo = data.hotspots_enabled && point.hotspot ? `<br><b>${tr("Hotspot di rischio")} (P${Math.round((data.hotspot_quantile || .9) * 100)})</b>` : "";
      marker.bindTooltip(`<b>${esc(variable.label)}: ${variable.key === "risk" ? formatRisk(value) : Number(value).toPrecision(4)}</b><br>${tr("Rischio medio predetto")}: ${formatRisk(point.risk)}<br>${tr("N nella cella")}: ${point.n.toLocaleString(localeTag())} · ${data.resolution} m${metricNInfo}${areaInfo}${hotspotInfo}${exposureInfo}${sesInfo}`, {sticky: true});
      layer.addLayer(marker);
    });
    layer.addTo(entry.map);
    entry.map._riskLayer = layer;
    if (entry.map._layerControl) entry.map.removeControl(entry.map._layerControl);
    entry.map._layerControl = L.control.layers({"OpenStreetMap": entry.base}, {[tr("Griglia rischio")]: layer}, {collapsed: false}).addTo(entry.map);
    if (layer.getLayers().length && !entry.map._riskAutoFitDone) {
      entry.map.fitBounds(layer.getBounds().pad(.08), {animate: false});
      entry.map._riskAutoFitDone = true;
    }
    const english = window.VERAI18n?.locale === "en";
    const count = data.count.toLocaleString(localeTag()), cells = data.cells.toLocaleString(localeTag());
    const suppressed = data.suppressed_cells ? (english
      ? ` (${data.suppressed_cells.toLocaleString(localeTag())} cells below ${data.min_n} suppressed)`
      : ` (${data.suppressed_cells.toLocaleString(localeTag())} celle < ${data.min_n} soppresse)`) : "";
    const hotspot = data.hotspots_enabled ? (english
      ? ` · hotspots above P${Math.round((data.hotspot_quantile || .9) * 100)} of predicted risk`
      : ` · hotspot sopra P${Math.round((data.hotspot_quantile || .9) * 100)} del rischio`) : "";
    const coordinateReference = data.converted
      ? (english ? ` · coordinates converted from ${data.source_crs}` : ` · coordinate convertite da ${data.source_crs}`)
      : (english ? " · WGS84 coordinates" : " · coordinate WGS84");
    entry.status.textContent = english
      ? `${count} observations aggregated into ${cells} cells${suppressed} · layer: ${variable.label}${hotspot}${coordinateReference}.`
      : `${count} osservazioni aggregate in ${cells} celle${suppressed} · layer: ${variable.label}${hotspot}${coordinateReference}.`;
    refreshRiskMapLayouts(entry.element.closest(".results-tab-pane") || entry.element);
  }
}

function refreshRiskMapLayouts(container = document) {
  requestAnimationFrame(() => {
    $$(".leaflet-map", container).forEach(element => {
      const map = element._riskMap;
      if (!map) return;
      const pane = element.closest(".results-tab-pane");
      const view = element.closest("#view-results");
      if ((pane && !pane.classList.contains("active")) || (view && !view.classList.contains("active"))) return;
      map.invalidateSize({pan: false, animate: false});
      const layer = map._riskLayer;
      if (layer?.getLayers().length && !map._riskAutoFitDone) {
        map.fitBounds(layer.getBounds().pad(.08), {animate: false});
        map._riskAutoFitDone = true;
      }
    });
  });
}
window.SMCRiskMapsRefresh = refreshRiskMapLayouts;
window.addEventListener("resize", () => refreshRiskMapLayouts(document));

function startPolling() {
  if (state.pollTimer) clearInterval(state.pollTimer);
  state.pollTimer = setInterval(refreshActiveRun, 2500);
}

async function uploadFile(event) {
  event.preventDefault();
  const file = $("#dataset-file").files[0]; if (!file) return;
  const message = $("#upload-message"); message.classList.remove("hidden", "error"); message.textContent = `Caricamento e lettura di ${file.name}…`;
  const form = new FormData(); form.append("file", file);
  try {
    const dataset = await api("/api/datasets", {method:"POST", body:form});
    state.selectedDataset = dataset.id; message.textContent = `${dataset.name}: ${Number(dataset.profile.rows).toLocaleString(localeTag())} righe e ${dataset.profile.columns_count} colonne.`;
    $("#dataset-file").value = ""; await refreshAll(); go("dataset"); toast("Dataset importato e profilato.");
  } catch (error) { message.classList.add("error"); message.textContent = error.message; }
}
async function importReferenceDataset() {
  const filename = $("#reference-dataset-select").value;
  if (!filename) return;
  const button = $("#reference-dataset-add");
  button.disabled = true;
  try {
    const dataset = await api("/api/datasets/from-reference", {method: "POST",
      headers: {"Content-Type": "application/json"}, body: JSON.stringify({filename})});
    state.selectedDataset = dataset.id;
    await refreshAll();
    go("dataset");
    toast(`${dataset.name} aggiunto con hash SHA-256 registrato.`);
  } catch (error) {
    toast(error.message, true);
  } finally { button.disabled = false; }
}
function applyEpidemiologyPreset() {
  const enabled = new Set([
    "analysis-bootstrap", "analysis-model-comparison", "analysis-importance",
    "analysis-shap", "analysis-brier", "analysis-subgroup",
    "analysis-spatial-map", "analysis-spatial-hotspots",
  ]);
  $$('input[type="checkbox"][id^="analysis-"]').forEach(input => {
    input.checked = enabled.has(input.id);
  });
  $$('input[name="model"]').forEach(input => {
    input.checked = ["Cox PH", "XGBoost Cox"].includes(input.value);
  });
  $("#mode-baseline").checked = true;
  $("#mode-landmark").checked = false;
  syncAnalysisControls();
  renderConfigSummary();
}

function getRunConfig() {
  const preset = $("#reference-preset").value;
  const epidemiology = preset === "epidemiology";
  const hasCoordinates = Boolean($("#analysis-latitude-column").value && $("#analysis-longitude-column").value);
  const modes = [];
  if ($("#mode-baseline").checked) modes.push("baseline");
  if ($("#mode-landmark").checked) modes.push("landmark");
  const landmarks = $("#landmarks").value.split(",").map(v => v.trim()).filter(Boolean).map(Number);
  const rawHorizons = $("#evaluation-horizons").value.split(",").map(value => value.trim()).filter(Boolean);
  const evaluationHorizons = rawHorizons.map(Number);
  if (($("#analysis-brier").checked || $("#analysis-time-auc").checked) && (!evaluationHorizons.length || evaluationHorizons.some(value => !Number.isFinite(value) || value <= 0))) {
    throw new Error("Inserisci orizzonti di valutazione positivi, separati da virgola.");
  }
  let valueMaps;
  try { valueMaps = JSON.parse($("#value-mappings").value || "{}"); }
  catch { throw new Error("La mappatura deve essere un JSON valido."); }
  const excludedFeatures = $$("#excluded-features option:checked").map(option => option.value);
  const selectedFeatures = $$("input[name=feature]:checked").map(x => x.value).filter(column => !excludedFeatures.includes(column));
  return {
    presentation_profile: epidemiology ? "epidemiology" : null,
    reference_preset: preset && !epidemiology && !preset.startsWith("custom:") ? preset : null,
    time_col: $("#time-column").value,
    event_col: $("#event-column").value,
    event_value: $("#event-value").value,
    time_unit: $("#time-unit").value.trim() || "unità temporali",
    features: selectedFeatures,
    models: getChosenModels(), modes, landmarks,
    test_size: Number($("#test-size").value), seed: Number($("#seed").value),
    bootstrap_reps: Number($("#bootstrap-reps").value),
    model_params: readModelParams(),
    analysis_flags: {
      bootstrap_ci: $("#analysis-bootstrap").checked,
      feature_importance: $("#analysis-importance").checked,
      shap: $("#analysis-shap").checked && getChosenModels().includes("XGBoost Cox") && $("#analysis-importance").checked,
      brier_calibration: $("#analysis-brier").checked,
      time_dependent_auc: $("#analysis-time-auc").checked,
      model_comparison: $("#analysis-model-comparison").checked,
      age_baseline: $("#analysis-age-baseline").checked,
      subgroup: $("#analysis-subgroup").checked && (!epidemiology || Boolean($("#analysis-group-column").value)),
      dose_response: $("#analysis-dose-response").checked,
      joint_exposure_analysis: $("#analysis-joint-exposures").checked,
      clinical_synergy: $("#analysis-clinical-synergy").checked,
      partial_dependence: $("#analysis-partial-dependence").checked,
      shap_by_group: $("#analysis-shap-by-group").checked,
      multidimensional_profile: $("#analysis-profile").checked,
      propensity_score_matching: $("#analysis-psm").checked,
      spatial_risk_map: $("#analysis-spatial-map").checked && (!epidemiology || hasCoordinates),
      spatial_hotspots: $("#analysis-spatial-hotspots").checked && (!epidemiology || hasCoordinates),
      exposure_scenario: $("#analysis-scenario").checked,
      risk_advancement_period: $("#analysis-rap").checked,
      feature_correlation: $("#analysis-correlation").checked,
      cox_hazard_ratios: $("#analysis-cox-hr").checked,
    },
    analysis_options: {
      age_column: $("#analysis-age-column").value || null,
      group_column: $("#analysis-group-column").value || null,
      subject_id_column: $("#analysis-subject-id").value || null,
      correlation_features: $$("#analysis-correlation-features option:checked").map(option => option.value),
      scenario_features: $$("#analysis-scenario-features option:checked").map(option => option.value),
      clinical_features: $$("#analysis-clinical-features option:checked").map(option => option.value),
      scenario_increase_pct: Number($("#analysis-scenario-increase").value),
      scenario_targets: (() => { try { return JSON.parse($("#analysis-scenario-targets").value || "{}"); } catch { throw new Error("I target scenario devono essere un JSON valido."); } })(),
      horizon: Number($("#analysis-horizon").value),
      rap_increment: Number($("#analysis-rap-increment").value),
      treatment_column: $("#analysis-treatment-column").value || null,
      treatment_value: $("#analysis-treatment-value").value.trim(),
      psm_confounders: $$("#analysis-psm-confounders option:checked").map(option => option.value),
      psm_caliper: Number($("#analysis-psm-caliper").value),
      latitude_column: $("#analysis-latitude-column").value || null,
      longitude_column: $("#analysis-longitude-column").value || null,
      coordinate_crs: $("#analysis-coordinate-crs").value.trim() || "AUTO",
      spatial_ses_column: $("#analysis-spatial-ses").value || null,
    },
    evaluation_horizons: evaluationHorizons,
    preprocessing: {
      excluded_features: excludedFeatures,
      row_filters: readCohortFilters(),
      value_maps: valueMaps,
      numeric_imputation: $("#numeric-imputation").value,
      numeric_constant: Number($("#numeric-constant").value),
      categorical_imputation: $("#categorical-imputation").value,
      categorical_constant: $("#categorical-constant").value,
      categorical_encoding: $("#categorical-encoding").value,
      scaling: $("#preprocessing-scaling").value,
      column_rules: {
        numeric_imputation: {method: $("#numeric-imputation").value, columns: $$("#numeric-imputation-columns option:checked").map(option => option.value)},
        categorical_imputation: {method: $("#categorical-imputation").value, columns: $$("#categorical-imputation-columns option:checked").map(option => option.value)},
        categorical_encoding: {method: $("#categorical-encoding").value, columns: $$("#categorical-encoding-columns option:checked").map(option => option.value)},
        scaling: {method: $("#preprocessing-scaling").value, columns: $$("#scaling-columns option:checked").map(option => option.value)},
      },
      aggregation: {
        group_by: $("#aggregation-enabled").checked ? $$("#aggregation-groups option:checked").map(option => option.value) : [],
        numeric: $("#aggregation-numeric").value,
        categorical: $("#aggregation-categorical").value,
        time: $("#aggregation-time").value,
        event: $("#aggregation-event").value,
      },
      sampling: {
        rows: $("#sample-rows").value ? Number($("#sample-rows").value) : null,
        stratified: $("#sample-stratified").checked,
        stratify_by: $("#sample-stratified").checked ? $$("#sample-stratify option:checked").map(option => option.value) : [],
        numeric_bins: Number($("#sample-bins").value),
      },
    },
    feature_roles: Object.fromEntries(Object.entries(roleNames).map(([role]) => [role, selectedFeatures.filter(column => (selectedDataset()?.profile.roles?.[role] || []).includes(column))])),
  };
}
async function startRun(event) {
  event.preventDefault(); const message = $("#run-form-message"); message.textContent = "";
  const ds = selectedDataset(); if (!ds) { message.textContent = "Carica e seleziona un dataset."; return; }
  let config;
  try { config = getRunConfig(); } catch (error) { message.textContent = error.message; return; }
  if (!config.time_col || !config.event_col) { message.textContent = "Seleziona durata ed evento."; return; }
  if (!config.features.length) { message.textContent = "Seleziona almeno una feature."; return; }
  const colMap = new Map((ds.profile.columns || []).map(c => [c.name, c]));
  const prep = config.preprocessing;
  if (prep.row_filters.some(rule => !rule.column || (!["is_null", "not_null"].includes(rule.operator) && !String(rule.value).trim()))) {
    message.textContent = "Completa ogni criterio di coorte oppure rimuovilo prima di avviare."; return;
  }
  if (!prep.aggregation.group_by.length) {
    const uncovered = missingFeatureRules(config.features).filter(rule => rule.missing.length);
    if (uncovered.length) {
      message.textContent = uncovered.map(rule =>
        `${tr(rule.label)}: ${rule.missing.map(column => `${column.name} (${column.missing})`).join(", ")}`
      ).join(" · ") + `. ${tr("Apri Preprocessing e applica la correzione suggerita.")}`;
      return;
    }
  }
  if (prep.categorical_encoding === "none") {
    const rawCat = config.features.filter(c => !colMap.get(c)?.numeric);
    if (rawCat.length) {
      message.textContent = `Feature categoriche senza codifica: ${rawCat.slice(0, 6).join(", ")}. Seleziona OneHotEncoder o OrdinalEncoder nello step Prepara.`;
      toast("Seleziona una codifica per le feature categoriche.", true);
      return;
    }
  }
  if (!config.models.length || !config.modes.length) { message.textContent = "Seleziona almeno un modello e un percorso."; return; }
  if ($("#analysis-age-baseline").checked && !config.analysis_options.age_column) { message.textContent = "Seleziona la feature età per il benchmark."; return; }
  if ($("#analysis-subgroup").checked && !config.analysis_options.group_column) { message.textContent = "Seleziona una feature per i sottogruppi."; return; }
  if ($("#analysis-dose-response").checked && !config.analysis_options.scenario_features.length) { message.textContent = "Seleziona almeno una feature numerica per la dose-response."; return; }
  if ($("#analysis-joint-exposures").checked && (config.analysis_options.scenario_features.length < 2 || config.analysis_options.scenario_features.length > 6)) { message.textContent = "Seleziona da due a sei esposizioni numeriche per l'analisi congiunta."; return; }
  if ($("#analysis-clinical-synergy").checked && (!config.analysis_options.scenario_features.length || !config.analysis_options.clinical_features.length)) { message.textContent = "Per la matrice clinica seleziona almeno un'esposizione e una variabile clinica/demografica."; return; }
  if ($("#analysis-partial-dependence").checked && (!config.analysis_options.scenario_features.length || !config.analysis_options.clinical_features.length)) { message.textContent = "Per la PDP seleziona esposizioni e modificatori clinici o SES."; return; }
  if ($("#analysis-profile").checked && new Set([...config.analysis_options.scenario_features, ...config.analysis_options.clinical_features]).size < 3) { message.textContent = "Per il profilo multidimensionale seleziona almeno tre feature numeriche."; return; }
  if ($("#analysis-psm").checked && (!config.analysis_options.treatment_column || !config.analysis_options.treatment_value || !config.analysis_options.psm_confounders.length)) { message.textContent = "Per il PSM seleziona trattamento, valore trattato e almeno un confondente pre-trattamento."; return; }
  if ($("#analysis-spatial-map").checked && (!config.analysis_options.latitude_column || !config.analysis_options.longitude_column || config.analysis_options.latitude_column === config.analysis_options.longitude_column)) { message.textContent = "Per la mappa seleziona due colonne numeriche diverse: latitudine e longitudine."; return; }
  if (($("#analysis-scenario").checked || $("#analysis-rap").checked) && !config.analysis_options.scenario_features.length) { message.textContent = "Seleziona almeno una feature numerica di esposizione."; return; }
  if ($("#analysis-rap").checked && !config.models.includes("Cox PH")) { message.textContent = "Seleziona Cox PH per calcolare il Risk Advancement Period."; return; }
  if ($("#aggregation-enabled").checked && !config.preprocessing.aggregation.group_by.length) { message.textContent = "Seleziona almeno una colonna per l'aggregazione."; return; }
  if (config.preprocessing.sampling.rows && config.preprocessing.sampling.rows < 20) { message.textContent = "La sotto-coorte deve contenere almeno 20 righe."; return; }
  if (config.preprocessing.sampling.rows && config.preprocessing.sampling.stratified && !config.preprocessing.sampling.stratify_by.length) { message.textContent = "Seleziona almeno una variabile per stratificare il campionamento."; return; }
  if (config.modes.includes("landmark") && (!config.landmarks.length || config.landmarks.some(n => !Number.isInteger(n) || n < 0))) { message.textContent = "Inserisci landmark interi non negativi."; return; }
  const button = $("#start-run"); button.disabled = true; button.textContent = "Avvio…";
  try {
    const run = await api("/api/runs", {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({dataset_id:ds.id, config})});
    state.activeRun = run.id; await refreshAll(); go("runs"); toast(`Run ${run.id} avviato.`);
  } catch (error) { message.textContent = error.message; }
  finally { button.disabled = false; button.innerHTML = "▶ Avvia pipeline"; }
}

$("#navigation").addEventListener("click", event => { const item = event.target.closest("[data-view]"); if (item) go(item.dataset.view); });
$$('[data-goto]').forEach(el => el.addEventListener("click", () => go(el.dataset.goto)));
$("#upload-form").addEventListener("submit", uploadFile);
$("#reference-dataset-add").addEventListener("click", importReferenceDataset);
$("#start-run").addEventListener("click", startRun);
$("#refresh-button").addEventListener("click", refreshAll);
$("#refresh-runs").addEventListener("click", refreshAll);
$("#config-dataset").addEventListener("change", event => {
  state.selectedDataset = event.target.value; renderDatasets(); renderConfig();
  const preset = $("#reference-preset").value;
  if (preset && preset !== "epidemiology") applyReferencePreset(preset);
});
$("#reference-preset").addEventListener("change", event => applyReferencePreset(event.target.value));
$("#save-custom-preset")?.addEventListener("click", async () => {
  const name = prompt(tr("Nome del preset personalizzato:"));
  if (!name || !name.trim()) return;
  try {
    const config = getRunConfig();
    const saved = await api("/api/custom-presets", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({name: name.trim(), config})});
    await refreshAll();
    $("#reference-preset").value = `custom:${saved.id}`;
    $("#delete-custom-preset")?.classList.remove("hidden");
    toast(`Preset "${saved.name}" salvato.`);
  } catch (error) { toast(error.message, true); }
});
$("#delete-custom-preset")?.addEventListener("click", async () => {
  const val = $("#reference-preset").value;
  if (!val.startsWith("custom:")) return;
  if (!confirm(tr("Eliminare il preset personalizzato selezionato?"))) return;
  try {
    await api(`/api/custom-presets/${encodeURIComponent(val.slice(7))}`, {method: "DELETE"});
    $("#reference-preset").value = "";
    await refreshAll();
    toast("Preset personalizzato eliminato.");
  } catch (error) { toast(error.message, true); }
});
$("#event-column").addEventListener("change", () => { populateEventValues(); updateRoleTargetState(); updateAggregationControls(); });
$("#time-column").addEventListener("change", () => { updateRoleTargetState(); updateAggregationControls(); });
$("#analysis-subject-id").addEventListener("change", () => {
  const subject = $("#analysis-subject-id").value;
  const matchingFeature = $$('input[name="feature"]').find(input => input.value === subject);
  if (matchingFeature?.checked) {
    matchingFeature.checked = false;
    updateAnalysisOptionChoices(selectedDataset()?.profile.columns || []);
  }
  syncAnalysisControls();
  renderConfigSummary();
});
$("#sample-stratified").addEventListener("change", () => { updateSamplingControls(); renderConfigSummary(); });
$("#add-cohort-filter").addEventListener("click", () => {
  const columns = selectedDataset()?.profile.columns || [];
  const firstNumeric = columns.find(column => column.numeric && ![ $("#time-column").value, $("#event-column").value ].includes(column.name));
  state.cohortFilters.push({column: firstNumeric?.name || "", operator: "gte", value: ""});
  renderCohortFilters(columns); renderConfigSummary();
});
$("#cohort-filter-list").addEventListener("click", event => {
  const button = event.target.closest("[data-remove-cohort-filter]");
  if (!button) return;
  const index = Number(button.dataset.removeCohortFilter);
  if (Number.isInteger(index)) state.cohortFilters.splice(index, 1);
  renderCohortFilters(); renderConfigSummary();
});
$("#cohort-filter-list").addEventListener("input", () => { state.cohortFilters = readCohortFilters(); renderConfigSummary(); });
$("#cohort-filter-list").addEventListener("change", event => {
  state.cohortFilters = readCohortFilters();
  if (event.target.matches("[data-filter-operator]")) renderCohortFilters();
  renderConfigSummary();
});
["#sample-rows", "#sample-stratify", "#sample-bins", "#excluded-features", "#numeric-imputation", "#numeric-imputation-columns", "#numeric-constant", "#categorical-imputation", "#categorical-imputation-columns", "#categorical-constant", "#categorical-encoding", "#categorical-encoding-columns", "#preprocessing-scaling", "#scaling-columns", "#aggregation-enabled", "#aggregation-groups", "#aggregation-numeric", "#aggregation-categorical", "#aggregation-time", "#aggregation-event", "#time-unit", "#analysis-brier", "#analysis-time-auc", "#evaluation-horizons", "#analysis-model-comparison", "#analysis-age-baseline", "#analysis-subgroup", "#analysis-dose-response", "#analysis-joint-exposures", "#analysis-clinical-synergy", "#analysis-partial-dependence", "#analysis-profile", "#analysis-clinical-features", "#analysis-psm", "#analysis-spatial-map", "#analysis-spatial-hotspots", "#analysis-latitude-column", "#analysis-longitude-column", "#analysis-coordinate-crs", "#analysis-spatial-ses", "#analysis-subject-id", "#analysis-correlation-features", "#analysis-shap-by-group", "#analysis-treatment-column", "#analysis-treatment-value", "#analysis-psm-confounders", "#analysis-psm-caliper", "#analysis-scenario", "#analysis-rap", "#analysis-correlation", "#analysis-cox-hr", "#analysis-group-column", "#analysis-age-column", "#analysis-scenario-features", "#analysis-scenario-increase", "#analysis-scenario-targets", "#analysis-horizon", "#analysis-rap-increment"].forEach(sel => $(sel).addEventListener("change", () => { updatePreprocessingColumnChoices(); updateAggregationControls(); updateSamplingControls(); syncAnalysisControls(); renderConfigSummary(); }));
$("#add-value-map").addEventListener("click", () => {
  const columns = selectedDataset()?.profile.columns || [];
  const host = $("#value-map-rows");
  if (host.querySelector(".mapping-empty")) host.innerHTML = "";
  host.insertAdjacentHTML("beforeend", valueMapRowMarkup(columns, {column: columns[0]?.name || ""}));
  syncValueMaps();
});
$("#value-map-rows").addEventListener("input", () => { syncValueMaps(); renderConfigSummary(); });
$("#value-map-rows").addEventListener("change", () => { syncValueMaps(); renderConfigSummary(); });
$("#value-map-rows").addEventListener("click", event => {
  if (!event.target.closest("[data-map-remove]")) return;
  event.target.closest(".value-map-row").remove();
  if (!$("#value-map-rows").querySelector(".value-map-row")) $("#value-map-rows").innerHTML = `<p class="mapping-empty">Nessuna regola: i valori restano invariati.</p>`;
  syncValueMaps(); renderConfigSummary();
});
$("#add-scenario-target").addEventListener("click", () => {
  const columns = (selectedDataset()?.profile.columns || []).filter(column => column.numeric
    && $$('input[name="feature"]:checked').some(input => input.value === column.name));
  const host = $("#scenario-target-rows");
  if (host.querySelector(".mapping-empty")) host.innerHTML = "";
  host.insertAdjacentHTML("beforeend", scenarioTargetRowMarkup(columns, {column: columns[0]?.name || ""}));
  syncScenarioTargets();
});
$("#scenario-target-rows").addEventListener("input", () => { syncScenarioTargets(); renderConfigSummary(); });
$("#scenario-target-rows").addEventListener("change", () => { syncScenarioTargets(); renderConfigSummary(); });
$("#scenario-target-rows").addEventListener("click", event => {
  if (!event.target.closest("[data-scenario-remove]")) return;
  event.target.closest(".scenario-target-row").remove();
  if (!$("#scenario-target-rows").querySelector(".scenario-target-row")) $("#scenario-target-rows").innerHTML = `<p class="mapping-empty">Nessun valore manuale: usa la variazione percentuale.</p>`;
  syncScenarioTargets(); renderConfigSummary();
});
["#event-value", "#mode-baseline", "#mode-landmark", "#landmarks", "#test-size", "#seed", "#bootstrap-reps", "#analysis-bootstrap", "#analysis-importance", "#analysis-shap", "#xgb-n-estimators", "#xgb-learning-rate", "#xgb-max-depth", "#xgb-min-child-weight", "#xgb-subsample", "#xgb-colsample", "#rsf-n-estimators", "#rsf-min-split", "#rsf-min-leaf", "#ssvm-max-iter", "#ssvm-tol", "#cox-alpha", "#cox-penalizer", "#cox-fallback-penalizer"].forEach(sel => $(sel).addEventListener("change", renderConfigSummary));
$("#role-groups").addEventListener("change", () => { updatePreprocessingColumnChoices(); updateAnalysisOptionChoices(selectedDataset()?.profile.columns || []); renderConfigSummary(); });
$("#excluded-features").addEventListener("change", () => { updateAnalysisOptionChoices(selectedDataset()?.profile.columns || []); renderConfigSummary(); });
$$('input[name=model]').forEach(el => el.addEventListener("change", renderConfigSummary));
$("#select-numeric").addEventListener("click", () => {
  const ds = selectedDataset(); if (!ds) return;
  const target = [$("#time-column").value, $("#event-column").value];
  $$("input[name=feature]").forEach(el => {
    const col = ds.profile.columns.find(c => c.name === el.value);
    if (!el.disabled && col?.numeric && !target.includes(el.value) && !$$(`#excluded-features option:checked`).some(option => option.value === el.value)) el.checked = true;
  }); updatePreprocessingColumnChoices(); renderConfigSummary();
});
window.addEventListener("analysis-catalog-updated", () => {
  syncAnalysisControls();
  renderConfigSummary();
});
window.addEventListener("vera-language-changed", () => {
  renderOverview();
  renderModules(state.modules);
  renderDatasets();
  renderConfigSummary();
  renderRecentRuns();
  if ($("#view-runs")?.classList.contains("active")) renderRuns();
  renderConfig({ preserveFeatures: true });
  if ($("#view-results")?.classList.contains("active") && state.activeRunData?.status === "completed") showResults(state.activeRunData);
});
refreshAll();
