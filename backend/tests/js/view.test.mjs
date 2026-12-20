// The page's logic, without a browser: docker compose run --rm page-tests
import assert from "node:assert/strict";
import { test } from "node:test";
import { changes, questionToSave, sendUntilConfirmed, title, traceItems, withUnit } from "../../app/static/view.js";

const refused = (status) => Object.assign(new Error("no"), { status });

function sender(...outcomes) {
  const waits = [];
  const log = { sent: 0, retries: 0, waits };
  const run = (tries) => sendUntilConfirmed(async () => {
    const next = outcomes[Math.min(log.sent, outcomes.length - 1)];
    log.sent += 1;
    if (next instanceof Error) throw next;
    return next;
  }, { tries, pause: async (ms) => { waits.push(ms); }, onRetry: () => { log.retries += 1; } });
  return { log, run };
}

test("a lost connection and a server error are sent again until confirmed", async () => {
  const { log, run } = sender(new TypeError("network"), refused(503), { id: "r1" });
  assert.deepEqual(await run(), { id: "r1" });
  assert.deepEqual(log, { sent: 3, retries: 2, waits: [1000, 2000] });
});

test("a refused request is not sent again", async () => {
  const { log, run } = sender(refused(422));
  await assert.rejects(run(), { status: 422 });
  assert.equal(log.sent, 1);
});

test("it gives up after seven tries, waiting 8 seconds at most", async () => {
  const { log, run } = sender(new TypeError("network"));
  await assert.rejects(run());
  assert.equal(log.sent, 7);
  assert.equal(Math.max(...log.waits), 8000);
});

test("a first question is saved as asked; a follow-up offers its full version to check", () => {
  assert.deepEqual(questionToSave({ question: "How many?", follows: null }), { text: "How many?", edit: false });
  const follow = { question: "And jazz?", follows: "r1", answer: { standalone_question: "How many jazz tracks are there?" } };
  assert.equal(questionToSave(follow).text, "How many jazz tracks are there?");
  assert.equal(questionToSave(follow).edit, true);
});

test("a follow-up without a full version can still be saved, after editing", () => {
  const { text, edit, hint } = questionToSave({ question: "And jazz?", follows: "r1", answer: {} });
  assert.deepEqual([text, edit], ["And jazz?", true]);
  assert.match(hint, /Write the question out in full/);
});

const event = (seq, type, payload) => ({ seq, type, payload, created_at: "2026-12-20T10:00:00Z" });

test("a tool call is one step that goes from running to its result or error", () => {
  const started = event(1, "tool_call_started", { tool: "run_query", arguments: { sql: "SELECT 1" } });
  const [running] = traceItems([started], true);
  assert.deepEqual([running.state, running.input], ["running", "SELECT 1"]);
  assert.equal(traceItems([started], false)[0].state, "stopped"); // the run ended before a result came
  const [done] = traceItems([started, event(2, "tool_call_finished", { tool: "run_query", ok: true, summary: "1 row" })], false);
  assert.deepEqual([done.ok, done.state], [true, "1 row"]);
  const [bad] = traceItems([started, event(2, "tool_call_finished", { tool: "run_query", ok: false, error: "no such column" })], false);
  assert.deepEqual([bad.ok, bad.error], [false, "no such column"]);
});

test("two calls to the same tool each keep their own result", () => {
  const items = traceItems([
    event(1, "tool_call_started", { tool: "run_query", arguments: { sql: "A" } }),
    event(2, "tool_call_started", { tool: "run_query", arguments: { sql: "B" } }),
    event(3, "tool_call_finished", { tool: "run_query", ok: true, summary: "first" }),
    event(4, "tool_call_finished", { tool: "run_query", ok: true, summary: "second" })], false);
  assert.deepEqual(items.map((i) => [i.input, i.state]), [["A", "first"], ["B", "second"]]);
});

test("waiting, retries and errors are steps a person can read", () => {
  const texts = traceItems([
    event(1, "waiting_for_model", { limit: 2 }),
    event(2, "model_retry", { error: "provider_rate_limited", wait_seconds: 3 }),
    event(3, "error", { message: "It failed.", detail: "HTTP 500" })], false).map((i) => i.text);
  assert.deepEqual(texts, ["Waiting: all 2 model slots are in use",
    "The model call failed (provider_rate_limited). Trying again in 3 s", "It failed. Detail: HTTP 500"]);
});

test("small labels: units from column names, and the question out of its introduction", () => {
  assert.equal(withUnit("duration_min", 4.1), "4.1 min");
  assert.equal(withUnit("plays", 4), null);
  assert.equal(title("I'm Asha. Who were my most-played artists?"), "Who were my most-played artists?");
});

const plays = (label, ...rows) => ({ table: { columns: [{ label: "Artist" }, { label }], rows } });

test("two table answers are compared by their first column", () => {
  const before = plays("Plays", ["Kites", 6], ["Marble", 6], ["Lunar", 4]);
  const now = plays("Plays", ["Wild Tides", 15], ["Kites", 6], ["Marble", 8]);
  assert.deepEqual(changes(now, before), { added: ["Wild Tides (15)"], gone: ["Lunar"], changed: ["Marble (6 to 8)"] });
  assert.deepEqual(changes(plays("Minutes", ["Kites", 9]), before).changed, []); // not the same measure
});

test("two playlists are compared by song", () => {
  const list = (...ids) => ({ selections: ids.map((id) => ({ id, label: `Song ${id}` })) });
  assert.deepEqual(changes(list("1", "2"), list("2", "3")), { added: ["Song 1"], gone: ["Song 3"], changed: [] });
  assert.equal(changes(list("1"), plays("Plays", ["Kites", 6])), null);
  assert.equal(changes(list("1"), null), null);
});
