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
