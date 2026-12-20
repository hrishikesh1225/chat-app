// The web client: a thin client of /api. All work happens in the backend, so closing this
// page never stops a run. Text from the model or the data is only ever set as text, never
// as HTML, so it can't run as code.

import { ACTIVE, STATUS, changes, isNumber, questionToSave, sendUntilConfirmed, show, title, traceItems, withUnit } from "./view.js";

const $ = (id) => document.getElementById(id);
const TRACE_TYPES = ["status", "waiting_for_model", "model_call_started", "model_call_finished", "model_retry", "model_note",
  "tool_call_started", "tool_call_finished", "clarification_requested", "clarification_answered", "rule_check"];

const state = { turns: [], ticket: 0, busy: false, maxQuestions: 7, questions: [], runs: [] };

// ---------------------------------------------------------------- small helpers

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k === "class") node.className = v;
    else if (k === "style") node.style.cssText = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else if (v !== undefined && v !== null) node[k] = v;
  }
  node.append(...children.flat().filter((c) => c !== null && c !== undefined && c !== false));
  return node;
}

// Redraw a part of the page only when what it shows has changed, so nothing flickers.
function fill(node, data, draw) {
  const key = JSON.stringify(data) ?? "";
  if (!node || node.dataset.key === key) return;
  node.dataset.key = key;
  node.replaceChildren(...[draw()].flat().filter(Boolean));
}

const when = (iso) => new Date(iso).toLocaleString([], { day: "numeric", month: "short", hour: "numeric", minute: "2-digit" });
const hour = (iso) => new Date(iso).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
const seconds = (from, to) => (new Date(to) - new Date(from)) / 1000;
function day(iso) {
  const days = Math.round((new Date().setHours(0, 0, 0, 0) - new Date(iso).setHours(0, 0, 0, 0)) / 86400000);
  return days === 0 ? "Today" : days === 1 ? "Yesterday" : new Date(iso).toLocaleDateString([], { day: "numeric", month: "long" });
}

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
    throw Object.assign(new Error(body.message || detail || `The request failed (${response.status}).`), { status: response.status, code: body.error });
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
    const run = await sendUntilConfirmed(
      () => api(pending.path, { method: "POST", body: pending.body, headers: { "Idempotency-Key": pending.key } }),
      { pause: (ms) => new Promise((done) => setTimeout(done, ms)),
        onRetry: () => notice("Connection lost. Retrying the same request; it won't run twice.") });
    localStorage.removeItem("pending");
    notice("");
    await openRun(run.id);
    return true;
  } catch (error) {
    const refused = error.status && error.status < 500;
    if (refused) localStorage.removeItem("pending");
    notice(refused ? error.message
      : "The backend can't be reached. Reload the page when it is back, and this same request will be sent again.");
    if (error.code === "chat_moved_on") await showLatest(pending.body.follows);
    return false;
  } finally {
    setBusy(false);
    refreshLists();
  }
}

// Another tab has asked the next question: load the chat again, up to the newest one.
async function showLatest(id) {
  try {
    const { chat_id } = await api(`/runs/${id}`);
    const { runs } = await api(`/runs?chat_id=${chat_id}&limit=1`);
    closeStreams();
    state.turns = [];
    await openRun(runs[0].id);
  } catch { /* the message above already says what happened */ }
}

function setBusy(busy) {
  state.busy = busy;
  document.querySelectorAll(".starts-run").forEach((b) => { b.disabled = busy; });
  updateComposer();
}
const runSaved = (id) => startRun(`/questions/${id}/runs`, { origin: "web", effort: $("effort").value });

function ruleFromForm() {
  if ($("rule").hidden) return null;
  return {
    type: "playlist", listener: $("rule-listener").value.trim() || null, window_days: Number($("rule-days").value),
    min_minutes: Number($("rule-min").value), max_minutes: Number($("rule-max").value), unique_by: "artist",
  };
}

// ---------------------------------------------------------------- one run

// The page shows one chat: its questions in order, each a run with its own answer and steps.
// A turn is {run, events, page, stream}.

const last = () => state.turns.at(-1);

