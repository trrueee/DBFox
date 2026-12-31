"""Reconstruct bounded leads from executed queries without persisting a second history."""
from __future__ import annotations

import re
import sqlite3

from dbfox_dlc_api import ArtifactRelationType, ContextFragment, ToolInputError, json_dumps
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.scope import traverse_scope

from .artifact_contracts import CatalogProfile, RESULT_VIEW_ARTIFACT_TYPE, SQL_ARTIFACT_TYPE
from .catalog_index import fold
from .query_identity import query_fingerprint
from .resource_kind import DATABASE_RESOURCE_KIND
from .sql.parser import parse_sql
from .store import DataStateStore, current_catalog_revision


def _analysis_roles(select, field):
    """Retain operator shape and physical operands, never values or projection aliases."""
    roles = []

    def add(role, expr):
        if expr.find(exp.Select, exp.Window) is not None:
            return
        columns = [field(c) for c in expr.find_all(exp.Column)]
        if not all(columns):
            return
        # SQLGlot node kinds are grammar, not arbitrary function or literal text.
        # Preserve repeated operands, CASE, DISTINCT, FILTER and arithmetic.
        shape = [node.key for node in expr.walk() if not isinstance(node, exp.Identifier)]
        roles.append({"role": role, "operators": shape, "columns": columns})

    for projection in select.expressions:
        value = projection.unalias()
        if value.find(exp.AggFunc) is not None:
            add("measure", value)
    for clause in ("where", "having", "qualify"):
        if predicate := select.args.get(clause):
            add(clause, predicate.this)
    return roles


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
            else:
                pattern["unresolved_group"] = True
        if select.args.get("where") or select.args.get("having") or select.args.get("qualify"):
            pattern["filtered"] = True
        if roles := _analysis_roles(select, field):
            pattern["roles"] = roles
        patterns.append(pattern)
    return patterns


def _mentioned(pattern, request):
    """Match complete identifiers, including names embedded in a Han sentence."""
    names = {parts[-1] for parts in pattern["tables"]}
    names.update(col[-1] for col in pattern.get("grouped_by", ()))
    names.update(col[-1] for role in pattern.get("roles", ()) for col in role["columns"])
    for group in pattern.get("join_equalities", ()):
        names.update(col[-1] for pair in group for col in pair)
    for side in ("left", "right"):
        key = pattern.get("key_profile", {}).get(side)
        if key:
            names.update(key["columns"])
    return any(re.search(r"(?<![a-z0-9_])" + re.escape(fold(name)) + r"(?![a-z0-9_])", request)
               for name in names if name)


def _executed_patterns(ref, sql, result):
    if (not ref.version or sql.get("source") or result.get("source") or sql.get("keyProfile")
            or result.get("datasourceGeneration") != ref.version or not result.get("executedAt")
            or result.get("backend") != "sql_reexecution" or result.get("evidenceKind") != "query_result"
            or not sql.get("safeSql") or sql.get("queryFingerprint") != result.get("queryFingerprint")
            or query_fingerprint(ref, sql["safeSql"], sql.get("parameters")) != result.get("queryFingerprint")):
        return []
    try:
        return _patterns(sql)
    except (SqlglotError, ValueError, KeyError, RecursionError):
        return []


def resolved_inputs(db, database_id, pattern):
    """Resolve direct input fields even when the complete operation is unsuitable for reuse."""
    tables = {}
    for parts in pattern["tables"]:
        if len(parts) not in (1, 2):
            return None
        rows = db.execute("""SELECT id, schema_name, table_name FROM catalog_tables
            WHERE database_resource_id=? AND table_name=? AND (? OR schema_name=?) LIMIT 2""",
            (database_id, parts[-1], len(parts) == 1, parts[0])).fetchall()
        if len(rows) != 1 or tuple(parts) in tables:
            return None
        tables[tuple(parts)] = rows[0]

    def field(col):
        table = tables[tuple(col[:-1])]
        if not db.execute("SELECT 1 FROM catalog_columns WHERE table_id=? AND column_name=?",
                          (table["id"], col[-1])).fetchone():
            raise ValueError("Column not in inventory")
        return [table["schema_name"], table["table_name"], col[-1]]

    try:
        groups = [field(col) for col in pattern.get("grouped_by", [])]
        joins = [[[field(a), field(b)] for a, b in group] for group in pattern.get("join_equalities", [])]
        roles = [dict(role, columns=[field(c) for c in role["columns"]]) for role in pattern.get("roles", ())]
    except (KeyError, ValueError):
        return None
    return {"tables": [[t["schema_name"], t["table_name"]] for t in tables.values()],
            "grouped_by": groups, "join_equalities": joins, "filtered": bool(pattern.get("filtered")),
            "roles": roles}


