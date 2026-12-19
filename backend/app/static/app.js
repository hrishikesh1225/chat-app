// The web client: a thin client of /api. All work happens in the backend, so closing this
// page never stops a run. Text from the model or the data is only ever set as text, never
// as HTML, so it can't run as code.

const $ = (id) => document.getElementById(id);
const ACTIVE = new Set(["queued", "running", "waiting_for_model"]);
const STATUS = {
  queued: ["Queued", ""], running: ["Working", ""], waiting_for_model: ["Waiting for a model slot", ""],
  needs_clarification: ["Needs your answer", "warn"], succeeded: ["Answered", "ok"],
  succeeded_rule_failed: ["Breaks the rule", "bad"], failed: ["Failed", "bad"],
};
const TRACE_TYPES = ["status", "waiting_for_model", "model_call_started", "model_call_finished", "model_retry", "model_note",
  "tool_call_started", "tool_call_finished", "clarification_requested", "clarification_answered", "rule_check"];

const state = { run: null, events: [], stream: null, questions: [], runs: [], showTrace: null };

// ---------------------------------------------------------------- small helpers

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k === "class") node.className = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else if (v !== undefined && v !== null) node[k] = v;
  }
  node.append(...children.flat().filter((c) => c !== null && c !== undefined && c !== false));
  return node;
}
const when = (iso) => new Date(iso).toLocaleString([], { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
const clock = (iso) => new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
const pill = (status) => el("span", { class: `pill ${STATUS[status][1]}` }, STATUS[status][0]);
const isNumber = (v) => typeof v === "number" || (typeof v === "string" && /^-?[\d,]+(\.\d+)?$/.test(v));
const show = (v) => (typeof v === "number" ? v.toLocaleString(undefined, { maximumFractionDigits: 2, useGrouping: Math.abs(v) >= 10000 })
  : v === null || v === undefined ? "" : typeof v === "object" ? JSON.stringify(v) : String(v));

function notice(text) {
  $("notice").textContent = text || "";
  $("notice").hidden = !text;
}

async function api(path, options = {}) {
  const response = await fetch(`/api${path}`, options.body
    ? { ...options, body: JSON.stringify(options.body), headers: { "Content-Type": "application/json", ...options.headers } } : options);
  const body = await response.json();
  if (!response.ok) {
    const detail = Array.isArray(body.detail) ? body.detail.map((d) => d.msg).join("; ") : "";
    throw Object.assign(new Error(body.message || detail || `The request failed (${response.status}).`), { status: response.status });
  }
  return body;
}

// ---------------------------------------------------------------- starting a run
// One key per click. The request is remembered until the backend confirms it, so a lost
// connection, or even a page reload, retries the same request and gets the same run.

const newKey = () => (crypto.randomUUID ? crypto.randomUUID()
  : Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) => b.toString(16).padStart(2, "0")).join(""));

async function startRun(path, body, pending = { key: newKey(), path, body }) {
  localStorage.setItem("pending", JSON.stringify(pending));
  setBusy(true);
  try {
    for (let attempt = 0; ; attempt += 1) {
      try {
        const run = await api(pending.path, { method: "POST", body: pending.body, headers: { "Idempotency-Key": pending.key } });
        localStorage.removeItem("pending");
        notice("");
        await openRun(run.id);
        return true;
      } catch (error) {
        if (error.status && error.status < 500) {
          localStorage.removeItem("pending");
          notice(error.message);
          return false;
        }
        if (attempt === 6) {
          notice("The backend can't be reached. Reload the page when it is back, and this same request will be sent again.");
          return false;
        }
        notice("Connection lost. Retrying the same request; it won't run twice.");
        await new Promise((done) => setTimeout(done, Math.min(1000 * 2 ** attempt, 8000)));
      }
    }
  } finally {
    setBusy(false);
    refreshLists();
  }
}

