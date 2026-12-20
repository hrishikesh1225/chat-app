"""The agent loop: model -> tools -> model ... until a valid submit_answer, or the step cap.

    messages = [system prompt, question]
    for step in 1..max_steps:                    one step = one model call
        reply = call_model(messages, tools)      the gate + retries + model, in production
        broken reply?   one corrective message; the same problem twice fails the run
        narration?      trace it as model_note
        each tool call, in order:
            MCP tool               run it; the result (or its error) goes back as a `tool` message
            submit_answer          validate; valid -> rule check -> finished
            ask_user_clarification stop: needs_clarification (answering it comes in a later phase)
    no answer after max_steps -> failed: step_limit, or tool_error_unrecovered when every
                                 tool call in the last 3 steps failed (D43)

At most max_tool_calls_per_reply MCP tool calls run per reply (D42, provisional); the rest
get an error reply, because the API needs one `tool` message per tool call.

Everything outside the loop comes in as an argument, so tests use fakes and the executor
passes the real things:
    call_model(messages, tools, step)   ModelGate + call_model + SarvamModel
    tools.call(name, arguments)         the MCP client
    emit(type, payload)                 append_event (redacted, numbered trace)
    check_rule(rule=..., ...)           rules.verify.verify_playlist

Broken replies, each costing a step (research R1/R2; the cut-off case was found in the
Phase 2 laptop check):
    raw_tool_text   tool-call markup written as text (SarvamModel flags it as malformed).
                    Never treated as an answer and never fed back to the model.
    cut_off         finish_reason "length" with no tool call: max_tokens ran out, often on
                    hidden reasoning. Billed, but never an answer.
    no_tool_call    plain text. A run only ends through submit_answer.
    invalid_answer  submit_answer that breaks contracts/answer-schema.md.

An answer with a column or figure that is in no query result goes back to the model too, up to
GROUNDING_REPAIRS times (grounding.py). If it still isn't backed, the run fails: it is never shown.

An answer that breaks the rule goes back to the model with the violations, up to
rule_repairs times. If it never passes, the last one is returned as succeeded_rule_failed.

reasoning_content is always kept in the run's stored messages. It is sent back on later
calls only when resend_reasoning is on (the default, decision D40).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from app.agent import grounding
from app.agent.model import ModelError, ModelReply

LOCAL_TOOLS = {"submit_answer", "ask_user_clarification"}
GROUNDING_REPAIRS = 3  # how often an answer with unbacked columns or figures is sent back
KINDS = ("recommendation", "comparison", "other")

NUDGES = {
    "raw_tool_text": ("Your last reply wrote a tool call as text instead of calling the tool. "
                      "Call the tool properly, or call submit_answer."),
    "cut_off": ("Your last reply ran out of room before it finished. Think less, keep it short, "
                "and call a tool or submit_answer."),
    "no_tool_call": ("Don't answer in plain text. Finish by calling submit_answer with the headline "
                     "first, or call a tool if you need more data."),
}


@dataclass
class LoopResult:
    status: str  # succeeded | succeeded_rule_failed | failed | needs_clarification
    messages: list[dict[str, Any]]
    answer: dict[str, Any] | None = None
    rule_check: dict[str, Any] | None = None
    failure: tuple[str, str | None] | None = None  # (failure-catalogue type, technical detail)
    clarification: dict[str, Any] | None = None  # the question to show, with its tool_call_id
    steps: int = 0


Emit = Callable[[str, dict[str, Any]], Awaitable[None]]


def answer_problems(args: Any, *, has_rule: bool) -> list[str]:
    """What's wrong with a submit_answer payload (contracts/answer-schema.md). Empty = valid."""
    if not isinstance(args, dict):
        return ["the arguments must be a JSON object"]
    problems = []
    headline = args.get("headline")
    if not isinstance(headline, str) or not headline.strip():
        problems.append("headline is required: the answer in one or two sentences, stated first")
    kind = args.get("kind")
    if kind not in KINDS:
        problems.append(f"kind must be one of {', '.join(KINDS)}")
    if kind == "comparison":
        table = args.get("table")
        columns = table.get("columns") if isinstance(table, dict) else None
        if not isinstance(columns, list) or not columns or not isinstance(table.get("rows"), list):
            problems.append("a comparison needs a table with columns and rows")
        elif not all(isinstance(c, dict) and c.get("label") for c in columns):
            problems.append("every table column needs a label (and a unit where values are quantities)")
    if kind == "recommendation":
        selections = args.get("selections")
        if not isinstance(selections, list) or not selections:
            problems.append("a recommendation needs selections")
        elif not all(isinstance(s, dict) and s.get("id") is not None and s.get("reason") for s in selections):
            problems.append("each selection needs an id and a reason")
    if has_rule and not isinstance(args.get("field_mapping"), dict):
        problems.append("field_mapping is required for this question, so the rule can be checked")
    return problems


