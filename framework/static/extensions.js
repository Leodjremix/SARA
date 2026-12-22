/* Estensioni modulari UI/UX: Catalogo Analisi + Formula Builder, Auto-Mapping, Wizard e Tab Risultati */
(function () {
  const catalogState = { items: [], filter: "all", query: "", editingId: null };
  const tr = text => window.VERAI18n?.translate(text) || text;

  // 1. CATALOGO ANALISI & FORMULA BUILDER
  async function loadCatalog() {
    try {
      catalogState.items = await api("/api/analysis-catalog");
      window.SMCCatalogAvailability = Object.fromEntries(catalogState.items.flatMap(item =>
        (item.flags || []).map(flag => [flag, item.enabled !== false])));
      const baseSelect = $("#cat-base");
      if (baseSelect) {
        const selected = baseSelect.value;
        baseSelect.innerHTML = catalogState.items.filter(item => item.is_builtin && item.switchable)
          .map(item => `<option value="${esc(item.id)}">${esc(item.name)}</option>`).join("");
        if (selected && catalogState.items.some(item => item.id === selected)) baseSelect.value = selected;
      }
      renderCatalog();
      window.dispatchEvent(new Event("analysis-catalog-updated"));
    } catch (err) {
      toast(err.message, true);
    }
  }

  function renderCatalog() {
    const grid = $("#catalog-grid");
    if (!grid) return;
    const filtered = catalogState.items.filter(item => {
      const categoryMatch = catalogState.filter === "all" ? true
        : catalogState.filter === "custom" ? !item.is_builtin : item.category === catalogState.filter;
      const searchable = [item.name, item.description, item.category, ...(item.required_roles || []),
        ...Object.values(item.params || {}), ...Object.values(item.fields || {})].flat().join(" ").toLocaleLowerCase(window.VERAI18n?.localeTag || "it-IT");
      return categoryMatch && (!catalogState.query || searchable.includes(catalogState.query));
    });
    if (!filtered.length) {
      grid.innerHTML = `<p class="empty-state">${catalogState.query ? "Nessuna analisi corrisponde alla ricerca." : "Nessuna analisi in questa categoria."}</p>`;
      return;
    }
    const rows = filtered.map((item, index) => {
      const f = item.formula || {};
      const formulaHtml = item.base_module === "custom_map_index" && f.enabled && f.expression
        ? `<div class="catalog-row-formula"><span>Indice mappa</span><code>${esc(f.output_label || "Indice custom")}</code></div>` : "";
      const fieldLabels = Object.fromEntries((item.fields || []).map(([key, label]) => [key, label]));
      const paramsInfo = Object.entries(item.params || {}).map(([k,v]) => `${esc(fieldLabels[k] || k)}: ${esc(Array.isArray(v) ? v.join(", ") : v)}`).join(" · ");
      const roleLabels = {duration: tr("durata"), time: tr("durata"), event: tr("evento"), features: tr("feature numeriche"),
        exposure: tr("esposizione"), coordinates: tr("coordinate"), latitude: tr("latitudine"), longitude: tr("longitudine"),
        group: tr("colonna di gruppo"), treatment: tr("trattamento"), confounders: tr("confondenti")};
      const inputSummary = (item.required_roles || []).length
        ? item.required_roles.map(role => esc(roleLabels[role] || tr(role.replaceAll("_", " ")))).join(" · ")
        : paramsInfo || tr("Nessun parametro aggiuntivo");
      const lastRun = item.last_run || {};
      const lastRunLabel = tr(lastRun.label || "Nessun run registrato");
      let lastRunDetail = lastRun.detail || (item.enabled === false ? "Esclusa dai nuovi run." : "Selezionabile durante la configurazione.");
      const cohortDetail = /^Coorte descritta: ([\d.,]+) righe\.$/.exec(lastRunDetail);
      if (cohortDetail) lastRunDetail = `${tr("Coorte descritta")}: ${cohortDetail[1]} ${tr("righe")}.`;
      else lastRunDetail = tr(lastRunDetail);
      const meta = item.module_meta || {};
      const stateLabel = tr(!item.switchable ? "Base del run" : item.enabled !== false ? "Disponibile" : "Esclusa");
      const stateClass = !item.switchable ? "base" : item.enabled !== false ? "available" : "excluded";
      const impactLabel = tr(meta.phase === "training" ? "Nuovo training" : meta.phase === "post_run" ? "Post-run" : "Ricalcolo");
      const categoryLabel = tr(item.is_builtin ? item.category : "Personalizzata");
      return `<article class="catalog-row ${item.is_builtin ? "" : "custom"}">
        <div class="catalog-row-rail"><span class="catalog-row-index" aria-hidden="true">${String(index + 1).padStart(3, "0")}</span><span class="catalog-category">${esc(categoryLabel)}</span></div>
        <div class="catalog-row-main">
          <div class="catalog-row-tags"><span class="catalog-state ${stateClass}">${stateLabel}</span></div>
          <h3 ${item.is_builtin ? "" : "data-no-translate"}>${esc(item.is_builtin ? tr(item.name) : item.name)}</h3>
          <p>${esc(item.is_builtin ? tr(item.description || "Modulo analitico configurabile.") : item.description || "Modulo analitico configurabile.")}</p>
        </div>
        <div class="catalog-row-inputs"><span class="catalog-column-label">COSA SERVE</span><span class="catalog-row-input-value">${inputSummary}</span>${paramsInfo && (item.required_roles || []).length ? `<span class="catalog-row-param">Impostazioni: ${paramsInfo}</span>` : paramsInfo ? `<span class="catalog-row-param">${paramsInfo}</span>` : ""}${formulaHtml}${meta.impact ? `<span class="catalog-row-impact">${impactLabel} · ${esc(tr(meta.impact))}</span>` : ""}</div>
        <div class="catalog-row-run"><span class="catalog-column-label">${tr("UTILIZZO")}</span><b>${esc(lastRunLabel)}</b><span>${esc(lastRunDetail)}</span></div>
        <div class="catalog-row-actions">
          <button type="button" class="catalog-config-action" data-cat-edit="${esc(item.id)}">Configura <span aria-hidden="true">↗</span></button>
          ${item.is_builtin ? "" : `<button type="button" class="catalog-delete-action" data-cat-del="${esc(item.id)}">${tr("Elimina")}</button>`}
        </div>
      </article>`;
    }).join("");
    grid.innerHTML = `<div class="catalog-register-head" aria-hidden="true"><span>TIPO</span><span>ANALISI E SCOPO</span><span>COLONNE / PARAMETRI</span><span>STATO E UTILIZZO</span><span></span></div>${rows}`;

    $$("[data-cat-edit]", grid).forEach(btn => btn.addEventListener("click", () => openCatalogEditor(btn.dataset.catEdit, false)));
    $$("[data-cat-del]", grid).forEach(btn => btn.addEventListener("click", async () => {
      if (!confirm(tr("Eliminare questa variante dal catalogo?"))) return;
      try {
        await api(`/api/analysis-catalog/${encodeURIComponent(btn.dataset.catDel)}`, { method: "DELETE" });
        toast("Variante eliminata.");
        await loadCatalog();
      } catch (e) { toast(e.message, true); }
    }));
  }

  function renderCatalogEditorTitle() {
    const panel = $("#catalog-editor-panel");
    const title = $("#cat-editor-title");
    const mode = panel?.dataset.titleMode;
    const name = panel?.dataset.titleName || "";
    if (!title || !mode) return;
    if (mode === "duplicate" || mode === "configure") {
      title.innerHTML = `${esc(tr(mode === "duplicate" ? "Duplica" : "Configura"))}: <span data-no-translate>${esc(name)}</span>`;
    } else title.textContent = tr("Nuova variante / indice custom");
  }

  function openCatalogEditor(itemId, duplicate) {
    const panel = $("#catalog-editor-panel");
    const item = itemId ? catalogState.items.find(x => x.id === itemId) : null;
    catalogState.editingId = (!duplicate && item) ? item.id : null;
    panel.dataset.titleMode = duplicate ? "duplicate" : item ? "configure" : "new";
    panel.dataset.titleName = item?.name || "";
    renderCatalogEditorTitle();
    const moduleMeta = item?.module_meta || {};
    $("#cat-editor-help").textContent = moduleMeta.impact
      ? `${tr(moduleMeta.output || "Output analitico")}. ${tr(moduleMeta.impact)}`
      : "Le opzioni mostrate dipendono dal calcolo selezionato.";
    $("#cat-name").value = item ? (duplicate ? `${item.name} (Variante)` : item.name) : "";
    $("#cat-base").value = item?.base_module || "spatial_map";
    $("#cat-base").disabled = Boolean(item);
    $("#cat-base-wrap").style.display = item ? "none" : "";
    $("#cat-name-wrap").style.display = item?.is_builtin ? "none" : "";
    $("#cat-desc-wrap").style.display = item?.is_builtin ? "none" : "";
    $("#cat-desc").value = item?.description || "";
    syncFormulaEditor();
    $("#cat-enabled").checked = item ? item.enabled !== false : false;
    $("#cat-enabled").disabled = Boolean(item && !item.switchable);
    $("#cat-enabled").closest("label").style.display = item && !item.switchable ? "none" : "";
    $("#cat-formula-enabled").checked = Boolean(item?.formula?.enabled);
    $("#cat-formula-expr").value = item?.formula?.expression || "";
    $("#cat-formula-label").value = item?.formula?.output_label || "";
    $("#cat-formula-feedback").innerHTML = "";
    renderSpecificFields(item);
    renderDatasetFormulaChips();
    panel.classList.remove("hidden");
    panel.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }

  function syncFormulaEditor() {
    const visible = $("#cat-base")?.value === "custom_map_index";
    ["#cat-formula-enabled", "#cat-formula-expr", "#cat-formula-label"].forEach(sel => { const el = $(sel); if (el) el.closest("label").style.display = visible ? "" : "none"; });
    ["#cat-formula-chips", "#cat-formula-feedback", "#cat-validate-btn"].forEach(sel => { const el = $(sel); if (el) el.style.display = visible ? "" : "none"; });
  }

  function renderSpecificFields(item) {
    const base = $("#cat-base").value;
    const source = catalogState.items.find(x => x.id === base);
    const fields = source?.fields || item?.fields || [];
    const columns = selectedDataset()?.profile?.columns || [];
    const values = item?.params || {};
    const defaults = source?.defaults || item?.defaults || {};
    const selectOptions = (kind, selected, multi, fieldKey) => {
      const locallyExcluded = new Set();
      const reserved = new Set([$("#time-column")?.value, $("#event-column")?.value,
        $("#analysis-subject-id")?.value].filter(Boolean));
      const modelBackedFields = {
        age_baseline: ["age_column"],
        feature_importance: ["included_features", "excluded_features"],
        shap: ["features", "dependence_feature", "color_feature"],
        shap_by_group: ["group_column", "features"],
        subgroups: ["group_column"],
        dose_response: ["scenario_features"],
        joint_exposure_analysis: ["scenario_features"],
        clinical_synergy: ["scenario_features", "clinical_features"],
        partial_dependence: ["scenario_features", "clinical_features"],
        multidimensional_profile: ["features", "scenario_features", "clinical_features"],
        exposure_scenarios: ["scenario_features"],
        interactive_counterfactual: ["scenario_features"],
        dice_counterfactual: ["scenario_features"],
        cox_hazard_ratios: ["features"],
        risk_advancement_period: ["age_column", "scenario_features"],
        spatial_map: ["scenario_features", "shap_features"],
      };
      const needsModelFeature = (modelBackedFields[base] || []).includes(fieldKey);
      const selectedModelFeatures = new Set($$('input[name="feature"]:checked').map(input => input.value));
      const excludesOutcomes = (base === "correlation" && ["correlation_features", "excluded_features"].includes(fieldKey))
        || (base === "spatial_hotspots" && fieldKey === "spatial_ses_column")
        || (base === "spatial_map" && fieldKey === "area_column")
        || (base === "spatial_map" && ["latitude_column", "longitude_column"].includes(fieldKey))
        || (base === "propensity_matching" && ["treatment_column", "psm_confounders"].includes(fieldKey));
      if (["correlation", "dose_response", "feature_importance", "multidimensional_profile"].includes(base)
          && fieldKey !== "excluded_features") (values.excluded_features || []).forEach(value => locallyExcluded.add(value));
      if (base === "propensity_matching" && fieldKey === "psm_confounders") {
        reserved.forEach(value => locallyExcluded.add(value));
        const treatment = $("[data-cat-param='treatment_column']", $("#cat-specific-fields"))?.value;
        if (treatment) locallyExcluded.add(treatment);
      }
      const allowed = columns.filter(c => (!kind.startsWith("numeric") || c.numeric)
        && (!needsModelFeature || selectedModelFeatures.has(c.name))
        && !locallyExcluded.has(c.name)
        && !(excludesOutcomes && reserved.has(c.name)));
      const saved = (multi ? (selected || []) : selected ? [selected] : []).filter(v => !allowed.some(c => c.name === v) && !locallyExcluded.has(v));
      return `${multi ? "" : '<option value="">Usa configurazione del run</option>'}${allowed.map(c => `<option value="${esc(c.name)}" ${multi ? (selected || []).includes(c.name) ? "selected" : "" : selected === c.name ? "selected" : ""}>${esc(c.name)}</option>`).join("")}${saved.map(v => `<option value="${esc(v)}" selected>${esc(v)} · salvata</option>`).join("")}`;
    };
    $("#cat-specific-fields").innerHTML = fields.length ? fields.map(([key, label, kind]) => {
      const val = Object.prototype.hasOwnProperty.call(values, key) ? values[key] : defaults[key];
      if (["numeric", "feature", "column", "numeric_multi", "feature_multi", "column_multi"].includes(kind)) {
        const multi = kind.endsWith("_multi");
        return `<label>${esc(label)}${multi ? `<input type="search" data-cat-search="${esc(key)}" placeholder="Filtra colonne…">` : ""}<select data-cat-param="${esc(key)}" data-kind="${kind}" ${multi ? "multiple size=5" : ""}>${selectOptions(kind, val, multi, key)}</select></label>`;
      }
      if (kind === "map_metric") {
        const index = catalogState.items.find(entry => entry.base_module === "custom_map_index");
        const customReady = Boolean(index?.enabled && index?.formula?.enabled && index?.formula?.expression);
        return `<label>${esc(label)}<select data-cat-param="${key}" data-kind="${kind}">${[["risk","Rischio predetto"],["exposure","Esposizione"],["ses","Indice SES"],["rap","RAP · anni equivalenti"],["shap","SHAP · contributo al rischio"],["custom","Indice cartografico personalizzato"]].map(([v,l]) => `<option value="${v}" ${val === v ? "selected" : ""} ${v === "custom" && !customReady ? "disabled" : ""}>${l}${v === "custom" && !customReady ? " · configura prima la scheda indice" : ""}</option>`).join("")}</select><small>RAP e SHAP compaiono solo quando il relativo calcolo è attivo e disponibile per il modello.</small></label>`;
      }
      if (kind === "grid_resolution") return `<label>${esc(label)}<select data-cat-param="${key}" data-kind="${kind}">${[[500,"500 m"],[1000,"1 km"],[5000,"5 km"]].map(([v,l]) => `<option value="${v}" ${Number(val || 500) === v ? "selected" : ""}>${l}</option>`).join("")}</select></label>`;
      if (kind === "choice") return `<label>${esc(label)}<select data-cat-param="${key}" data-kind="${kind}">${[["full","Matrice completa"],["lower","Triangolo inferiore"],["upper","Triangolo superiore"]].map(([v,l]) => `<option value="${v}" ${val === v ? "selected" : ""}>${l}</option>`).join("")}</select></label>`;
      if (kind === "importance_method") return `<label>${esc(label)}<select data-cat-param="${esc(key)}" data-kind="${kind}">${[["automatic","Automatica per modello"],["permutation","Permutation · Δ C-index"],["both","Automatica + permutation"]].map(([v,l]) => `<option value="${v}" ${val === v ? "selected" : ""}>${l}</option>`).join("")}</select><small>La permutation misura il calo del C-index sul test set; l'opzione automatica mantiene il metodo già previsto per il modello.</small></label>`;
      if (kind === "correlation_method") return `<label>${esc(label)}<select data-cat-param="${key}" data-kind="${kind}">${[["pearson","Pearson · lineare"],["spearman","Spearman · ranghi"]].map(([v,l]) => `<option value="${v}" ${val === v ? "selected" : ""}>${l}</option>`).join("")}</select></label>`;
      if (kind === "direction") return `<label>${esc(label)}<select data-cat-param="${key}" data-kind="${kind}">${[["lower","Riduci il rischio"],["higher","Aumenta il rischio"]].map(([v,l]) => `<option value="${v}" ${val === v ? "selected" : ""}>${l}</option>`).join("")}</select></label>`;
      if (kind === "cohort_metrics") return `<label>${esc(label)}<select data-cat-param="${esc(key)}" data-kind="${kind}" multiple size="4">${[["events","Eventi"],["censored","Censurati"],["event_rate","Proporzione evento"],["duration_median","Mediana durata"]].map(([v,l]) => `<option value="${v}" ${(val || []).includes(v) ? "selected" : ""}>${l}</option>`).join("")}</select><small>Il totale della coorte resta sempre visibile.</small></label>`;
      if (kind === "correlation_order" || kind === "feature_order") {
        const options = kind === "correlation_order"
          ? [["dataset","Ordine del dataset"],["alphabetical","Alfabetico"],["mean_abs","Per correlazione media assoluta"]]
          : [["importance","Per importanza"],["alphabetical","Alfabetico"],["hazard_ratio","Per HR crescente"]];
        const selected = val || (kind === "correlation_order" ? "dataset" : "importance");
        return `<label>${esc(label)}<select data-cat-param="${esc(key)}" data-kind="${kind}">${options.map(([v,l]) => `<option value="${v}" ${selected === v ? "selected" : ""}>${l}</option>`).join("")}</select></label>`;
      }
      if (kind === "boolean") return `<label class="checkline"><input type="checkbox" data-cat-param="${esc(key)}" data-kind="${kind}" ${val === true ? "checked" : ""}><span>${esc(label)}</span></label>`;
      if (kind === "json") {
        const exampleColumn = (selectedDataset()?.profile.roles?.pollutants || []).find(name => columns.some(column => column.name === name))
          || columns.find(column => column.numeric)?.name || "nome_colonna";
        const example = key === "scenario_targets" ? JSON.stringify({[exampleColumn]: 5})
          : key === "plausible_limits" ? JSON.stringify({[exampleColumn]: [0, 35]})
          : key === "rap_units" ? JSON.stringify({[exampleColumn]: "unità"}) : JSON.stringify({[exampleColumn]: 5});
        return `<label>${esc(label)}<textarea data-cat-param="${esc(key)}" data-kind="${kind}" rows="3" spellcheck="false" placeholder='${esc(example)}'>${esc(val == null ? "" : typeof val === "string" ? val : JSON.stringify(val))}</textarea></label>`;
      }
      const numericKinds = ["number","integer","integer_small","count","quantile","probability","precision","threshold","seed"];
      const minMax = kind === "quantile" ? 'min="0.5" max="0.99" step="0.01"'
        : kind === "probability" ? 'min="0.01" max="0.99" step="0.01"'
        : kind === "precision" ? 'min="0" max="6" step="1"'
        : kind === "threshold" ? 'min="0" max="1" step="0.01"'
        : kind === "seed" ? 'min="0" max="2147483647" step="1"'
        : kind.includes("integer") || kind === "count" ? 'min="1" step="1"' : "";
      const placeholder = kind === "numbers" ? "365, 1095, 1825" : "Usa configurazione del run";
      const renderedValue = val == null ? "" : Array.isArray(val) ? val.join(", ") : val;
      return `<label>${esc(label)}<input data-cat-param="${esc(key)}" data-kind="${kind}" type="${numericKinds.includes(kind) ? "number" : "text"}" ${minMax} value="${esc(renderedValue)}" placeholder="${esc(placeholder)}"></label>`;
    }).join("") : `<p class="muted catalog-editor-note">${esc(item?.module_meta?.impact || "Questa scheda non ha parametri aggiuntivi; le opzioni del training si definiscono nella configurazione del run.")}</p>`;
    $$('[data-cat-search]', $("#cat-specific-fields")).forEach(search => search.addEventListener("input", () => {
      const select = $(`[data-cat-param="${CSS.escape(search.dataset.catSearch)}"]`, $("#cat-specific-fields"));
      const needle = search.value.trim().toLocaleLowerCase();
      Array.from(select?.options || []).forEach(option => {
        option.hidden = Boolean(needle) && !option.textContent.toLocaleLowerCase().includes(needle);
      });
    }));
    const localSelections = {
      correlation: "correlation_features", dose_response: "scenario_features",
      feature_importance: "included_features", multidimensional_profile: "features"
    };
    if (localSelections[base]) {
      const included = $(`[data-cat-param="${localSelections[base]}"]`, $("#cat-specific-fields"));
      const excluded = $('[data-cat-param="excluded_features"]', $("#cat-specific-fields"));
      const applyLocalExclusions = () => {
        const blocked = new Set(Array.from(excluded?.selectedOptions || []).map(option => option.value));
        Array.from(included?.options || []).forEach(option => {
          option.disabled = blocked.has(option.value);
          if (option.disabled) option.selected = false;
        });
      };
      excluded?.addEventListener("change", applyLocalExclusions);
      applyLocalExclusions();
    }
    if (base === "propensity_matching") {
      const treatment = $('[data-cat-param="treatment_column"]', $("#cat-specific-fields"));
      const confounders = $('[data-cat-param="psm_confounders"]', $("#cat-specific-fields"));
      const applyPsmExclusions = () => {
        const blocked = new Set([treatment?.value, $("#time-column")?.value, $("#event-column")?.value].filter(Boolean));
        Array.from(confounders?.options || []).forEach(option => {
          option.disabled = blocked.has(option.value);
          if (option.disabled) option.selected = false;
        });
      };
      treatment?.addEventListener("change", applyPsmExclusions);
      applyPsmExclusions();
    }
  }

  function readSpecificFields() {
    const result = {};
    $$("[data-cat-param]", $("#cat-specific-fields")).forEach(el => {
      const kind = el.dataset.kind;
      if (kind === "boolean") {
        result[el.dataset.catParam] = el.checked;
      } else if (kind === "cohort_metrics") {
        result[el.dataset.catParam] = Array.from(el.selectedOptions).map(option => option.value);
      } else if (kind.endsWith("_multi")) {
        const values = Array.from(el.selectedOptions).map(o => o.value);
        result[el.dataset.catParam] = values;
      } else if (kind === "json") {
        result[el.dataset.catParam] = el.value.trim();
      } else if (el.value !== "") {
        result[el.dataset.catParam] = kind === "numbers" ? el.value.split(",").map(Number) : ["number", "integer", "integer_small", "count", "quantile", "probability", "grid_resolution", "precision", "threshold", "seed"].includes(kind) ? Number(el.value) : el.value;
      }
    });
    return result;
  }

  function renderDatasetFormulaChips() {
    const box = $("#cat-formula-chips");
    if (!box) return;
    const ds = selectedDataset();
    const numericCols = (ds?.profile?.columns || []).filter(c => c.numeric).map(c => c.name).slice(0, 18);
    const ops = ["+", "-", "*", "/", "(", ")", "log(", "sqrt(", "zscore(", "risk"];
    box.innerHTML = [
      ...ops.map(op => `<button type="button" class="formula-chip" data-ins="${esc(op)}">${esc(op)}</button>`),
      ...numericCols.map(c => `<button type="button" class="formula-chip" data-ins="${esc(c)}">${esc(c)}</button>`)
    ].join("");
    $$("[data-ins]", box).forEach(btn => btn.addEventListener("click", () => {
      const input = $("#cat-formula-expr");
      input.value = (input.value ? input.value + " " : "") + btn.dataset.ins;
      input.focus();
    }));
  }

  async function validateCurrentFormula() {
    const expr = $("#cat-formula-expr").value.trim();
    const fb = $("#cat-formula-feedback");
    if (!expr) { fb.innerHTML = ""; return true; }
    try {
      const res = await api("/api/analysis-catalog/validate-formula", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ expression: expr,
          available_variables: [...(selectedDataset()?.profile?.columns || []).filter(column => column.numeric).map(column => column.name), "risk"] })
      });
      fb.className = "formula-feedback ok";
      fb.textContent = `${tr("Formula valida. Variabili rilevate:")} ${res.variables.join(", ") || tr("nessuna (costante)")}.`;
      return true;
    } catch (err) {
      fb.className = "formula-feedback err";
      fb.textContent = err.message;
      return false;
    }
  }

  function initCatalogUI() {
    $$(".catalog-filter-btn").forEach(btn => btn.addEventListener("click", () => {
      $$(".catalog-filter-btn").forEach(b => b.classList.remove("active"));
      btn.classList.add("active");
      catalogState.filter = btn.dataset.catFilter;
      renderCatalog();
    }));
    $("#catalog-search")?.addEventListener("input", event => {
      catalogState.query = event.target.value.trim().toLocaleLowerCase(window.VERAI18n?.localeTag || "it-IT");
      renderCatalog();
    });
    $("#cat-new-btn")?.addEventListener("click", () => openCatalogEditor(null, false));
    $("#cat-base")?.addEventListener("change", () => { renderSpecificFields(null); syncFormulaEditor(); });
    $("#cat-cancel-btn")?.addEventListener("click", () => $("#catalog-editor-panel").classList.add("hidden"));
    $("#cat-validate-btn")?.addEventListener("click", validateCurrentFormula);
    $("#cat-save-btn")?.addEventListener("click", async () => {
      const enabled = $("#cat-base").value === "custom_map_index" && $("#cat-formula-enabled").checked;
      if (enabled && !(await validateCurrentFormula())) return;
      const payload = {
        name: $("#cat-name").value.trim(),
        base_module: $("#cat-base").value,
        description: $("#cat-desc").value.trim(),
        enabled: $("#cat-enabled").checked,
        params: readSpecificFields(),
        dataset_id: selectedDataset()?.id || null,
        formula: {
          enabled,
          expression: $("#cat-formula-expr").value.trim(),
          output_label: $("#cat-formula-label").value.trim() || $("#cat-name").value.trim(),
        },
      };
      try {
        if (catalogState.editingId) {
          await api(`/api/analysis-catalog/${encodeURIComponent(catalogState.editingId)}`, {
            method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload)
          });
          toast("Modulo aggiornato nel catalogo.");
        } else {
          await api("/api/analysis-catalog", {
            method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload)
          });
          toast("Nuova variante salvata nel catalogo.");
        }
        $("#catalog-editor-panel").classList.add("hidden");
        await loadCatalog();
      } catch (err) { toast(err.message, true); }
    });
  }

  // 2. AUTO-MAPPING SEMANTICO & WIZARD CONFIGURA ANALISI
  function initConfigWizard() {
    const panels = $$("#view-configure .config-main > .config-panel");
    const steps = $$("#view-configure .config-stepper .config-step-button");
    if (!panels.length || !steps.length) return;

    const formActions = $(".config-main > .form-actions");
    if (formActions) panels[panels.length - 1].append(formActions);
    let current = 0;
    const validateStep = idx => {
      const message = $("#run-form-message");
      if (message) message.textContent = "";
      if (idx === 0 && (!$("#config-dataset").value || !$("#time-column").value || !$("#event-column").value || !$("#event-value").value)) {
        if (message) message.textContent = "Seleziona dataset, durata, evento e il valore che identifica l'evento avvenuto.";
        return false;
      }
      const excluded = new Set($$("#excluded-features option:checked").map(option => option.value));
      if (idx === 1 && !$$('input[name="feature"]:checked').some(input => !excluded.has(input.value))) {
        if (message) message.textContent = "Seleziona almeno una feature da usare nel modello.";
        return false;
      }
      if (idx === 2) {
        const incomplete = typeof readCohortFilters === "function" && readCohortFilters().some(rule => !rule.column || (!['is_null','not_null'].includes(rule.operator) && !String(rule.value || "").trim()));
        if (incomplete) { if (message) message.textContent = "Completa o rimuovi i criteri di inclusione lasciati a metà."; return false; }
        if ($("#aggregation-enabled").checked && !$$('#aggregation-groups option:checked').length) {
          if (message) message.textContent = "Per aggregare, scegli almeno una colonna di raggruppamento.";
          return false;
        }
      }
      if (idx === 3 && (!$$('input[name="model"]:checked').length || (!$("#mode-baseline").checked && !$("#mode-landmark").checked))) {
        if (message) message.textContent = "Scegli almeno un modello e un percorso di previsione.";
        return false;
      }
      return true;
    };
    function setStep(idx) {
      current = Math.max(0, Math.min(steps.length - 1, idx));
      steps.forEach((s, i) => {
        const active = i === current;
        const stepLabels = ["Esito", "Feature", "Coorte e dati", "Modelli", "Analisi"];
        s.classList.toggle("is-active", active);
        s.classList.toggle("is-complete", i < current);
        const stepName = tr(stepLabels[i]);
        $("span", s).textContent = stepName;
        s.setAttribute("aria-label", `${tr("Fase")} ${i + 1}: ${stepName}`);
        if (active) s.setAttribute("aria-current", "step");
        else s.removeAttribute("aria-current");
      });
      panels.forEach((p, i) => {
        const visible = i === current;
        p.style.display = visible ? "" : "none";
        p.setAttribute("aria-hidden", visible ? "false" : "true");
      });
      $$(".wizard-controls").forEach(controls => {
        const previous = controls.querySelector("[data-wizard-prev]");
        const next = controls.querySelector("[data-wizard-next]");
        previous.disabled = current === 0;
        previous.textContent = `← ${tr("Indietro")}`;
        next.hidden = current === steps.length - 1;
        next.textContent = `${tr("Continua")} →`;
        controls.querySelector(".wizard-step-caption").textContent = `${tr("Passaggio")} ${current + 1} ${window.VERAI18n?.locale === "en" ? "of" : "di"} ${steps.length}`;
      });
      if (formActions) formActions.hidden = current !== steps.length - 1;
    }
    const controls = document.createElement("div");
    controls.className = "wizard-controls";
    controls.innerHTML = `<span class="wizard-step-caption"></span><div><button type="button" class="button secondary" data-wizard-prev>← Indietro</button><button type="button" class="button primary" data-wizard-next>Continua →</button></div>`;
    panels.forEach((panel, i) => {
      if (i === panels.length - 1) panel.append(controls);
      else {
        const localControls = controls.cloneNode(true);
        panel.append(localControls);
      }
    });
    if (formActions) controls.after(formActions);
    $$(".wizard-controls").forEach(el => {
      el.querySelector("[data-wizard-prev]").addEventListener("click", () => setStep(current - 1));
      el.querySelector("[data-wizard-next]").addEventListener("click", () => {
        if (validateStep(current)) setStep(current + 1);
      });
    });
    steps.forEach((s, i) => s.addEventListener("click", () => {
      if (i <= current) setStep(i);
      else if (i === current + 1 && validateStep(current)) setStep(i);
    }));
    setStep(0);
    window.addEventListener("vera-language-changed", () => setStep(current));

    const analysisCards = $$(".analysis-groups > .analysis-card");
    if (analysisCards.length) {
      const tabs = document.createElement("nav");
      tabs.className = "analysis-section-tabs";
      tabs.setAttribute("aria-label", "Sezioni delle analisi opzionali");
      const labels = ["Prestazioni", "Spiegabilità", "Coorte", "Scenari", "PSM", "Territorio"];
      tabs.innerHTML = analysisCards.map((_, i) => `<button type="button" class="analysis-section-tab ${i === 0 ? "is-active" : ""}" data-analysis-tab="${i}" aria-current="${i === 0 ? "page" : "false"}"><b>0${i + 1}</b><span>${tr(labels[i] || `${tr("Sezione")} ${i + 1}`)}</span></button>`).join("");
      const groups = $(".analysis-groups");
      groups.before(tabs);
      const showCard = index => {
        analysisCards.forEach((card, i) => { card.hidden = i !== index; });
        $$(".analysis-section-tab", tabs).forEach((tab, i) => {
          tab.classList.toggle("is-active", i === index);
          tab.setAttribute("aria-current", i === index ? "page" : "false");
        });
      };
      window.addEventListener("vera-language-changed", () => {
        $$(".analysis-section-tab", tabs).forEach((tab, i) => { $("span", tab).textContent = tr(labels[i] || `${tr("Sezione")} ${i + 1}`); });
      });
      $$(".analysis-section-tab", tabs).forEach(tab => tab.addEventListener("click", () => showCard(Number(tab.dataset.analysisTab))));
      showCard(0);
    }

    $("#auto-map-btn")?.addEventListener("click", async () => {
      const ds = selectedDataset();
      if (!ds) { toast("Carica e seleziona un dataset prima di usare l'auto-mapping.", true); return; }
      try {
        const res = await api(`/api/datasets/${encodeURIComponent(ds.id)}/suggest-mapping`, { method: "POST" });
        const t = res.targets || {};
        const c = res.clusters || {};
        if (t.time?.column) $("#time-column").value = t.time.column;
        if (t.event?.column) { $("#event-column").value = t.event.column; await populateEventValues(); }
        if (t.subject_id?.column) $("#analysis-subject-id").value = t.subject_id.column;
        const suggestedFeats = new Set([
          ...(c.pollutants || []).map(x => x.column),
          ...(c.socioeconomic || []).map(x => x.column),
          ...(c.clinical || []).map(x => x.column),
          ...(c.demographic || []).map(x => x.column),
        ]);
        $$('input[name="feature"]').forEach(inp => { if (!inp.disabled) inp.checked = suggestedFeats.has(inp.value); });
        updateRoleTargetState();
        updateAnalysisOptionChoices(ds.profile.columns || []);
        if (t.latitude?.column) $("#analysis-latitude-column").value = t.latitude.column;
        if (t.longitude?.column) $("#analysis-longitude-column").value = t.longitude.column;
        if (c.geographic_area?.[0]?.column && $$("option", $("#analysis-group-column")).some(o => o.value === c.geographic_area[0].column)) {
          $("#analysis-group-column").value = c.geographic_area[0].column;
        }
        syncAnalysisControls();
        renderConfigSummary();
        toast(`Auto-mapping applicato (${suggestedFeats.size} feature suggerite). Verifica prima di avviare.`);
      } catch (err) { toast(err.message, true); }
    });

    $("#clear-mapping-btn")?.addEventListener("click", () => {
      $$('input[name="feature"]').forEach(inp => { inp.checked = false; });
      $$('input[name="model"]').forEach(inp => { inp.checked = false; });
      renderConfigSummary();
      toast("Selezione azzerata.");
    });
  }

  // 3. TAB RISULTATI (GRAFICI ABOVE THE FOLD vs TABELLE vs MAPPE) + FORMULE CUSTOM SU MAPPA
  function enhanceResults(run) {
    const root = $("#results-content");
    if (!root) return;
    const oldNav = $(".results-nav", root);
    if (oldNav) oldNav.remove();

    const allPanels = $$(".results-group .result-panel", root);
    $$(".results-group", root).forEach(g => g.remove());

    const panes = {
      charts: { label: "Grafici", els: [] },
      tables: { label: "Tabelle", els: [] },
      maps: { label: "Mappe", els: [] },
      simulator: { label: "Simulatore", els: [] },
      export: { label: "Config. ed export", els: [] },
    };

    allPanels.forEach(panel => {
      const title = $("h2", panel)?.textContent || "";
      if (panel.classList.contains("scenario-explorer")) { panes.simulator.els.push(panel); return; }
      if (/Mappa territoriale|Mappa del rischio/i.test(title)) { panes.maps.els.push(panel); return; }
      if (/Esporta risultati|Configurazione riproducibile|Copertura delle analisi/i.test(title)) { panes.export.els.push(panel); return; }
      const hasChart = Boolean($(".plotly-chart", panel));
      const hasTable = Boolean($(".table-wrap", panel));
      if (hasChart && hasTable) {
        // Estrae la tabella in un pannello dedicato nel tab Tabelle, lasciando il grafico pulito sopra la piega
        const tableClonePanel = document.createElement("article");
        tableClonePanel.className = "result-panel analytics-panel result-table-copy";
        tableClonePanel.innerHTML = `<h2>${esc(title)} · ${esc(tr("Dati"))}</h2>`;
        $$(".table-wrap", panel).forEach(tw => {
          const heading = tw.previousElementSibling;
          if (heading?.tagName === "H3") tableClonePanel.append(heading);
          tableClonePanel.append(tw);
        });
        panes.tables.els.push(tableClonePanel);
        panes.charts.els.push(panel);
      } else if (hasChart) {
        panes.charts.els.push(panel);
      } else {
        panes.tables.els.push(panel);
      }
    });

    const tabsBar = document.createElement("nav");
    tabsBar.className = "results-tabs-bar";
    const panesContainer = document.createElement("div");
    const keys = Object.keys(panes).filter(k => panes[k].els.length > 0);
    if (!keys.length) return;

    keys.forEach((key, idx) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `results-tab-btn ${idx === 0 ? "active" : ""}`;
      btn.textContent = `${tr(panes[key].label)} (${panes[key].els.length})`;
      btn.dataset.tabKey = key;
      btn.dataset.tabCount = panes[key].els.length;
      tabsBar.append(btn);

      const pane = document.createElement("div");
      pane.className = `results-tab-pane ${idx === 0 ? "active" : ""}`;
      pane.id = `results-pane-${key}`;
      const inner = document.createElement("div");
      inner.className = key === "charts" ? "charts-grid-2" : "table-pane-stack";
      panes[key].els.forEach(el => inner.append(el));
      pane.append(inner);
      panesContainer.append(pane);

      btn.addEventListener("click", () => {
        $$(".results-tab-btn", tabsBar).forEach(b => b.classList.toggle("active", b === btn));
        $$(".results-tab-pane", panesContainer).forEach(p => p.classList.toggle("active", p === pane));
        // Ridimensiona i grafici e ricalcola l'inquadratura dopo aver reso visibile la scheda.
        window.dispatchEvent(new Event("resize"));
        if (key === "maps") window.SMCRiskMapsInit?.();
      });
    });

    const anchor = $(".result-warning", root) || $(".result-kpis", root);
    anchor.after(tabsBar, panesContainer);
    // Plotly is drawn before panels are moved into the two-column results grid.
    // Resize once the new grid has a real layout, or its SVG can keep the old
    // full-width dimensions and force horizontal scrolling on the page.
    requestAnimationFrame(() => window.dispatchEvent(new Event("resize")));
    if (keys[0] === "maps") window.SMCRiskMapsInit?.();

  }

  window.addEventListener("vera-language-changed", () => {
    renderCatalog();
    const editor = $("#catalog-editor-panel");
    if (editor?.dataset.titleMode) renderCatalogEditorTitle();
    const tabLabels = {charts: "Grafici", tables: "Tabelle", maps: "Mappe", simulator: "Simulatore", export: "Config. ed export"};
    $$(".results-tab-btn").forEach(btn => { btn.textContent = `${tr(tabLabels[btn.dataset.tabKey] || btn.dataset.tabKey)} (${btn.dataset.tabCount || 0})`; });
  });

  window.SMCExtensions = { loadCatalog, enhanceResults, getCatalog: () => catalogState.items };
  document.addEventListener("DOMContentLoaded", () => {
    initCatalogUI();
    initConfigWizard();
    loadCatalog();
  });
})();