def _catalog_pattern(db, database_id, pattern):
    if pattern.get("unresolved_group"):
        # A derived grain is not an ungrouped population total.
        return None
    scope = resolved_inputs(db, database_id, pattern)
    if not scope or not (scope["grouped_by"] or scope["join_equalities"]
                         or any(r["role"] == "measure" for r in scope["roles"])):
        return None
    if len(json_dumps(scope).encode()) <= 1400:
        return scope
    return None


def result_structure(db, context, ref, table_id, result_id, requested):
    """Only a tool with a live, run-scoped artifact loader may attach a durable pattern."""
    try:
        result = context.artifact(result_id)
        if result.type != RESULT_VIEW_ARTIFACT_TYPE or result.resource_refs != (ref,):
            raise ToolInputError("Select an executed result from this source.")
        sql = context.artifact(result.payload["sourceSqlArtifactId"])
    except (RuntimeError, KeyError) as exc:
        raise ToolInputError("Query or result unavailable in this run.") from exc
    if (sql.type != SQL_ARTIFACT_TYPE or sql.resource_refs != (ref,) or sql.session_id != result.session_id
            or not any(edge.relation == ArtifactRelationType.DERIVED_FROM and edge.artifact_id == sql.id
                       for edge in result.relations)):
        raise ToolInputError("Result is not bound to this query and source.")
    row = db.execute("SELECT schema_name,table_name FROM catalog_tables WHERE id=? AND database_resource_id=?",
                     (table_id, ref.id)).fetchone()
    if not row or list(row) not in requested["tables"]:
        raise ToolInputError("Select a table from this query structure.")
    for pattern in _executed_patterns(ref, sql.payload, result.payload):
        scope = _catalog_pattern(db, ref.id, pattern)
        if scope and dict(scope, query_fingerprint=result.payload["queryFingerprint"]) == requested:
            return
    raise ToolInputError("No matching query structure. Omit result_artifact_id for a narrative note.")


def learning_candidates(db, input, refs):
    """Propose structures during exploration, without writing from a read-only query or checkpoint."""
    sources = {a.artifact_id: a for a in input.recent_artifacts if a.artifact_type == SQL_ARTIFACT_TYPE
               and a.run_status in ("running", "completed")}
    proposals = {}
    counted = set()
    for result in input.recent_artifacts:
        if (result.artifact_type != RESULT_VIEW_ARTIFACT_TYPE or result.run_status not in ("running", "completed")
                or len(result.resource_refs) != 1 or result.resource_refs[0] not in refs):
            continue
        source = sources.get(result.payload.get("sourceSqlArtifactId"))
        if not source or source.resource_refs != result.resource_refs:
            continue
        ref, = result.resource_refs
        for pattern in _executed_patterns(ref, source.payload, result.payload):
            if not (pattern.get("grouped_by") or pattern.get("join_equalities") or pattern.get("roles")):
                continue
            scope = _catalog_pattern(db, ref.id, pattern)
            if not scope:
                continue
            # Structural roles omit literals and parameter values. Only count the
            # same validated input as repeated work, including across sessions.
            scope["query_fingerprint"] = result.payload["queryFingerprint"]
            # Repeated scopes in one UNION do not count as independent executions.
            key = ref, json_dumps(scope)
            if (key, result.artifact_id) in counted:
                continue
            counted.add((key, result.artifact_id))
            entry = proposals.setdefault(key, dict(
                database_id=ref.id, resource_version=ref.version, structure=scope,
                result_artifact_id=result.artifact_id, executions=0, current=False))
            entry["executions"] += 1
            if result.run_status == "running" and not entry["current"]:
                entry.update(current=True, result_artifact_id=result.artifact_id)
    return [p for p in proposals.values() if p["current"] or p["executions"] > 1]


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
            if ref not in active:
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
        return (ContextFragment(source_id=self.id, source_version="3", lane="evidence",
            content=json_dumps({"historical_query_patterns": leads,
                "limits": "Partial structure only. Prior execution does not establish valid joins or current "
                          "values. key_profile records keys tested, not outcomes. Roles show operators and "
                          "direct operands only. Literals and parameters omitted. Recheck populations and units."})),)