async function openRun(id) {
  const ticket = ++state.ticket; // if another run is opened meanwhile, this one gives way
  let run;
  try { run = await api(`/runs/${id}`); } catch (error) { notice(error.message); return; }
  if (ticket !== state.ticket) return;
  const known = state.turns.find((t) => t.run.id === id);
  if (known) {
    known.run = run;
    known.events = run.events;
  } else if (last()?.run.id === run.follows && run.follows) {
    last().page.querySelector(".trace").open = false;
    state.turns.push(newTurn(run));
    $("view").firstChild.append(last().page);
  } else {
    let turns = [run];
    try {
      const { runs } = await api(`/runs?chat_id=${run.chat_id}&limit=100`);
      turns = await Promise.all(runs.reverse().map((r) => (r.id === id ? run : api(`/runs/${r.id}`))));
    } catch (error) { notice(error.message); }
    if (ticket !== state.ticket) return;
    closeStreams();
    state.turns = turns.map(newTurn);
    $("view").replaceChildren(el("div", { class: "chat" }, state.turns.map((t) => t.page)));
  }
  if (location.hash !== `#run=${id}`) history.pushState(null, "", `#run=${id}`);
  closeMenu();
  state.turns.forEach(render);
  const turn = state.turns.find((t) => t.run.id === id);
  if (turn === state.turns[0]) $("view").scrollTop = 0; else turn.page.scrollIntoView({ block: "start" });
  markCurrent();
  state.turns.filter((t) => ACTIVE.has(t.run.status) && !t.stream).forEach(follow);
}

const newTurn = (run) => ({ run, events: run.events, page: runPage(run), stream: null });

// The service may be restarting when a run ends, so this read waits for it to come back.
async function readRun(id) {
  for (let tries = 0; ; tries++) {
    try {
      return await api(`/runs/${id}`);
    } catch (e) {
      if (e.status || tries >= 30) throw e;
      await new Promise((done) => setTimeout(done, 1000));
    }
  }
}

function follow(turn) {
  const { id } = turn.run;
  const stream = new EventSource(`/api/runs/${id}/events?after=${turn.events.at(-1)?.seq ?? 0}`); // reconnects by itself, from the last event
  turn.stream = stream;
  const take = (message) => {
    const event = JSON.parse(message.data);
    if (turn.events.some((e) => e.seq === event.seq)) return;
    turn.events.push(event);
    if (event.type === "clarification_requested") turn.run.clarification = event.payload;
    if (event.payload.status && STATUS[event.payload.status]) turn.run.status = event.payload.status;
    render(turn);
  };
  TRACE_TYPES.forEach((type) => stream.addEventListener(type, take));
  stream.addEventListener("error", (e) => { if (e.data) take(e); }); // without data it is a dropped connection
  stream.addEventListener("end", async () => {
    stream.close();
    turn.stream = null;
    const run = await readRun(id);
    if (!state.turns.includes(turn)) return;
    turn.run = run;
    turn.events = run.events;
    render(turn);
    refreshLists();
  });
}

function closeStreams() {
  state.turns.forEach((t) => { t.stream?.close(); t.stream = null; });
}

// The box continues the open chat. It waits while the last question there is unfinished.
function updateComposer() {
  const run = last()?.run;
  const asking = run?.status === "needs_clarification";
  const waiting = Boolean(run) && (asking || ACTIVE.has(run.status));
  const full = state.turns.length >= state.maxQuestions;
  $("ask").disabled = state.busy || waiting || full;
  $("question").disabled = full && !waiting;
  $("question").placeholder = full && !waiting ? `This chat has reached ${state.maxQuestions} questions. Start a new chat to ask more.` : !run ? "Ask about your data" : asking ? "Answer the question above first"
    : waiting ? "You can ask a follow-up when this is done" : state.turns.length === state.maxQuestions - 1 ? "Ask a follow-up (the last one in this chat)" : "Ask a follow-up";
  $("dataset").disabled = Boolean(run);
  $("dataset").title = run ? "A chat stays on one dataset. Start a new chat to change it." : "";
  if (run) $("dataset").value = run.dataset;
}

