"""Read-only projections of project knowledge. Never open a user database here."""
import json
import sqlite3

from dbfox_dlc_api import ContextFragment, json_dumps
from sqlglot.errors import SqlglotError

from .catalog_knowledge import (_Scope, _scope, _today, active_reviews, rank_with_aliases,
                                search_clock)
from .catalog_notes import UNSUPPORTED, rank
from .query_context import _patterns, learning_candidates, resolved_inputs
from .resource_kind import DATABASE_RESOURCE_KIND
from .store import current_catalog_revision


def table_memory(store, handle, revision, table_id, *, keys_only=False):
    target = _Scope(database_id=handle.id, resource_version=handle.scope_version,
                    catalog_revision=revision, table_id=table_id)
    with store._connect() as db:
        db.execute("BEGIN")
        scope = _scope(db, target, handle.project_id)
        items = []
        # A presentation window must not silently retire an older candidate.
        limit = -1 if keys_only else 5
        for row in active_reviews(db, *scope, limit=limit):
            definition = json.loads(row["body"])
            if keys_only:
                items.append(dict(kind="confirmed", grain_keys=definition["keys"]))
                continue
            items.append(dict(kind="confirmed", topic=row["term"], revision=row["revision"],
                              statement=definition["meaning"], applies_to=definition["applies_when"],
                              basis=definition["source_id"], recorded_at=row["recorded_at"],
                              grain_keys=definition["keys"], grain=definition["grain"],
                              unit=definition["unit"], time_basis=definition["time_basis"]))
        rows = db.execute(f"""
            SELECT n.*, {UNSUPPORTED} AS unsupported,
                   (SELECT json_extract(p.body,'$.query_structure.query_fingerprint')
                      FROM catalog_notes_v1 p WHERE p.table_id=n.table_id AND p.source_version=n.source_version
                       AND p.topic=n.topic AND p.applies=n.applies AND p.revision=n.revision-1) AS previous_input
              FROM catalog_notes_v1 n WHERE database_id=? AND source_version=?
               AND catalog_revision=? AND table_id=?
               AND EXISTS(SELECT 1 FROM catalog_note_terms_v1 a WHERE a.seq=n.seq)
               AND coalesce(json_extract(n.body,'$.revisit_on'),'9999-12-31')>?
               AND (?=0 OR json_array_length(n.body,'$.grain_keys')>0)
             ORDER BY seq DESC LIMIT ?
        """, (_today(), *scope, _today(), keys_only, limit))
        for row in rows:
            finding = json.loads(row["body"])
            if keys_only:
                if row["unsupported"]:
                    continue
                items.append(dict(kind=finding["kind"], grain_keys=finding["grain_keys"]))
                continue
            fingerprint = finding.get("query_structure", {}).get("query_fingerprint")
            items.append(dict(kind=finding["kind"], topic=row["topic"], revision=row["revision"],
                              query_input_changed=bool(fingerprint and row["previous_input"]
                                                       and fingerprint != row["previous_input"]),
                              note_id=row["seq"], premise_changed=bool(row["unsupported"]),
                              statement=finding["statement"], applies_to=row["applies"],
                              basis=finding["basis"], recorded_at=row["recorded_at"],
                              **{k: finding[k] for k in ("grain_keys", "grain", "unit", "time_basis", "depends_on") if k in finding}))
        return items


def _shared_inputs(db, database_id, version, revision, structures):
    """Look up current observations by physical operands, independently of the user's vocabulary."""
    operands = set()
    for scope in structures:
        operands.update(tuple(c) for r in scope["roles"] for c in r["columns"])
        operands.update(tuple(c) for c in scope["grouped_by"])
        operands.update(tuple(c) for group in scope["join_equalities"] for pair in group for c in pair)
    if not operands:
        return []
    rows = db.execute(f"""
        WITH hits AS (
          SELECT n.seq, t.schema_name, t.table_name, json_extract(n.body,'$.kind') AS kind,
                 json_extract(q.value,'$[2]') AS col
          FROM json_each(?) q
          JOIN catalog_tables t ON t.database_resource_id=?
            AND t.schema_name=json_extract(q.value,'$[0]') AND t.table_name=json_extract(q.value,'$[1]')
          JOIN catalog_notes_v1 n ON n.table_id=t.id AND n.database_id=t.database_resource_id
          WHERE n.source_version=? AND n.catalog_revision=?
            AND EXISTS (SELECT 1 FROM catalog_note_terms_v1 a WHERE a.seq=n.seq)
            AND coalesce(json_extract(n.body,'$.revisit_on'),'9999-12-31')>?
            AND NOT {UNSUPPORTED}
            AND (col IN (SELECT value FROM json_each(n.body,'$.columns'))
              OR col IN (SELECT value FROM json_each(n.body,'$.grain_keys')))
        )
        SELECT seq,schema_name,table_name,kind,json_group_array(col) AS shared
        FROM hits GROUP BY seq ORDER BY count(*) DESC,seq DESC LIMIT 3
    """, (json.dumps(sorted(operands)), database_id, version, revision, _today(), _today()))
    return [dict(note_id=r["seq"], schema=r["schema_name"], table=r["table_name"],
                 kind=r["kind"], shared_columns=json.loads(r["shared"])) for r in rows]


