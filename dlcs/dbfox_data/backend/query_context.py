"""Reconstruct bounded leads from executed queries without persisting a second history."""
from __future__ import annotations

import re
import sqlite3

from dbfox_dlc_api import ContextFragment, json_dumps
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.scope import traverse_scope

from .artifact_contracts import CatalogProfile, RESULT_VIEW_ARTIFACT_TYPE, SQL_ARTIFACT_TYPE
from .catalog_index import fold
from .query_identity import query_fingerprint
from .resource_kind import DATABASE_RESOURCE_KIND
from .sql.parser import parse_sql
from .store import DataStateStore, current_catalog_revision


def _patterns(payload):
    """Only direct physical bindings. Never guess through a CTE, expression or ambiguous name."""
    sql = payload.get("safeSql")
    if not sql or len(sql) > 16000:
        return []
    query, = parse_sql(sql, payload["dialect"])
    patterns = []
    for scope in traverse_scope(query.copy()):
        select = scope.expression
        if not isinstance(select, exp.Select):
            continue
        sources = scope.selected_sources
        names = {
            alias: [part.name for part in table.parts]
            for alias, (_, table) in sources.items()
            if isinstance(table, exp.Table) and isinstance(table.this, exp.Identifier)
        }
        if not names or len(names) > 6:
            continue

        def field(node):
            if not isinstance(node, exp.Column) or not isinstance(node.this, exp.Identifier):
                return None
            alias = node.table or (next(iter(sources)) if len(sources) == 1 else None)
            return [*names[alias], node.name] if alias in names else None

        joins = []
        for join in select.args.get("joins") or []:
            on = join.args.get("on")
            if on is None:
                continue
            predicates = list(on.flatten()) if isinstance(on, exp.And) else [on]
            pairs = []
            for predicate in predicates:
                if not isinstance(predicate, exp.EQ):
                    break
                left, right = field(predicate.this), field(predicate.expression)
                if not left or not right or left[:-1] == right[:-1]:
                    break
                pairs.append([left, right])
            else:
                if 1 <= len(pairs) <= 8:
                    joins.append(pairs)
        pattern = {"tables": list(names.values())}
        if joins:
            pattern["join_equalities"] = joins
        group = select.args.get("group")
        if group and group.expressions:
            columns = [field(node) for node in group.expressions]
            if all(columns):
                pattern["grouped_by"] = columns
        if select.args.get("where") or select.args.get("having") or select.args.get("qualify"):
            pattern["filtered"] = True
        patterns.append(pattern)
    return patterns


def _mentioned(pattern, request):
    """Match complete identifiers, including names embedded in a Han sentence."""
    names = {parts[-1] for parts in pattern["tables"]}
    names.update(col[-1] for col in pattern.get("grouped_by", ()))
    for group in pattern.get("join_equalities", ()):
        names.update(col[-1] for pair in group for col in pair)
    for side in ("left", "right"):
        key = pattern.get("key_profile", {}).get(side)
        if key:
            names.update(key["columns"])
    return any(re.search(r"(?<![a-z0-9_])" + re.escape(fold(name)) + r"(?![a-z0-9_])", request)
               for name in names if name)


class QueryContext:
    id = "dbfox.data.query_patterns"

    def __init__(self, store: DataStateStore):
        self.store = store

    def _profile(self, ref, source, result):
        # A result view is a re-execution reference. It has no historical row
        # values. Retain the ordered hypothesis, never infer a successful join.
        profile = CatalogProfile.model_validate(source["keyProfile"])
        if (profile.top_k is not None or not ref.version or source.get("source")
                or result.get("datasourceGeneration") != ref.version or not result.get("executedAt")
                or result.get("backend") != "sql_reexecution"
                or query_fingerprint(ref, source["safeSql"], source.get("parameters")) != result["queryFingerprint"]):
            return []
        with self.store._connect() as connection:
            if current_catalog_revision(connection, ref.id, ref.version) != profile.catalog_revision:
                return []
        keys = [key for key in (profile.left, profile.right) if key]
        return [{"tables": [[key.table] for key in keys],
                 "key_profile": profile.model_dump(mode="json", by_alias=True, exclude_none=True)}]

    def build(self, input):
        sql = {a.artifact_id: a for a in input.recent_artifacts
               if a.artifact_type == SQL_ARTIFACT_TYPE and a.run_status == "completed"}
        active = {r for r in input.resource_refs if r.kind == DATABASE_RESOURCE_KIND}
        request = fold(input.current_request)
        relevant, recent = [], []
        seen = set()
        for result in input.recent_artifacts:
            if result.artifact_type != RESULT_VIEW_ARTIFACT_TYPE or result.run_status != "completed":
                continue
            source = sql.get(result.payload.get("sourceSqlArtifactId"))
            if (not source or len(result.resource_refs) != 1 or result.resource_refs != source.resource_refs
                    or not source.payload.get("queryFingerprint")
                    or source.payload["queryFingerprint"] != result.payload.get("queryFingerprint")):
                continue
            ref, = result.resource_refs
            if ref.kind != DATABASE_RESOURCE_KIND or (active and ref not in active):
                continue
            try:
                if source.payload.get("keyProfile") is not None:
                    patterns = self._profile(ref, source.payload, result.payload)
                else:
                    patterns = _patterns(source.payload)
            except (SqlglotError, ValueError, KeyError, RecursionError, sqlite3.Error):
                continue
            matching = [p for p in patterns if _mentioned(p, request)]
            patterns = matching or patterns
            key = (ref, json_dumps(patterns))
            if not patterns or key in seen:
                continue
            entry = {"database_id": ref.id, "resource_version": ref.version, "scopes": patterns,
                     "result_artifact_id": result.artifact_id, "executed_at": result.payload.get("executedAt")}
            seen.add(key)
            (relevant if matching else recent).append(entry)
        leads = []
        # Preserve recency within a tier. A follow-up with no literal object
        # names still gets the most recent structures.
        for entry in relevant or recent:
            if len(json_dumps([*leads, entry])) > 2200:
                continue
            leads.append(entry)
            if len(leads) == 3:
                break
        if not leads:
            return ()
        return (ContextFragment(source_id=self.id, source_version="2", lane="evidence",
            content=json_dumps({"historical_query_patterns": leads,
                "limits": "Partial structure only. Prior execution does not establish valid joins or current "
                          "values. key_profile records keys tested, not outcomes. Filters and expressions "
                          "omitted. Inspect current sources and revalidate."})),)
