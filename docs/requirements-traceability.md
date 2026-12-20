# Requirements traceability

This file connects each line of the take-home brief to:

- the requirement (FR) or success criterion (SC) that covers it in [`spec.md`](../specs/001-chat-over-datasets/spec.md)
- the design decision in [`research.md`](../specs/001-chat-over-datasets/research.md) (R1–R13), the [decision log](decision-log.md) (D1…) or a contract in [`contracts/`](../specs/001-chat-over-datasets/contracts/)
- the tasks in [`tasks.md`](../specs/001-chat-over-datasets/tasks.md) that build it
- the test or check that shows it works

**The brief's words are quoted exactly**, not paraphrased. A paraphrase can quietly narrow a requirement, and a check against the paraphrase can't notice (see the correction log at the end). Where one brief sentence holds several asks, it is split across rows, and each row quotes its part.

**Status**, last checked on 2026-12-20:

- *Verified*: automated tests pass, plus a check by hand where the Proof column says so.
- *Verified by hand*: checked on the running app; no automated test covers all of it.
- *Built*: done, with something outside the code still open.
- *To do*: not finished.

ID prefixes follow the brief's sections: **F** = the opening paragraphs, **B** = "What to build", **C** = the paragraph after it, **S** = "What to submit" and "Interview walkthrough".

## Opening paragraphs

| ID | The brief says | Spec | Design | Tasks | Proof | Status |
|---|---|---|---|---|---|---|
| F1 | "Submit within 48 hours of your agreed start time." | — (process) | — | all | The submission itself | To do |
| F2 | "Design and build a chat app from scratch that people can connect to different datasets." | FR-003, FR-005, FR-009 | R1 (hand-written loop), R8 (discovery), D17 (attach any dump) | T030–T032, T042, T047 | `test_loop.py`; by hand with the bundled music data, Pagila, and a dataset with unfamiliar names | Verified |
| F3 | "Users can ask a question, save it, and run it again as the data changes." | FR-019, FR-020, FR-023, FR-028 | data-model (`saved_questions`, `runs`) | T036–T040 | `test_questions.py`, `test_cli.py`; by hand before and after the batch | Verified |
| F4 | "Choose a user and a dataset for your demo." | Assumptions (persona `asha_commutes`, music dataset) | R11 | T002 | `datasets/music/DATASET.md` | Verified |
| F5 | "We'll provide Sarvam model credits." | FR-009, FR-034 | R2, R13 | T016, T017 | Real runs use the key in `.env`; the tests need none | Verified |
| F6 | "Choose a question that fits your dataset and involves a rule you can verify." | FR-015, SC-001 | R3 (`submit_answer`), contracts/answer-schema | T026, T029 | `test_rule.py`, `test_verify.py`; real playlist runs, see `docs/research/deepseek-on-sarvam.md` | Verified |
| F7 | "After a week of new listening history, you want a fresh playlist and you still want to see last week's." | FR-022, FR-024, FR-028 | D14 (runs keep a snapshot) | T039, T044 | `test_recovery.py` (history unchanged by a restart); by hand: the runs before and after the batch are both in history, and **Compared with…** shows what changed | Verified |

## What to build

