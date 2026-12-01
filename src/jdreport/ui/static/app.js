/* jdreport UI — five screens, one page, no framework.
 *
 * Everything here talks to the local server on 127.0.0.1.  There is no
 * telemetry, no external fetch, no CDN: the page would work with the network
 * cable pulled out. */

const state = {
  session: null,
  step: "files",
  periods: [],
  inspect: null,
  mapping: null,
  checks: null,
  choices: new Map(), // rule id -> "keep" | "repair"
  timer: null,
};

/* ------------------------------------------------------------------- words */
/* The page hands over one table of strings for the chosen language; every
 * sentence the script writes comes from it, so a new language is one dictionary
 * plus one <option>, not a hunt through this file. */
const I18N = window.__I18N__ || {};
const t = (key, values) => {
  let text = I18N[key];
  if (text === undefined) return key; // visible, not silent
  if (values) {
    for (const [name, value] of Object.entries(values)) {
      text = text.split(`{${name}}`).join(String(value));
    }
  }
  return text;
};

const $ = (sel) => document.querySelector(sel);
const el = (tag, props = {}, ...children) => {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = value;
    else if (key === "html") node.innerHTML = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (value !== null && value !== undefined) node.setAttribute(key, value);
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined) continue;
    node.append(child.nodeType ? child : document.createTextNode(String(child)));
  }
  return node;
};

/* -------------------------------------------------------------------- busy */
/* Reading a 5,000-row JD workbook takes a few seconds; a silent screen reads as
 * "it broke", so every slow call shows a timer.  It appears only after 250 ms,
 * so the fast paths never flash it. */
let busyCount = 0;
let busyTimer = null;
let busyStarted = 0;

function busyStart(label) {
  busyCount += 1;
  if (busyCount > 1) return;
  const node = $("#busy");
  if (!node) return;
  $("#busy-text").textContent = label || t("busy.working");
  $("#busy-elapsed").textContent = t("busy.seconds", { s: "0.0" });
  busyStarted = performance.now();
  window.clearTimeout(busyTimer);
  busyTimer = window.setTimeout(() => {
    node.hidden = false;
    const tick = () => {
      if (node.hidden) return;
      $("#busy-elapsed").textContent = t("busy.seconds", { s: ((performance.now() - busyStarted) / 1000).toFixed(1) });
      window.setTimeout(tick, 100);
    };
    tick();
  }, 250);
}

function busyStop() {
  busyCount = Math.max(0, busyCount - 1);
  if (busyCount > 0) return;
  window.clearTimeout(busyTimer);
  const node = $("#busy");
  if (node) node.hidden = true;
}

async function slow(label, work) {
  busyStart(label);
  try {
    return await work();
  } finally {
    busyStop();
  }
}

/* ---------------------------------------------------------------- transport */
async function api(path, { method = "GET", body = null, form = null } = {}) {
  const headers = {};
  if (state.session) headers["X-Session"] = state.session;
  let payload;
  if (form) {
    payload = form;
  } else if (body !== null) {
    headers["Content-Type"] = "application/json";
    payload = JSON.stringify(body);
  }
  const response = await fetch(path, { method, headers, body: payload });
  const text = await response.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = { error: text }; }
  if (!response.ok) throw new Error((data && data.error) || `HTTP ${response.status}`);
  return data;
}

function fail(error) {
  const box = $("#error");
  box.textContent = error.message || String(error);
  box.hidden = false;
  window.scrollTo({ top: 0, behavior: "smooth" });
}

function clearError() { $("#error").hidden = true; }

/* -------------------------------------------------------------------- steps */
const STEP_ORDER = ["files", "mapping", "checks", "run", "result"];

function showStep(step) {
  state.step = step;
  document.querySelectorAll(".screen").forEach((node) => {
    node.hidden = node.dataset.screen !== step;
  });
  const index = STEP_ORDER.indexOf(step);
  document.querySelectorAll(".step").forEach((node, i) => {
    node.dataset.state = i < index ? "done" : i === index ? "current" : "";
    node.disabled = i > index;
    node.onclick = i < index ? () => showStep(STEP_ORDER[i]) : null;
  });
  window.scrollTo({ top: 0, behavior: "instant" });
}

