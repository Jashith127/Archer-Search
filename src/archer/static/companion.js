// Archer companion: the settings window (/app) and first-run setup (/app/welcome).
// Typed fields and provider cards collect in a save bar (the app) or save per step (setup);
// switches like "Use AI" and "Start with Windows" apply at once. Keys never come back to the page:
// it only knows whether one is set and its last four characters.
"use strict";

document.addEventListener("DOMContentLoaded", () => {
  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
  let state = JSON.parse($("#settings-state").textContent);
  const csrf = document.body.dataset.csrf;
  const isSetup = document.body.classList.contains("c-welcome");
  const rows = $$("[data-field]");
  const toastBox = $("[data-toast]");
  let toastTimer = 0;

  const toast = (text, bad = false) => {
    toastBox.textContent = text;
    toastBox.classList.toggle("is-bad", bad);
    toastBox.classList.add("is-shown");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => toastBox.classList.remove("is-shown"), bad ? 5200 : 2600);
  };
  const post = async (path, data = {}) => {
    const response = await fetch(path, { method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-Archer-CSRF": csrf }, body: JSON.stringify(data) });
    const body = await response.json().catch(() => ({}));
    if (!response.ok && response.status !== 422) {
      throw new Error(typeof body.detail === "string" ? body.detail : "Archer couldn't complete that. Reload and try again.");
    }
    return { status: response.status, body };
  };
  const el = (tag, props = {}, ...children) => {
    const node = Object.assign(document.createElement(tag), props);
    node.append(...children);
    return node;
  };

  // ------------------------------------------------------- the window itself
  // In ArcherWindow (window/src/Window.cs) the page is the whole window. The host marks <html> with
  // is-hosted before the page's first paint, and the header becomes the title bar through CSS
  // (app-region: drag), so moving, Snap, double-click to maximise and the system menu are Windows'
  // own. The page draws minimise, maximise and close, and a grip along the top edge, which has no
  // native border. In a browser none of this runs.
  const host = window.chrome?.webview || null;
  const scroller = $("[data-scroller]");
  const toTop = () => { scroller?.scrollTo(0, 0); scrollTo(0, 0); };

  const becomeWindow = () => {
    const root = document.documentElement;
    const tell = text => host.postMessage(text);
    root.classList.add("is-hosted");
    for (const button of $$("[data-winctl-act]")) {
      button.addEventListener("click", () => tell(button.dataset.winctlAct));
    }
    const maxButton = $('[data-winctl-act="maximize"]');
    host.addEventListener("message", event => {
      const win = event.data?.window;
      if (!win) return;
      root.classList.toggle("is-max", win.maximized);
      root.classList.toggle("is-inactive", !win.active);
      const label = win.maximized ? "Restore" : "Maximise";
      $("use", maxButton)?.setAttribute("href", win.maximized ? "#c-win-restore" : "#c-win-max");
      maxButton?.setAttribute("aria-label", label);
      if (maxButton) maxButton.title = label;
    });
    // The window's top edge sits inside the page, so the page hands a press there to Windows' own
    // resize loop. The other edges are native borders outside the page.
    for (const [edge, name] of [["n", "top"], ["nw", "topleft"], ["ne", "topright"]]) {
      const grip = el("div", { className: `winedge winedge--${edge}` });
      grip.setAttribute("aria-hidden", "true");
      grip.addEventListener("pointerdown", event => {
        if (event.button !== 0) return;
        event.preventDefault();
        tell("resize:" + name);
      });
      document.body.append(grip);
    }
  };
  if (host) becomeWindow();
  const fieldState = name => state.fields.find(f => f.name === name) || {};
  // OpenAI and Claude can run on the person's own plan ("openai:account") or an API key.
  const PLAN_PROVIDERS = ["openai", "anthropic"];
  let accounts = {};  // sign-in state from /api/app/accounts (no tokens)
  const onPlan = name => PLAN_PROVIDERS.includes(name) && current(name + "_auth") === "account";
  const aiDefaults = name => state.providers.ai.defaults[onPlan(name) ? name + ":account" : name] || { model: "", models: [], key: "" };

  // Logos come through Archer's favicon proxy; a miss shows the provider's initial instead.
  for (const img of $$("img[data-logo]")) {
    const fail = () => { img.closest(".c-logo")?.classList.add("is-blank"); img.remove(); };
    img.addEventListener("error", fail);
    if (img.complete && !img.naturalWidth) fail();
  }

  // ---------------------------------------------------------------- field values
  const valueOf = row => {
    const kind = row.dataset.kind;
    if (kind === "cards" || kind === "choice") return $("[data-input]:checked", row)?.value ?? "";
    if (kind === "switch") return $("[data-input]", row).checked ? "true" : "false";
    // Tidbits: one switch per card, saved as the keys switched off.
    if (kind === "tidbits") return $$("[data-input]", row).filter(i => !i.checked).map(i => i.value).join(",");
    const input = $("[data-input]", row);
    if (kind === "secret") {
      if (row.classList.contains("is-removing")) return "";
      return input.value.trim() || undefined;
    }
    return input.value.trim();
  };
  function renderBrave() {
    const node = $("[data-brave-usage]");
    if (!node) return;
    const usage = state.brave_usage;
    if (!usage || usage.error) {
      node.textContent = usage?.error || "Usage unavailable";
      return;
    }
    const limit = Math.floor(Number(current("brave_monthly_usd")) * usage.per_usd + 1e-9);
    const used = usage.calls + Math.max(usage.external || 0, Number(current("brave_prior_calls")));
    const left = Math.max(0, Math.min(limit - used, usage.quota ?? Infinity));
    const status = !left ? "API paused" : !fieldState("brave_api_key").set ? "Save a key to use Brave" :
      left.toLocaleString() + " calls available";
    node.replaceChildren(el("b", { textContent: status }),
      document.createTextNode(usage.calls + " Archer calls · $" + (used / usage.per_usd).toFixed(3) + " estimated this month"));
    if (usage.synced) node.append(el("span", {textContent: "Brave reported " + usage.admin_total.toLocaleString() +
      " Search calls across your organization · checked " + usage.synced}));
    if (usage.sync_error) node.append(el("span", {textContent: usage.sync_error}));
    if (usage.quota != null) node.append(" · Brave allowance remaining (estimate) " + usage.quota);
  }
  $("[data-count-searches]")?.addEventListener("click", async event => {
    const button = event.currentTarget, out = $("[data-search-volume]");
    button.disabled = true;
    out.textContent = "Counting local visits…";
    try {
      const {body} = await post("/api/settings/search-volume");
      if (body.error) { out.textContent = body.error; return; }
      const limit = Math.floor(Number(current("brave_monthly_usd")) * 200 + 1e-9);
      const months = Object.entries(body.monthly);
      const peak = Math.max(body.rolling, ...Object.values(body.monthly));
      const label = m => new Date(m + "-01T00:00:00Z").toLocaleDateString("en", {month:"short",year:"numeric",timeZone:"UTC"});
      out.replaceChildren(el("b", {textContent: body.rolling + " searches in the last " + (body.days || 1) + " days"}), el("br"),
        "At one Brave call each, $" + (body.rolling / 200).toFixed(2) + ". Free results use no API credit.", el("br"),
        "Your " + limit.toLocaleString() + " monthly calls " + (limit >= peak ? "cover" : "fall short of") +
        " the highest observed count (" + peak + ").", el("br"),
        "UTC months since " + body.since + " · First and current months may be partial.", el("br"),
        months.map(([m,n]) => label(m) + " (" + n + ")").join(" · "));
    } catch { out.textContent = "Could not estimate usage. Try again."; }
    finally { button.disabled = false; }
  });
  async function refreshBrave() {
    if (!$("[data-brave-usage]") || document.hidden || location.hash !== "#search") return;
    try {
      const response = await fetch("/api/settings/brave-usage", { cache: "no-store" });
      if (response.ok) state.brave_usage = await response.json();
    } catch { state.brave_usage = { error: "Usage unavailable" }; }
    renderBrave();
  }
  window.addEventListener("focus", refreshBrave);
  window.addEventListener("hashchange", refreshBrave);
  setInterval(refreshBrave, 30000);

  const current = name => {
    const row = rows.find(r => r.dataset.field === name && !r.closest("[hidden]")) || rows.find(r => r.dataset.field === name);
    return row ? valueOf(row) : (fieldState(name).value ?? "");
  };
  const isDirty = row => {
    if (row.hasAttribute("data-locked")) return false;
    const value = valueOf(row);
    if (row.dataset.kind === "secret") return value !== undefined;
    return value !== (fieldState(row.dataset.field).value ?? "");
  };
  const typedSecret = name => {
    const row = rows.find(r => r.dataset.field === name);
    return row ? $("[data-input]", row).value.trim() : "";
  };
  const setError = (row, message) => {
    const error = $("[data-error]", row);
    if (!error) return;
    error.textContent = message || "";
    error.hidden = !message;
    row.classList.toggle("has-error", Boolean(message));
  };
  const setValue = (name, value) => {
    for (const row of rows.filter(r => r.dataset.field === name)) {
      if (row.dataset.kind === "cards" || row.dataset.kind === "choice") {
        const radio = $(`[data-input][value="${CSS.escape(value)}"]`, row);
        if (radio) radio.checked = true;
      } else if (row.dataset.kind === "switch") {
        $("[data-input]", row).checked = value === "true";
      } else if (row.dataset.kind === "tidbits") {
        const off = value.split(",");
        for (const input of $$("[data-input]", row)) input.checked = !off.includes(input.value);
      } else if (row.dataset.kind !== "secret") {
        const input = $("[data-input]", row);
        if (input.tagName === "SELECT" && ![...input.options].some(o => o.value === value)) continue;
        input.value = value;
      }
    }
  };

  // ------------------------------------------------- conditional rows (data-when)
  // "ai_provider=openai,anthropic;google_backend=serper": every clause must match.
  const matches = rule => rule.split(";").every(clause => {
    const [name, values] = clause.split("=");
    return values.split(",").includes(current(name));
  });
  const applyWhen = () => {
    for (const node of $$("[data-when]")) node.hidden = !matches(node.dataset.when);
  };

  // ------------------------------------------------------------ live previews
  // Small pictures of what the settings mean, redrawn on every edit.
  const optionText = name => {
    const row = rows.find(r => r.dataset.field === name && !r.closest("[hidden]")) || rows.find(r => r.dataset.field === name);
    if (!row) return "";
    if (row.dataset.kind === "cards" || row.dataset.kind === "choice") return $("[data-input]:checked", row)?.dataset.label || "";
    const select = $("select", row);
    return select ? select.options[select.selectedIndex]?.text || "" : "";
  };
  const symbolFor = code => {
    try {
      return new Intl.NumberFormat("en", { style: "currency", currency: code.toUpperCase(), currencyDisplay: "narrowSymbol" })
        .formatToParts(0).find(part => part.type === "currency")?.value || code.toUpperCase();
    } catch { return "¤"; }
  };
  const OPEN = { none: ["Stays in the tray", "#c-tray"], app: ["Opens this app", "#c-window"], search: ["Opens search", "#c-search"] };
  const renderLive = () => {
    for (const prefix of $$("[data-prefix]")) {
      const value = $("select", prefix.parentElement)?.value || "";
      prefix.textContent = prefix.dataset.prefix === "symbol" ? symbolFor(value) : value.toUpperCase();
    }
    for (const box of $$("[data-persona]")) {
      const currency = current("home_currency"), country = current("home_country");
      $("[data-persona-symbol]", box).textContent = symbolFor(currency || "usd");
      $("[data-persona-currency]", box).textContent = optionText("home_currency").split(" · ")[1] || currency.toUpperCase();
      $("[data-persona-code]", box).textContent = country.toUpperCase() || "··";
      $("[data-persona-country]", box).textContent = optionText("home_country") || country;
    }
    // Hero titles show the value being chosen: a provider's name, the home town.
    for (const title of $$("[data-live]")) {
      const name = title.dataset.live;
      const row = rows.find(r => r.dataset.field === name);
      const text = row && ["cards", "choice", "select"].includes(row.dataset.kind) ? optionText(name) : current(name);
      title.textContent = text || (name === "home_location" ? "No home set" : title.textContent);
      title.classList.toggle("is-empty", !text);
    }
    const auto = $("[data-autostart]:not([data-autostart-setup])"), startupTitle = $("[data-startup-state]");
    if (auto && startupTitle) startupTitle.textContent = auto.checked ? "Starts with Windows" : "Starts when you open it";
    for (const line of $$("[data-timeline]")) {
      const delay = Number(current("startup_delay") || 0);
      const [text, href] = OPEN[current("startup_open")] || OPEN.none;
      $("[data-tl-delay]", line).textContent = delay ? `Waits ${delay >= 60 ? `${Math.floor(delay / 60)} min${delay % 60 ? ` ${delay % 60} s` : ""}` : `${delay} s`}` : "No wait";
      $("[data-tl-wait]", line).classList.toggle("is-skipped", !delay);
      $("[data-tl-notify]", line).classList.toggle("is-skipped", current("startup_notify") !== "true");
      $("[data-tl-open]", line).textContent = text;
      $("[data-tl-open-icon]", line)?.setAttribute("href", href);
      const auto = $("[data-autostart]");
      line.classList.toggle("is-off", Boolean(auto) && !auto.checked);
    }
    for (const node of $$("[data-address-host]")) node.textContent = current("public_host") || "archer.localhost";
    for (const node of $$("[data-address-port]")) node.textContent = current("port") || "4747";
    for (const node of $$("[data-chain-provider]")) node.textContent = optionText("search_provider");
    for (const node of $$("[data-chain-next]")) {
      const route = current("search_provider") === "searxng" ? current("brave_fallback") : "off";
      node.textContent = route === "last" ? "DuckDuckGo → Brave API" :
        route === "second" ? "Brave API → DuckDuckGo" : "DuckDuckGo";
    }
    renderBrave();
    for (const range of $$("[data-range]")) {
      const input = $("[data-input]", range.closest("[data-field]"));
      if (input.value !== "" && document.activeElement !== range) range.value = input.value;
      range.style.setProperty("--c-fill", ((range.value - range.min) / (range.max - range.min) * 100) + "%");
    }
    for (const button of $$("[data-preset]")) {
      const input = $("[data-input]", button.closest("[data-field]"));
      button.classList.toggle("is-on", Number(input.value) === Number(button.dataset.preset));
    }
  };

  // ------------------------------------------------------- provider details
  const renderModelHints = (fromProviderChange = false) => {
    const provider = current("ai_provider");
    const defaults = aiDefaults(provider);
    const shownFor = provider + (onPlan(provider) ? ":account" : "");
    for (const row of rows.filter(r => r.dataset.kind === "model")) {
      const input = $("[data-input]", row);
      if (fromProviderChange) input.value = "";
      input.placeholder = defaults.model ? defaults.model : provider === "ollama" ? "Load models to choose one" : "Model name";
      const list = $("[data-models]", row);
      if (!list.dataset.loadedFor || list.dataset.loadedFor !== shownFor) {
        list.replaceChildren(...defaults.models.map(model => el("option", { value: model })));
        list.dataset.loadedFor = "";
      }
      const result = $("[data-test-result]", row);
      if (fromProviderChange && result) { result.textContent = ""; result.className = "c-result"; }
    }
  };
  const renderCardStatus = () => {
    const keyed = name => fieldState(name).set;
    const status = {
      deepseek: keyed("deepseek_api_key"), gemini: keyed("gemini_api_key"),
      openai: onPlan("openai") ? accounts.chatgpt?.signed_in && accounts.chatgpt?.plan : keyed("openai_api_key"),
      anthropic: onPlan("anthropic") ? accounts.claude?.signed_in : keyed("anthropic_api_key"),
      openrouter: keyed("openrouter_api_key"), custom: Boolean(fieldState("ai_base_url").value) && current("ai_provider") === "custom",
      brave: keyed("brave_api_key"), google: keyed("serper_api_key") || (keyed("google_api_key") && Boolean(fieldState("google_cx").value)),
    };
    for (const node of $$("[data-card-status]")) {
      const id = node.dataset.cardStatus;
      node.textContent = status[id] ? (id === "custom" ? "Configured" : onPlan(id) ? "Signed in" : "Key saved") : "";
    }
  };

  // ------------------------------------------------------------------ secrets
  const renderSecret = row => {
    const item = fieldState(row.dataset.field);
    const box = $("[data-secret]", row);
    box.dataset.set = String(Boolean(item.set));
    box.classList.remove("is-editing", "is-removing");
    row.classList.remove("is-removing");
    $("[data-secret-hint]", row).textContent = item.set ? item.hint : "Not set";
    $(".c-secret-entry", row).hidden = true;
    $("[data-input]", row).value = "";
    const edit = $("[data-secret-edit]", row), remove = $("[data-secret-remove]", row);
    if (edit) edit.textContent = item.set ? "Replace" : "Add key";
    if (remove) { remove.hidden = !item.set; remove.textContent = "Remove"; }
  };
  const openSecret = row => {
    const box = $("[data-secret]", row);
    row.classList.remove("is-removing");
    box.classList.remove("is-removing");
    box.classList.add("is-editing");
    $(".c-secret-entry", row).hidden = false;
    const edit = $("[data-secret-edit]", row);
    if (edit) edit.textContent = "Cancel";
    const remove = $("[data-secret-remove]", row);
    if (remove) remove.hidden = true;
  };

  // ------------------------------------------------------------- dirty state
  const savebar = $("[data-savebar]");
  let homeEditor, settingsSaving = false;
  const homeControlsSavebar = () => homeEditor?.shown() && homeEditor.count() > 0;
  const renderSavebar = count => {
    const home = homeControlsSavebar() ? homeEditor : null;
    const changes = home ? home.count() : count;
    $("[data-dirty-count]", savebar).textContent = changes === 1 ? "1 change" : changes + " changes";
    $("[data-save]", savebar).disabled = home ? !home.canSave() : settingsSaving;
    $("[data-discard]", savebar).disabled = home ? !home.canDiscard() : settingsSaving;
    savebar.hidden = !changes;
  };
  // Tidbits: the count in the pane's head, and "Edited" on each switch that differs from what is saved.
  const renderTidbits = () => {
    const row = rows.find(r => r.dataset.kind === "tidbits");
    if (!row) return;
    const saved = (fieldState("tidbits_off").value ?? "").split(",");
    const inputs = $$("[data-input]", row);
    for (const input of inputs) input.closest(".c-row").classList.toggle("is-dirty", input.checked === saved.includes(input.value));
    const count = $("[data-tidbits-count]");
    if (count) count.textContent = `${inputs.filter(i => i.checked).length} of ${inputs.length}`;
  };
  for (const button of $$("[data-tidbits-all]")) {
    button.addEventListener("click", () => {
      const group = $(`[data-tidbit-group="${CSS.escape(button.dataset.tidbitsAll)}"]`);
      for (const input of $$("[data-input]", group)) input.checked = button.dataset.on === "1";
      refreshDirty();
    });
  }

  const refreshDirty = () => {
    applyWhen();
    renderTidbits();
    renderLive();
    if (!savebar) return;
    const dirty = rows.filter(isDirty);
    rows.forEach(row => row.classList.toggle("is-dirty", dirty.includes(row)));
    const names = new Set(dirty.map(row => row.dataset.field));
    renderSavebar(names.size);
  };
  const discard = () => {
    for (const row of rows) {
      setError(row, "");
      if (row.dataset.kind === "secret") renderSecret(row);
      else setValue(row.dataset.field, fieldState(row.dataset.field).value ?? "");
    }
    renderModelHints();
    refreshDirty();
  };

  for (const row of rows) {
    for (const input of $$("[data-input]", row)) {
      input.addEventListener("input", () => { setError(row, ""); refreshDirty(); });
      input.addEventListener("change", () => {
        if (row.dataset.field === "ai_provider" || row.dataset.field.endsWith("_auth")) {
          renderModelHints(true);
          applyWhen();
          // Asking a local Ollama for its models is free, so do it straight away.
          const load = current("ai_provider") === "ollama" && $$("[data-load-models]").find(b => !b.closest("[hidden]"));
          if (load) runTest(load, true);
        }
        // Twin rows (the same setting shown twice) follow each other.
        if (row.dataset.kind !== "secret") {
          for (const twin of rows.filter(r => r !== row && r.dataset.field === row.dataset.field)) {
            if (twin.dataset.kind === row.dataset.kind) setValue(row.dataset.field, valueOf(row));
          }
        }
        refreshDirty();
      });
    }
    if (row.dataset.kind !== "secret") continue;
    const input = $("[data-input]", row);
    $("[data-secret-edit]", row)?.addEventListener("click", () => {
      if ($("[data-secret]", row).classList.contains("is-editing")) {
        renderSecret(row); setError(row, ""); refreshDirty(); return;
      }
      openSecret(row);
      input.focus();
    });
    $("[data-secret-remove]", row)?.addEventListener("click", () => {
      const removing = !row.classList.contains("is-removing");
      row.classList.toggle("is-removing", removing);
      $("[data-secret]", row).classList.toggle("is-removing", removing);
      $("[data-secret-remove]", row).textContent = removing ? "Keep" : "Remove";
      refreshDirty();
    });
    $("[data-reveal]", row).addEventListener("click", event => {
      const shown = input.type === "text";
      input.type = shown ? "password" : "text";
      event.currentTarget.setAttribute("aria-label", shown ? "Show key" : "Hide key");
    });
  }
  // A slider and its number box are one setting: the box holds the value that is saved.
  for (const range of $$("[data-range]")) {
    const input = $("[data-input]", range.closest("[data-field]"));
    range.addEventListener("input", () => { input.value = range.value; input.dispatchEvent(new Event("input")); });
    range.addEventListener("change", () => input.dispatchEvent(new Event("change")));
  }
  for (const button of $$("[data-preset]")) {
    const input = $("[data-input]", button.closest("[data-field]"));
    button.addEventListener("click", () => { input.value = button.dataset.preset; input.dispatchEvent(new Event("input")); });
  }

  // In setup, an unset key opens ready to paste.
  if (isSetup) {
    for (const row of rows.filter(r => r.dataset.kind === "secret" && !fieldState(r.dataset.field).set && !r.hasAttribute("data-locked"))) {
      openSecret(row);
      $("[data-secret-edit]", row).hidden = true;  // nothing to cancel back to
    }
  }

  const saveRows = async (subset, quiet = false) => {
    const dirty = subset.filter(isDirty);
    if (!dirty.length) return true;
    const values = {};
    for (const row of dirty) values[row.dataset.field] = valueOf(row);
    const { status, body } = await post("/api/settings", { values });
    if (status === 422) {
      let first = null;
      for (const [name, message] of Object.entries(body.errors || {})) {
        const row = subset.find(r => r.dataset.field === name && !r.closest("[hidden]")) || rows.find(r => r.dataset.field === name);
        if (row) { setError(row, message); first ||= row; }
      }
      first?.scrollIntoView({ block: "center", behavior: "smooth" });
      if (!quiet) toast("Some settings need a look before they can be saved.", true);
      return false;
    }
    state = body.state;
    for (const row of subset) {
      setError(row, "");
      if (row.dataset.kind === "secret") renderSecret(row);
    }
    renderState();
    if (!quiet) toast(body.restart ? "Saved. Restart Archer to apply the new address." : "Saved and applied.");
    return true;
  };

  if (savebar) {
    const save = async () => {
      if (homeControlsSavebar()) return homeEditor.save();
      if (settingsSaving) return;
      settingsSaving = true;
      refreshDirty();
      try {
        if (await saveRows(rows)) discard();
      } catch (error) { toast(error.message, true); }
      finally { settingsSaving = false; refreshDirty(); }
    };
    $("[data-save]").addEventListener("click", save);
    $("[data-discard]").addEventListener("click", () => {
      if (homeControlsSavebar()) homeEditor.discard();
      else discard();
    });
    document.addEventListener("keydown", event => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s") { event.preventDefault(); save(); }
    });
    addEventListener("beforeunload", event => { if (homeEditor?.count() || rows.some(isDirty)) event.preventDefault(); });
  }

  // --------------------------------------------------- ChatGPT and Claude plans
  // Sign-in runs outside this page (OpenAI's page in the browser; Claude Code in a terminal), so the
  // panels poll /api/app/accounts while a sign-in is under way and redraw when it lands.
  let accountTimer = 0, accountUntil = 0;
  const accountPanels = () => $$("[data-account]");
  const showIn = (panel, selector, on) => { for (const node of $$(selector, panel)) node.hidden = !on; };
  const renderAccounts = () => {
    for (const panel of accountPanels()) {
      const kind = panel.dataset.account;
      const info = accounts[kind];
      const line = $("[data-account-line]", panel);
      if (!info) continue;
      let text, stateName;
      if (kind === "chatgpt") {
        if (info.pending) { stateName = "pending"; text = "Finish signing in on the ChatGPT page in your browser."; }
        else if (info.signed_in && info.plan) { stateName = "ready"; text = "Signed in" + (info.email ? " as " + info.email : "") + ". Answers use your plan."; }
        else if (info.signed_in) { stateName = "warn"; text = "Signed in, but plan use wasn't allowed. Sign in again and allow it."; }
        else { stateName = "out"; text = info.error || "Not signed in."; }
        showIn(panel, '[data-account-action="signin"]', !info.pending && !(info.signed_in && info.plan));
        showIn(panel, '[data-account-action="signout"]', info.signed_in);
        const signin = $('[data-account-action="signin"]', panel);
        if (signin) signin.textContent = info.signed_in ? "Sign in again" : "Continue with ChatGPT";
      } else {
        const waiting = accountUntil > Date.now();
        if (!info.installed) { stateName = "out"; text = "Claude Code isn't installed on this computer."; }
        else if (info.signed_in && info.api_billing) { stateName = "warn"; text = "Claude Code is signed in with an API key, so answers would bill that key. Sign in with your Claude account instead."; }
        else if (info.signed_in) { stateName = "ready"; text = "Signed in" + (info.email ? " as " + info.email : "") + (info.plan ? " · " + info.plan.replace(/^./, c => c.toUpperCase()) + " plan" : "") + ". Answers use your plan."; }
        else if (info.signed_in === null) { stateName = "checking"; text = "Checking Claude Code…"; }
        else { stateName = waiting ? "pending" : "out"; text = waiting ? "Finish signing in from the terminal window and your browser." : "Claude Code is installed but not signed in."; }
        showIn(panel, "[data-account-install]", !info.installed);
        showIn(panel, '[data-account-action="signin"]', info.installed && (!info.signed_in || Boolean(info.api_billing)));
        showIn(panel, '[data-account-action="check"]', !info.installed || (!info.signed_in && waiting));
        showIn(panel, '[data-account-action="signout"]', Boolean(info.signed_in));
      }
      panel.dataset.state = stateName;
      line.textContent = text;
    }
    // A plan's own model list replaces the guesses once the account is known.
    const chatgpt = accounts.chatgpt;
    const planDefaults = state.providers.ai.defaults["openai:account"];
    if (chatgpt && planDefaults) Object.assign(planDefaults, { model: chatgpt.default_model || "", models: chatgpt.models.map(m => m.id) });
    renderCardStatus();
    renderModelHints();
  };
  const loadAccounts = async (force = false) => {
    if (!accountPanels().length) return;
    try {
      const response = await fetch("/api/app/accounts" + (force ? "?force=true" : ""), { credentials: "same-origin", cache: "no-store" });
      if (response.ok) {
        const before = accounts;
        accounts = await response.json();
        const landed = (accounts.chatgpt?.signed_in && accounts.chatgpt?.plan && before.chatgpt && !before.chatgpt.signed_in)
          || (accounts.claude?.signed_in && before.claude && !before.claude.signed_in);
        if (landed) toast("Signed in. Answers will use your plan.");
        if (accounts.claude?.signed_in) accountUntil = 0;
        renderAccounts();
      }
    } catch { /* the panel keeps its last state */ }
    clearTimeout(accountTimer);
    if (accounts.chatgpt?.pending || accountUntil > Date.now()) accountTimer = setTimeout(() => loadAccounts(accountUntil > Date.now()), 2500);
  };
  for (const panel of accountPanels()) {
    for (const button of $$("[data-account-action]", panel)) {
      button.addEventListener("click", async () => {
        const action = button.dataset.accountAction;
        if (action === "check") { await loadAccounts(true); return; }
        button.disabled = true;
        try {
          await post("/api/app/accounts", { account: panel.dataset.account, action });
          if (action === "signin") {
            if (panel.dataset.account === "claude") { accountUntil = Date.now() + 180000; toast("A terminal opened. Sign in there, and this updates when you're done."); }
            else toast("Sign in on the ChatGPT page that opened in your browser.");
          } else toast("Signed out.");
          await loadAccounts(true);
        } catch (error) { toast(error.message, true); }
        finally { button.disabled = false; }
      });
    }
  }
  // "Use an API key instead" and back: flips the hidden radio like any other edit.
  for (const button of $$("[data-auth-switch]")) {
    button.addEventListener("click", () => {
      const row = button.closest("[data-field]");
      const radio = $(`[data-input][value="${button.dataset.authSwitch}"]`, row);
      if (!radio) return;
      radio.checked = true;
      radio.dispatchEvent(new Event("change", { bubbles: true }));
      applyWhen();
      const keyRow = rows.find(r => r.dataset.kind === "secret" && !r.closest("[hidden]") && !r.hidden && r.dataset.field.endsWith("_api_key"));
      (button.dataset.authSwitch === "key" ? keyRow : $("[data-account]", row))?.scrollIntoView({ block: "nearest", behavior: "smooth" });
    });
  }
  loadAccounts(true);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) loadAccounts(); });

  // ---------------------------------------------------------- connection tests
  const visibleInput = name => {
    const row = rows.find(r => r.dataset.field === name && !r.closest("[hidden]"));
    return row ? $("[data-input]", row).value.trim() : "";
  };
  const runTest = async (button, silent = false) => {
    const row = button.closest(".c-row");
    const result = $("[data-test-result]", row);
    const target = button.dataset.test;
    const payload = { target, value: "" };
    if (target === "ai") {
      const provider = current("ai_provider");
      payload.provider = provider;
      payload.value = typedSecret(aiDefaults(provider).key || "");
      payload.base = visibleInput("ai_base_url");
      payload.model = visibleInput("ai_model");
      if (PLAN_PROVIDERS.includes(provider)) payload.extra = current(provider + "_auth");
    } else if (target === "google") {
      payload.value = typedSecret("google_api_key");
      payload.extra = visibleInput("google_cx");
    } else if (row.dataset.kind === "secret") {
      payload.value = typedSecret(row.dataset.field);
    } else if (row.dataset.field) {
      payload.value = $("[data-input]", row)?.value.trim() || "";
    }
    button.disabled = true;
    if (result) { result.className = "c-result is-busy"; result.textContent = "Checking…"; }
    try {
      const { body } = await post("/api/settings/test", payload); if (["brave", "brave_admin"].includes(target)) refreshBrave();
      if (result) { result.className = "c-result " + (body.ok ? "is-ok" : "is-bad"); result.textContent = body.message; }
      if (body.models?.length) {
        const provider = current("ai_provider");
        for (const list of $$("[data-models]")) {
          list.replaceChildren(...body.models.map(model => el("option", { value: model })));
          list.dataset.loadedFor = provider + (onPlan(provider) ? ":account" : "");
        }
        // Ollama has no default model: pick the first installed one so setup can continue.
        const model = rows.find(r => r.dataset.kind === "model" && !r.closest("[hidden]"));
        if (provider === "ollama" && model && !$("[data-input]", model).value) {
          $("[data-input]", model).value = body.models[0];
          refreshDirty();
        }
        if (model) renderModelSelect(model, body.models);
      }
      return body;
    } catch (error) {
      if (result) { result.className = "c-result is-bad"; result.textContent = error.message; }
      if (!silent) toast(error.message, true);
      return { ok: false };
    } finally { button.disabled = false; }
  };
  // A short list of choices reads better as chips than a datalist hidden behind a click.
  const renderModelSelect = (row, models) => {
    let chips = $(".c-chips", row);
    if (!chips) { chips = el("div", { className: "c-chips" }); row.append(chips); }
    const input = $("[data-input]", row);
    const shown = models.slice(0, 12);
    chips.replaceChildren(...shown.map(model => {
      const chip = el("button", { type: "button", className: "c-chip", textContent: model });
      chip.classList.toggle("is-on", input.value === model);
      chip.addEventListener("click", () => {
        input.value = model;
        $$(".c-chip", chips).forEach(c => c.classList.toggle("is-on", c === chip));
        refreshDirty();
      });
      return chip;
    }));
    if (models.length > shown.length) chips.append(el("span", { className: "c-chip-more", textContent: `+${models.length - shown.length} more in the list` }));
  };
  for (const button of $$("[data-test]")) button.addEventListener("click", () => runTest(button));

  // ---------------------------------------------------------- instant switches
  const consent = $("[data-ai-consent]");
  const modeInputs = $$('input[name="ai-mode"]');
  const syncAI = () => {
    if (consent) consent.checked = state.ai.consent;
    if (!isSetup) modeInputs.forEach(input => { input.checked = input.value === state.ai.mode; input.disabled = !state.ai.consent; });
  };
  const savePreferences = async (nextConsent, nextMode, quiet = false) => {
    const { body } = await post("/api/ai/preferences", { consent: nextConsent, mode: nextConsent ? nextMode : "classic" });
    state.ai.consent = body.consent;
    state.ai.mode = body.default_mode;
    if (!quiet) toast(!body.consent ? "AI is off. Nothing will be sent." : body.default_mode === "balanced" ? "Balanced answers will start automatically." : "Saved. AI starts only when you ask.");
    syncAI();
    renderTiles();
  };
  if (!isSetup) {
    consent?.addEventListener("change", () => savePreferences(consent.checked, state.ai.mode).catch(error => { toast(error.message, true); syncAI(); }));
    modeInputs.forEach(input => input.addEventListener("change", () => savePreferences(true, input.value).catch(error => { toast(error.message, true); syncAI(); })));
  }

  for (const box of $$("[data-local]")) {
    const key = box.dataset.local;
    try { box.checked = (localStorage.getItem(key) ?? box.dataset.localDefault) === "1"; } catch { box.disabled = true; }
    box.addEventListener("change", () => {
      try { localStorage.setItem(key, box.checked ? "1" : "0"); toast("Saved."); }
      catch { toast("This window isn't keeping site data.", true); }
    });
  }

  const setAutostart = async enabled => {
    const { body } = await post("/api/settings/autostart", { enabled });
    state.autostart = body;
    for (const box of $$("[data-autostart]")) box.checked = body.enabled;
    renderTiles();
    renderLive();
    return body;
  };
  for (const box of $$("[data-autostart]:not([data-autostart-setup])")) {
    box.addEventListener("change", async () => {
      try {
        const body = await setAutostart(box.checked);
        toast(body.enabled ? "Archer will start when you sign in." : "Archer won't start automatically.");
      } catch (error) { box.checked = !box.checked; toast(error.message, true); }
    });
  }

  // ------------------------------------------------------------ browser + copy
  const bindBrowsers = root => {
    for (const button of $$("[data-browser]", root)) {
      button.addEventListener("click", async () => {
        try {
          const { body } = await post("/api/app/browser", { browser: button.dataset.browser });
          toast(button.dataset.browser === "firefox" ? "Opened Archer in Firefox. Right-click the address bar and choose Add “Archer”."
            : body.discover ? "Opened. Under Inactive shortcuts, activate Archer, then choose Make default from its ⋮ menu."
            : "Opened. Choose Make default from Archer's ⋮ menu.");
        } catch (error) { toast(error.message, true); }
      });
    }
  };
  bindBrowsers(document);

  // While the browser list is on screen, re-read each browser's setup every few seconds (from its
  // profile, on this computer) and redraw the list when one changes, so it turns green on its own.
  const watchBrowsers = () => {
    let busy = false;
    const tick = async () => {
      const list = $("[data-browsers]");
      if (busy || !list || document.hidden || !list.offsetParent || !list.querySelector("[data-state]")) return;
      busy = true;
      try {
        const states = await (await fetch("/api/app/browsers", { cache: "no-store" })).json();
        const changed = $$("[data-browser-row]", list).some(row => states[row.dataset.browserRow] !== row.dataset.state);
        if (!changed) return;
        const page = new DOMParser().parseFromString(await (await fetch(location.pathname, { cache: "no-store" })).text(), "text/html");
        const fresh = page.querySelector("[data-browsers]");
        if (!fresh) return;
        const next = document.importNode(fresh, true);
        list.replaceWith(next);
        bindBrowsers(next);
        if (next.querySelector(".c-browser.is-ready")) toast("Archer is now your default search engine.");
      } catch { /* try again on the next tick */ } finally { busy = false; }
    };
    setInterval(tick, 3000);
    document.addEventListener("visibilitychange", tick);
  };
  watchBrowsers();
  for (const button of $$("[data-copy]")) {
    const label = button.lastChild;
    button.addEventListener("click", async () => {
      try { await navigator.clipboard.writeText(button.dataset.copy); label.textContent = "Copied"; button.classList.add("is-done"); }
      catch { label.textContent = "Select and copy"; }
      setTimeout(() => { label.textContent = "Copy"; button.classList.remove("is-done"); }, 1500);
    });
  }

  // ---------------------------------------------------------------- detection
  // Time zone and browser language only; nothing is looked up online.
  const ZONES = { "Asia/Kolkata": "IN", "Asia/Calcutta": "IN", "Europe/London": "GB", "Europe/Dublin": "IE", "Europe/Berlin": "DE",
    "Europe/Paris": "FR", "Europe/Madrid": "ES", "Europe/Rome": "IT", "Europe/Amsterdam": "NL", "Europe/Stockholm": "SE",
    "Europe/Oslo": "NO", "Europe/Copenhagen": "DK", "Europe/Helsinki": "FI", "Europe/Zurich": "CH", "Europe/Vienna": "AT",
    "Europe/Brussels": "BE", "Europe/Warsaw": "PL", "Europe/Lisbon": "PT", "Europe/Istanbul": "TR", "Asia/Singapore": "SG",
    "Asia/Dubai": "AE", "Asia/Tokyo": "JP", "Asia/Seoul": "KR", "Asia/Shanghai": "CN", "Asia/Hong_Kong": "HK", "Asia/Taipei": "TW",
    "Asia/Bangkok": "TH", "Asia/Kuala_Lumpur": "MY", "Asia/Jakarta": "ID", "Asia/Manila": "PH", "Asia/Karachi": "PK",
    "Asia/Dhaka": "BD", "Asia/Colombo": "LK", "Asia/Kathmandu": "NP", "Asia/Riyadh": "SA", "Africa/Johannesburg": "ZA",
    "Africa/Lagos": "NG", "Africa/Nairobi": "KE", "Australia/Sydney": "AU", "Australia/Melbourne": "AU", "Australia/Brisbane": "AU",
    "Australia/Perth": "AU", "Pacific/Auckland": "NZ", "America/Toronto": "CA", "America/Vancouver": "CA", "America/Sao_Paulo": "BR",
    "America/Mexico_City": "MX", "America/Argentina/Buenos_Aires": "AR", "America/New_York": "US", "America/Chicago": "US",
    "America/Denver": "US", "America/Los_Angeles": "US", "America/Phoenix": "US" };
  const CURRENCY = { IN: "inr", US: "usd", GB: "gbp", CA: "cad", AU: "aud", NZ: "nzd", SG: "sgd", AE: "aed", JP: "jpy", KR: "krw",
    CN: "cny", HK: "hkd", CH: "chf", SE: "sek", BR: "brl", ZA: "zar", MX: "mxn", TR: "try", PL: "pln",
    DE: "eur", FR: "eur", ES: "eur", IT: "eur", NL: "eur", IE: "eur", AT: "eur", BE: "eur", FI: "eur", PT: "eur" };
  // onlyDefaults: first-run suggestions never replace something the person already chose.
  const detect = (onlyDefaults = false) => {
    const zone = Intl.DateTimeFormat().resolvedOptions().timeZone || "";
    const [lang, region] = (navigator.language || "en").split("-");
    const country = ZONES[zone] || (region || "").toUpperCase();
    // A zone named after one city stands for a whole country in India (and is wrong for most of it).
    const city = zone.includes("/") && !["Asia/Kolkata", "Asia/Calcutta"].includes(zone) ? zone.split("/").pop().replace(/_/g, " ") : "";
    const put = (name, value) => { if (value && !(onlyDefaults && fieldState(name).explicit)) setValue(name, value); };
    put("home_location", city);
    put("home_country", country);
    put("home_currency", CURRENCY[country]);
    const languageRow = rows.find(r => r.dataset.field === "search_language");
    if (languageRow) {
      const options = [...$("select", languageRow).options].map(o => o.value);
      put("search_language", [`${lang}-${country}`, lang].find(v => options.includes(v)));
    }
    refreshDirty();
    if (!onlyDefaults) toast(city ? `Filled in from your time zone (${zone}).` : "Filled in from your time zone and language.");
  };
  $$("[data-detect]").forEach(button => button.addEventListener("click", () => detect()));

  // ----------------------------------------------------------- system actions
  for (const button of $$("[data-open]")) {
    button.addEventListener("click", async () => {
      try { await post("/api/settings/open", { target: button.dataset.open }); }
      catch (error) { toast(error.message, true); }
    });
  }
  const clear = $("[data-clear]");
  let confirmTimer = 0;
  clear?.addEventListener("click", async () => {
    if (!clear.classList.contains("is-confirming")) {
      clear.classList.add("is-confirming");
      clear.textContent = "Clear all?";
      confirmTimer = setTimeout(() => { clear.classList.remove("is-confirming"); clear.textContent = "Clear"; }, 3500);
      return;
    }
    clearTimeout(confirmTimer);
    clear.classList.remove("is-confirming");
    clear.textContent = "Clear";
    try {
      await post("/api/settings/conversations/clear");
      $("[data-conversations]").textContent = "0";
      toast("AI conversations cleared.");
    } catch (error) { toast(error.message, true); }
  });

  const historyClear = $("[data-history-clear-all]");
  let historyTimer = 0;
  historyClear?.addEventListener("click", async () => {
    if (!historyClear.classList.contains("is-confirming")) {
      historyClear.classList.add("is-confirming");
      historyClear.textContent = "Clear all?";
      historyTimer = setTimeout(() => { historyClear.classList.remove("is-confirming"); historyClear.textContent = "Clear"; }, 3500);
      return;
    }
    clearTimeout(historyTimer);
    historyClear.classList.remove("is-confirming");
    historyClear.textContent = "Clear";
    try {
      await post("/api/history/clear", { range: "all" });
      toast("Search history cleared. Site preferences are kept.");
    } catch (error) { toast(error.message, true); }
  });

  // Learn from browser history: import now instead of waiting for the next 6-hourly sync.
  const historyImport = $("[data-history-import]");
  historyImport?.addEventListener("click", async () => {
    historyImport.disabled = true;
    historyImport.textContent = "Syncing…";
    try {
      const { body: { imported } } = await post("/api/history/import");
      toast(`Learned ${imported.searches.toLocaleString()} searches and ${imported.pages.toLocaleString()} visited pages.`);
      const count = $("[data-imported-count]");
      if (count) count.textContent = imported.searches.toLocaleString();
    } catch (error) { toast(error.message, true); }
    historyImport.disabled = false;
    historyImport.textContent = "Sync browser history now";
  });

  const overlay = $("[data-overlay]");
  const waitForArcher = async url => {
    const target = new URL(url, location.href);
    const deadline = Date.now() + 25000;
    await new Promise(resolve => setTimeout(resolve, 1200));
    if (target.origin !== location.origin) {
      setTimeout(() => { location.href = target.href; }, 2200);
      return;
    }
    while (Date.now() < deadline) {
      try {
        const response = await fetch("/health", { cache: "no-store" });
        if (response.ok) { location.reload(); return; }
      } catch { /* still restarting */ }
      await new Promise(resolve => setTimeout(resolve, 500));
    }
    $("[data-overlay-text]").textContent = "Archer is taking longer than usual. Start it from the Start menu if it doesn't come back.";
  };
  for (const button of $$("[data-restart]")) {
    button.addEventListener("click", async () => {
      if (rows.some(isDirty) && !confirm("Restart without saving your changes?")) return;
      try {
        const { body } = await post("/api/settings/restart");
        overlay.hidden = false;
        waitForArcher(body.url);
      } catch (error) { toast(error.message, true); }
    });
  }

  // ------------------------------------------------------------ state display
  // Home's status rows and the tabs' warning dots. tone: "ok", "warn" or "" (neutral).
  function renderTiles() {
    const p = state.providers;
    const paint = (name, title, text, badge, tone) => {
      const tile = $(`[data-tile="${name}"]`);
      if (tile) {
        $("[data-tile-title]", tile).textContent = title;
        $("[data-tile-text]", tile).textContent = text;
        const chip = $("[data-tile-badge]", tile);
        chip.textContent = badge;
        chip.className = "c-state" + (tone ? " is-" + tone : "");
      }
      const dot = $(`[data-nav-dot="${name}"]`);
      if (dot) { dot.className = "c-nav-dot" + (tone === "warn" ? " is-warn" : ""); dot.textContent = tone === "warn" ? "Set up" : ""; }
      $(`[data-hop-link="${name}"]`)?.classList.toggle("is-on", tone === "ok");
    };
    const plain = text => (text || "").replace(/,? in Archer's settings \(AI\)/, "");
    paint("search", p.search.label,
      !p.search.ready ? plain(p.search.missing) : p.search.fallback ? (p.search.id === "searxng" ? $("[data-chain-next]").textContent :
        p.search.id === "duckduckgo" ? "SearXNG" : "DuckDuckGo") + " if it fails" : "Fallback off",
      p.search.ready ? "Ready" : "Needs setup", p.search.ready ? "ok" : "warn");
    paint("ai", p.ai.label + (p.ai.model ? " · " + p.ai.model : ""),
      !p.ai.ready ? plain(p.ai.missing) : !state.ai.consent ? "Turned off until you enable it"
        : state.ai.mode === "balanced" ? "Balanced answers on" : "Answers when you ask",
      !p.ai.ready ? "Needs setup" : state.ai.consent ? "On" : "Off", !p.ai.ready ? "warn" : state.ai.consent ? "ok" : "");
    const on = Boolean(state.autostart?.enabled);
    paint("startup", on ? "Starts with Windows" : "Starts when you open it",
      on ? "Search works as soon as you sign in" : "Turn on Start with Windows so searches always work", on ? "On" : "Off", on ? "ok" : "");
  }
  // Home's line under the title: what still needs the owner, in words, or that nothing does.
  function renderGreeting() {
    const status = $("[data-greet-status]");
    if (!status) return;
    const p = state.providers, todo = [];
    const plain = text => (text || "").replace(/,? in Archer's settings \(AI\)/, "").replace(/\.?$/, ".");
    if (!p.search.ready) todo.push("Search: " + plain(p.search.missing));
    if (!p.ai.ready) todo.push("AI answers: " + plain(p.ai.missing));
    if (state.autostart?.available && !state.autostart.enabled) todo.push("Archer won't start with Windows.");
    status.textContent = todo.length ? todo.join(" ") : `Set up and running. Searches go to ${p.search.label}.`;
  }
  function renderState() {
    renderGreeting();
    syncAI();
    renderCardStatus();
    renderTiles();
    const usage = state.usage || {};
    for (const box of $$("[data-usage]")) {
      const note = $("[data-usage-note]", box);
      if (usage.error) { note.textContent = usage.error; continue; }
      const usd = Number(usage.usd || 0), tokens = Number(usage.tokens || 0);
      $("[data-usage-usd]", box).replaceChildren(document.createTextNode(usage.priced ? "$" + usd.toFixed(2) : "–"),
        el("small", { textContent: " of $" + Number(usage.usd_limit).toFixed(2) }));
      $("[data-usage-tokens]", box).replaceChildren(document.createTextNode(tokens.toLocaleString()),
        el("small", { textContent: " of " + Number(usage.token_limit).toLocaleString() }));
      const bar = (selector, share) => {
        const fill = $(selector, box);
        fill.style.width = Math.min(100, Math.max(share > 0 ? 1.5 : 0, share * 100)) + "%";
        fill.classList.toggle("is-high", share >= .8);
      };
      bar("[data-usage-usd-bar]", usage.priced ? usd / usage.usd_limit : 0);
      bar("[data-usage-tokens-bar]", tokens / usage.token_limit);
      note.textContent = usage.priced ? "" : "This model's price is unknown, so only the token cap applies.";
    }
    const banner = $("[data-restart-banner]");
    if (banner) {
      banner.hidden = !state.system.restart_pending;
      $("[data-saved-url]").textContent = state.system.saved_url.replace("http://", "");
      $$("[data-restart]").forEach(b => { b.disabled = !state.system.restart_available; });
      if (!state.system.restart_available) banner.querySelector("p").lastChild.textContent = ". Quit Archer from the tray and start it again.";
    }
    const conversations = $("[data-conversations]");
    if (conversations) conversations.textContent = String(state.system.conversations);
  }

  // The dot field from the foot of Archer's pages (dotField in archer.js, without the cursor glow or
  // tint): rounded-square cells, thinning toward a curved horizon, stepping their ink at ~15fps.
  const dotField = (canvas, { pitch = 10, sq = 7.5, density = 0.55, curve = 0.55, ink = 0.8 } = {}) => {
    const ctx = canvas.getContext("2d");
    const still = matchMedia("(prefers-reduced-motion: reduce)").matches;
    const LEVELS = [0.05, 0.12, 0.24, 0.42, 0.7];
    let cols, fade, level, next, sprite, dpr, last = 0, visible = true, looping = false;
    const layout = () => {
      dpr = devicePixelRatio || 1;
      const w = canvas.clientWidth, h = canvas.clientHeight, now = performance.now();
      canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr);
      cols = Math.ceil(w / pitch);
      const rows = Math.ceil(h / pitch);
      fade = new Float32Array(cols * rows); level = new Float32Array(cols * rows); next = new Float64Array(cols * rows);
      for (let c = 0; c < cols; c++) {
        const u = ((c + 0.5) / cols) * 2 - 1, horizon = curve * (1 - u * u);
        for (let r = 0; r < rows; r++) {
          const depth = ((r + 1) / rows - horizon) / (1 - horizon);
          if (depth <= 0) continue;
          const k = r * cols + c;
          fade[k] = Math.random() < density * depth ** 1.1 ? ink * depth ** 1.8 : 0;
          level[k] = LEVELS[(Math.random() * LEVELS.length) | 0];
          next[k] = now + Math.random() * 3000;
        }
      }
      sprite = document.createElement("canvas");
      sprite.width = sprite.height = Math.ceil(sq * dpr);
      const g = sprite.getContext("2d");
      g.scale(dpr, dpr); g.fillStyle = "#ededed"; g.beginPath(); g.roundRect(0, 0, sq, sq, sq * 0.25); g.fill();
    };
    const draw = now => {
      ctx.setTransform(1, 0, 0, 1, 0, 0);
      ctx.clearRect(0, 0, canvas.width, canvas.height);
      const off = (pitch - sq) / 2, size = sprite.width;
      for (let k = 0; k < fade.length; k++) {
        if (!fade[k]) continue;
        if (!still && now >= next[k]) {
          const i = Math.random() < 0.08 ? LEVELS.length - 1 : (Math.random() * (LEVELS.length - 1)) | 0;
          level[k] = LEVELS[i];
          next[k] = now + (i === LEVELS.length - 1 ? 180 + Math.random() * 400 : 600 + Math.random() * 2800);
        }
        ctx.globalAlpha = level[k] * fade[k];
        ctx.drawImage(sprite, Math.round(((k % cols) * pitch + off) * dpr), Math.round(((k / cols | 0) * pitch + off) * dpr), size, size);
      }
    };
    const tick = now => {
      if (!visible) { looping = false; return; }
      if (now - last > 66) { draw(now); last = now; }
      requestAnimationFrame(tick);
    };
    const start = () => { if (!still && visible && !looping) { looping = true; requestAnimationFrame(tick); } };
    new IntersectionObserver(([entry]) => { visible = entry.isIntersecting; start(); }).observe(canvas);
    addEventListener("resize", () => { layout(); draw(performance.now()); });
    layout(); draw(performance.now()); start();
  };
  for (const canvas of $$("canvas.c-field")) {
    dotField(canvas, canvas.classList.contains("c-field--home") ? { pitch: 12, sq: 9, density: 0.7, curve: 0.45, ink: 1 } : {});
  }

  // Browser guides: one tab per way of adding Archer.
  for (const box of $$("[data-guides]")) {
    const tabs = $$("[data-guide-tab]", box);
    const pick = key => {
      tabs.forEach(tab => {
        tab.setAttribute("aria-selected", String(tab.dataset.guideTab === key));
        tab.classList.toggle("is-active", tab.dataset.guideTab === key);
      });
      $$("[data-guide]", box).forEach(panel => { panel.hidden = panel.dataset.guide !== key; });
    };
    tabs.forEach(tab => tab.addEventListener("click", () => pick(tab.dataset.guideTab)));
    pick(box.dataset.guides);
  }

  renderModelHints();
  renderState();
  applyWhen();
  renderLive();
  if (isSetup) setupWizard(); else { appNavigation(); searxngMonitor(); }

  // ------------------------------------------------------------ SearXNG monitor
  // A heartbeat every few seconds while the Search pane is on screen: one cell per health check, the
  // newest on the right, with the instance's state in words and the buttons that change it.
  function searxngMonitor() {
    const box = $("[data-sx]");
    if (!box) return;
    const pane = box.closest("[data-pane]");
    const part = name => $(`[data-sx-${name}]`, box);
    const WORDS = {
      running: ["Running", "Healthy and answering."],
      resting: ["Running, with engines resting", "Some engines pushed back and are paused for a while."],
      starting: ["Starting", "This takes a few seconds."],
      restarting: ["Restarting", "This takes a few seconds."],
      stopping: ["Stopping", ""],
      stopped: ["Stopped", "Press Start. Until then searches use the fallback."],
      crashed: ["Stopped unexpectedly", "See the recent log below, then press Start."],
      unresponsive: ["Not responding", "The process is running but not answering. Restart it."],
      blocked: ["Port in use", "Another program holds SearXNG's port. Start moves it to a free one."],
      unreachable: ["Unreachable", "Nothing answers at this address."],
      not_installed: ["Not installed", "Install downloads and sets it up. It takes a few minutes."]
    };
    const TONE = { running: "ok", resting: "warn", starting: "warn", restarting: "warn", stopping: "warn", unresponsive: "bad",
                   crashed: "bad", blocked: "bad", unreachable: "bad", not_installed: "idle", stopped: "idle" };
    const BEATS = 48;
    const beats = [];
    let timer = 0, working = false, last = "";
    const span = seconds => seconds == null ? "–" : seconds < 60 ? seconds + " s" : seconds < 3600 ? Math.floor(seconds / 60) + " min"
      : Math.floor(seconds / 3600) + " h " + Math.floor(seconds % 3600 / 60) + " min";
    const drawTrace = () => {
      const cells = [];
      for (let i = beats.length; i < BEATS; i++) cells.push(el("i"));
      for (const beat of beats) cells.push(el("i", { className: "is-" + beat.tone, title: beat.title }));
      part("trace").replaceChildren(...cells);
    };
    const draw = data => {
      const [word, detail] = WORDS[data.state] || [data.state, ""];
      const installing = data.install.running;
      box.dataset.tone = installing ? "warn" : TONE[data.state] || "idle";
      part("state").textContent = installing ? "Installing" : word;
      part("detail").textContent = installing ? data.install.line
        : data.install.error || detail + (data.selected ? "" : " Your search provider is something else, so Archer isn't using it now.");
      part("latency").textContent = data.latency == null ? "–" : data.latency + " ms";
      part("uptime").textContent = span(data.uptime);
      part("release").textContent = data.release ? data.release.slice(0, 7) + (data.update ? " · newer tested release available" : "") : "–";
      part("url").textContent = data.url.replace("http://", "");
      const running = ["running", "resting", "unresponsive"].includes(data.state);
      const moving = installing || ["starting", "stopping", "restarting"].includes(data.state);
      for (const button of $$("[data-sx-act]", box)) {
        const act = button.dataset.sxAct;
        if (act === "install") {
          button.hidden = !(data.runtime === "native" && (!data.installed || data.update));
          button.textContent = data.installed ? "Update" : "Install";
        } else if (act !== "test") button.hidden = !data.controls;
        button.disabled = working || moving || (act === "start" && running) || (act === "stop" && !running)
          || (act === "restart" && !running) || (act === "test" && !running && data.runtime === "native");
      }
      const list = part("resting");
      list.hidden = !data.resting.length;
      list.replaceChildren(...data.resting.map(r => el("li", {},
        el("b", { textContent: r.engine }), el("span", { textContent: r.reason + (r.seconds ? " · back in " + span(r.seconds) : "") }))));
      beats.push({ tone: TONE[data.state] || "idle", title: new Date().toLocaleTimeString() + " · " + word + (data.latency == null ? "" : " · " + data.latency + " ms") });
      if (beats.length > BEATS) beats.shift();
      drawTrace();
      // Engines and log are read again when the state changes, not on every beat.
      if (data.state !== last) { last = data.state; loadEngines(); loadLog(); }
    };
    const read = async path => (await fetch(path, { credentials: "same-origin", cache: "no-store" })).json();
    const beat = async () => {
      clearTimeout(timer);
      if (document.hidden || pane.hidden) return;
      try { draw(await read("/api/app/searxng")); }
      catch {
        box.dataset.tone = "bad";
        part("state").textContent = "Archer isn't answering";
        part("detail").textContent = "";
      }
      timer = setTimeout(beat, 3000);
    };
    const loadEngines = async () => {
      if (!$("[data-sx-engines]").open) return;
      const data = await read("/api/app/searxng/engines").catch(() => null);
      const holder = $("[data-sx-engine-list]");
      if (!data || !data.groups.length) { holder.replaceChildren(el("p", { textContent: "Start SearXNG to list its engines." })); return; }
      holder.replaceChildren(...data.groups.map(group => el("fieldset", {},
        el("legend", { textContent: { general: "Web", images: "Images", videos: "Videos", news: "News" }[group.category] }),
        ...group.engines.map(engine => {
          const input = el("input", { type: "checkbox", checked: engine.on, value: engine.token });
          return el("label", { className: engine.resting ? "is-resting" : "", title: engine.resting ? "Resting" : "" }, input, el("span", { textContent: engine.name }));
        }))));
    };
    const loadLog = async () => {
      if (!$("[data-sx-logs]").open) return;
      const data = await read("/api/app/searxng/log").catch(() => null);
      $("[data-sx-log]").textContent = data?.lines.length ? data.lines.join("\n") : "Nothing yet.";
    };
    const engines = $("[data-sx-engines]");
    engines.addEventListener("toggle", loadEngines);
    $("[data-sx-logs]").addEventListener("toggle", loadLog);
    // Switches save at once. Engines switched off that aren't listed now (SearXNG changed) are kept.
    engines.addEventListener("change", async () => {
      const boxes = $$("input[type=checkbox]", engines);
      const shown = new Set(boxes.map(b => b.value));
      const off = (fieldState("searxng_engines_off").value || "").split(",").filter(t => t && !shown.has(t))
        .concat(boxes.filter(b => !b.checked).map(b => b.value));
      const { status, body } = await post("/api/settings", { values: { searxng_engines_off: off.join(",") } });
      if (status === 200) fieldState("searxng_engines_off").value = off.join(",");
      else part("note").textContent = body.errors?.searxng_engines_off || "Archer couldn't save that.";
    });
    for (const button of $$("[data-sx-act]", box)) {
      button.addEventListener("click", async () => {
        const act = button.dataset.sxAct;
        working = true;
        for (const other of $$("[data-sx-act]", box)) other.disabled = true;
        part("note").textContent = act === "test" ? "Searching" : "";
        try {
          const { status, body } = await post("/api/app/searxng", { action: act });
          part("note").textContent = status === 200 ? body.message || "" : body.detail || "That didn't work.";
        } catch { part("note").textContent = "Archer isn't answering."; }
        working = false;
        last = "";
        beat();
      });
    }
    drawTrace();
    addEventListener("hashchange", beat);
    document.addEventListener("visibilitychange", beat);
    beat();
  }

  // ------------------------------------------------------------- app: panes
  function appNavigation() {
    const links = $$("[data-nav]");
    const panes = $$("[data-pane]");
    const toolbar = $(".c-toolbar");
    const show = () => {
      // A hash may name a nested layer: #overview/start-page is still the Overview pane.
      const [id, view] = (location.hash || "#overview").slice(1).split("/");
      const pane = panes.find(p => p.dataset.pane === id) || panes[0];
      panes.forEach(p => { p.hidden = p !== pane; });
      const layers = $$("[data-overview-view]", pane);
      if (layers.length) {
        const layer = layers.some(l => l.dataset.overviewView === view) ? view : "overview";
        layers.forEach(l => { l.hidden = l.dataset.overviewView !== layer; });
      }
      links.forEach(link => {
        const on = link.dataset.nav === pane.dataset.pane;
        link.setAttribute("aria-current", String(on));
        link.classList.toggle("is-active", on);
      });
      window.dispatchEvent(new Event("archer-nav"));
      toTop();
    };
    addEventListener("hashchange", show);
    settingsSearch(show);
    (host && scroller ? scroller : window).addEventListener("scroll", () => {
      toolbar?.classList.toggle("is-scrolled", (host && scroller ? scroller.scrollTop : scrollY) > 4);
    }, { passive: true });
    show();
    homeCustomizer();
  }

  function homeCustomizer() {
    const form = $("[data-home-settings]");
    if (!form) return;
    const pane = form.closest("[data-pane]"), layer = form.closest("[data-overview-view]");
    const frame = $("[data-home-frame]", layer || pane);
    const controls = $("[data-home-controls]", form);
    const reset = $("[data-home-reset]", form), retry = $("[data-home-retry]", form);
    const remove = $("[data-home-remove]", form), status = $("[data-home-status]", form);
    const fileLabel = $("[data-home-file-label]", form);
    const file = form.elements.file;
    const url = "/api/settings/home";
    let saved, defaults, draft, loading = false, saving = false, uploading = false;

    const usesImage = () => ["photo", "dots"].includes(draft.background);
    const count = () => draft ? Object.keys(defaults).filter(key => draft[key] !== saved[key]).length : 0;
    const canDiscard = () => count() > 0 && !saving && !uploading;
    const canSave = () => canDiscard() && (!usesImage() || Boolean(draft.wallpaper));
    const shown = () => !pane.hidden && !layer?.hidden;
    const sendPreview = () => {
      if (!draft) return;
      const settings = usesImage() && !draft.wallpaper ? { ...draft, background: "default" } : draft;
      frame.contentWindow?.postMessage({ type: "archer-home-preview", settings }, location.origin);
    };
    const update = (message = "") => {
      for (const [key, value] of Object.entries(draft)) {
        const field = form.elements.namedItem(key);
        if (!field) continue;
        // Radio groups come back as a RadioNodeList: setting value checks the matching radio.
        if (field instanceof RadioNodeList) { if (field.value !== value) field.value = value; }
        else if (field.type === "checkbox") field.checked = Boolean(value);
        else if (field.value !== value) field.value = value;
      }
      const swatch = $("[data-home-swatch-color]", form);
      if (swatch) swatch.style.setProperty("--sw", draft.color);
      const hex = $("[data-home-color-value]", form);
      if (hex) hex.textContent = draft.color.toUpperCase();
      $("[data-home-color]", form).hidden = draft.background !== "color";
      $("[data-home-upload]", form).hidden = !usesImage();
      remove.hidden = !draft.wallpaper;
      remove.disabled = uploading;
      fileLabel.textContent = draft.wallpaper ? "Replace image" : "Choose image";
      controls.disabled = saving;
      reset.disabled = saving || uploading || Object.keys(defaults).every(key => draft[key] === defaults[key]);
      const missing = usesImage() && !draft.wallpaper;
      status.textContent = message || (uploading ? "Preparing wallpaper…" : missing ? "Choose a wallpaper image." : "");
      refreshDirty();
      sendPreview();
    };
    const load = async () => {
      if (!shown() || draft || loading) return;
      loading = true;
      retry.hidden = true;
      status.textContent = "Loading Home settings…";
      if (!frame.hasAttribute("src")) frame.src = "/app/home-preview";
      try {
        const response = await fetch(url, { credentials: "same-origin", cache: "no-store" });
        if (!response.ok) throw new Error();
        ({ saved, defaults } = await response.json());
        draft = { ...saved };
        update();
      } catch {
        status.textContent = "Archer couldn't load the Home settings.";
        retry.hidden = false;
      } finally {
        loading = false;
      }
    };
    frame.addEventListener("load", sendPreview);
    retry.addEventListener("click", load);


    form.addEventListener("input", event => {
      const field = event.target;
      if (!draft || !(field.name in draft)) return;
      draft[field.name] = field.type === "checkbox" ? field.checked : field.value;
      update();
    });
    file.addEventListener("change", async () => {
      const image = file.files[0];
      if (!image) return;
      file.value = "";
      if (uploading) return;
      uploading = true;
      file.disabled = true;
      update();
      let message = "";
      try {
        draft.wallpaper = await prepareHomeWallpaper(image);
      } catch (error) {
        message = error.message;
      } finally {
        uploading = false;
        file.disabled = false;
        update(message);
      }
    });
    remove.addEventListener("click", () => {
      draft.wallpaper = "";
      draft.background = "default";
      update();
      $('input[name="background"]:checked', form)?.focus();
    });
    reset.addEventListener("click", () => {
      draft = { ...defaults };
      update();
    });
    const save = async () => {
      if (!canSave()) return;
      saving = true;
      update("Saving Home settings…");
      let message;
      try {
        const { status: code, body } = await post(url, draft);
        if (code !== 200) throw new Error("Check the Home settings and try again.");
        saved = body;
        draft = { ...saved };
        message = "Home settings saved.";
        toast("Saved and applied.");
      } catch (error) {
        message = error.message;
      } finally {
        saving = false;
        update(message);
      }
    };
    const discardHome = () => {
      if (!canDiscard()) return;
      draft = { ...saved };
      update();
    };
    homeEditor = { shown, count, canSave, canDiscard, save, discard: discardHome };
    form.addEventListener("submit", event => { event.preventDefault(); save(); });

    // Render the real Home at viewport size, then scale the entire iframe into the editor.
    const viewport = frame.parentElement;
    const previewPanel = viewport.parentElement;
    const fitPreview = () => {
      if (!shown()) return;
      const width = document.documentElement.clientWidth;
      const height = document.documentElement.clientHeight;
      const available = previewPanel.clientWidth - 2 * parseFloat(getComputedStyle(previewPanel).paddingInlineStart);
      const scale = Math.min(available / width, 0.46);
      viewport.style.width = width * scale + "px";
      viewport.style.height = height * scale + "px";
      frame.style.width = width + "px";
      frame.style.height = height + "px";
      frame.style.transform = `scale(${scale})`;
    };
    const observer = new ResizeObserver(fitPreview);
    observer.observe(previewPanel);
    addEventListener("resize", fitPreview);

    const loadShortcuts = homeShortcutEditor(form, frame);
    const navigate = () => {
      refreshDirty();
      if (!shown()) return;
      fitPreview();
      load();
      loadShortcuts();
    };
    addEventListener("archer-nav", navigate);
    navigate();
  }

  function homeShortcutEditor(parent, frame) {
    const path = "/api/home/shortcuts";
    const list = $("[data-shortcut-list]", parent);
    const add = $("[data-shortcut-add]", parent);
    const retry = $("[data-shortcut-retry]", parent);
    const status = $("[data-shortcut-status]", parent);
    const dialog = $("[data-shortcut-dialog]");
    const form = $("[data-shortcut-form]", dialog);
    const title = $("h2", dialog);
    const name = form.elements.name, url = form.elements.url;
    const save = $("[data-shortcut-save]", form), remove = $("[data-shortcut-remove]", form);
    const cancel = $("[data-shortcut-cancel]", form), error = $("[data-shortcut-error]", form);
    let items, editing, loading = false, busy = false;

    const open = index => {
      editing = index;
      const item = items[index];
      title.textContent = item ? "Edit shortcut" : "Add shortcut";
      save.textContent = item ? "Save" : "Add";
      remove.hidden = !item;
      name.value = item?.name || "";
      url.value = item?.url || "";
      error.textContent = "";
      dialog.showModal();
      (item ? name : url).focus();
    };
    const render = shortcuts => {
      items = shortcuts;
      list.replaceChildren(...items.map((item, index) => {
        const button = el("button", { type: "button", className: "c-button", title: item.url },
          el("span", { textContent: item.name }), el("small", { textContent: item.host }));
        button.setAttribute("aria-label", `Edit ${item.name}`);
        button.addEventListener("click", () => open(index));
        return el("li", {}, button);
      }));
      list.hidden = !items.length;
      add.hidden = items.length >= 8;
      status.textContent = add.hidden ? "8 of 8 shortcuts. Remove one to add another." : "";
    };
    const load = async () => {
      if (items || loading) return;
      loading = true;
      retry.hidden = true;
      status.textContent = "Loading shortcuts…";
      try {
        const response = await fetch(path, { cache: "no-store" });
        if (!response.ok) throw new Error();
        render((await response.json()).shortcuts);
      } catch {
        status.textContent = "Archer couldn't load the shortcuts.";
        retry.hidden = false;
      } finally { loading = false; }
    };
    const change = async action => {
      if (busy) return;
      if (action !== "remove" && !url.value.trim()) {
        error.textContent = "Enter a web address, like example.com.";
        url.focus();
        return;
      }
      const payload = action === "remove" ? { action, index: editing }
        : { action, index: editing, name: name.value.trim(), url: url.value.trim() };
      busy = save.disabled = remove.disabled = cancel.disabled = true;
      error.textContent = "";
      try {
        const { status: code, body } = await post(path, payload);
        if (code !== 200) throw new Error("Check the shortcut and try again.");
        dialog.close();
        render(body.shortcuts);
        // Home renders shortcuts on the server. Reload the preview and reapply the preference draft.
        frame.contentWindow?.location.reload();
        toast(action === "remove" ? "Shortcut removed." : "Shortcut saved.");
        const index = action === "add" ? items.length - 1 : Math.min(editing, items.length - 1);
        ($$("button", list)[index] || add).focus();
      } catch (problem) {
        error.textContent = problem.message;
      } finally { busy = save.disabled = remove.disabled = cancel.disabled = false; }
    };
    add.addEventListener("click", () => open(null));
    retry.addEventListener("click", load);
    cancel.addEventListener("click", () => dialog.close());
    dialog.addEventListener("cancel", event => { if (busy) event.preventDefault(); });
    form.addEventListener("submit", event => {
      event.preventDefault();
      change(editing === null ? "add" : "edit");
    });
    remove.addEventListener("click", () => change("remove"));
    return load;
  }

  async function prepareHomeWallpaper(file) {
    if (file.size > 20_000_000) throw new Error("Choose an image up to 20 MB.");
    if (!["image/jpeg", "image/png", "image/webp"].includes(file.type)) {
      throw new Error("Choose a JPEG, PNG or WebP image.");
    }
    const image = await createImageBitmap(file).catch(() => {
      throw new Error("Archer couldn't open this image. Choose another file.");
    });
    try {
      const scale = Math.min(1, 1600 / Math.max(image.width, image.height));
      const canvas = document.createElement("canvas");
      canvas.width = Math.max(1, Math.round(image.width * scale));
      canvas.height = Math.max(1, Math.round(image.height * scale));
      const ctx = canvas.getContext("2d", { alpha: false });
      ctx.fillStyle = "#111111";
      ctx.fillRect(0, 0, canvas.width, canvas.height);
      ctx.drawImage(image, 0, 0, canvas.width, canvas.height);
      const photo = canvas.toDataURL("image/jpeg", 0.86);
      return photo.length <= 1_500_000 ? photo : canvas.toDataURL("image/jpeg", 0.68);
    } finally {
      image.close();
    }
  }

  // ------------------------------------------------------- search settings
  // The top bar's field finds a setting by its name, its help or its section, across every pane.
  // A match opens its pane, unfolds an "Advanced" group if it sits in one, and outlines the row.
  function settingsSearch(show) {
    const box = $("[data-find]");
    if (!box) return;
    const input = $("[data-find-input]", box), list = $("[data-find-list]", box);
    const fold = text => (text || "").toLowerCase().normalize("NFKD").replace(/[\u0300-\u036f]/g, "").replace(/\s+/g, " ").trim();
    const entries = [];
    for (const pane of $$("[data-pane]")) {
      const paneWhere = $("h1", pane)?.textContent.trim() || "";
      for (const sec of $$(".c-sec, .c-home-group", pane)) {
        // Overview holds nested layers (#overview and #overview/start-page); label results by the
        // layer's own title and remember which layer to open when a match is chosen.
        const layer = sec.closest("[data-overview-view]");
        const layerName = layer?.dataset.overviewView || "";
        const where = (layer && $("h1", layer)?.textContent.trim()) || paneWhere;
        const title = $(".c-sec-head h2, .c-home-group-head h2", sec)?.textContent.trim() || "";
        const help = $(".c-sec-head p, .c-home-group-head p", sec)?.textContent || "";
        entries.push({ pane, layer: layerName, node: sec, name: title, where, text: fold(`${title} ${help} ${where}`), weight: 1 });
        for (const row of $$(".c-row", sec)) {
          const name = $(".c-label label, .c-label-text", row)?.textContent.replace(/Edited$/, "").trim();
          if (!name) continue;
          const rowHelp = $$(".c-label p", row).map(p => p.textContent).join(" ");
          entries.push({ pane, layer: layerName, node: row, name, where: `${where} · ${title}`, text: fold(`${name} ${rowHelp} ${title} ${where}`), weight: 2 });
        }
        for (const field of $$(".c-home-field", sec)) {
          const name = $("span", field)?.textContent.trim();
          if (!name) continue;
          entries.push({ pane, layer: layerName, node: field, name, where: `${where} · ${title}`, text: fold(`${name} ${title} ${where}`), weight: 2 });
        }
      }
    }
    let shown = [], index = 0;
    // Hidden panes and hidden layers are reachable by navigation, so only nodes hidden for another
    // reason are skipped. Choosing a layer entry opens #pane/layer before focusing it.
    const visible = entry => !entry.node.closest("[hidden]:not([data-pane]):not([data-overview-view])");
    const close = () => { list.hidden = true; input.setAttribute("aria-expanded", "false"); input.removeAttribute("aria-activedescendant"); };
    const mark = () => {
      $$("li", list).forEach((li, i) => li.setAttribute("aria-selected", String(i === index)));
      const on = $$("li", list)[index];
      if (on?.id) { input.setAttribute("aria-activedescendant", on.id); on.scrollIntoView({ block: "nearest" }); }
    };
    const go = entry => {
      close();
      input.value = "";
      const reveal = () => {
        const details = entry.node.closest("details");
        if (details) details.open = true;
        entry.node.scrollIntoView({ block: "center" });
        entry.node.classList.remove("is-fading");
        entry.node.classList.add("is-found");
        setTimeout(() => entry.node.classList.add("is-fading"), 1400);
        setTimeout(() => entry.node.classList.remove("is-found", "is-fading"), 2100);
        ($("input:not([type=hidden]), select, button", entry.node) || input).focus({ preventScroll: true });
      };
      const id = entry.pane.dataset.pane;
      const target = entry.layer && entry.layer !== "overview" ? `${id}/${entry.layer}` : id;
      if ((location.hash || "#overview").slice(1) !== target) {
        location.hash = target;
        show();
      }
      requestAnimationFrame(reveal);
    };
    const render = () => {
      const terms = fold(input.value).split(" ").filter(Boolean);
      if (!terms.length) { close(); return; }
      shown = entries.filter(e => visible(e) && terms.every(t => e.text.includes(t)))
        .map(e => ({ e, score: (fold(e.name).startsWith(terms[0]) ? 4 : 0) + (terms.every(t => fold(e.name).includes(t)) ? 2 : 0) + e.weight }))
        .sort((a, b) => b.score - a.score).slice(0, 8).map(x => x.e);
      index = 0;
      list.replaceChildren(...(shown.length
        ? shown.map((entry, i) => {
          const li = el("li", { id: `c-find-${i}`, role: "option" }, el("b", { textContent: entry.name }), el("span", { textContent: entry.where }));
          li.addEventListener("mousedown", event => { event.preventDefault(); go(entry); });
          return li;
        })
        : [el("li", { className: "is-empty", textContent: `No setting matches “${input.value.trim()}”` })]));
      list.hidden = false;
      input.setAttribute("aria-expanded", "true");
      mark();
    };
    input.addEventListener("input", render);
    input.addEventListener("focus", () => { if (input.value.trim()) render(); });
    input.addEventListener("blur", close);
    input.addEventListener("keydown", event => {
      if (event.key === "Escape") { if (!list.hidden) close(); else input.blur(); event.preventDefault(); return; }
      if (list.hidden || !shown.length) return;
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        index = (index + (event.key === "ArrowDown" ? 1 : shown.length - 1)) % shown.length;
        mark(); event.preventDefault();
      } else if (event.key === "Enter") { go(shown[index]); event.preventDefault(); }
    });
    addEventListener("keydown", event => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") { input.focus(); input.select(); event.preventDefault(); }
    });
  }

  // ------------------------------------------------------------ setup wizard
  function setupWizard() {
    const steps = $$("[data-step]");
    const order = steps.map(step => step.dataset.step);
    const next = $("[data-next]"), back = $("[data-back]"), status = $("[data-step-status]");
    const noAI = $("[data-no-ai]");
    let index = 0;

    const say = (text, bad = false) => { status.textContent = text || ""; status.classList.toggle("is-bad", bad); };
    const stepRows = step => rows.filter(row => step.contains(row));
    const finished = () => post("/api/app/onboarded", { enabled: true }).catch(() => {});

    const summary = () => {
      const p = state.providers;
      const items = [
        ["Search", p.search.label + (p.search.fallback && p.search.id !== "duckduckgo" ? ", with DuckDuckGo as backup" : "")],
        ["AI", !state.ai.consent ? "Off. Turn it on any time in the companion app." : `${p.ai.label}${p.ai.model ? " · " + p.ai.model : ""}, ${state.ai.mode === "balanced" ? "answering automatically" : "when you ask"}`],
        ["Startup", state.autostart?.enabled ? "Starts with Windows" : "Starts when you open it"],
      ];
      $("[data-summary]").replaceChildren(...items.map(([label, text]) => el("li", {}, el("b", { textContent: label }), el("span", { textContent: text }))));
    };

    const show = i => {
      index = Math.max(0, Math.min(order.length - 1, i));
      steps.forEach((step, n) => { step.hidden = n !== index; });
      $$("[data-step-dot]").forEach((dot, n) => {
        dot.classList.toggle("is-done", n < index);
        dot.classList.toggle("is-current", n === index);
      });
      const key = order[index];
      const current = $("[data-step-dot].is-current");
      $("[data-current-step]").textContent = current.textContent;
      $("[data-step-count]").textContent = (index + 1) + " / " + steps.length;
      $$(".step-meter i").forEach((cell, i) => cell.classList.toggle("filled", i <= index));
      $(".setup-map canvas").dataset.matrix = key;
      current.scrollIntoView({ inline: "nearest", block: "nearest" });
      back.hidden = index === 0 || key === "done";
      $("[data-wizard-nav]").hidden = key === "done";
      next.firstChild.textContent = key === "hello" ? "Get started" : key === "browser" ? "Finish" : "Continue";
      say("");
      applyWhen();
      enter(key);
      toTop();
    };

    // Suggestions for a first run: only for settings that are still Archer's defaults.
    const enter = async key => {
      if (key === "search" && !enter.searchChecked) {
        enter.searchChecked = true;
        const url = fieldState("searxng_url").value;
        try {
          const { body } = await post("/api/settings/test", { target: "searxng", value: url });
          if (body.ok) {
            $("[data-searxng-found]").hidden = false;
            $("[data-searxng-url]").textContent = url;
          }
          if (!fieldState("search_provider").explicit) setValue("search_provider", body.ok ? "searxng" : "duckduckgo");
        } catch {
          if (!fieldState("search_provider").explicit) setValue("search_provider", "duckduckgo");
        }
        refreshDirty();
      }
      if (key === "ai" && current("ai_provider") === "ollama") {
        const button = $("[data-step='ai'] [data-load-models]");
        if (button && !button.closest("[hidden]")) runTest(button, true);
      }
      if (key === "personal" && !enter.personalChecked) { enter.personalChecked = true; detect(true); }
      if (key === "done") { summary(); finished(); }
    };

    const validate = key => {
      if (key === "search") {
        const provider = current("search_provider");
        const need = provider === "brave" ? ["brave_api_key"] : provider === "google"
          ? (current("google_backend") === "cse" ? ["google_api_key"] : ["serper_api_key"]) : [];
        for (const name of need) {
          if (!fieldState(name).set && !typedSecret(name)) {
            const row = rows.find(r => r.dataset.field === name && !r.closest("[hidden]"));
            if (row) { setError(row, "Paste your key, or choose DuckDuckGo to start without one."); openSecret(row); }
            return false;
          }
        }
        if (provider === "google" && current("google_backend") === "cse" && !visibleInput("google_cx")) {
          const row = rows.find(r => r.dataset.field === "google_cx" && !r.closest("[hidden]"));
          if (row) setError(row, "Add the search engine ID too.");
          return false;
        }
      }
      if (key === "ai" && !noAI.checked) {
        const provider = current("ai_provider");
        const keyName = aiDefaults(provider).key;
        if (onPlan(provider)) {
          const info = provider === "openai" ? accounts.chatgpt : accounts.claude;
          const ready = provider === "openai" ? info?.signed_in && info?.plan : info?.signed_in && !info?.api_billing;
          if (!ready) {
            toast(provider === "openai" ? "Sign in with ChatGPT first, use an API key, or tick “Skip AI for now”."
              : "Sign in to Claude first, use an API key, or tick “Skip AI for now”.", true);
            $(`[data-account="${provider === "openai" ? "chatgpt" : "claude"}"]`)?.scrollIntoView({ block: "nearest", behavior: "smooth" });
            return false;
          }
        }
        if (keyName && provider !== "custom" && !fieldState(keyName).set && !typedSecret(keyName)) {
          const row = rows.find(r => r.dataset.field === keyName && !r.closest("[hidden]"));
          if (row) { setError(row, "Paste your key, or tick “Skip AI for now”."); openSecret(row); }
          return false;
        }
        if ((provider === "ollama" || provider === "custom") && !visibleInput("ai_model")) {
          const row = rows.find(r => r.dataset.kind === "model");
          if (row) setError(row, provider === "ollama" ? "Load models and pick one. Is Ollama running?" : "Enter the model name your server uses.");
          return false;
        }
        if (provider === "custom" && !visibleInput("ai_base_url")) {
          const row = rows.find(r => r.dataset.field === "ai_base_url" && !r.closest("[hidden]"));
          if (row) setError(row, "Enter your server's address.");
          return false;
        }
      }
      return true;
    };

    const advance = async () => {
      const key = order[index];
      const step = steps[index];
      if (!validate(key)) { say("Something needs a look before you continue.", true); return; }
      next.disabled = true;
      say("Saving…");
      try {
        const subset = stepRows(step).filter(row => key !== "ai" || !noAI.checked || row.dataset.field === "ai_provider");
        if (!(await saveRows(subset, true))) { say("Something needs a look before you continue.", true); return; }
        if (key === "ai") {
          const mode = $$('input[name="ai-mode"]', step).find(input => input.checked)?.value || "classic";
          await savePreferences(!noAI.checked, mode, true);
        }
        if (key === "startup") {
          const box = $("[data-autostart-setup]");
          if (box && box.checked !== Boolean(state.autostart?.enabled)) await setAutostart(box.checked);
        }
        show(index + 1);
      } catch (error) {
        say(error.message, true);
      } finally { next.disabled = false; }
    };

    next.addEventListener("click", advance);
    back.addEventListener("click", () => show(index - 1));
    $("[data-skip]").addEventListener("click", async event => {
      event.preventDefault();
      await finished();
      location.href = "/app";
    });
    noAI.addEventListener("change", () => {
      $("[data-ai-fields]").classList.toggle("is-off", noAI.checked);
      $("[data-step='ai'] .c-cards").classList.toggle("is-off", noAI.checked);
      $("[data-ai-fields-mode]")?.classList.toggle("is-off", noAI.checked);
    });
    noAI.checked = !state.ai.consent && fieldState("search_provider").explicit && state.app.onboarded;
    noAI.dispatchEvent(new Event("change"));
    document.addEventListener("keydown", event => {
      if (event.key === "Enter" && !event.target.closest("textarea, button, a") && !$("[data-wizard-nav]").hidden) {
        event.preventDefault();
        advance();
      }
    });
    show(0);
  }
});