| ID | The brief says | Spec | Design | Tasks | Proof | Status |
|---|---|---|---|---|---|---|
| B1 | "Support one SQL or NoSQL database technology of your choice." | FR-001 | plan: Postgres 16 | T006–T008 | `docker-compose.yml` (PostgreSQL 16) | Verified |
| B2 | "Bundle a shareable dataset of at least 1,000 records and load it on first startup." | FR-002 | R11; init scripts run only on an empty volume (D7) | T002, T008 | 7,810 rows; a restart does not reload them | Verified by hand |
| B3 | "Provide a command or UI flow to attach a second dataset in the same technology." | FR-003 (corrected: any PostgreSQL dump, Pagila bundled) | R11, D17, contracts/cli `attach-dataset` | T003, T047 | `db/admin/test-scripts.sh` (names, rights, failed and foreign dumps, both formats); by hand with Pagila and a separate dump | Verified |
| B4 | "Discover its tables or collections, fields, and available type information automatically." | FR-004 | R8, contracts/mcp-tools (`list_tables`, `describe_table`) | T010, T042 | `test_readonly.py`; by hand on the attached datasets | Verified |
| B5 | "A reviewer should be able to use different field names without editing code or writing a schema." | FR-005 | R8; the rule check uses the model's `field_mapping` | T029, T048 | `scripts/test-own-dataset.sh` (attaches a dataset with unfamiliar names and text ids, then discovery, the unit question and the rule check on it); `test_verify.py` | Verified |
| B6 | "Ask for clarification when a field's meaning is ambiguous." | FR-006 | R8 (ambiguity flags), contracts/answer-schema `ask_user_clarification` | T041–T043 | `test_clarification.py`, `test_ambiguity.py`; by hand in the page | Verified |
| B7 | "Build one web, mobile, or desktop frontend." | FR-007 | R12 (plain HTML/JS served by the backend) | T034, T039 | `backend/app/static/`, on desktop and phone widths | Verified by hand |
| B8 | "Expose read-only dataset tools through a Model Context Protocol (MCP) server." | FR-008, FR-010 | R10, D4, D6, D8, D9, contracts/mcp-tools | T009–T011 | `test_sqlguard.py`, `test_readonly.py`, `test_columns.py` | Verified |
| B9 | "Use DeepSeek V4.1 Flash through Sarvam Token Factory to select tools and answer from their results." | FR-009 | R1, R2 (probe) | T016, T030–T032, T035 | `test_sarvam_model.py`; real runs, see `docs/research/deepseek-on-sarvam.md` | Verified |
| B10 | "Lead with the answer." | FR-012 | R3 (`headline` field first) | T031, T034 | The page and the command line show the headline before the details | Verified by hand |
| B11 | "For a comparison, show labeled values and units in a table or chart." | FR-013 | contracts/answer-schema (column `label`, `unit`) | T031, T049 | `test_loop.py` (answer format), `test_grounding.py` (units need a known source); a Pagila comparison in the page | Verified |
| B12 | "For a recommendation, show what was selected and why." | FR-014 | contracts/answer-schema (`selections[].reason`) | T031 | `test_loop.py`; playlist runs in the page | Verified |
| B13 | "While a run is in progress, let the user inspect each tool call, its relevant inputs, status, and a short result or error." | FR-016, SC-008 | R7 (SSE + `Last-Event-ID`), data-model `run_events` | T023, T028, T033, T034 | `test_sse.py`, `test_loop.py` (inputs and outcome of each call); by hand in the page | Verified |
| B14 | "Keep the trace accessible from run history for both frontend and CLI runs." | FR-017, SC-006 | Events stored in Postgres, not only streamed | T023, T039, T044 | `test_recovery.py`; by hand: every page and command-line run opened from history with its steps, and `show-run` | Verified |
| B15 | "Show observable tool activity and redact credentials." | FR-016, FR-018, SC-007 | R10, `redact.py` applied before every write | T014, T023 | `test_redaction.py` (plants a fake secret), `test_events.py` (reads back what was stored) | Verified |
| B16 | "Let users save and run questions from the chat frontend." | FR-019 | contracts/http-api `/api/questions` | T037, T039 | `test_questions.py`, `tests/js/view.test.mjs`; by hand in the page, including a follow-up | Verified |
| B17 | "Provide a CLI command such as run-question \<id\> that triggers the same backend to run a saved question…" | FR-020 | Principle III (one backend, thin clients), contracts/cli | T038 | `test_cli.py`; by hand | Verified |
| B18 | "…while the frontend is closed." | FR-020 | All processing in the backend container | T038 | `run-question` with no page open | Verified by hand |
| B19 | "Show when each run happened, its status, and its answer or a useful failure message." | FR-022, SC-009 | R9 (failure catalogue) | T015, T039, T046 | `test_messages.py`; by hand in the page and with `list-runs` | Verified |
| B20 | "Run against the current data…" | FR-023 | No answer cache | T024 | No answer cache. `db/admin/test-scripts.sh` (the batch changes who is most played); by hand: saved question 2 goes from a tie at 6 plays to Wild Tides with 15 | Verified |
| B21 | "…and preserve earlier results across restarts." | FR-024, FR-025 | R6, Docker volume | T044, T045 | `test_recovery.py`; by hand with a container restart | Verified |
| B22 | "If a caller loses its connection, retrying the same request should recover the original run and its result." | FR-026 | R4 (client key, UNIQUE constraint) | T019, T022 | `test_idempotency.py`, `test_cli.py`; by hand with a command killed part-way | Verified |
| B23 | "Two concurrent copies of that request should resolve to one run." | FR-026, SC-005 | R4 (`INSERT … ON CONFLICT DO NOTHING`) | T019, T022 | `test_idempotency.py` (10 copies at once: 1 run, 1 model call), `test_run_service.py` | Verified |
| B24 | "Deliberately running the same saved question again should create a new history entry." | FR-028 | R4 (one key per click, not per question) | T019, T022 | `test_idempotency.py` (a new key gives a new run) | Verified |
| B25 | "For a single running service instance, allow at most two model calls in flight across the chat client and command combined." | FR-029, SC-004 | R5 (`ModelGate` around each model call) | T020, T021, T024 | `test_concurrency.py`, `test_gate.py` | Verified |
| B26 | "Make the limit configurable." | FR-029 | `MAX_MODEL_CALLS` env var | T001, T012 | `test_concurrency.py` (`MAX_MODEL_CALLS=3` gives a peak of 3) | Verified |
| B27 | "When five distinct requests arrive together, accept all five, keep their status available, and finish them as capacity becomes available." | FR-030, SC-004 | R5 (queue, never reject; `waiting_for_model` status) | T020, T024 | `test_concurrency.py`; by hand with five real requests at once | Verified |

## After "What to build"

