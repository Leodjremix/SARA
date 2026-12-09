/* Presentation-only controls. Original form elements and their change handlers stay in place. */
(() => {
  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
  const tr = text => window.VERAI18n?.translate(text) || text;
  const escapeHtml = value => String(value ?? "").replace(/[&<>"']/g, ch => ({"&":"&amp;","<":"&lt;",">":"&gt;","\"":"&quot;","'":"&#39;"}[ch]));
  const nav = $(".sidebar");
  const toggle = $("#nav-toggle");
  const navLabels = {overview:"Panoramica", dataset:"Dataset", analyses:"Analisi", configure:"Configura analisi", runs:"Esecuzioni", results:"Risultati", settings:"Impostazioni"};
  const setCollapsed = collapsed => {
    document.body.classList.toggle("nav-collapsed", collapsed);
    toggle.setAttribute("aria-expanded", String(!collapsed));
    toggle.setAttribute("aria-label", tr(collapsed ? "Espandi navigazione" : "Comprimi navigazione"));
    toggle.title = toggle.getAttribute("aria-label");
    const direction = $(".nav-toggle > span:first-child", toggle);
    if (direction) direction.textContent = collapsed ? "→" : "←";
    const label = $(".nav-toggle-label", toggle);
    if (label) label.textContent = tr(collapsed ? "Espandi" : "Riduci pannello");
    localStorage.setItem("smc-nav-collapsed", collapsed ? "1" : "0");
  };
  toggle?.addEventListener("click", () => setCollapsed(!document.body.classList.contains("nav-collapsed")));
  const navPreference = localStorage.getItem("smc-nav-collapsed");
  setCollapsed(navPreference === null ? false : navPreference === "1");

  const columnInfo = name => window.state?.datasets?.find(d => d.id === window.state.selectedDataset)?.profile?.columns?.find(c => c.name === name)
    || (typeof state !== "undefined" ? state.datasets.find(d => d.id === state.selectedDataset)?.profile?.columns?.find(c => c.name === name) : null);
  const kind = info => tr(!info ? "Colonna" : info.numeric ? "Numerica" : /date|time/i.test(info.dtype || "") ? "Temporale" : "Categorica");
  const preview = info => info?.values?.length ? info.values.slice(0, 3).join(" · ") : info?.unique != null ? `${info.unique} valori distinti` : "";

  function enhanceSelect(select) {
    if (select.dataset.enhanced === "true" || select.closest(".operational-picker")) return;
    select.dataset.enhanced = "true";
    select.tabIndex = -1;
    select.setAttribute("aria-hidden", "true");
    const wrapper = document.createElement("div");
    wrapper.className = "operational-picker";
    select.classList.add("operational-native");
    const host = select.closest("label") || select;
    host.insertAdjacentElement("afterend", wrapper);
    const tools = document.createElement("div");
    tools.className = "picker-tools";
    const search = document.createElement("input");
    search.type = "search"; search.className = "picker-search";
    search.placeholder = tr("Cerca una variabile…");
    search.setAttribute("aria-label", `${tr("Cerca in")} ${select.closest("label")?.firstChild?.textContent?.trim() || tr("variabili")}`);
    tools.appendChild(search);
    const actions = document.createElement("div"); actions.className = "picker-actions";
    const all = document.createElement("button"); all.type = "button"; all.textContent = tr("Seleziona visibili");
    const clear = document.createElement("button"); clear.type = "button"; clear.textContent = tr("Svuota");
    actions.append(all, clear); tools.appendChild(actions);
    const chips = document.createElement("div"); chips.className = "picker-chips";
    const list = document.createElement("div"); list.className = "picker-list";
    wrapper.append(tools, chips, list);
    const render = () => {
      const locale = window.VERAI18n?.localeTag || "it-IT";
      const query = search.value.trim().toLocaleLowerCase(locale);
      const options = [...select.options].filter(option => option.value);
      chips.innerHTML = options.filter(option => option.selected).map(option => `<button type="button" class="picker-chip" data-remove="${escapeHtml(option.value)}" title="${escapeHtml(tr("Rimuovi"))} ${escapeHtml(option.value)}">${escapeHtml(option.value)} <span aria-hidden="true">×</span></button>`).join("");
    list.innerHTML = options.filter(option => option.textContent.toLocaleLowerCase(locale).includes(query)).map(option => {
        const info = columnInfo(option.value);
        return `<div class="picker-item ${option.selected ? "is-selected" : ""} ${option.disabled ? "is-disabled" : ""}" data-value="${escapeHtml(option.value)}"><input type="checkbox" value="${escapeHtml(option.value)}" aria-label="${escapeHtml(tr("Seleziona"))} ${escapeHtml(option.value)}" ${option.selected ? "checked" : ""} ${option.disabled ? "disabled" : ""}><span class="picker-item-text"><span class="picker-item-label" data-no-translate>${escapeHtml(option.textContent.trim())}</span><code>${escapeHtml(option.value)}</code></span><span class="picker-meta"><b>${kind(info)}</b><small data-no-translate>${escapeHtml(preview(info))}</small></span></div>`;
      }).join("") || `<p class="picker-empty">${tr("Nessuna variabile corrispondente.")}</p>`;
    };
    const choose = (value, checked) => {
      const option = [...select.options].find(item => item.value === value);
      if (!option || option.disabled) return;
      option.selected = checked;
      select.dispatchEvent(new Event("change", {bubbles: true}));
      render();
    };
    wrapper._setLanguage = () => {
      search.placeholder = tr("Cerca una variabile…");
      search.setAttribute("aria-label", `${tr("Cerca in")} ${select.closest("label")?.firstChild?.textContent?.trim() || tr("variabili")}`);
      all.textContent = tr("Seleziona visibili");
      clear.textContent = tr("Svuota");
      render();
    };
    search.addEventListener("input", render);
    list.addEventListener("change", event => { if (event.target.matches("input[type=checkbox]")) choose(event.target.value, event.target.checked); });
    list.addEventListener("click", event => { if (event.target.closest("input")) return; const item = event.target.closest("[data-value]"); if (item) { const input = $("input", item); choose(item.dataset.value, !input.checked); } });
    chips.addEventListener("click", event => { const button = event.target.closest("[data-remove]"); if (button) choose(button.dataset.remove, false); });
    all.addEventListener("click", () => { $$('input[type="checkbox"]:not(:disabled)', list).forEach(input => { const option = [...select.options].find(item => item.value === input.value); if (option) option.selected = true; }); select.dispatchEvent(new Event("change", {bubbles: true})); render(); });
    clear.addEventListener("click", () => { [...select.options].forEach(option => { option.selected = false; }); select.dispatchEvent(new Event("change", {bubbles: true})); render(); });
    select.addEventListener("change", render);
    new MutationObserver(render).observe(select, {childList: true, subtree: true, attributes: true, attributeFilter: ["selected", "disabled"]});
    render();
  }
  function scan() {
    $$("#view-configure select[multiple], #view-analyses select[multiple]").forEach(enhanceSelect);
    $$("#role-groups .role-option").forEach(item => {
      if (item.dataset.described === "true") return;
      const name = $("input", item)?.value;
      if (!name) return;
      const info = columnInfo(name);
      const details = document.createElement("span"); details.className = "role-column-meta";
      details.innerHTML = `<code>${escapeHtml(name)}</code><small>${kind(info)} · ${escapeHtml(preview(info))}</small>`;
      item.appendChild(details); item.dataset.described = "true";
    });
    let dataset = typeof selectedDataset === "function" ? selectedDataset() : null;
    if ($("#view-results")?.classList.contains("active") && typeof state !== "undefined") {
      const run = state.runs.find(item => item.id === state.activeRun);
      dataset = state.datasets.find(item => item.id === run?.dataset_id) || dataset;
    }
    const context = $("#active-dataset-context");
    const label = dataset ? `${dataset.name} · ${dataset.profile?.columns_count || 0} ${tr("colonne")}` : tr("Nessun dataset selezionato");
    if (context && context.textContent !== label) context.innerHTML = dataset
      ? `<span data-no-translate>${escapeHtml(dataset.name)}</span> · ${dataset.profile?.columns_count || 0} ${tr("colonne")}`
      : label;
  }
  function localizeNavigation() {
    $("#navigation")?.setAttribute("aria-label", tr("Sezioni del framework"));
    const sideCaption = $(".side-caption span");
    if (sideCaption) sideCaption.textContent = tr("PERCORSO DI LAVORO");
    const groupNames = ["PREPARA", "DEFINISCI", "CONSULTA", "PREFERENZE"];
    $$(".nav-group-title").forEach((item, index) => { item.textContent = tr(groupNames[index] || item.textContent); });
    $$(".nav-item").forEach(item => {
      const label = tr(navLabels[item.dataset.view] || item.dataset.view || "");
      $(".nav-label", item).textContent = label;
      item.setAttribute("aria-label", label);
      item.title = label;
    });
    const collapsed = document.body.classList.contains("nav-collapsed");
    setCollapsed(collapsed);
    const footer = $(".sidebar-foot > span:nth-child(2)");
    if (footer) footer.textContent = tr("Ambiente locale");
    scan();
  }
  new MutationObserver(() => scan()).observe(document.body, {childList: true, subtree: true, attributes: true, attributeFilter: ["class"]});
  window.addEventListener("vera-language-changed", () => {
    localizeNavigation();
    $$(".operational-picker").forEach(wrapper => wrapper._setLanguage?.());
  });
  localizeNavigation();
})();
