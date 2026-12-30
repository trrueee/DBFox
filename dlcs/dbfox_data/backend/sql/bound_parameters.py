from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from typing import Any
from uuid import uuid4

import sqlglot
from sqlglot import exp
from sqlglot.dialects.duckdb import DuckDB

from dbfox_dlc_api import json_dumps

from .parser import normalize_dialect, parse_sql


_INTERNAL_PARAMETER = re.compile(r"^dbfox_p\d+$")


class _DuckDBBoundGenerator(DuckDB.Generator):
    def placeholder_sql(self, expression: exp.Placeholder) -> str:
        name = expression.name
        return f"${name}" if name else "?"


def bind_values(sql, parameters, dialect):
    if not parameters:
        return sql, {}
    trees = parse_sql(sql, dialect)
    if len(trees) != 1 or not isinstance(trees[0], exp.Query):
        raise ValueError("Expected one query")
    tree = trees[0].copy()  # never mutate the shared parser cache
    slots = {name: f"dbfox_p{i}" for i, name in enumerate(sorted(parameters))}
    nodes = list(tree.find_all(exp.Placeholder))
    if (any(not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", name) for name in slots)
            or {node.name for node in nodes} != slots.keys()):
        raise ValueError("Parameter declaration mismatch")
    for node in nodes:
        node.replace(exp.Placeholder(this=slots[node.name]))
    return tree.sql(dialect=normalize_dialect(dialect)), {slots[k]: v for k, v in parameters.items()}


def parameter_fingerprint(parameters: Mapping[str, Any] | None) -> str | None:
    if not parameters:
        return None
    canonical = json_dumps(dict(sorted((parameters or {}).items())))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def render_dbapi_sql(
    sql: str,
    dialect: str,
    parameters: Mapping[str, Any] | None,
) -> tuple[str, dict[str, Any]]:
    """Render canonical named placeholders to the target DB-API paramstyle."""
    bound = dict(parameters or {})
    expression = sqlglot.parse_one(sql, read=_sqlglot_dialect(dialect))
    names = [node.name for node in expression.find_all(exp.Placeholder) if node.name]
    if any(not _INTERNAL_PARAMETER.fullmatch(name) for name in names):
        raise ValueError("Only DBFox internal named parameters are allowed.")
    if set(names) != set(bound):
        raise ValueError("SQL placeholders and bound parameters do not match.")
    if not names:
        if bound:
            raise ValueError(
                "Bound parameters were supplied for SQL without placeholders."
            )
        return sql, {}

    canonical = normalize_dialect(dialect)
    if canonical in {"mysql", "postgres"}:
        # Both drivers use percent formatting. Escape literal percent signs
        # (LIKE, modulo, date formats) before inserting driver markers.
        marker = "dbfox_" + uuid4().hex + "_"
        for node in list(expression.find_all(exp.Placeholder)):
            if not node.name:
                raise ValueError("Unnamed parameter")
            node.replace(exp.Var(this=marker + node.name + "_end"))
        rendered = expression.sql(dialect=canonical).replace("%", "%%")
        for name in bound:
            rendered = rendered.replace(marker + name + "_end", f"%({name})s")
    elif canonical == "duckdb":
        rendered = _DuckDBBoundGenerator(dialect="duckdb").generate(expression)
    else:
        rendered = expression.sql(dialect=canonical)
    return rendered, bound


def _sqlglot_dialect(dialect: str) -> str:
    return normalize_dialect(dialect)
