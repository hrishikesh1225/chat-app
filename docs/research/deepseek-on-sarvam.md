# DeepSeek V4.1 Flash on Sarvam: what we measured

An earlier probe on 2026-12-18 (13 calls) settled the API details listed in `specs/001-chat-over-datasets/research.md`, R2. This page covers the first full runs of the finished app on 2026-12-19, with `deepseekv4.1-flash-1017`, default reasoning effort, through Docker Compose. Costs are worked out from token counts at the listed introductory prices: ₹14 input, ₹0.25 cached input and ₹55 output per million tokens.

| Question | Dataset | Result | Model calls |
|---|---|---|---|
| Commute playlist, first run | music | Asked about `tracks.length` and the two play times, then passed the rule check | 8 (₹0.50) |
| The same, from the command line after `add-batch` | music | Passed. Wild Tides first, with 15 recent plays | not noted |
| The same, three more times | music | All passed on the first submission: 8, 14 and 7 songs | 9, 7, 9 |
| Revenue and rentals by film category | pagila | Asked for the currency. The figures checked match our own SQL | 5 (₹0.16) |
| Longest film categories | pagila | Asked for the unit. The figures checked match our own SQL | 3 (₹0.12) |
| Top 5 artists, with minutes | music | Ranked by minutes instead of plays. Fixed in the prompt (D55), then correct | 2 (₹0.08) |
| Yesterday's weather in Mumbai | music | Said the dataset can't answer it, without querying | 1 (₹0.02) |
| Playlist from one flat table (`performer`, `dur`, `heard_on`) | a generated dump | Asked for the unit of `dur`, then passed | 6 |
| Backend restarted during the first call | music | Marked interrupted, no second call | 1 |

The first five questions after the opening run were submitted together: all finished, with at most two model calls in flight.

## What to know

- The playlist differs from run to run even when the data doesn't change, because many playlists satisfy the rule. The change to look for after `add-batch` is Wild Tides, which had no plays before it.
- The rule check covers what was picked, not the model's free text. One note said "all 16,049 rentals"; that is the number of payments, and there are 16,044 rentals.

## Performance, 2026-12-20

Where the time went in the first runs (1017, default effort), per step:

| Step | Typical | Worst |
|---|---|---|
| Accept a request and start the run | 1 to 2 ms | 28 ms |
| Open the MCP tools and load the dataset's structure | 20 to 60 ms | 125 ms, for a cached structure |
| One model call | 2.2 s | 30 s |
| One dataset query through MCP | 22 ms | 108 ms |
| Rule check | 40 ms | 42 ms |
| Page and history requests | 1 to 12 ms | 33 ms |

Model time correlated 0.94 with the number of tokens written, so the settings that reduce thinking matter most. Playlist question, same data, real runs:

| Model and effort | Runs | Time | Estimated cost | Valid |
|---|---|---|---|---|
| 1017, high | 2 | 53 and 63 s | ₹0.97 to ₹1.34 | 2 of 2 |
| 1017, low | 4 | 19 to 56 s | ₹0.52 to ₹1.22 | 4 of 4 |
| 1017, none | 3 | 15 to 25 s | ₹0.33 to ₹0.88 | 0 of 3 |
| 1017-interactive, low | 3 | 20 to 25 s | about double the price per token | 3 of 3 |
| 1214, low | 4 | 7 to 16 s | ₹0.36 to ₹0.61 | 4 of 4 |
| **1214, low, final prompt** | 6 | 8 to 13 s | ₹0.33 to ₹0.65 | 6 of 6, all on the first try |

These are small samples, and one earlier run with two clarifications took 24 s. Five comparison questions, three times each, took 1 to 3.4 s. Fourteen matched our own SQL row by row; the fifteenth listed display names instead of handles, so only its headline figures were compared.

## Accuracy by thinking level, 2026-12-20

`deepseekv4.1-flash-1214`, final prompt, 90 real runs: nine data questions and the playlist, three times at each level, in shuffled order. Each data answer was compared with our own SQL, run right after it: grouped totals, a join that repeats rows, two-step joins, a top artist per listener, percentages and a "never rented" count. Every row and figure had to match.

| Level | Data answers correct | Typical data question | Valid playlists | Typical playlist | Cost: data, playlist |
|---|---|---|---|---|---|
| Low | 27 of 27 | 1.6 s | 3 of 3 (2 on the first try) | 11 s | ₹0.04, ₹0.49 |
| High | 27 of 27 | 1.6 s | 3 of 3 (all on the first try) | 9 s | ₹0.04, ₹0.40 |
| Max | 27 of 27 | 2.2 s | 3 of 3 (all on the first try) | 15 s | ₹0.07, ₹0.64 |

- These questions don't separate the levels. Harder ones might, and three playlists per level is a small sample.
- With 1214, low and high take about the same time. The earlier speed-up came mostly from the newer model version.
- Times leave out waiting for a slot or after a refusal. The first pass ran four calls at a time, twice the app's limit, and Sarvam refused so many that 10 runs failed. Those 10, and only those, were run again at the normal limit of two. No run gave a wrong answer in either pass.

## Guardrails against invented columns, 2026-12-20

90 real runs with D62 on, across low, high and max: all 90 final answers were correct (66 data answers and 24 playlists, in two rounds). The check sent answers back in 17 of them, and every one was then fixed. Most were totals the model had added up itself, such as "1,043 plays", or columns it made up, such as `position`. The first round also had false alarms on playlist values whose song id came from a typed-in list; that was fixed, and the 12 playlists after it had none. We also replayed 68 queries from earlier real runs through the column guard: it refused none.