// The page of a run is a fixed set of parts. render() refills only those that changed.
function runPage(run) {
  const part = (name, tag = "div") => el(tag, { class: `enter part-${name}` });
  return el("article", { class: "run" },
    el("header", {}, el("p", { class: "question" }, run.question), el("div", { class: "meta" })),
    part("save"), part("live"), part("ask"), part("failure"), part("headline"), part("check"), part("picks"), part("table"), part("notes"), part("changes"),
    el("details", { class: "trace" }, el("summary"), el("ol")));
}

function render(turn) {
  const { run, page, events } = turn;
  const part = (name) => page.querySelector(`.part-${name}`);
  const active = ACTIVE.has(run.status);
  const { answer, rule_check: check } = run;
  fill(page.querySelector(".meta"), [run.status, run.finished_at, run.saved_question_id], () => meta(run, active));
  fill(part("live"), [active, active && activity(events)], () => active && [
    el("div", { class: "live" }, el("span", { class: "bars", ariaHidden: "true" }, [0, 1, 2, 3].map(() => el("i"))),
      el("span", { role: "status" }, activity(events)), el("span", { class: "secs" }))]);
  fill(part("ask"), run.status === "needs_clarification" ? run.clarification : null,
    () => run.status === "needs_clarification" && run.clarification && clarificationBox(run));
  fill(part("failure"), run.failure, () => run.failure && el("div", { class: "box bad" }, run.failure.message));
  fill(part("headline"), answer?.headline, () => answer && el("p", { class: "headline" }, answer.headline));
  fill(part("check"), [check, Boolean(answer)], () => (check ? ruleLine(check) : unchecked(run)));
  fill(part("picks"), answer?.selections, () => answer?.selections?.length && picks(answer.selections));
  fill(part("table"), answer?.table, () => answer?.table?.rows?.length && el("div", {}, dataTable(answer.table, true), sourceLine(answer.table)));
  fill(part("notes"), answer?.notes, () => answer?.notes && el("p", { class: "soft" }, answer.notes));
  if (answer && run.saved_question_id) showChanges(turn);
  renderTrace(page.querySelector(".trace"), run, events, active);
  tick();
  updateComposer();
}

function meta(run, active) {
  const saved = run.saved_question_id;
  const [label, tone] = STATUS[run.status];
  return [
    !active && el("span", { class: tone === "bad" ? "err" : "" }, label),
    el("span", {}, when(run.created_at) + { cli: ", from the command line", web: "", api: ", from the API" }[run.origin]),
    run.finished_at && run.started_at && el("span", {}, `${show(Math.round(seconds(run.started_at, run.finished_at)))} s`),
    run.model === "demo" ? el("span", {}, "Demo, no model used") : run.effort && el("span", {}, `${run.effort[0].toUpperCase()}${run.effort.slice(1)} thinking`),
    saved && el("span", {}, `Saved question ${saved}`),
    !active && (!run.follows || run.answer) && el("span", { class: "actions" }, saved
      ? el("button", { type: "button", class: "starts-run", onclick: () => runSaved(saved) }, "Run again")
      : el("button", { type: "button", onclick: (e) => chooseSave(e.target, run) }, "Save question"))];
}

function activity(events) {
  // One plain line saying what is happening right now.
  const e = events.findLast((x) => ["waiting_for_model", "model_call_started", "model_retry", "tool_call_started", "rule_check"].includes(x.type));
  switch (e?.type) {
    case "waiting_for_model": return "Waiting for a model slot";
    case "model_call_started": return e.payload.step === 1 ? "Reading your question" : "Thinking about the results";
    case "model_retry": return "The model is busy, trying again";
    case "tool_call_started": return e.payload.tool === "run_query" ? "Querying the data" : "Looking at the tables";
    case "rule_check": return e.payload.passed ? "Finishing" : "Fixing the answer to fit the rule";
    default: return "Starting";
  }
}

function tick() {
  for (const { run, page } of state.turns) {
    const node = page.querySelector(".live .secs");
    if (node) node.textContent = `${Math.max(0, Math.round((Date.now() - new Date(run.created_at)) / 1000))} s`;
  }
}
setInterval(tick, 1000);