/* -------------------------------------------------------------------- files */
function bytes(n) {
  if (n === null || n === undefined) return "";
  if (n > 1048576) return `${(n / 1048576).toFixed(1)} MB`;
  if (n > 1024) return `${(n / 1024).toFixed(0)} KB`;
  return `${n} B`;
}

function renderFiles() {
  const data = state.inspect;
  if (!data) return;
  for (const slot of ["sales", "aftersales", "traffic"]) {
    const list = document.querySelector(`.slot[data-slot="${slot}"] .files`);
    list.replaceChildren();
    for (const file of data[slot] || []) {
      const meta = [
        file.format || "",
        file.encrypted ? t("col.encrypted") : "",
        bytes(file.bytes),
      ].filter(Boolean).join(" · ");
      list.append(el("li", {},
        el("span", { class: "fname", text: file.filename, title: file.detail || "" }),
        el("span", { class: "meta", text: meta }),
        el("button", {
          class: "x", type: "button", title: t("remove"), text: "×",
          onclick: async () => {
            try {
              state.inspect = await api("/api/remove", { method: "POST", body: { slot, name: file.filename } });
              state.periods = (state.inspect.inferred_periods || []).slice();
              renderFiles();
            } catch (error) { fail(error); }
          },
        }),
      ));
    }
  }
  renderSummary();
}

function renderSummary() {
  const data = state.inspect;
  const box = $("#files-summary");
  if (!data || !(data.sales || []).length) { box.hidden = true; return; }
  box.hidden = false;

  const body = $("#files-body");
  body.replaceChildren();
  const rows = [];
  for (const slot of ["sales", "aftersales", "traffic"]) {
    for (const file of data[slot] || []) {
      rows.push(el("tr", {},
        el("td", { text: slot }),
        el("td", { text: file.filename }),
        el("td", { text: file.format || "?" }),
        el("td", {
          class: file.encrypted && !file.unlocked ? "unlock-bad" : "",
          text: !file.encrypted ? t("no") : (file.unlocked ? t("unlocked") : t("locked")),
        }),
        el("td", { class: "num", text: bytes(file.bytes) }),
      ));
    }
  }
  body.append(el("table", {},
    el("thead", {}, el("tr", {},
      el("th", { text: t("col.slot") }), el("th", { text: t("col.file") }),
      el("th", { text: t("col.format") }), el("th", { text: t("col.encrypted") }), el("th", { class: "num", text: t("col.size") }),
    )),
    el("tbody", {}, ...rows),
  ));

  const overlap = data.overlap || [];
  if (overlap.length) {
    for (const item of overlap) {
      const span =
      item.from === item.to
        ? t("msg.overlap.day", { d: item.from })
        : t("msg.overlap.range", { a: item.from, b: item.to });
      body.append(el("p", { class: "hint" },
        t("msg.overlap", { a: item.files[0], b: item.files[1], span })));
    }
  }
  for (const warning of data.warnings || []) {
    body.append(el("p", { class: "hint", text: warning }));
  }

  renderPeriods();
  const locked = ["sales", "aftersales", "traffic"]
    .flatMap((slot) => (data[slot] || []).filter((file) => file.encrypted && !file.unlocked));
  const encrypted = locked.length > 0;
  $("#password-box").hidden = !encrypted;
  if (encrypted) {
    const names = locked.map((file) => file.filename);
    $("#password-box").querySelector("p").textContent =
      t("msg.encrypted", { names: names.join(t("impact.list_sep")) });
  }
  const salesLocked = (data.sales || []).some((file) => file.encrypted && !file.unlocked);
  $("#to-mapping").disabled = !(data.sales || []).length || salesLocked;
  if (salesLocked) {
    $("#to-mapping").title = t("msg.unlock_first");
  } else {
    $("#to-mapping").removeAttribute("title");
  }
}

