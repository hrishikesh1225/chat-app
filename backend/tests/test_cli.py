"""The CLI over dropped connections. A fake HTTP server stands in for the backend, so these
need no database."""

import argparse
import json

import httpx
import pytest

from app import cli

RUN = {"id": "r1", "question": "Q?", "status": "succeeded", "answer": {"headline": "Forty-two.", "kind": "other"},
       "rule_check": None, "failure": None, "clarification": None}


def event(seq, type_="status", **payload):
    body = {"seq": seq, "type": type_, "payload": payload or {"status": "running"}, "created_at": "2026-01-01T00:00:00+00:00"}
    return f"id: {seq}\nevent: {type_}\ndata: {json.dumps(body)}\n\n"


class Backend:
    """Loses the first POST reply, and cuts the first event stream after two events."""

    def __init__(self, final=RUN):
        self.final, self.keys, self.resumed_from = final, [], []

    def __call__(self, request):
        if request.method == "POST":
            self.keys.append(request.headers["idempotency-key"])
            if len(self.keys) == 1:
                raise httpx.ReadError("connection dropped", request=request)
            return httpx.Response(200, json={**RUN, "status": "running"})
        if request.url.path.endswith("/events"):
            self.resumed_from.append(request.headers["last-event-id"])
            if len(self.resumed_from) == 1:
                return httpx.Response(200, text=event(1) + event(2))
            return httpx.Response(200, text=event(3) + 'event: end\ndata: {"status": "succeeded"}\n\n')
        return httpx.Response(200, json=self.final)


def run(backend, **args):
    ns = argparse.Namespace(**{"id": 1, "no_follow": False, "request_id": None, "effort": None, **args})
    with httpx.Client(transport=httpx.MockTransport(backend), base_url="http://test") as client:
        return cli.run_question(client, ns, sleep=lambda s: None)


def test_one_key_across_a_dropped_connection_and_the_trace_resumes(capsys):
    backend = Backend()
    assert run(backend) == 0
    assert len(backend.keys) == 2 and len(set(backend.keys)) == 1
    assert backend.resumed_from == ["0", "2"]
    out = capsys.readouterr().out
    assert "Forty-two." in out and f"--request-id {backend.keys[0]}" in out


def test_request_id_recovers_an_earlier_run():
    backend = Backend()
    run(backend, request_id="my-key")
    assert set(backend.keys) == {"my-key"}


@pytest.mark.parametrize("status,code", [("succeeded", 0), ("failed", 1), ("succeeded_rule_failed", 2), ("needs_clarification", 3)])
def test_exit_codes(status, code, capsys):
    final = {**RUN, "status": status,
             "failure": {"message": "It broke."} if status == "failed" else None,
             "clarification": {"question": "Seconds or minutes?"} if status == "needs_clarification" else None,
             "rule_check": {"passed": False, "violations": ["too long"]} if code == 2 else None}
    assert run(Backend(final)) == code
    expected = {1: "It broke.", 2: "too long", 3: "Seconds or minutes?"}.get(code, "Forty-two.")
    assert expected in capsys.readouterr().out


def test_a_backend_that_stays_down_gives_a_plain_message():
    def down(request):
        raise httpx.ConnectError("refused", request=request)
    with pytest.raises(cli.CliError, match="could not be reached"):
        run(down)