function picks(selections) {
  const keys = [...new Set(selections.flatMap((s) => Object.keys(s.values || {})))];
  const main = keys.find((k) => selections.every((s) => withUnit(k, s.values?.[k]) && isNumber(s.values[k])));
  return [
    el("ol", { class: "picks" }, selections.map((s, i) => el("li", { style: `animation-delay:${Math.min(i * 35, 400)}ms` },
      el("span", { class: "n" }, String(i + 1)),
      el("span", {}, el("div", { class: "label" }, s.label || s.id), el("div", { class: "why" }, s.reason)),
      main && el("span", { class: "value" }, withUnit(main, s.values[main]))))),
    keys.length > 1 && el("details", { class: "more" }, el("summary", {}, "All values"), dataTable({
      columns: [{ label: "Pick" }, ...keys.map((k) => ({ label: k.replaceAll("_", " ") }))],
      rows: selections.map((s) => [s.label || s.id, ...keys.map((k) => s.values?.[k])]) }))];
}

function dataTable({ columns, rows }, bars = false) {
  const value = (v) => Number(String(v).replaceAll(",", ""));
  const numeric = columns.map((_, i) => rows.length > 0 && rows.every((r) => isNumber(r[i]) || r[i] === null || r[i] === undefined));
  // Bars go on the column the answer is ranked by: the first one that runs from high to low.
  const ranked = bars && rows.length > 2 ? columns.findIndex((_, i) => numeric[i] && value(rows[0][i]) > value(rows.at(-1)[i])
    && rows.every((r, n) => value(r[i]) >= 0 && (!n || value(r[i]) <= value(rows[n - 1][i])))) : -1;
  // One format per column, so the digits line up. Years and ids get no thousands separator.
  const decimals = columns.map((_, i) => Math.min(2, Math.max(0, ...rows.map((r) => (String(r[i] ?? "").split(".")[1] || "").length))));
  const text = (v, i) => (!numeric[i] || v === null || v === undefined ? show(v) : value(v).toLocaleString(undefined, {
    minimumFractionDigits: decimals[i], maximumFractionDigits: decimals[i], useGrouping: !/\b(year|id)\b/i.test(columns[i].label) }));
  const cell = (r, i) => el("td", { class: numeric[i] ? "num" : "" }, text(r[i], i),
    i === ranked && el("span", { class: "bar", style: `width:${(100 * value(r[i])) / value(rows[0][i])}%` }));
  return el("div", { class: "scroll" }, el("table", {},
    el("thead", {}, el("tr", {}, columns.map((c, i) => el("th", { class: numeric[i] ? "num" : "", scope: "col" },
      c.label + (c.unit && !c.label.toLowerCase().includes(c.unit.toLowerCase()) ? ` (${c.unit})` : ""))))),
    el("tbody", {}, rows.map((r) => el("tr", {}, columns.map((_, i) => cell(r, i)))))));
}

// Where each column really comes from, so a misleading label can be spotted.
function sourceLine({ columns }) {
  const known = columns.filter((c) => c.sources?.length);
  return known.length ? el("details", { class: "more" }, el("summary", {}, "Where these columns come from"),
    el("ul", {}, known.map((c) => el("li", {}, `${c.label}: ${c.sources.join(", ")}`)))) : null;
}

// A follow-up may change the limits, so the earlier rule isn't applied to it. Say so.
function unchecked(run) {
  const ruled = state.turns.some((t) => t.run.rule && t.run.created_at < run.created_at);
  return run.follows && run.answer?.selections?.length && ruled
    ? el("p", { class: "soft" }, "Not checked against the playlist rule. To check a follow-up, turn on Playlist rule before asking.") : null;
}