def _is_text(value: Any) -> bool:
    return isinstance(value, str) and 0 < len(value.strip()) <= 2000


def resume_messages(messages: list[dict[str, Any]], tool_call_id: str, meaning: str) -> list[dict[str, Any]]:
    """The stored conversation, continued with the user's answer to a clarification.

    The API needs one `tool` message per tool call. The model may have asked for other things
    in the same reply, after the question; those were never run, and it is told so."""
    last = max(i for i, m in enumerate(messages) if m["role"] == "assistant")
    answered = {m.get("tool_call_id") for m in messages[last + 1:]}
    extra = []
    for call in messages[last].get("tool_calls", []):
        if call["id"] in answered:
            continue
        content = (f"The user answered: {meaning}" if call["id"] == tool_call_id
                   else "Not run, because the run paused for the user's answer. Ask again if you still need it.")
        extra.append({"role": "tool", "tool_call_id": call["id"], "content": content})
    return messages + extra


def _summary(result: Any) -> str:
    if isinstance(result, dict) and result.get("row_count_exact") is False:  # a large table or slow view
        return f"about {result['row_count']:,} rows" if result["row_count"] else "row count not known"
    if isinstance(result, dict) and "row_count" in result:
        return f"{result['row_count']} row{'' if result['row_count'] == 1 else 's'}" + (" (truncated)" if result.get("truncated") else "")
    if isinstance(result, list):
        return f"{len(result)} items"
    text = json.dumps(result, default=str)
    return text if len(text) <= 120 else text[:117] + "..."


def _assistant_message(reply: ModelReply) -> dict[str, Any]:
    msg = reply.as_message()
    if reply.reasoning_content:
        msg["reasoning_content"] = reply.reasoning_content
    return msg


def _for_model(messages: list[dict[str, Any]], resend_reasoning: bool) -> list[dict[str, Any]]:
    if resend_reasoning:
        return messages
    return [{k: v for k, v in m.items() if k != "reasoning_content"} for m in messages]


