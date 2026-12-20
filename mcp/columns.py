"""Column guard: every column in a query must really exist where the query reads it.

Postgres already refuses a column that exists nowhere. This adds what it lets through:

  * A column borrowed by accident. In `... FROM artists WHERE genre IN (SELECT genre FROM plays)`,
    plays has no genre, so SQL silently uses the one from artists and the filter matches
    every row. Here a subquery must write `artists.genre` if it means the outer table.
  * Values typed into the query. `SELECT 42 AS happiness_score` returns a column that looks
    like data. `trace` reports which real columns each output column comes from; one with no
    source is listed as typed in, and the backend won't accept it as evidence for an answer.
"""

from __future__ import annotations

import sqlglot
from sqlglot import exp
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import Scope, build_scope, traverse_scope

from sqlguard import GuardError

Schema = dict[str, dict[str, dict[str, str]]]  # {schema: {table: {column: type}}}


def _table_columns(table: exp.Table, schema: Schema) -> set[str] | None:
    """The table's real columns, or None if it isn't a table we know (a function, a CTE)."""
    for name in [table.db] if table.db else ["public", *schema]:
        if table.name in schema.get(name, {}):
            return set(schema[name][table.name])
    return None


def _source_columns(source: exp.Expression | Scope, schema: Schema) -> set[str] | None:
    if isinstance(source, exp.Table):
        return _table_columns(source, schema)
    names = set(source.expression.named_selects)
    return None if not names or "*" in names else names


def _own_names(scope: Scope, schema: Schema) -> tuple[set[str], list[str]]:
    """The column names this SELECT's own sources offer, and the names of those sources."""
    names: set[str] = set()
    for alias, (node, source) in scope.selected_sources.items():
        names |= {alias, *(getattr(node, "alias_column_names", None) or [])}
        names |= _source_columns(source, schema) or set()
    for join_or_from in scope.find_all(exp.TableAlias):  # x(a, b): VALUES, functions, renamed columns
        names |= {c.name for c in join_or_from.args.get("columns") or []} | {join_or_from.name}
    return names, list(scope.selected_sources)


def check_columns(root: exp.Expression, schema: Schema) -> None:
    """Refuse an unqualified column in a subquery that would be read from the query around it."""
    for scope in traverse_scope(root):
        if not (scope.is_subquery or scope.is_udtf) or not isinstance(scope.expression, exp.Select):
            continue
        own, sources = _own_names(scope, schema)
        if not sources:
            continue
        labels = {a.alias for a in scope.expression.expressions if isinstance(a, exp.Alias)}
        for column in scope.find_all(exp.Column):
            if column.table or column.name in own or isinstance(column.this, exp.Star):
                continue
            if column.name in labels and column.find_ancestor(exp.Order, exp.Group, exp.Select) is not scope.expression:
                continue
            raise GuardError(f'column "{column.name}" does not exist in {", ".join(sources)}. If you mean the '
                             f'outer query\'s column, write it with its table name, like table.{column.name}')


def _sources(node: exp.Expression, scope: Scope, seen: frozenset) -> set[str]:
    """The real columns an expression is computed from. Empty: it is only typed-in values."""
    nested = {id(sub.expression): sub for sub in scope.subquery_scopes}
    found: set[str] = set()
    for part in node.walk(prune=lambda n: id(n) in nested):
        if id(part) in nested:  # a subquery used as a value: its own output is what counts
            found |= _output_at(nested[id(part)], 0, seen)
        elif isinstance(part, exp.Count) and (isinstance(part.this, exp.Star) or not part.find(exp.Column)):
            found |= {f"{t} rows" for t in _tables_under(scope, frozenset())}
        elif isinstance(part, (exp.CurrentTimestamp, exp.CurrentDate)):
            found.add("current time")
        elif isinstance(part, exp.Column):
            at: Scope | None = scope
            while at and part.table not in at.sources:
                at = at.parent
            source = at.sources[part.table] if at else None
            if isinstance(source, exp.Table):
                found.add(f"{source.name}.{part.name}")
            elif isinstance(source, Scope):
                found |= _output(source, part.name, seen)
    return found


def _tables_under(scope: Scope, seen: frozenset) -> set[str]:
    if id(scope) in seen:
        return set()
    seen |= {id(scope)}
    out: set[str] = set()
    for source in [s for _, s in scope.selected_sources.values()] + list(scope.set_operation_scopes or []):
        out |= {source.name} if isinstance(source, exp.Table) else _tables_under(source, seen)
    return out


def _output(scope: Scope, name: str, seen: frozenset) -> set[str]:
    """Where the output column `name` of a subquery or CTE comes from."""
    key = (id(scope.expression), name)
    if key in seen:
        return set()
    if isinstance(scope.expression, exp.UDTF) and not isinstance(scope.expression, exp.Values):
        if scope.subquery_scopes:  # LATERAL (SELECT ...)
            return _output(scope.subquery_scopes[0], name, seen | {key})
        return _sources(scope.expression, scope, seen | {key})  # unnest(column) and similar
    names = scope.expression.named_selects
    return _output_at(scope, names.index(name), seen | {key}) if name in names else set()


def _output_at(scope: Scope, index: int, seen: frozenset) -> set[str]:
    if scope.set_operation_scopes:  # UNION matches columns by position
        return set().union(*(_output_at(s, index, seen) for s in scope.set_operation_scopes))
    selects = getattr(scope.expression, "selects", [])
    return _sources(selects[index], scope, seen) if index < len(selects) else set()


def trace(sql: str, schema: Schema) -> list[list[str]]:
    """Check the columns, then return, for each output column in order, the real columns behind it."""
    try:
        root = sqlglot.parse_one(sql, read="postgres")
        check_columns(root, schema)
        tree = qualify(root.copy(), schema=schema, dialect="postgres", db="public", validate_qualify_columns=False,
                       quote_identifiers=False, identify=False)
        scope = build_scope(tree)
        return [sorted(_output_at(scope, i, frozenset())) for i in range(len(tree.named_selects))]
    except GuardError:
        raise
    except Exception as e:  # fail closed: a query we can't trace isn't run
        raise GuardError(f"could not trace this query's columns ({type(e).__name__}); write it more simply") from None