function renderPeriods() {
  const box = $("#periods");
  box.replaceChildren();
  const periods = state.periods.length ? state.periods : (state.inspect?.inferred_periods || []);
  state.periods = periods.slice();
  if (!periods.length) {
    box.append(el("p", { class: "hint", text: t("msg.no_window") }));
  }
  periods.forEach((period, index) => {
    const input = el("input", { type: "text", value: period });
    input.addEventListener("change", () => {
      state.periods[index] = input.value.trim();
      api("/api/periods", { method: "POST", body: { periods: state.periods } }).catch(fail);
    });
    box.append(el("div", { class: "period-row" }, el("span", { class: "mono", text: t("msg.period", { n: index + 1 }) }), input));
  });
}

async function upload(slot, fileList) {
  const files = Array.from(fileList || []);
  if (!files.length) return;
  try {
    clearError();
    for (const file of files) {
      const form = new FormData();
      form.append("slot", slot);
      form.append("file", file, file.name);
      state.inspect = await api("/api/files", { method: "POST", form });
    }
    state.periods = (state.inspect.inferred_periods || []).slice();
    renderFiles();
  } catch (error) {
    fail(error);
  }
}

function wireDropZones() {
  document.querySelectorAll(".slot").forEach((slotNode) => {
    const slot = slotNode.dataset.slot;
    const input = slotNode.querySelector('input[type="file"]');
    const drop = slotNode.querySelector(".drop");
    input.addEventListener("change", () => upload(slot, input.files));
    drop.addEventListener("dragover", (event) => { event.preventDefault(); drop.classList.add("over"); });
    drop.addEventListener("dragleave", () => drop.classList.remove("over"));
    drop.addEventListener("drop", (event) => {
      event.preventDefault();
      drop.classList.remove("over");
      upload(slot, event.dataTransfer.files);
    });
  });

  $("#password-go").addEventListener("click", async () => {
    const password = $("#password-input").value;
    try {
      clearError();
      state.inspect = await slow(t("busy.unlock"), () =>
        api("/api/password", { method: "POST", body: { password } }),
      );
      const opened = ["sales", "aftersales", "traffic"]
        .flatMap((slot) => (state.inspect[slot] || []).filter((file) => file.unlocked && file.encrypted));
      $("#password-hint").className = "hint unlock-ok";
      $("#password-hint").textContent = opened.length
        ? t("msg.unlocked_files", { names: opened.map((file) => file.filename).join(t("impact.list_sep")) })
        : t("unlocked");
      $("#password-input").value = "";
      renderFiles();
    } catch (error) {
      $("#password-hint").className = "hint unlock-bad";
      $("#password-hint").textContent = error.message || String(error);
      fail(error);
    }
  });

  $("#to-mapping").addEventListener("click", async () => {
    try {
      clearError();
      state.periods = state.periods.length ? state.periods : (state.inspect?.inferred_periods || []);
      await api("/api/periods", { method: "POST", body: { periods: state.periods } });
      state.mapping = await slow(t("busy.mapping"), () => api("/api/mapping"));
      renderMapping();
      showStep("mapping");
    } catch (error) { fail(error); }
  });
  $("#back-files").addEventListener("click", () => showStep("files"));
}