function setBusy(busy) {
  document.querySelectorAll("#ask, .starts-run").forEach((b) => { b.disabled = busy; });
}
const runSaved = (id) => startRun(`/questions/${id}/runs`, { origin: "web" });

function ruleFromForm() {
  if (!$("rule").open) return null;
  return {
    type: "playlist", listener: $("rule-listener").value.trim() || null, window_days: Number($("rule-days").value),
    min_minutes: Number($("rule-min").value), max_minutes: Number($("rule-max").value), unique_by: "artist",
  };
}

// ---------------------------------------------------------------- one run

async function openRun(id) {
  closeStream();
  let run;
  try { run = await api(`/runs/${id}`); } catch (error) { notice(error.message); return; }
  state.run = run;
  state.events = run.events;
  state.showTrace = null;
  if (location.hash !== `#run=${id}`) history.pushState(null, "", `#run=${id}`);
  render();
  $("view").scrollTop = 0;
  markCurrent();
  if (ACTIVE.has(run.status)) follow(id);
}

function follow(id) {
  const last = state.events.length ? state.events[state.events.length - 1].seq : 0;
  const stream = new EventSource(`/api/runs/${id}/events?after=${last}`); // reconnects by itself, from the last event
  state.stream = stream;
  const take = (message) => {
    const event = JSON.parse(message.data);
    if (state.events.some((e) => e.seq === event.seq)) return;
    state.events.push(event);
    if (event.type === "clarification_requested") state.run.clarification = event.payload;
    if (event.payload.status && STATUS[event.payload.status]) state.run.status = event.payload.status;
    render();
  };
  TRACE_TYPES.forEach((type) => stream.addEventListener(type, take));
  stream.addEventListener("error", (e) => { if (e.data) take(e); }); // without data it is a dropped connection
  stream.addEventListener("end", async () => {
    closeStream();
    const run = await api(`/runs/${id}`);
    if (state.run?.id !== id) return;
    state.run = run;
    state.events = run.events;
    render();
    refreshLists();
  });
}

function closeStream() {
  state.stream?.close();
  state.stream = null;
}

function render() {
  const { run } = state;
  if (!run) return;
  const saved = run.saved_question_id;
  const answer = run.answer;
  $("view").replaceChildren(el("article", { class: "run" },
    el("div", { class: "asked" }, run.question),
    el("div", { class: "run-bar" }, pill(run.status),
      el("span", {}, `${when(run.created_at)}, from ${{ cli: "the command line", web: "this page", api: "the API" }[run.origin]}`),
      saved && el("span", {}, `Saved question ${saved}`),
      el("span", { class: "actions" },
        saved ? el("button", { type: "button", class: "starts-run", disabled: ACTIVE.has(run.status), onclick: () => runSaved(saved) }, "Run again")
          : el("button", { type: "button", onclick: (e) => saveQuestion(e.target, run) }, "Save question"))),
    answer && el("p", { class: "headline" }, answer.headline),
    run.failure && el("div", { class: "box bad" }, run.failure.message),
    run.status === "needs_clarification" && run.clarification && clarificationBox(run),
    run.rule_check && ruleBox(run.rule_check),
    answer?.selections?.length ? selectionsTable(answer.selections) : null,
    answer?.table && dataTable(answer.table),
    answer?.notes && el("p", {}, answer.notes),
    el("div", { id: "changes" }),
    trace(run)));
  if (saved && answer) showChanges(run);
}

function selectionsTable(selections) {
  const keys = [...new Set(selections.flatMap((s) => Object.keys(s.values || {})))];
  return dataTable({
    columns: [{ label: "Pick" }, { label: "Why" }, ...keys.map((k) => ({ label: k.replaceAll("_", " ") }))],
    rows: selections.map((s) => [s.label || s.id, s.reason, ...keys.map((k) => s.values?.[k])]),
  });
}