function ruleLine(check) {
  if (!check.passed) {
    return el("div", { class: "box bad" }, el("strong", {}, "This answer breaks the rule"), el("ul", {}, check.violations.map((v) => el("li", {}, v))));
  }
  const { total_ms: total, sources = {}, duration_unit: unit, artist_field: artist } = check.data;
  const length = total ? `, ${Math.floor(total / 60000)}:${String(Math.floor(total / 1000) % 60).padStart(2, "0")} in total` : "";
  return el("details", { class: "check ok" }, el("summary", {}, `Rule checked${length}`),
    el("p", { class: "soft" }, "Recomputed from the database, not taken from the model."
      + (sources.duration_unit ? ` Durations are read as ${unit}, according to ${sources.duration_unit}.` : "")
      + (artist ? ` Artists are compared by ${artist}.` : "")));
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
  return el("div", { class: "box ask" }, el("h3", {}, question), why && el("p", { class: "soft" }, why),
    el("div", { class: "choices" }, options.map((o) => el("button", { type: "button", onclick: () => answer(o) }, o)),
      el("form", { onsubmit: (e) => { e.preventDefault(); answer(other.value); } }, other, el("button", { type: "submit" }, "Answer"))),
    el("p", { class: "soft" }, "You'll only be asked once for this dataset."));
}

async function showChanges({ run, page }) {
  // What differs from the previous answer to the same saved question.
  const { runs } = await api(`/runs?question_id=${run.saved_question_id}`);
  const before = runs.find((r) => r.created_at < run.created_at && changes(run.answer, r.answer));
  if (!before) return;
  const { added, gone, changed } = changes(run.answer, before.answer);
  const line = (label, list) => el("p", {}, el("strong", {}, `${label}: `), list.join(", ") || "none");
  fill(page.querySelector(".part-changes"), before.id, () => el("details", { class: "more" },
    el("summary", {}, `Compared with ${when(before.created_at)}`),
    el("div", { class: "box plain", style: "margin-top:.6rem" },
      line("New", added), line("Gone", gone), changed.length > 0 && line("Changed", changed),
      el("p", {}, el("button", { type: "button", class: "link", onclick: () => openRun(before.id) }, "Open that run")))));
}

// ---------------------------------------------------------------- the trace

function renderTrace(node, run, events, active) {
  const { prompt = 0, completion = 0 } = run.tokens || {};
  const tools = events.filter((e) => e.type === "tool_call_started").length;
  const plural = (n, word) => `${n.toLocaleString()} ${word}${n === 1 ? "" : "s"}`;
  fill(node.querySelector("summary"), [active, tools, run.model_calls, completion], () => document.createTextNode(active ? `Steps so far: ${plural(tools, "tool call")}`
    : `Steps: ${plural(tools, "tool call")}, ${run.model === "demo" ? plural(run.model_calls, "scripted reply").replace("replys", "replies") : `${plural(run.model_calls, "model call")}, ${(prompt + completion).toLocaleString()} tokens`}`));
  const list = node.querySelector("ol");
  const start = events[0]?.created_at;
  for (const item of traceItems(events, active)) {
    let row = list.querySelector(`[data-seq="${item.seq}"]`);
    if (!row) {
      row = el("li", {}, el("time", { dateTime: item.at, title: when(item.at) }, `${seconds(start, item.at).toFixed(1)} s`), el("div"));
      row.dataset.seq = item.seq;
      list.append(row);
    }
    fill(row.lastChild, item, () => (item.tool
      ? [el("details", { open: row.querySelector("details")?.open ?? false },
        el("summary", {}, `${item.tool} `, el("span", { class: item.ok ? "state" : "err" }, item.state)), el("pre", {}, item.input)),
      item.error && el("div", { class: "err" }, item.error)]
      : el("div", { class: item.ok ? "" : "err" }, item.text)));
  }
}

// ---------------------------------------------------------------- lists

const dot = (status) => el("span", { class: `dot ${ACTIVE.has(status) ? "live" : STATUS[status][1]}`, title: STATUS[status][0] }, el("span", { class: "sr" }, STATUS[status][0]));