/* ------------------------------------------------------------------ mapping */
function renderMapping() {
  const data = state.mapping;
  const body = $("#mapping-body");
  body.replaceChildren();
  if (!data) return;

  if (data.missing_required && data.missing_required.length) {
    body.append(el("p", { class: "error", text: t("msg.missing_required", { fields: data.missing_required.join(t("impact.list_sep")) }) }));
  }

  const byFile = new Map();
  for (const row of data.rows || []) {
    const key = `${row.slot} · ${row.file}`;
    if (!byFile.has(key)) byFile.set(key, []);
    byFile.get(key).push(row);
  }

  const CONF_TEXT = () => ({
    exact: t("conf.exact"), loose: t("conf.loose"), none: t("conf.none"),
    missing: t("conf.missing"), manual: t("conf.manual"),
  });

  async function remap(file, field, column) {
    try {
      clearError();
      state.mapping = await api(column ? "/api/remap" : "/api/unmap", {
        method: "POST",
        body: column ? { file, field, column } : { file, field },
      });
      renderMapping();
    } catch (error) { fail(error); }
  }

  function columnSelect(row) {
    const select = el("select", { class: "cols" });
    select.append(el("option", { value: "", text: t("mapping.auto"), selected: row.confidence === "manual" ? null : "selected" }));
    for (const column of row.columns || []) {
      select.append(el("option", {
        value: column,
        text: column,
        selected: row.column === column ? "selected" : null,
      }));
    }
    select.addEventListener("change", () => remap(row.file, row.field, select.value));
    return select;
  }

  function mappingTable(rows) {
    return el("table", {},
      el("thead", {}, el("tr", {},
        el("th", { text: t("col.field") }),
        el("th", { text: t("col.column") }),
        el("th", { text: t("col.confidence") }),
        el("th", { class: "num", text: t("col.header_row") }),
      )),
      el("tbody", {}, ...rows.map((row) => el("tr", {}, 
        el("td", {}, row.label, row.required ? el("span", { class: "badge req", text: t("slot.required") }) : null),
        el("td", { class: "mono" }, row.columns ? columnSelect(row) : (row.column || "—")),
        el("td", {}, el("span", { class: `conf ${row.confidence}`, text: CONF_TEXT()[row.confidence] || row.confidence })),
        el("td", { class: "num", text: row.header_row }),
      ))),
    );
  }

  for (const [title, rows] of byFile) {
    const needsEyes = rows.filter((row) => row.confidence !== "exact" || !row.column);
    const headerRow = rows[0] ? rows[0].header_row : 1;
    body.append(el("h3", { text: title }));
    // the header row can be wrong on a real export; let the person correct it here
    body.append(el("div", { class: "hint" },
      t("msg.header_row"),
      el("input", {
        type: "number", min: "1", value: headerRow ? String(headerRow) : "",
        class: "row-input",
        onchange: (event) => {
          const row = Number(event.target.value || 0);
          api("/api/header-row", { method: "POST", body: { file: rows[0].file, row } })
            .then((data) => { state.mapping = data; renderMapping(); })
            .catch(fail);
        },
      }),
      t("msg.header_row.note"),
    ));
    if (!needsEyes.length) {
      body.append(el("p", { class: "hint", text:
        t("msg.all_exact", { n: rows.length, row: headerRow }) }));
    } else {
      body.append(el("p", { class: "hint", text:
        t("msg.some_ok", { ok: rows.length - needsEyes.length, need: needsEyes.length }) }));
      body.append(mappingTable(needsEyes));
    }
    const rest = rows.filter((row) => !needsEyes.includes(row));
    if (rest.length) {
      const details = el("details", { class: "all-fields" },
        el("summary", { text: t("msg.show_all", { n: rows.length }) }),
        mappingTable(rows),
      );
      body.append(details);
    }
  }

  const pii = $("#pii-box");
  pii.replaceChildren();
  if ((data.pii_columns || []).length) {
    pii.append(el("p", { class: "hint", text: t("mapping.privacy.hint") }));
    pii.append(el("p", { class: "pii", text: data.pii_columns.join(t("impact.list_sep")) }));
  } else {
    pii.append(el("p", { class: "hint", text: t("mapping.privacy.none") }));
  }

  const preview = $("#dimension-preview");
  preview.replaceChildren();
  if ((data.dimension_preview || []).length) {
    preview.append(el("table", {},
      el("thead", {}, el("tr", {}, el("th", { text: t("col.name") }), el("th", { text: t("col.variant") }), el("th", { text: t("col.brand") }))),
      el("tbody", {}, ...data.dimension_preview.map((row) => el("tr", {},
        el("td", { class: "name", title: String(row.name || ""), text: String(row.name || "") }),
        el("td", { text: row.variant || "—" }),
        el("td", { text: row.brand || "—" }),
      ))),
    ));
  } else {
    preview.append(el("p", { class: "hint", text: t("mapping.empty") }));
  }

  $("#to-checks").disabled = !data.ready;
}

