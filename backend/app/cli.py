"""The command line: run-question, list-runs, show-run, list-questions (contracts/cli.md).

A thin client of the same HTTP API the web page uses. It holds no API key and does no work
itself, so a run it starts shares the backend's queue, limit and history.

Retries: one command makes one Idempotency-Key and reuses it for every retry, so a dropped
connection can't start a second run. If the command itself dies, the key it printed can be
passed back with --request-id to pick up the same run.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import uuid
from datetime import datetime
from typing import Any, Iterator

import httpx

EXIT = {"succeeded": 0, "failed": 1, "succeeded_rule_failed": 2, "needs_clarification": 3}
TRIES = 5
WEB_URL = os.environ.get("WEB_URL", "http://localhost:8000")

STATUS_TEXT = {
    "queued": "queued", "running": "running", "waiting_for_model": "waiting for a model slot",
    "needs_clarification": "needs your answer", "succeeded": "succeeded",
    "succeeded_rule_failed": "answered, but breaks the rule", "failed": "failed",
}


class CliError(Exception):
    pass


def make_client() -> httpx.Client:
    return httpx.Client(base_url=os.environ.get("API_URL", "http://localhost:8000"),
                        timeout=httpx.Timeout(30.0, connect=5.0))


def request(client: httpx.Client, method: str, path: str, *, sleep=time.sleep, **kwargs: Any) -> httpx.Response:
    """One API request, retried on connection trouble. Safe: run creation carries a key."""
    for attempt in range(1, TRIES + 1):
        try:
            r = client.request(method, path, **kwargs)
            if r.status_code < 500:
                return r
            problem = f"HTTP {r.status_code}"
        except httpx.TransportError as e:
            problem = type(e).__name__
        if attempt < TRIES:
            wait = min(2 ** (attempt - 1), 8)
            print(f"  connection problem ({problem}); retrying the same request in {wait}s", file=sys.stderr)
            sleep(wait)
    raise CliError(f"The backend could not be reached ({problem}). Is it running? Try: docker compose ps")


def checked(r: httpx.Response) -> dict[str, Any]:
    body = r.json()
    if r.status_code >= 400:
        raise CliError(body.get("message") or json.dumps(body.get("detail", body)))
    return body


# ---------------------------------------------------------------- following a run


def sse(lines: Iterator[str]) -> Iterator[tuple[int | None, str, dict[str, Any]]]:
    id_, event, data = None, "message", ""
    for line in lines:
        if line.startswith("id: "):
            id_ = int(line[4:])
        elif line.startswith("event: "):
            event = line[7:]
        elif line.startswith("data: "):
            data = line[6:]
        elif not line and data:
            yield id_, event, json.loads(data)
            id_, event, data = None, "message", ""


def follow(client: httpx.Client, run_id: str, *, sleep=time.sleep) -> None:
    """Print the trace as it happens. After a dropped connection, continue from the last event."""
    last, failures = 0, 0
    while True:
        try:
            with client.stream("GET", f"/api/runs/{run_id}/events", headers={"Last-Event-ID": str(last)}) as r:
                r.raise_for_status()
                for id_, event, data in sse(r.iter_lines()):
                    if event == "end":
                        return
                    failures = 0
                    last = id_ or last
                    print_event(data)
            problem = "the stream ended early"
        except httpx.HTTPError as e:
            problem = type(e).__name__
        failures += 1
        if failures >= TRIES:
            raise CliError(f"Lost the connection while following the run ({problem}). It carries on in the backend.\n"
                           f"See it with: show-run {run_id}")
        print(f"  connection lost ({problem}); reconnecting", file=sys.stderr)
        sleep(min(2 ** (failures - 1), 8))


def event_line(e: dict[str, Any]) -> str | None:
    p, t = e["payload"], e["type"]
    if t == "status":
        return f"{STATUS_TEXT.get(p['status'], p['status'])}" + (f": {p['reason']}" if p.get("reason") else "")
    if t == "waiting_for_model":
        return f"waiting: all {p['limit']} model slots are in use"
    if t == "model_call_started":
        return f"step {p['step']}: asking the model"
    if t == "model_retry":
        return f"model call failed ({p['error']}); trying again in {p['wait_seconds']}s"
    if t == "model_note":
        return "model: " + " ".join(p["text"].split())[:300]
    if t == "tool_call_started":
        args = p["arguments"]
        shown = args.get("sql") or ", ".join(f"{k}={v}" for k, v in args.items())
        return f"-> {p['tool']}: {' '.join(str(shown).split())}"
    if t == "tool_call_finished":
        return f"<- {p['tool']}: {p['summary']}" if p["ok"] else f"<- {p['tool']} failed: {p['error']}"
    if t == "clarification_requested":
        return f"question for you: {p['question']}"
    if t == "clarification_answered":
        return f"you answered: {p['field']} = {p['meaning']}"
    if t == "rule_check":
        return "rule check: passed" if p["passed"] else "rule check: failed: " + "; ".join(p["violations"])
    if t == "error":
        return f"problem: {p.get('detail') or p.get('message')}"
    return None  # model_call_finished: token counts, shown by the web client


def print_event(e: dict[str, Any]) -> None:
    line = event_line(e)
    if line:
        print(f"  {local_time(e['created_at'], '%H:%M:%S')}  {line}", flush=True)


# ---------------------------------------------------------------- printing


def local_time(iso: str, fmt: str = "%Y-%m-%d %H:%M %Z") -> str:
    return datetime.fromisoformat(iso).astimezone().strftime(fmt)


def table(headers: list[str], rows: list[list[Any]]) -> str:
    cells = [headers] + [["" if v is None else str(v) for v in r] for r in rows]
    widths = [max(len(r[i]) if i < len(r) else 0 for r in cells) for i in range(len(headers))]
    lines = ["  ".join(v.ljust(w) for v, w in zip(r, widths)).rstrip() for r in cells]
    return "\n".join([lines[0], "  ".join("-" * w for w in widths), *lines[1:]])


def print_result(run: dict[str, Any]) -> None:
    print()
    answer = run.get("answer")
    if answer:
        print(answer["headline"])
        t = answer.get("table")
        if t:
            print("\n" + table([c["label"] + (f" ({c['unit']})" if c.get("unit") else "") for c in t["columns"]], t["rows"]))
            known = [c for c in t["columns"] if c.get("sources")]
            if known:
                print("\nFrom: " + "; ".join(f"{c['label']} = {', '.join(c['sources'])}" for c in known))
        picks = answer.get("selections")
        if picks:
            print("\n" + table(["#", "Pick", "Why", "Values"], [
                [i, s.get("label") or s["id"], s["reason"],
                 ", ".join(f"{k}={v}" for k, v in (s.get("values") or {}).items())] for i, s in enumerate(picks, 1)]))
        if answer.get("notes"):
            print(f"\nNote: {answer['notes']}")
    check = run.get("rule_check")
    if check:
        print("\nRule check: passed" if check["passed"] else
              "\nRule check: FAILED\n" + "\n".join(f"  - {v}" for v in check["violations"]))
    if run.get("failure"):
        print(run["failure"]["message"])
    if run.get("model") == "demo":
        print("\nDemo mode: the replies were scripted. No model was used.")
    if run["status"] == "needs_clarification":
        c = run["clarification"]
        print(f"{c['question']}\nOpen {WEB_URL}/#run={run['id']} to answer. The run then continues, "
              "and later runs won't ask again.")
    print(f"\nRun {run['id']}: {STATUS_TEXT[run['status']]}")


def _main(parser: argparse.ArgumentParser, action) -> int:
    args = parser.parse_args()
    try:
        with make_client() as client:
            return action(client, args)
    except CliError as e:
        print(e, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nStopped watching. The run carries on in the backend.", file=sys.stderr)
        return 130


# ---------------------------------------------------------------- commands


def run_question(client: httpx.Client, args: argparse.Namespace, *, sleep=time.sleep) -> int:
    key = args.request_id or str(uuid.uuid4())
    print(f"Request id {key} (to recover this run later: run-question {args.id} --request-id {key})")
    r = request(client, "POST", f"/api/questions/{args.id}/runs", json={"origin": "cli"} | ({"effort": args.effort} if args.effort else {}),
                headers={"Idempotency-Key": key}, sleep=sleep)
    run = checked(r)
    print(f"{'Started' if r.status_code == 202 else 'Found the original'} run {run['id']}\n  {run['question']}\n")
    if args.no_follow:
        return 0
    follow(client, run["id"], sleep=sleep)
    run = checked(request(client, "GET", f"/api/runs/{run['id']}", sleep=sleep))
    print_result(run)
    return EXIT.get(run["status"], 1)


def list_runs(client: httpx.Client, args: argparse.Namespace) -> int:
    params = {"limit": args.limit} | ({"question_id": args.question} if args.question else {})
    runs = checked(request(client, "GET", "/api/runs", params=params))["runs"]
    print(table(["When", "From", "Question", "Status", "Result", "Run id"], [
        [local_time(r["created_at"]), r["origin"], f"#{r['saved_question_id']}" if r["saved_question_id"] else "",
         STATUS_TEXT[r["status"]],
         ((r["answer"] or {}).get("headline") or (r["failure"] or {}).get("message") or r["question"])[:70], r["id"]]
        for r in runs]) if runs else "No runs yet.")
    return 0


def show_run(client: httpx.Client, args: argparse.Namespace) -> int:
    run = checked(request(client, "GET", f"/api/runs/{args.id}"))
    print(f"{run['question']}\n{local_time(run['created_at'])}, from {run['origin']}, dataset {run['dataset']}, "
          f"{run['model_calls']} model call(s)" + (f", {run['effort']} thinking" if run.get("effort") else "") + "\n")
    for e in run["events"]:
        print_event(e)
    print_result(run)
    return 0


def list_questions(client: httpx.Client, args: argparse.Namespace) -> int:
    rows = checked(request(client, "GET", "/api/questions"))["questions"]
    print(table(["Id", "Dataset", "Runs", "Last run", "Question"], [
        [q["id"], q["dataset"], q["runs"],
         f"{local_time(q['last_run']['created_at'])} {STATUS_TEXT[q['last_run']['status']]}" if q["last_run"] else "",
         q["text"][:90]] for q in rows]))
    return 0


def run_question_main() -> None:
    p = argparse.ArgumentParser(prog="run-question", description="Run a saved question and follow it.")
    p.add_argument("id", type=int, help="the saved question's id (see list-questions)")
    p.add_argument("--effort", choices=["low", "high", "max"], help="how hard the model thinks (default: the server's)")
    p.add_argument("--no-follow", action="store_true", help="start it and return at once")
    p.add_argument("--request-id", help="recover the run an earlier command started with this id")
    sys.exit(_main(p, run_question))


def list_runs_main() -> None:
    p = argparse.ArgumentParser(prog="list-runs", description="Show the run history, newest first.")
    p.add_argument("--limit", type=int, default=20)
    p.add_argument("--question", type=int, help="only runs of this saved question")
    sys.exit(_main(p, list_runs))


def show_run_main() -> None:
    p = argparse.ArgumentParser(prog="show-run", description="Show one run: trace, answer, rule check.")
    p.add_argument("id")
    sys.exit(_main(p, show_run))


def list_questions_main() -> None:
    sys.exit(_main(argparse.ArgumentParser(prog="list-questions", description="Show the saved questions."), list_questions))