async function refreshLists() {
  try {
    const [{ questions }, { runs }] = await Promise.all([api("/questions"), api("/runs?limit=50")]);
    state.questions = questions;
    state.runs = runs;
  } catch { return; } // the next refresh will catch up
  fill($("questions"), state.questions, () => state.questions.map((q) => el("li", {},
    el("button", { type: "button", class: "open", title: `Question ${q.id}: ${q.text}`, onclick: () => (q.last_run ? openRun(q.last_run.id) : runSaved(q.id)) },
      el("span", { class: "time" }, String(q.id)), el("span", { class: "name" }, title(q.text))),
    el("button", { type: "button", class: "run-saved starts-run", ariaLabel: `Run saved question ${q.id}`, onclick: () => runSaved(q.id) }, "Run"))));
  fill($("history"), [new Date().toDateString(), state.runs.map((r) => [r.id, r.status])], () => {
    if (!state.runs.length) return el("li", { class: "none" }, "Your runs will appear here.");
    const chats = Object.values(Object.groupBy(state.runs, (r) => r.chat_id)); // newest first, and so is each chat
    let last = "";
    return chats.flatMap((chat) => {
      const [r, first] = [chat[0], chat.at(-1)];
      const heading = day(r.created_at) !== last && el("li", { class: "day" }, (last = day(r.created_at)));
      const item = el("li", {}, el("button", { type: "button", class: "open", title: first.question, onclick: () => openRun(r.id) },
        dot(r.status), el("span", { class: "name" }, title(first.question)),
        chat.length > 1 && el("span", { class: "count", title: `${chat.length} questions` }, String(chat.length)), el("span", { class: "time" }, (r.origin === "cli" ? "CLI " : "") + hour(r.created_at))));
      item.dataset.id = r.chat_id;
      return [heading, item];
    });
  });
  markCurrent();
}

function markCurrent() {
  document.querySelectorAll("#history li").forEach((li) => li.classList.toggle("current", Boolean(li.dataset.id) && li.dataset.id === state.turns[0]?.run.chat_id));
}

function chooseSave(button, run) {
  const { text, edit, hint } = questionToSave(run);
  if (!edit) { saveQuestion(button, run, text); return; }
  const box = button.closest(".run").querySelector(".part-save");
  if (box.firstChild) { box.replaceChildren(); return; } // a second click closes it
  const input = el("textarea", { rows: 3, maxLength: 2000, required: true, value: text, ariaLabel: "Question to save" });
  box.replaceChildren(el("form", { class: "box plain save", onsubmit: async (e) => {
    e.preventDefault();
    if (input.value.trim() && await saveQuestion(button, run, input.value.trim())) box.replaceChildren();
  } }, el("p", { class: "soft" }, hint), input, el("div", { class: "choices" }, el("button", { type: "submit" }, "Save"),
    el("button", { type: "button", onclick: () => box.replaceChildren() }, "Cancel"))));
  input.focus();
}

async function saveQuestion(button, run, text) {
  button.disabled = true;
  try {
    const q = await api("/questions", { method: "POST", body: { text, dataset: run.dataset, rule: run.rule } });
    button.replaceWith(el("span", {}, `Saved as question ${q.id} `, el("button", { type: "button", class: "starts-run", onclick: () => runSaved(q.id) }, "Run it")));
    refreshLists();
    return true;
  } catch (error) { button.disabled = false; notice(error.message); return false; }
}

// ---------------------------------------------------------------- datasets and start-up

async function loadDatasets() {
  const { datasets, warning } = await api("/datasets");
  const chosen = $("dataset").value || localStorage.getItem("dataset");
  $("dataset").replaceChildren(...datasets.map((d) => el("option", { value: d.name }, d.title)));
  if (datasets.some((d) => d.name === chosen)) $("dataset").value = chosen;
  updateComposer();
  if (warning) notice(warning);
}

function closeMenu() {
  $("rail").classList.remove("open");
  $("menu").ariaExpanded = "false";
}

function leaveRun() {
  closeStreams();
  closeMenu();
  state.ticket += 1;
  state.turns = [];
  updateComposer();
  if (location.hash) history.pushState(null, "", location.pathname);
  markCurrent();
}

const rowCount = (t) => (t.row_count === null ? "" : `, ${t.row_count_exact === false ? "about " : ""}${t.row_count.toLocaleString()} rows`);