function dataTable({ columns, rows }) {
  const numeric = columns.map((_, i) => rows.length > 0 && rows.every((r) => isNumber(r[i]) || r[i] === null || r[i] === undefined));
  return el("div", { class: "scroll" }, el("table", {},
    el("thead", {}, el("tr", {}, columns.map((c, i) => el("th", { class: numeric[i] ? "num" : "", scope: "col" }, c.label + (c.unit ? ` (${c.unit})` : ""))))),
    el("tbody", {}, rows.map((r) => el("tr", {}, columns.map((_, i) => el("td", { class: numeric[i] ? "num" : "" }, show(r[i]))))))));
}

function ruleBox(check) {
  if (!check.passed) {
    return el("div", { class: "box bad" }, el("strong", {}, "Rule check failed"), el("ul", {}, check.violations.map((v) => el("li", {}, v))));
  }
  const { total_ms: total, sources = {}, duration_unit: unit } = check.data;
  const length = total ? ` Total length ${Math.floor(total / 60000)}:${String(Math.floor(total / 1000) % 60).padStart(2, "0")}.` : "";
  const trust = sources.duration_unit ? ` Durations read as ${unit}, according to ${sources.duration_unit}.` : "";
  const artist = check.data.artist_field ? ` Artists compared by ${check.data.artist_field}.` : "";
  return el("div", { class: "box ok" }, el("strong", {}, "Rule check passed."), ` Recomputed from the database, not taken from the model.${length}${trust}${artist}`);
}

function clarificationBox(run) {
  const { field, question, options = [], why } = run.clarification;
  const answer = async (meaning) => {
    try {
      await api(`/runs/${run.id}/clarifications`, { method: "POST", body: { field, meaning } });
      await openRun(run.id);
    } catch (error) { notice(error.message); }
  };
  const other = el("input", { type: "text", placeholder: "Something else", maxLength: 200, required: true, ariaLabel: "Your own answer" });
  return el("div", { class: "box warn" }, el("strong", {}, question), why && el("p", {}, why),
    el("div", { class: "answers" }, options.map((o) => el("button", { type: "button", onclick: () => answer(o) }, o)),
      el("form", { onsubmit: (e) => { e.preventDefault(); answer(other.value); } }, other, el("button", { type: "submit" }, "Answer"))),
    el("p", { class: "hint" }, "Your answer is remembered for this dataset."));
}

async function showChanges(run) {
  // What differs from the previous answer to the same saved question.
  if (!run.answer.selections?.length) return;
  const { runs } = await api(`/runs?question_id=${run.saved_question_id}`);
  const before = runs.find((r) => r.created_at < run.created_at && r.answer?.selections?.length);
  const slot = $("changes");
  if (!before || !slot || state.run?.id !== run.id) return;
  const ids = (r) => new Set(r.answer.selections.map((s) => String(s.id)));
  const [now, then] = [ids(run), ids(before)];
  const names = (list) => list.map((s) => s.label || s.id).join(", ") || "none";
  slot.replaceChildren(el("div", { class: "box plain" },
    el("strong", {}, `Compared with the run on ${when(before.created_at)}`),
    el("ul", {},
      el("li", {}, `New: ${names(run.answer.selections.filter((s) => !then.has(String(s.id))))}`),
      el("li", {}, `Gone: ${names(before.answer.selections.filter((s) => !now.has(String(s.id))))}`)),
    el("button", { type: "button", class: "link", onclick: () => openRun(before.id) }, "Open that run")));
}

// ---------------------------------------------------------------- the trace

