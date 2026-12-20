# Model-facing tool schemas (local tools; not on the MCP server)

These two tools are offered alongside the MCP tools. A run ends only through `submit_answer`, or pauses through `ask_user_clarification`.

## `submit_answer`
```json
{
  "headline": "string: the answer in one or two sentences, stated first",
  "kind": "recommendation | comparison | other",
  "table": {
    "columns": [{"label": "Total listening time", "unit": "min", "column": "minutes"}],
    "rows": [["..."]]
  },
  "selections": [
    {"id": "track id as returned by a tool", "label": "Artist – Title", "reason": "why it was picked",
     "values": {"duration_min": 4.1}}
  ],
  "field_mapping": {
    "tracks_table": "tracks", "track_id": "id", "artist": "artist_id",
    "duration": "length", "duration_unit": "ms",
    "plays_table": "plays", "plays_track": "track_id", "played_at": "played_at",
    "listener_column": "listener_id", "listener_value": "1",
    "listeners_table": "listeners", "listener_id_column": "id", "listener_handle_column": "handle"
  },
  "notes": "optional: caveats, e.g. no valid answer exists and why",
  "standalone_question": "follow-ups only, optional: the question in full"
}
```
- `table` is required when `kind` is `comparison`; every column has a label, and units where values are quantities.
- `column` names the query result column being shown. The backend adds `sources`, the real `table.column` names behind it.
- **Evidence check (D62).** Every table column and cell, selection id, label and value, and every figure in the headline, notes and reasons must match a query result from this run. Values typed into the SQL don't count. An unbacked answer is sent back up to 3 times, then the run fails with `unbacked_answer`.
- `selections` with reasons are required when `kind` is `recommendation`.
- `field_mapping` is required when the run has a rule. The rule check builds its verification query from it, with identifiers quoted and the query sent through the read-only path. No column name is hardcoded.
- The duration unit and date column come from the user's clarifications when the field was flagged, whatever the model says (D47). `listeners_*` may be left out when the plays table names the listener itself, and one flat table can be both `tracks_table` and `plays_table`.
- `field_mapping` supplies names only. The listener, the window and the limits come from the run's rule, never from the answer (D38, D39). The rule check finds the listener itself: it looks up the rule's handle in `listeners_table.listener_handle_column` and reads `listener_id_column`. Zero or several matches fail the check.
- `listener_value` is optional. It is never used to read data. If it is given and differs from the id found by handle, the check reports a violation.
- `selections[].id` are the track ids the check fetches. A missing id, or one picked twice, is a violation.

- `standalone_question` fills in the box when a follow-up is saved, and the user can change it (D69). A missing or unusable one is ignored; it never costs the answer.

## `ask_user_clarification`
```json
{ "field": "tracks.length", "question": "Is tracks.length in seconds or milliseconds?",
  "options": ["seconds", "milliseconds"], "why": "Needed to total the playlist duration." }
```
- `field` is required: `table.column`. Two competing time columns are one question, `plays.played_at|logged_at`. For a flagged field the backend replaces the question and options with its own (D46).
- The run moves to `needs_clarification`. A CLI-origin run ends there with exit code 3 and the message "Open the app and answer: <question>".