async function showDataset() {
  leaveRun();
  let d;
  try { d = await api(`/datasets/${encodeURIComponent($("dataset").value)}`); } catch (error) { notice(error.message); return; }
  const name = $("dataset").selectedOptions[0]?.textContent || d.name;
  $("view").replaceChildren(el("article", { class: "run enter" },
    el("p", { class: "headline" }, name),
    d.unclear_fields.length ? el("div", { class: "box plain" }, el("strong", {}, "Fields whose meaning the database doesn't state"),
      el("ul", {}, d.unclear_fields.map((f) => el("li", {}, `${f.field.replace("|", " or ")}: `, f.meaning
        ? el("span", {}, `you said ${f.meaning} `, el("button", { type: "button", class: "link", onclick: () => forget(d.name, f.field) }, "Ask me again"))
        : "you'll be asked when a question needs it")))) : null,
    d.tables.map((t, i) => el("details", { class: "more", open: i < 1 }, el("summary", {}, `${t.table}${rowCount(t)}`),
      dataTable({ columns: [{ label: "Field" }, { label: "Type" }, { label: "Examples" }], rows: t.columns.map((c) => [c.name, c.type, c.samples.slice(0, 3).map(show).join(", ")]) })))));
}

async function forget(dataset, field) {
  try {
    await api(`/datasets/${encodeURIComponent(dataset)}/clarifications?field=${encodeURIComponent(field)}`, { method: "DELETE" });
    showDataset();
  } catch (error) { notice(error.message); }
}

async function welcome() {
  leaveRun();
  const page = el("div", { class: "welcome enter" }, el("h2", {}, "What do you want to know?"), el("ul"));
  $("view").replaceChildren(page);
  $("question").focus();
  if (!state.questions.length) await refreshLists();
  page.querySelector("ul").replaceChildren(...state.questions.slice(0, 4).map((q) => el("li", {},
    el("button", { type: "button", class: "starts-run", title: q.text, onclick: () => runSaved(q.id) }, title(q.text)))));
}

function route() {
  const id = location.hash.match(/^#run=([\w-]+)$/)?.[1];
  if (id) openRun(id); else welcome();
}

$("composer").addEventListener("submit", async (e) => {
  e.preventDefault();
  const question = $("question").value.trim();
  const follows = last()?.run.id;
  if (question && await startRun("/runs", { question, dataset: $("dataset").value, rule: ruleFromForm(), origin: "web", effort: $("effort").value, ...(follows && { follows }) })) $("question").value = "";
});
$("question").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); if (!$("ask").disabled) $("composer").requestSubmit(); }
});
$("dataset").addEventListener("change", () => localStorage.setItem("dataset", $("dataset").value));
$("effort").addEventListener("change", () => localStorage.setItem("effort", $("effort").value));
$("new").addEventListener("click", welcome);
$("about-dataset").addEventListener("click", showDataset);
$("rule-toggle").addEventListener("click", () => {
  $("rule").hidden = !$("rule").hidden;
  $("rule-toggle").ariaExpanded = String(!$("rule").hidden);
});
$("menu").addEventListener("click", () => { $("menu").ariaExpanded = String($("rail").classList.toggle("open")); });
window.addEventListener("popstate", route);
setInterval(refreshLists, 5000); // so runs started from the command line show up

async function start() {
  $("effort").value = localStorage.getItem("effort") || "low";
  route();
  refreshLists();
  try {
    await loadDatasets();
    const status = await api("/status");
    if (!localStorage.getItem("effort") && ["low", "high", "max"].includes(status.model.reasoning_effort)) $("effort").value = status.model.reasoning_effort;
    state.maxQuestions = status.limits.max_chat_questions;
    updateComposer();
    $("demo").hidden = !status.model.demo;
    $("effort").hidden = status.model.demo;
    if (status.hint) notice(status.hint);
  } catch { notice("The backend can't be reached. Check that it is running, then reload."); }
  const pending = localStorage.getItem("pending");
  if (pending) startRun(null, null, JSON.parse(pending));
}
start();