| ID | The brief says | Spec | Design | Tasks | Proof | Status |
|---|---|---|---|---|---|---|
| C1 | "You choose where the processing lives and what the two entry points share." | FR-020, Principle III | plan: the backend owns everything; UI and CLI are both HTTP clients | T025, T038 | `docs/design-decisions.md`, first answer; `test_cli.py` | Verified |
| C2 | "Use Docker Compose for the backend." | FR-032 | plan structure, D1 | T006 | `docker-compose.yml` | Verified |
| C3 | "Once the documented prerequisites and SARVAM_API_KEY are in place, one command from a fresh clone should start the backend and make the client ready to open." | FR-032, SC-002 | quickstart, D1 | T050, T051 | Fresh-clone check on 2026-12-20, following the README | Verified by hand |

## What to submit, and the interview

| ID | The brief says | Spec | Design | Tasks | Proof | Status |
|---|---|---|---|---|---|---|
| S1 | "Share a repository we can clone and the commands to start the app, run a saved question, and run the tests." | FR-032, FR-034 | quickstart | T050 | `README.md`, followed in the fresh-clone check. Reviewers still need access to the repository | Built |
| S1a | "Include credit-free tests for your dataset rule, duplicate requests, and the concurrency limit." | FR-034, SC-003 | R13 (FakeModel) | T017, T019, T020, T026 | `test_rule.py`, `test_verify.py`, `test_idempotency.py`, `test_concurrency.py`; no key needed | Verified |
| S1b | "For the limit test, submit five distinct requests and use a fake model to hold two calls open. Check that all five runs are visible, that another call can start when one finishes, and that all five complete without ever exceeding two simultaneous calls." | SC-004 (corrected: now names all four checks), User Story 3 | R5, R13 | T020 | `test_limit_of_two_with_five_runs` in `test_concurrency.py` checks all four | Verified |
| S2 | "Save and run a question in the client. Add a small, reproducible batch of records, then run the same question from the command line. Show both history entries and use the changed records to explain one difference you expected to see." | FR-033 | R11 (`add_batch.sql`: Wild Tides) | T040, T054 | The steps work by hand; the recording is still to be made | To do |
| S3 | "Explain what the client and command share, where the concurrency limit is enforced, and how you recognize a retried request. If the service restarts during a model call, what will the user see, and could a second paid call occur? Describe one trade-off and one thing you deliberately left out." (one page maximum) | — | design bank → `docs/design-decisions.md`, decision log | T052 | `docs/design-decisions.md`; `test_stop.py` and `test_recovery.py` back the restart answer | Built |
| S4 | "Share readable links or transcript exports for the sessions you used on this assignment. Remove credentials and unrelated personal information before sharing." | — | — | T056 | Transcripts still to be exported and cleaned | To do |
| S5 | "In the next interview, we'll walk through your submission together. Please have your repository ready." | — (process) | This file, the decision log | T057 | This file, the decision log and the README | To do |

## Reverse check: spec items that go beyond the brief

These requirements are our own additions. Each one supports a brief line but isn't asked for word for word:

| Spec | Why we added it | Supports |
|---|---|---|
| FR-011 (cap on model steps per run) | Stops a looping model from spending credits without end | F5, B25 |
| FR-021 (`list-runs`, `show-run`) | Lets a reviewer see CLI history without opening the UI | B14, B19 |
| FR-027 (same key with a different body → 422) | Without it, a reused key would quietly return the wrong run | B22 |
| FR-031 (backoff with jitter on 429/503) | Sarvam returns `model_overloaded`. Without retries, the queued runs from B27 would fail | B27 |
| SC-001 (9 of 10 runs pass the rule check) | Makes "a rule you can verify" measurable | F6 |

## Correction log

Changes made after a requirement was found to be narrower than the brief.

| Date | Item | What was wrong | Fix | Found by |
|---|---|---|---|---|
| 2026-12-18 | B3, F2, B5 | The spec turned "attach a second dataset" into a Pagila-only command. Read together, "people can connect to different datasets" (F2) and "a reviewer should be able to use different field names" (B5) mean a reviewer must be able to attach *their own* data. This file didn't catch it: its "brief asks" column was a paraphrase, and its proof column already named Pagila, so it recorded the narrowing instead of testing it. | FR-003, User Story 5, the CLI contract, the quickstart, plan, T047 and T048 now cover any PostgreSQL dump (name + file), with Pagila as the bundled example. The test uses a dump with unfamiliar names. This file now quotes the brief exactly. | The engineer, by asking whether a reviewer's own dataset was planned |
| 2026-12-18 | S1b | SC-004 named three of the brief's four limit-test checks; "another call can start when one finishes" was only in User Story 3 and the tasks. | SC-004 now names all four. | Full wording check prompted by the B3 finding |
| 2026-12-18 | C2 | FR-032 didn't say "Docker Compose"; that was only in the assumptions. | FR-032 now says it. | Same check |
| 2026-12-18 | F7, S5 | Two brief sentences had no row of their own: "you still want to see last week's" and "have your repository ready". Both were covered implicitly. | Rows F7 and S5 added. | Same check |