function trace(run) {
  const active = ACTIVE.has(run.status);
  const items = [];
  const open = []; // tool calls still waiting for their result
  for (const e of state.events) {
    const p = e.payload;
    if (e.type === "tool_call_started") {
      const body = el("div", {}, el("span", { class: "name" }, p.tool), " ");
      const args = p.arguments || {};
      body.append(el("span", { class: "pill" }, active ? "Running" : "Stopped"),
        el("pre", {}, args.sql || Object.entries(args).map(([k, v]) => `${k}: ${show(v)}`).join("\n") || "(no inputs)"));
      open.push({ tool: p.tool, body });
      items.push([e, body]);
    } else if (e.type === "tool_call_finished") {
      const i = open.findIndex((o) => o.tool === p.tool);
      if (i < 0) continue;
      const [{ body }] = open.splice(i, 1);
      body.querySelector(".pill").replaceWith(el("span", { class: `pill ${p.ok ? "ok" : "bad"}` }, p.ok ? "Done" : "Error"));
      body.append(el("div", { class: p.ok ? "" : "err" }, p.ok ? p.summary : p.error));
    } else {
      const text = traceText(e);
      if (text) items.push([e, el("div", { class: e.type === "error" || (e.type === "rule_check" && !p.passed) ? "err" : "" }, text)]);
    }
  }
  const { prompt = 0, completion = 0 } = run.tokens || {};
  return el("details", { class: "trace", open: state.showTrace ?? (active || !run.answer), ontoggle: (e) => {
    if (e.target.isConnected) state.showTrace = e.target.open;
  } },
  el("summary", {}, `Steps: ${state.events.filter((e) => e.type === "tool_call_started").length} tool calls`
    + (active ? "" : `, ${run.model_calls} model calls, ${(prompt + completion).toLocaleString()} tokens`)),
  el("ol", {}, items.map(([e, body]) => el("li", {}, el("time", { dateTime: e.created_at }, clock(e.created_at)), body))));
}

function traceText({ type, payload: p }) {
  switch (type) {
    case "status": return (STATUS[p.status]?.[0] || p.status) + (p.reason ? `: ${p.reason}` : "");
    case "waiting_for_model": return `Waiting: all ${p.limit} model slots are in use`;
    case "model_call_started": return `Asking the model (step ${p.step})`;
    case "model_retry": return `The model call failed (${p.error}). Trying again in ${p.wait_seconds} s`;
    case "model_note": return `Model: ${p.text}`;
    case "clarification_requested": return `Asked you: ${p.question}`;
    case "clarification_answered": return `You answered: ${p.meaning}`;
    case "rule_check": return p.passed ? "Rule check passed" : `Rule check failed: ${p.violations.join("; ")}`;
    case "error": return [p.message, p.detail].filter(Boolean).join(" Detail: ");
    default: return null;
  }
}

// ---------------------------------------------------------------- lists

async function refreshLists() {
  try {
    const [{ questions }, { runs }] = await Promise.all([api("/questions"), api("/runs?limit=50")]);
    state.questions = questions;
    state.runs = runs;
  } catch { return; } // the next refresh will catch up
  $("questions").replaceChildren(...state.questions.map((q) => el("li", {},
    el("button", { type: "button", class: "open", title: q.text, disabled: !q.last_run, onclick: () => openRun(q.last_run.id) }, el("span", { class: "text" }, q.text)),
    el("div", { class: "row" }, el("span", { class: "meta" }, `No. ${q.id}, ${q.dataset}, ${q.runs} ${q.runs === 1 ? "run" : "runs"}`),
      el("button", { type: "button", class: "starts-run", onclick: () => runSaved(q.id) }, "Run")))));
  $("history").replaceChildren(...(state.runs.length ? state.runs.map((r) => {
    const item = el("li", {}, el("button", { type: "button", class: "open", onclick: () => openRun(r.id) },
      el("span", { class: "text" }, r.answer?.headline || r.question),
      el("span", { class: "meta" }, pill(r.status), `${when(r.created_at)}${r.origin === "cli" ? ", command line" : ""}`)));
    item.dataset.id = r.id;
    return item;
  }) : [el("li", { class: "hint" }, "Your runs will appear here.")]));
  markCurrent();
}

function markCurrent() {
  document.querySelectorAll("#history li").forEach((li) => li.classList.toggle("current", li.dataset.id === state.run?.id));
}