def preview_leads(store, ref, dialect, sql):
    """A successful ephemeral preview can find prior work, but cannot validate or attach a note."""
    try:
        with store._connect() as db:
            db.execute("BEGIN")
            revision = current_catalog_revision(db, ref.id, ref.version)
            if not revision or not search_clock(db, ref.id)[2]:
                return []
            patterns = _patterns({"safeSql": sql, "dialect": dialect})
            structures = filter(None, (resolved_inputs(db, ref.id, p) for p in patterns))
            return _shared_inputs(db, ref.id, ref.version, revision, structures)
    except (sqlite3.Error, SqlglotError, KeyError, ValueError, RecursionError):
        return []


def _plan(db, candidate, revision, today):
    """Choose the next review step without exposing saved prose or making a write."""
    retired = False
    related = None
    # Look up the exact physical structure, even when the user used a new business
    # term. A matching grouping is not evidence of identical metric definitions.
    current = candidate["structure"].copy()
    fingerprint = current.pop("query_fingerprint")
    rows = db.execute(f"""
        SELECT n.seq,n.catalog_revision,t.schema_name,t.table_name,{UNSUPPORTED} AS unsupported,
               json_extract(n.body,'$.revisit_on') AS due,
               json_extract(n.body,'$.query_structure') AS pattern,
               next.body IS NULL AND next.seq IS NOT NULL AS retired
        FROM json_each(?) q
        JOIN catalog_tables t ON t.database_resource_id=?
            AND t.schema_name=json_extract(q.value,'$[0]') AND t.table_name=json_extract(q.value,'$[1]')
        JOIN catalog_notes_v1 n ON n.table_id=t.id AND n.source_version=? AND n.database_id=t.database_resource_id
        LEFT JOIN catalog_notes_v1 next ON next.table_id=n.table_id AND next.source_version=n.source_version
            AND next.topic=n.topic AND next.applies=n.applies AND next.revision=n.revision+1
        WHERE json_type(n.body,'$.query_structure')='object'
          AND (next.seq IS NULL OR next.body IS NULL)
        ORDER BY coalesce(json_extract(n.body,'$.query_structure.query_fingerprint')=?,0) DESC, n.seq DESC
    """, (today, json.dumps(current["tables"]), candidate["database_id"], candidate["resource_version"], fingerprint))
    for row in rows:
        previous = json.loads(row["pattern"])
        prior_input = previous.pop("query_fingerprint", None)
        if previous != current:
            # A different measurement on the same grouping can be a useful
            # counterexample. Do not classify it as a repeat, or revive withdrawn work.
            if (related is None and candidate["current"] and not row["retired"] and not row["unsupported"]
                    and revision == row["catalog_revision"] and not (row["due"] and row["due"] <= today)
                    and all(previous.get(k) == current[k] for k in ("tables", "grouped_by", "join_equalities"))):
                differences = []
                for role in ("measure", "where", "having", "qualify"):
                    before = [r for r in previous.get("roles", []) if r["role"] == role]
                    after = [r for r in current["roles"] if r["role"] == role]
                    if before != after:
                        differences.append(role)
                if "roles" not in previous:
                    differences = ["prior_scope_incomplete"]
                if differences:
                    related = dict(note_id=row["seq"], schema=row["schema_name"], table=row["table_name"],
                                   differs_in=differences)
            continue
        if row["retired"]:
            # No unsolicited prompt to recreate a deliberately retired method.
            retired = True
            continue
        if not candidate["current"]:
            return "verify_again"
        candidate["prior"] = dict(note_id=row["seq"], schema=row["schema_name"], table=row["table_name"])
        if prior_input != fingerprint:
            candidate["query_input"] = "changed" if prior_input else "unknown"
            return "recheck"
        if row["unsupported"] or revision != row["catalog_revision"] or (row["due"] and row["due"] <= today):
            return "recheck"
        return "compare"
    if retired:
        return None
    if related:
        candidate["related"] = related
    elif candidate["current"]:
        matches = _shared_inputs(db, candidate["database_id"], candidate["resource_version"],
                                 revision, [candidate["structure"]])
        if matches:
            candidate["related_notes"] = matches
    return "consider_record" if candidate["current"] else "verify_again"


