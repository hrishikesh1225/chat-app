"""The column guard. No database needed."""

import pytest

from columns import trace
from sqlguard import GuardError

SCHEMA = {"public": {
    "artists": {"id": "integer", "name": "text", "genre": "text"},
    "tracks": {"id": "integer", "artist_id": "integer", "title": "text", "length": "integer"},
    "plays": {"id": "integer", "track_id": "integer", "listener_id": "integer", "played_at": "timestamptz"}}}


@pytest.mark.parametrize("sql", [
    "SELECT count(*) FROM artists WHERE genre IN (SELECT genre FROM plays)",
    "SELECT name, (SELECT max(genre) FROM plays) FROM artists",
    "SELECT name FROM artists a WHERE EXISTS (SELECT 1 FROM tracks t WHERE t.artist_id = a.id AND genre = 'metal')",
    "WITH x AS (SELECT name FROM artists WHERE id IN (SELECT genre FROM plays)) SELECT * FROM x",
])
def test_a_subquery_cannot_borrow_a_column_by_accident(sql):
    with pytest.raises(GuardError, match='column "genre" does not exist in'):
        trace(sql, SCHEMA)


@pytest.mark.parametrize("sql, sources", [
    ("SELECT title FROM tracks", [["tracks.title"]]),
    ("SELECT * FROM artists", [["artists.id"], ["artists.name"], ["artists.genre"]]),
    ("SELECT title AS mood, 42 AS happiness_score FROM tracks", [["tracks.title"], []]),
    ("SELECT a.name, count(*) AS n FROM tracks t JOIN artists a ON a.id = t.artist_id GROUP BY 1 ORDER BY n",
     [["artists.name"], ["artists rows", "tracks rows"]]),
    ("SELECT round(sum(length) / 60000.0, 1) AS minutes FROM tracks", [["tracks.length"]]),
    ("SELECT name FROM artists a WHERE EXISTS (SELECT 1 FROM tracks WHERE artist_id = a.id)", [["artists.name"]]),
    ("WITH x AS (SELECT 42 AS score, title FROM tracks) SELECT score, title FROM x", [[], ["tracks.title"]]),
    ("SELECT genre FROM artists UNION ALL SELECT title FROM tracks", [["artists.genre", "tracks.title"]]),
    ("SELECT v.combo, sum(t.length) FROM (VALUES (1, 5), (1, 6)) v(combo, id) JOIN tracks t ON t.id = v.id GROUP BY 1",
     [[], ["tracks.length"]]),
    ("WITH RECURSIVE r(id, total) AS (SELECT id, length FROM tracks UNION ALL SELECT t.id, r.total + t.length "
     "FROM r JOIN tracks t ON t.id > r.id) SELECT total FROM r", [["tracks.length"]]),
    ("SELECT name, (SELECT count(*) FROM tracks t WHERE t.artist_id = a.id) AS n FROM artists a",
     [["artists.name"], ["tracks rows"]]),
    ("SELECT x.n FROM artists a CROSS JOIN LATERAL (SELECT count(*) AS n FROM tracks t WHERE t.artist_id = a.id) x",
     [["tracks rows"]]),
    ("SELECT id FROM (SELECT id, row_number() OVER (PARTITION BY artist_id ORDER BY length) AS k FROM tracks) q "
     "WHERE k = 1", [["tracks.id"]]),
    ("SELECT n FROM (SELECT count(*) AS n, artist_id FROM tracks GROUP BY artist_id ORDER BY n DESC LIMIT 3) q",
     [["tracks rows"]]),
])
def test_each_output_column_is_traced_to_real_columns(sql, sources):
    got = trace(sql, SCHEMA)
    assert got == sources