async function saveQuestion(button, run) {
  button.disabled = true;
  try {
    const q = await api("/questions", { method: "POST", body: { text: run.question, dataset: run.dataset, rule: run.rule } });
    button.replaceWith(el("span", {}, `Saved as question ${q.id} `, el("button", { type: "button", class: "starts-run", onclick: () => runSaved(q.id) }, "Run it")));
    refreshLists();
  } catch (error) { button.disabled = false; notice(error.message); }
}

// ---------------------------------------------------------------- datasets and start-up

async function loadDatasets() {
  const { datasets, warning } = await api("/datasets");
  const chosen = $("dataset").value || localStorage.getItem("dataset");
  $("dataset").replaceChildren(...datasets.map((d) => el("option", { value: d.name }, d.title)));
  if (datasets.some((d) => d.name === chosen)) $("dataset").value = chosen;
  if (warning) notice(warning);
}

function leaveRun() {
  closeStream();
  state.run = null;
  if (location.hash) history.pushState(null, "", location.pathname);
  markCurrent();
}

async function showDataset() {
  leaveRun();
  $("view").replaceChildren(el("p", { class: "hint" }, "Reading the dataset…"));
  let d;
  try { d = await api(`/datasets/${encodeURIComponent($("dataset").value)}`); } catch (error) { $("view").replaceChildren(el("p", {}, error.message)); return; }
  $("view").replaceChildren(el("article", { class: "run" },
    el("p", { class: "headline" }, `${d.name}: ${d.tables.length} tables`),
    d.unclear_fields.length ? el("div", { class: "box plain" }, el("strong", {}, "Fields whose meaning the database doesn't state"),
      el("ul", {}, d.unclear_fields.map((f) => el("li", {}, `${f.field.replace("|", " or ")}: `, f.meaning ? el("span", {}, `you said ${f.meaning} `, el("button", { type: "button", class: "link", onclick: () => forget(d.name, f.field) }, "Ask me again")) : "you'll be asked when a question needs it")))) : null,
    d.tables.map((t, i) => el("details", { open: i < 4 }, el("summary", {}, `${t.table}, ${t.row_count.toLocaleString()} rows`),
      dataTable({ columns: [{ label: "Field" }, { label: "Type" }, { label: "Examples" }], rows: t.columns.map((c) => [c.name, c.type, c.samples.slice(0, 3).map(show).join(", ")]) })))));
}

async function forget(dataset, field) {
  try {
    await api(`/datasets/${encodeURIComponent(dataset)}/clarifications?field=${encodeURIComponent(field)}`, { method: "DELETE" });
    showDataset();
  } catch (error) { notice(error.message); }
}

function welcome() {
  leaveRun();
  $("view").replaceChildren(el("div", { class: "welcome" }, el("h2", {}, "What do you want to know?"),
    el("p", {}, "Ask about the selected dataset, or run a saved question. Every answer is kept, so you can run a question again later and compare.")));
  $("question").focus();
}

function route() {
  const id = location.hash.match(/^#run=([\w-]+)$/)?.[1];
  if (id) openRun(id); else welcome();
}

$("composer").addEventListener("submit", async (e) => {
  e.preventDefault();
  const question = $("question").value.trim();
  if (question && await startRun("/runs", { question, dataset: $("dataset").value, rule: ruleFromForm(), origin: "web" })) $("question").value = "";
});
$("question").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); if (!$("ask").disabled) $("composer").requestSubmit(); }
});
$("dataset").addEventListener("change", () => localStorage.setItem("dataset", $("dataset").value));
$("new").addEventListener("click", welcome);
$("about-dataset").addEventListener("click", showDataset);
window.addEventListener("popstate", route);
setInterval(refreshLists, 5000); // so runs started from the command line show up

async function start() {
  route();
  refreshLists();
  try {
    await loadDatasets();
    const status = await api("/status");
    if (status.hint) notice(status.hint);
  } catch { notice("The backend can't be reached. Check that it is running, then reload."); }
  const pending = localStorage.getItem("pending");
  if (pending) startRun(null, null, JSON.parse(pending));
}
start();