class CatalogMemory:
    id = "dbfox.data.catalog_memory"

    def __init__(self, store):
        self.store = store

    def _leads(self, db, ref, query, revision):
        rows = rank_with_aliases(db, ref.id, query, [], 6, 90)
        rows = rank(db, ref.id, ref.version, revision, query, rows, 6, True)
        leads = []
        for row in rows:
            hint = dict(database_id=ref.id, resource_version=ref.version, catalog_revision=revision,
                        schema=row["schema_name"], table=row["table_name"])
            if note := row.get("agent_note"):
                hint["agent_note"] = {k: note[k] for k in ("note_id", "topic", "kind", "matching_scopes", "revision")}
                # A business topic can look like a project filename. Carry the
                # actual catalog address, without injecting the prior answer.
                parts = [p for p in (hint["schema"], hint["table"]) if p]
                target = ".".join(parts)
                if len(target) <= 256 and all("." not in p and p == p.strip() for p in parts):
                    hint["schema_inspect"] = dict(database_id=ref.id, targets=[target],
                                                  note_id=note["note_id"], column_terms=[])
            if match := row.get("confirmed_match"):
                hint["knowledge_term"] = match["term"]
            leads.append((row["score"], hint))
        return leads

    def build(self, input):
        refs = [r for r in input.resource_refs if r.kind == DATABASE_RESOURCE_KIND and r.version]
        if not refs or not input.current_request.strip():
            return ()
        candidates = []
        active = {}
        with self.store._connect() as db:
            db.execute("BEGIN")
            for ref in refs:
                try:
                    revision = current_catalog_revision(db, ref.id, ref.version)
                except ValueError:  # Revoked or replaced resource, including session-only datasets.
                    continue
                if not revision:
                    continue
                clock = search_clock(db, ref.id)
                active[ref] = revision, clock
                if clock[0] or clock[2]:
                    rows = self._leads(db, ref, input.current_request, revision)
                    candidates.extend((index, -score, hint) for index, (score, hint) in enumerate(rows))
            proposals = []
            versions = {r.id: rev for r, (rev, _) in active.items()}
            for p in learning_candidates(db, input, active):
                p["catalog_revision"] = versions[p["database_id"]]
                p["plan"] = _plan(db, p, p["catalog_revision"], _today())
                if p["plan"]:
                    proposals.append(p)
            db.commit()
            # An inventory change or withdrawal invalidates both the leads and the plan.
            for ref, previous in active.items():
                try:
                    if previous != (current_catalog_revision(db, ref.id, ref.version), search_clock(db, ref.id)):
                        return ()
                except ValueError:
                    return ()
        # Give each source a turn before filling the remaining space with secondary matches.
        data = {"project_knowledge_leads": [], "evidence": False}
        ordered = sorted(proposals, key=lambda p: (p["current"], p["plan"] == "recheck", p["executions"]),
                         reverse=True)
        # Reserve room for a current maintenance decision even in a busy catalog.
        if (ordered and ordered[0]["current"]
                and len(json_dumps({**data, "learning_candidates": ordered[:1]})) <= 3900):
            data["learning_candidates"] = [ordered.pop(0)]
        leads = data["project_knowledge_leads"]
        for _, _, hint in sorted(candidates, key=lambda entry: entry[:2]):
            if len(json_dumps({**data, "project_knowledge_leads": [*leads, hint]})) <= 3900:
                leads.append(hint)
            if len(leads) == 6:
                break
        for proposal in ordered:
            items = [*data.get("learning_candidates", []), proposal]
            if len(json_dumps({**data, "learning_candidates": items})) <= 3900:
                data["learning_candidates"] = items
        if not leads and not data.get("learning_candidates"):
            return ()
        return (ContextFragment(source_id=self.id, source_version="5", lane="resource",
                                content=json_dumps(data)),)