async def run_loop(*, question: str, system_prompt: str, dataset: str, rule: dict[str, Any] | None,
                   call_model: Callable[..., Awaitable[ModelReply]], tools: Any,
                   tool_schemas: list[dict[str, Any]], emit: Emit,
                   check_rule: Callable[..., Awaitable[dict[str, Any]]],
                   max_steps: int = 16, resend_reasoning: bool = True,
                   max_tool_calls_per_reply: int = 8, rule_repairs: int = 0,
                   clarify: Callable[[dict[str, Any]], tuple[str | None, dict[str, Any]]] | None = None,
                   unit_unknown: Callable[[str], bool] | None = None,
                   history: list[dict[str, Any]] | None = None, steps_done: int = 0) -> LoopResult:
    """rule_repairs   how often an answer that breaks the rule is sent back with the violations
    clarify        (known meaning or None, question to show) for an ask_user_clarification call
    unit_unknown   does nothing state the unit of this table.column?
    history, steps_done   continue a run that paused for a clarification"""
    messages: list[dict[str, Any]] = list(history) if history else [
        {"role": "system", "content": system_prompt}, {"role": "user", "content": question}]
    rule_broken: LoopResult | None = None  # the latest answer that failed the rule check
    mcp_tools = {s["function"]["name"] for s in tool_schemas} - LOCAL_TOOLS
    unbacked = 0  # answers refused because something in them is in no query result
    corrected: set[str] = set()  # broken-reply kinds that already got their one correction
    all_failed: list[bool] = []  # per step: did it make tool calls, all of which failed?
    last_error = ""

    def failed(type_: str, detail: str | None, step: int) -> LoopResult:
        if rule_broken:  # an answer marked as breaking the rule is more use than no answer
            rule_broken.messages, rule_broken.steps = messages, step
            return rule_broken
        return LoopResult("failed", messages, failure=(type_, detail), steps=step)

    async def broken(kind: str, detail: str, step: int) -> bool:
        """Trace a broken reply. True: the run may continue after one correction."""
        again = kind in corrected
        await emit("error", {"step": step, "kind": kind, "detail": detail, "retrying": not again})
        corrected.add(kind)
        return not again

    for step in range(steps_done + 1, max_steps + 1):
        try:
            reply = await call_model(_for_model(messages, resend_reasoning), tool_schemas, step)
        except ModelError as e:
            return failed(e.type, e.detail, step)

        # --- replies with no usable tool call ---
        if reply.malformed:
            if not await broken("raw_tool_text", reply.malformed, step):
                return failed("no_valid_answer", f"{reply.malformed}, twice", step)
            messages.append({"role": "user", "content": NUDGES["raw_tool_text"]})
            all_failed.append(False)
            continue
        if not reply.tool_calls:
            if reply.finish_reason == "length":
                detail = (f"finish_reason=length with no tool call "
                          f"({reply.usage.completion_tokens} completion tokens, "
                          f"{reply.usage.reasoning_tokens} of them reasoning)")
                if not await broken("cut_off", detail, step):
                    return failed("no_valid_answer", f"{detail}, twice", step)
                messages.append({"role": "user", "content": NUDGES["cut_off"]})
                all_failed.append(False)
                continue
            if reply.content:
                await emit("model_note", {"step": step, "text": reply.content})
            messages.append(_assistant_message(reply))
            if not await broken("no_tool_call", "the model replied with text instead of submit_answer", step):
                return failed("no_valid_answer", "plain text instead of submit_answer, twice", step)
            messages.append({"role": "user", "content": NUDGES["no_tool_call"]})
            all_failed.append(False)
            continue

        # --- tool calls ---
        if reply.content:
            await emit("model_note", {"step": step, "text": reply.content})
        messages.append(_assistant_message(reply))

        ran = failures = 0
        refused = False
        for call in reply.tool_calls:
            try:
                args = json.loads(call.arguments or "{}")
                bad_json = None
            except json.JSONDecodeError as e:
                args, bad_json = None, f"the arguments are not valid JSON ({e.msg})"

            if call.name == "submit_answer":
                problems = [bad_json] if bad_json else answer_problems(args, has_rule=rule is not None)
                if problems:
                    text = "; ".join(problems)
                    messages.append({"role": "tool", "tool_call_id": call.id,
                                     "content": f"submit_answer was not accepted: {text}. "
                                                "Fix these and call submit_answer again."})
                    if not await broken("invalid_answer", text, step):
                        return failed("no_valid_answer", f"invalid submit_answer twice: {text}", step)
                    continue
                problems = grounding.answer_problems(args, messages, rule, unit_unknown)
                if problems:
                    unbacked += 1
                    text = "; ".join(problems[:grounding.MAX_PROBLEMS])
                    again = unbacked <= GROUNDING_REPAIRS and step < max_steps
                    await emit("error", {"step": step, "kind": "unbacked_answer", "detail": text, "retrying": again})
                    messages.append({"role": "tool", "tool_call_id": call.id, "content":
                                     f"The answer was not accepted, because it must match your query results: {text}. "
                                     "Query what is missing or leave it out, then call submit_answer again."})
                    if not again:
                        return failed("unbacked_answer", text, step)
                    continue
                if not _is_text(args.get("standalone_question")):  # optional: never a reason to refuse an answer
                    args.pop("standalone_question", None)
                result = await _finish(args, rule=rule, dataset=dataset, tools=tools, emit=emit,
                                       check_rule=check_rule, messages=messages, step=step)
                if result.status == "succeeded" or rule_repairs < 1 or step == max_steps:
                    return result
                rule_repairs -= 1
                rule_broken = result
                messages.append({"role": "tool", "tool_call_id": call.id, "content":
                                 "The answer was checked against the database and breaks the rule: "
                                 + "; ".join(result.rule_check["violations"])
                                 + ". Fix it and call submit_answer again. If no valid answer exists, "
                                 "submit your closest one and say so in the headline."})
                continue

            if call.name == "ask_user_clarification":
                asked = args if isinstance(args, dict) else {}
                if not asked.get("field") or not asked.get("question"):
                    messages.append({"role": "tool", "tool_call_id": call.id,
                                     "content": "Error: field and question are both required"})
                    continue
                known, asked = clarify(asked) if clarify else (None, asked)
                if known is not None:
                    messages.append({"role": "tool", "tool_call_id": call.id,
                                     "content": f"The user already answered this: {known}"})
                    continue
                await emit("clarification_requested", asked)
                return LoopResult("needs_clarification", messages, steps=step,
                                  clarification={**asked, "tool_call_id": call.id})

            if call.name not in mcp_tools:
                content = f"Error: unknown tool {call.name!r}"
            elif bad_json:
                content = f"Error: {bad_json}"
            elif ran >= max_tool_calls_per_reply:
                content = (f"Error: too many tool calls in one reply (max {max_tool_calls_per_reply}). "
                           "This one was not run; ask for it again in your next reply if you still need it.")
                if not refused:
                    refused = True
                    await emit("error", {"step": step, "kind": "too_many_tool_calls",
                                         "detail": f"{len(reply.tool_calls)} tool calls, max {max_tool_calls_per_reply}",
                                         "retrying": True})
            else:
                ran += 1
                await emit("tool_call_started", {"step": step, "tool": call.name, "arguments": args})
                try:
                    result = await tools.call(call.name, args)
                except Exception as e:  # SQL errors, refusals, timeouts: the model can fix its query
                    content = f"Error: {e}"
                    failures += 1
                    last_error = str(e)
                    await emit("tool_call_finished", {"step": step, "tool": call.name, "ok": False,
                                                      "error": str(e)})
                else:
                    content = json.dumps(result, default=str)
                    await emit("tool_call_finished", {"step": step, "tool": call.name, "ok": True,
                                                      "summary": _summary(result)})
            # Results go back as JSON; errors as plain text, which the model reads more easily.
            messages.append({"role": "tool", "tool_call_id": call.id, "content": content})
        all_failed.append(ran > 0 and failures == ran)

    recent = all_failed[-3:]
    if len(recent) == min(3, max_steps) and all(recent):
        return failed("tool_error_unrecovered",
                      f"every tool call in the last {len(recent)} steps failed; last error: {last_error}", max_steps)
    return failed("step_limit", f"no valid answer after {max_steps} model calls", max_steps)


async def _finish(answer: dict[str, Any], *, rule, dataset, tools, emit, check_rule, messages, step) -> LoopResult:
    if rule is None:
        return LoopResult("succeeded", messages, answer=answer, steps=step)
    try:
        checked = await check_rule(rule=rule, field_mapping=answer.get("field_mapping"),
                                   selections=answer.get("selections"), dataset=dataset, tools=tools)
    except Exception as e:  # a bug in the check must not lose the answer
        checked = {"passed": False, "violations": [f"the rule check could not run: {e}"], "data": {}}
    await emit("rule_check", {"passed": checked["passed"], "violations": checked["violations"]})
    status = "succeeded" if checked["passed"] else "succeeded_rule_failed"
    return LoopResult(status, messages, answer=answer, rule_check=checked, steps=step)
