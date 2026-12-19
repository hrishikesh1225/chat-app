"""A tiny fake dataset, shaped like what the MCP tools return. Two fields are unclear:
tracks.length (no unit) and plays.played_at / logged_at (two clocks, 40 s apart)."""

from fakes import FakeTools


def col(name, type_="integer", samples=(), **extra):
    return {"name": name, "type": type_, "nullable": False, "samples": list(samples), **extra}


TABLES = {
    "tracks": {"table": "tracks", "row_count": 3, "foreign_keys": [],
               "columns": [col("id"), col("artist_id"), col("title", "text"), col("length", samples=[214000, 180000])]},
    "plays": {"table": "plays", "row_count": 9, "foreign_keys": [{"column": "track_id", "references": "tracks.id"}],
              "columns": [col("id"), col("track_id"), col("played_at", "timestamp with time zone"),
                          col("logged_at", "timestamp with time zone")]},
}
LENGTH = "tracks.length"
TIMES = "plays.played_at|logged_at"


def music_tools(run_query=None, tables=TABLES, gap=40.0):
    def query(args):
        if "percentile_cont" in args["sql"]:
            return {"columns": ["gap"], "rows": [[gap]], "row_count": 1, "truncated": False}
        return run_query(args) if run_query else {"columns": ["n"], "rows": [[3]], "row_count": 1, "truncated": False}

    return FakeTools({
        "list_datasets": [{"name": "music", "database": "ds_music"}],
        "list_tables": lambda a: [{"table": t["table"], "row_count": t["row_count"],
                                   "columns": [{"name": c["name"], "type": c["type"]} for c in t["columns"]]}
                                  for t in tables.values()],
        "describe_table": lambda a: tables[a["table"]],
        "run_query": query,
    })