/* ------------------------------------------------------------------- checks */
const LEVEL_TEXT = () => ({ info: t("level.info"), warn: t("level.warn"), block: t("level.block") });

function money(value) {
  return Number(value).toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

function impactText(impact) {
  if (!impact) return "";
  const parts = [];
  if (impact.gmv_if_untreated) parts.push(t("impact.gmv", { money: money(impact.gmv_if_untreated) }));
  if (impact.units_if_untreated) parts.push(t("impact.units", { n: impact.units_if_untreated }));
  if (impact.rows_dropped) parts.push(t("impact.rows", { n: impact.rows_dropped }));
  if (impact.columns) parts.push(t("impact.columns", { n: impact.columns }));
  if (impact.overstatement) parts.push(t("impact.overstatement", { money: money(impact.overstatement) }));
  if (impact.estimated) parts.push(t("impact.estimated"));
  if (Array.isArray(impact.files)) parts.push(t("impact.files", { n: impact.files.length }));
  else if (impact.files) parts.push(t("impact.files", { n: impact.files }));
  if (impact.cells) parts.push(t("impact.cells", { n: impact.cells }));
  if (Array.isArray(impact.sub_checks)) {
    const broken = impact.sub_checks.filter((sub) => sub.comparable === false).map((sub) => sub.sub_check);
    if (broken.length) parts.push(t("impact.incomparable", { fields: broken.join(t("impact.list_sep")) }));
  }
  return parts.join(t("impact.sep"));
}

function renderChecks() {
  const data = state.checks;
  const body = $("#checks-body");
  body.replaceChildren();
  if (!data) return;
  const summary = data.summary || {};
  body.append(el("p", { class: "hint", text:
    t("checks.summary", { total: (data.checks || []).length, block: summary.block || 0, warn: summary.warn || 0, info: summary.info || 0 }) }));

  for (const check of data.checks || []) {
    const repairable = check.id in (data.repairable || {});
    const choice = state.choices.get(check.id) || (check.level === "block" ? "" : "repair");
    const options = el("div", { class: "choices" });

    if (repairable) {
      const label = data.repairable[check.id];
      for (const [value, text] of [["repair", t("checks.repair", { kind: label })], ["keep", t("checks.keep")]]) {
        const input = el("input", { type: "radio", name: `ch-${check.id}`, value, checked: choice === value ? "checked" : null });
        input.addEventListener("change", () => { state.choices.set(check.id, value); submitChoice(check.id, false); });
        options.append(el("label", { class: "choice" }, input, el("span", { text })));
      }
    }

    if (check.level === "block") {
      const input = el("input", { type: "checkbox", checked: choice === "confirmed" ? "checked" : null });
      input.addEventListener("change", () => {
        state.choices.set(check.id, input.checked ? "confirmed" : "");
        submitChoice(check.id, input.checked);
      });
      options.append(el("label", { class: "choice" },
        input, el("span", { text: t("checks.confirmed") })));
    } else if (!repairable) {
      options.append(el("p", { class: "hint", text: t("checks.only_record") }));
    }

    body.append(el("div", { class: "check" },
      el("div", {},
        el("h4", {}, el("span", { class: `pill ${check.level}`, text: LEVEL_TEXT()[check.level] || check.level }), check.title || check.id),
        el("p", { class: "raw", text: check.message }),
        impactText(check.impact) ? el("p", { class: "impact", text: impactText(check.impact) }) : null,
      ),
      el("div", {}, options),
    ));
  }

  const unresolved = (data.checks || []).filter((check) => check.level === "block" && state.choices.get(check.id) !== "confirmed");
  $("#checks-note").textContent = unresolved.length
    ? t("checks.unresolved", { n: unresolved.length })
    : t("checks.all_confirmed");
  $("#to-run").disabled = unresolved.length > 0;
}

async function submitChoice(ruleId, confirmed) {
  const keep = state.choices.get(ruleId) === "keep";
  try {
    clearError();
    state.checks = await api("/api/decide", {
      method: "POST",
      body: { rule: ruleId, keep, confirmed: Boolean(confirmed), at: new Date().toISOString().slice(0, 19) },
    });
    state.checks.repairable = state.checks.repairable || {};
    renderChecks();
  } catch (error) { fail(error); }
}

/* ---------------------------------------------------------------------- run */
function renderRun(progress) {
  const log = $("#run-log");
  log.textContent = (progress.log || []).join("\n") || "…";
  log.scrollTop = log.scrollHeight;
  const lines = (progress.log || []).length;
  $("#bar").style.width = `${Math.min(95, lines ? 20 + lines * 6 : 8)}%`;
  $("#run-status").textContent = {
    running: t("run.running"),
    done: t("run.done"),
    error: t("run.failed", { message: progress.error || "" }),
  }[progress.status] || progress.status;
}

async function startRun() {
  try {
    clearError();
    showStep("run");
    await slow(t("busy.run"), () => api("/api/run", { method: "POST", body: {} }));
    poll();
  } catch (error) { fail(error); showStep("checks"); }
}

function poll() {
  clearInterval(state.timer);
  state.timer = setInterval(async () => {
    try {
      const progress = await api("/api/progress");
      renderRun(progress);
      if (progress.done) {
        clearInterval(state.timer);
        $("#bar").style.width = "100%";
        if (progress.status === "done") {
          await loadResult();
          showStep("result");
        }
      }
    } catch (error) {
      clearInterval(state.timer);
      fail(error);
    }
  }, 600);
}

/* ------------------------------------------------------------------- result */
async function loadResult() {
  const data = await api("/api/result");
  const head = $("#result-head");
  head.replaceChildren();
  for (const [key, value] of Object.entries(data.headline || {})) {
    head.append(el("div", { class: `kpi ${value.tone || ""}` },
      el("div", { class: "k", text: key }),
      el("div", { class: "v", text: value.text }),
    ));
  }
  head.append(el("div", { class: "kpi" },
    el("div", { class: "k", text: t("result.seconds") }),
    el("div", { class: "v", text: t("busy.seconds", { s: data.seconds ?? "?" }) })));

  const downloads = $("#downloads");
  downloads.replaceChildren();
  const reports = (data.reports && data.reports.length)
    ? data.reports
    : [{ locale: "zh-CN", url: data.report_url }];
  const links = [
    ...reports.map((report) => [
      report.locale === "en-US" ? t("result.report.en") : t("result.report.zh"),
      report.url,
    ]),
    ["facts.json", data.facts_url],
    [t("result.zip"), data.zip_url],
  ];
  for (const [text, href] of links) downloads.append(el("li", {}, el("a", { href, target: "_blank", text })));

  const side = $("#privacy-preview");
  side.replaceChildren();
  side.append(el("p", { text: t("result.privacy.text") }));
  side.append(el("p", { text: t("result.artifacts", { n: (data.files || []).length, session: data.session }) }));

  const frame = $("#preview");
  frame.src = (data.reports && data.reports[0]) ? data.reports[0].url : data.report_url;
  frame.addEventListener("load", () => {
    buildToc(frame, data.report_url);
    try {
      // same origin by construction: /preview/ is served by this very server
      const height = frame.contentDocument.documentElement.scrollHeight;
      if (height) frame.style.height = `${height + 8}px`;
    } catch (error) { /* cross-origin would just keep the default height */ }
  });
}

function buildToc(frame, base) {
  const toc = $("#toc");
  toc.replaceChildren();
  let doc;
  try { doc = frame.contentDocument; } catch { return; }
  if (!doc) return;
  const headings = Array.from(doc.querySelectorAll("h2"));
  headings.forEach((heading, index) => {
    const id = heading.id || `sec-${index}`;
    heading.id = id;
    toc.append(el("li", {}, el("a", {
      href: "#",
      text: heading.textContent.trim(),
      onclick: (event) => {
        event.preventDefault();
        heading.scrollIntoView({ behavior: "smooth", block: "start" });
      },
    })));
  });
  if (!headings.length) toc.append(el("li", { class: "hint", text: t("result.no_toc") }));
}

function applySnapshot(snap) {
  $("#session-id").textContent = snap.id;
  sessionStorage.setItem("jdreport.session", snap.id);
  state.periods = (snap.periods || []).slice();
  state.inspect = snap.inspect;
  renderFiles();
  if (snap.mapping) {
    state.mapping = snap.mapping;
    renderMapping();
  }
  if ((snap.checks || []).length) {
    state.checks = { checks: snap.checks, summary: summarize(snap.checks), repairable: snap.repairable || {} };
    renderChecks();
  }
  if (snap.step === "run" || snap.step === "result") {
    renderRun(snap.progress || {});
    if (snap.step === "result" && snap.result) {
      loadResult().then(() => showStep("result")).catch(fail);
      return;
    }
  }
  showStep(snap.step || "files");
}

function summarize(checks) {
  const out = { info: 0, warn: 0, block: 0 };
  for (const check of checks) out[check.level] = (out[check.level] || 0) + 1;
  return out;
}

/* --------------------------------------------------------------------- boot */
async function boot() {
  wireDropZones();
  $("#to-checks").addEventListener("click", async () => {
    try {
      clearError();
      state.checks = await slow(t("busy.checks"), () => api("/api/checks"));
      renderChecks();
      showStep("checks");
    } catch (error) { fail(error); }
  });
  $("#back-mapping").addEventListener("click", () => showStep("mapping"));
  $("#to-run").addEventListener("click", startRun);
  const cancelButton = $("#cancel-run");
  if (cancelButton) {
    cancelButton.addEventListener("click", async () => {
      try { await api("/api/cancel", { method: "POST", body: {} }); } catch (error) { fail(error); }
    });
  }
  $("#save-profile").addEventListener("click", async () => {
    try {
      const result = await api("/api/save-profile", { method: "POST", body: {} });
      $("#profile-path").textContent = t("mapping.saved", { path: result.path });
    } catch (error) { fail(error); }
  });

  const resume = new URLSearchParams(location.search).get("session")
    || sessionStorage.getItem("jdreport.session");
  if (resume) {
    try {
      state.session = resume;
      const snap = await api("/api/snapshot");
      const langSelect = $("#lang");
  if (langSelect) {
    langSelect.addEventListener("change", async () => {
      try {
        clearError();
        await api("/api/lang", { method: "POST", body: { lang: langSelect.value } });
        // the page is rendered in the chosen language, so reload in it
        const url = new URL(location.href);
        if (state.session) url.searchParams.set("session", state.session);
        location.replace(url.toString());
      } catch (error) { fail(error); }
    });
  }
  const bilingual = $("#bilingual");
  if (bilingual) {
    bilingual.addEventListener("change", async () => {
      try {
        clearError();
        await api("/api/bilingual", { method: "POST", body: { bilingual: bilingual.checked } });
      } catch (error) { fail(error); }
    });
  }
  applySnapshot(snap);
      return;
    } catch {
      sessionStorage.removeItem("jdreport.session");
      state.session = null;
    }
  }

  try {
    const created = await api("/api/session", { method: "POST", body: {} });
    state.session = created.id;
    sessionStorage.setItem("jdreport.session", created.id);
    $("#session-id").textContent = created.id;
  } catch (error) {
    fail(error);
    return;
  }
  state.inspect = await api("/api/inspect");
  state.periods = (state.inspect.inferred_periods || []).slice();
  renderFiles();
  showStep("files");
}

boot();
