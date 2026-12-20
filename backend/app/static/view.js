// The page's logic that needs no page: plain functions, so tests/js can check them without a browser.

export const ACTIVE = new Set(["queued", "running", "waiting_for_model"]);
export const STATUS = {
  queued: ["Queued", ""], running: ["Working", ""], waiting_for_model: ["Waiting for a model slot", ""],
  needs_clarification: ["Needs your answer", "warn"], succeeded: ["Answered", "ok"],
  succeeded_rule_failed: ["Breaks the rule", "bad"], failed: ["Failed", "bad"],
};

export const isNumber = (v) => typeof v === "number" || (typeof v === "string" && /^-?[\d,]+(\.\d+)?$/.test(v));
export const show = (v) => (typeof v === "number" ? v.toLocaleString(undefined, { maximumFractionDigits: 2, useGrouping: Math.abs(v) >= 10000 })
  : v === null || v === undefined ? "" : typeof v === "object" ? JSON.stringify(v) : String(v));

// A saved question often starts with who is asking; its longest sentence says what is asked.
export const title = (text) => text.split(/(?<=[.?!])\s+/).reduce((a, b) => (b.length > a.length ? b : a), "");

// "duration_min": 4.1 reads better as "4.1 min".
export const UNITS = { min: "min", mins: "min", minutes: "min", s: "s", sec: "s", seconds: "s", hours: "h", usd: "USD", inr: "INR", eur: "EUR", gbp: "GBP", km: "km", kg: "kg", pct: "%", percent: "%" };
export const withUnit = (key, v) => { const unit = UNITS[key.split("_").pop().toLowerCase()]; return unit ? `${show(v)} ${unit}` : null; };

// Sends one request until the backend confirms it. Every try is the same request, so it can't run twice.
// A refusal (4xx) is final: sending it again can't help.
export async function sendUntilConfirmed(send, { tries = 7, pause, onRetry }) {
  for (let n = 1; ; n += 1) {
    try {
      return await send();
    } catch (error) {
      if ((error.status && error.status < 500) || n === tries) throw error;
      onRetry();
      await pause(Math.min(1000 * 2 ** (n - 1), 8000));
    }
  }
}

// What saving this run should store. A follow-up like "what about jazz?" means nothing without its
// chat, so the model writes it out in full. `edit` asks the user to check the text first.
export function questionToSave(run) {
  if (!run.follows) return { text: run.question, edit: false };
  const full = run.answer?.standalone_question;
  return { text: full || run.question, edit: true, hint: full
    ? "Written out in full, so it makes sense without this chat. Change it if it isn't what you meant."
    : "Write the question out in full, so it makes sense without this chat." };
}

// What differs between two answers to the same saved question, or null if they can't be compared.
// Picks are matched by id, table rows by their first cell.
export function changes(now, before) {
  const picks = (a) => a?.selections?.length && a.selections.map((s) => [String(s.id), s.label || s.id, null]);
  const rows = ({ table } = {}) => {
    if (!table?.rows?.length) return null;
    const n = table.columns.findIndex((_, i) => i > 0 && table.rows.every((r) => isNumber(r[i])));
    const unit = n < 0 ? null : `${table.columns[n].label} ${table.columns[n].unit || ""}`.trim();
    return table.rows.map((r) => [String(r[0]), show(r[0]), n < 0 ? null : show(r[n]), unit]);
  };
  const read = picks(now) && picks(before) ? picks : rows;
  const [a, b] = [read(now || {}), read(before || {})];
  if (!a || !b) return null;
  const [inA, inB] = [a, b].map((list) => new Map(list.map((x) => [x[0], x])));
  return {
    added: a.filter(([id]) => !inB.has(id)).map(([, name, v]) => (v === null ? name : `${name} (${v})`)),
    gone: b.filter(([id]) => !inA.has(id)).map(([, name]) => name),
    changed: a.filter(([id, , v, unit]) => inB.has(id) && v !== null && inB.get(id)[3] === unit && inB.get(id)[2] !== v)
      .map(([id, name, v]) => `${name} (${inB.get(id)[2]} to ${v})`),
  };
}

// ---------------------------------------------------------------- the trace

export function traceItems(events, active) {
  const items = [];
  const open = []; // tool calls still waiting for their result
  for (const e of events) {
    const p = e.payload;
    if (e.type === "tool_call_started") {
      const args = p.arguments || {};
      const item = { seq: e.seq, at: e.created_at, tool: p.tool, state: active ? "running" : "stopped", ok: true,
        input: args.sql || Object.entries(args).map(([k, v]) => `${k}: ${show(v)}`).join("\n") || "(no inputs)" };
      open.push(item);
      items.push(item);
    } else if (e.type === "tool_call_finished") {
      const i = open.findIndex((o) => o.tool === p.tool);
      if (i < 0) continue;
      const [item] = open.splice(i, 1);
      item.ok = p.ok;
      item.state = p.ok ? p.summary : "error";
      item.error = p.ok ? null : p.error;
    } else {
      const text = traceText(e);
      if (text) items.push({ seq: e.seq, at: e.created_at, text, ok: !(e.type === "error" || (e.type === "rule_check" && !p.passed)) });
    }
  }
  return items;
}

export function traceText({ type, payload: p }) {
  switch (type) {
    case "status": return p.status === "running" ? null : (STATUS[p.status]?.[0] || p.status) + (p.reason ? `: ${p.reason}` : "");
    case "waiting_for_model": return `Waiting: all ${p.limit} model slots are in use`;
    case "model_call_started": return `Asked the model (step ${p.step})`;
    case "model_retry": return `The model call failed (${p.error}). Trying again in ${p.wait_seconds} s`;
    case "model_note": return `Model: ${p.text}`;
    case "clarification_requested": return `Asked you: ${p.question}`;
    case "clarification_answered": return `You answered: ${p.meaning}`;
    case "rule_check": return p.passed ? "Rule check passed" : `Rule check failed: ${p.violations.join("; ")}`;
    case "error": return [p.message, p.detail].filter(Boolean).join(" Detail: ");
    default: return null;
  }
}
