"""Human-reviewed catalog knowledge in the existing Data store.

Only project management operations mutate state. The model sees scoped hints
and can inspect confirmed definitions, not draft text or mutation handles.
"""
from __future__ import annotations

from datetime import UTC, date, datetime
from hashlib import sha256
import json
import re
import sqlite3
from typing import Annotated, Literal
import unicodedata

from pydantic import BaseModel, ConfigDict, Field, model_validator

from dbfox_dlc_api import DlcOperationError, DlcOperationSpec

from .catalog_pack import vocabulary


def initialize(db: sqlite3.Connection) -> None:
    # Additive, like published_window_settings. Refresh removes search keys
    # with the owning table, never recycles authorization for the same name.
    db.execute("""
        CREATE TABLE IF NOT EXISTS catalog_claims_v1 (
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            database_id TEXT NOT NULL REFERENCES database_resources(id) ON DELETE CASCADE,
            source_version TEXT NOT NULL, catalog_revision INTEGER NOT NULL,
            table_id TEXT NOT NULL, term TEXT NOT NULL, revision INTEGER NOT NULL,
            status TEXT NOT NULL, recorded_at TEXT NOT NULL, body TEXT NOT NULL,
            UNIQUE(database_id,source_version,catalog_revision,table_id,term,revision)
        )""")
    db.execute("""
        CREATE TABLE IF NOT EXISTS catalog_terms_v1 (
            table_id TEXT NOT NULL REFERENCES catalog_tables(id) ON DELETE CASCADE,
            seq INTEGER NOT NULL REFERENCES catalog_claims_v1(seq) ON DELETE CASCADE,
            alias TEXT NOT NULL, expires TEXT NOT NULL,
            PRIMARY KEY(table_id,seq,alias)
        )""")
    db.execute("""
        CREATE TABLE IF NOT EXISTS catalog_claim_bindings_v1 (
            seq INTEGER PRIMARY KEY REFERENCES catalog_claims_v1(seq) ON DELETE CASCADE,
            shape_sha256 TEXT NOT NULL,
            carried_from INTEGER REFERENCES catalog_claims_v1(seq) ON DELETE SET NULL
        )""")
    needs_backfill = db.execute("""
        SELECT 1 FROM sqlite_master WHERE type='table' AND name='catalog_phrase_terms_v1'
    """).fetchone() is None
    db.execute("""
        CREATE TABLE IF NOT EXISTS catalog_phrase_terms_v1 (
            table_id TEXT NOT NULL,
            seq INTEGER NOT NULL,
            alias TEXT NOT NULL,
            PRIMARY KEY(table_id,seq,alias),
            FOREIGN KEY(table_id,seq,alias) REFERENCES catalog_terms_v1(table_id,seq,alias) ON DELETE CASCADE
        )""")
    db.execute("CREATE INDEX IF NOT EXISTS ix_claim_alias ON catalog_terms_v1(alias,table_id)")
    db.execute("CREATE INDEX IF NOT EXISTS ix_claim_clock ON catalog_claims_v1(database_id,seq)")
    if needs_backfill:
        old = db.execute("""
            SELECT DISTINCT c.seq, c.table_id, c.term, c.body
            FROM catalog_claims_v1 c JOIN catalog_terms_v1 a ON a.seq=c.seq
            WHERE c.status='confirmed'
        """)
        for seq, table_id, term, body in old:
            try:
                aliases = json.loads(body)["aliases"]
                if not isinstance(aliases, list) or any(not isinstance(a, str) for a in aliases):
                    continue
            except (ValueError, TypeError, KeyError):
                continue
            db.executemany("""
                INSERT OR IGNORE INTO catalog_phrase_terms_v1(table_id,seq,alias)
                SELECT table_id,seq,alias FROM catalog_terms_v1 WHERE (table_id,seq,alias)=(?,?,?)
            """, [(table_id, seq, a) for a in {_fold(t) for t in (term, *aliases)}])


def clock(db, database_id):
    return db.execute("SELECT max(seq) FROM catalog_claims_v1 WHERE database_id=?",
                      (database_id,)).fetchone()[0]


def search_clock(db, database_id):
    revision = clock(db, database_id)
    notes = db.execute("SELECT max(seq) FROM catalog_notes_v1 WHERE database_id=?", (database_id,)).fetchone()[0]
    return (revision, _today() if revision or notes else None, notes)


def _fold(text):
    return unicodedata.normalize("NFKC", text).strip().casefold()


def _today():
    return datetime.now(UTC).date().isoformat()


Word = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[^\x00-\x1f]+$")]
Note = Annotated[str, Field(min_length=1, max_length=160, pattern=r"^[^\x00-\x1f]+$")]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class MeasureRule(_Model):
    method: Literal["sum_in_window", "sum_at_as_of", "distinct_in_window", "recompute_ratio", "not_additive"]
    numerator_role: Word | None = None
    denominator_role: Word | None = None

    @model_validator(mode="after")
    def ratio_arguments(self):
        arguments = self.numerator_role is not None or self.denominator_role is not None
        if self.method == "recompute_ratio":
            if not (self.numerator_role and self.denominator_role
                    and self.numerator_role != self.denominator_role):
                raise ValueError("A ratio requires distinct numerator and denominator roles.")
        elif arguments:
            raise ValueError("Only ratio rules take numerator and denominator roles.")
        return self


class AnalysisContract(_Model):
    grain_kind: Literal["event", "snapshot", "interval", "entity"]
    time_role: Word | None = None
    grouping_roles: list[Word] = Field(default_factory=list, max_length=8)
    required_partitions: list[Word] = Field(default_factory=list, max_length=5)
    measures: dict[Word, MeasureRule] = Field(default_factory=dict, max_length=8)

    @model_validator(mode="after")
    def valid_grain(self):
        if ((self.grain_kind != "entity" and not self.time_role)
                or len(set(self.grouping_roles)) != len(self.grouping_roles)
                or len(set(self.required_partitions)) != len(self.required_partitions)
                or not set(self.required_partitions) <= set(self.grouping_roles)):
            raise ValueError("A temporal grain requires a time role; required partitions must be unique grouping roles.")
        for rule in self.measures.values():
            if (rule.method == "sum_at_as_of" and self.grain_kind != "snapshot"
                    or rule.method in {"sum_in_window", "distinct_in_window"}
                    and self.grain_kind not in {"event", "interval"}):
                raise ValueError("The aggregation rule is inconsistent with the declared grain.")
        return self

    def uses_only(self, roles):
        members = set(self.grouping_roles) | set(self.measures)
        if self.time_role:
            members.add(self.time_role)
        for measure, rule in self.measures.items():
            if rule.method == "recompute_ratio":
                derived = {rule.numerator_role, rule.denominator_role}
                if measure in derived or derived.intersection(
                    k for k, v in self.measures.items() if v.method == "recompute_ratio"
                ):
                    return False
                members |= derived
        return members <= roles


def _known_entity(entity: str) -> bool:
    # Keep the packaged dictionary closed. A reviewer can explicitly define a project-local term.
    return bool(re.fullmatch(r"project:[\w.-]+", entity)) or entity in vocabulary()["entities"]


class Definition(_Model):
    entity: Word = Field(description="Packaged entity or project:<local entity> for other domains.")
    aliases: list[Word] = Field(default_factory=list, max_length=6)
    grain: Note
    meaning: Note
    fields: dict[Word, Word] = Field(min_length=1, max_length=10)
    keys: list[Word] = Field(min_length=1, max_length=5)
    applies_when: Note
    time_basis: Note
    unit: Word
    source_id: Word = Field(pattern=r"^[\w.:-]+$")
    expires_on: date | None = None  # UTC exclusive. Applicability is a separate business condition.
    analysis: AnalysisContract | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def check(self):
        if (not _known_entity(self.entity) or len(set(self.keys)) != len(self.keys)
                or not set(self.keys) <= set(self.fields.values())):
            raise ValueError("Unknown entity, duplicate key, or key outside mapped columns.")
        if self.analysis and not self.analysis.uses_only(set(self.fields)):
            raise ValueError("Analysis roles must reference mapped fields; ratios cannot depend on ratios.")
        return self


class _Scope(_Model):
    database_id: str = Field(min_length=1, max_length=256)
    resource_version: str = Field(pattern=r"^\d+:\d+$", max_length=40)
    catalog_revision: int = Field(ge=1, le=2**63-1, strict=True)
    table_id: str = Field(pattern=r"^catalog_table_[0-9a-f]{32}$")


class Review(_Scope):
    term: Word
    action: Literal["propose", "confirm", "withdraw"]
    expected_revision: int = Field(ge=0, le=2**63-2, strict=True)
    definition: Definition | None = None
    share_with_agent: bool = Field(default=False, strict=True)

    @model_validator(mode="after")
    def transition(self):
        if ((self.action == "propose") != (self.definition is not None)
                or (self.action == "confirm") != self.share_with_agent):
            raise ValueError("Only proposals supply text; confirmation must explicitly share it.")
        return self


class Read(_Scope):
    term: Word | None = None
    before_sequence: int | None = Field(default=None, ge=1, le=2**63-1, strict=True)
    previous_catalog_revision: int | None = Field(default=None, ge=1, le=2**63-1, strict=True)


class CarryForward(_Scope):
    term: Word
    previous_catalog_revision: int = Field(ge=1, le=2**63-1, strict=True)
    previous_revision: int = Field(ge=1, le=2**63-2, strict=True)


class Event(_Model):
    sequence: int
    revision: int
    term: str
    status: Literal["candidate", "confirmed", "withdrawn"]
    recorded_at: str
    definition: Definition
    active: bool
    carried_from_sequence: int | None = None


class History(_Scope):
    events: list[Event]
    next_before_sequence: int | None = None
    previous_catalog_revision: int | None = None
    earlier_catalog_revisions: list[int] = Field(default_factory=list)


class PortfolioInput(_Model):
    entities: list[Word] = Field(default_factory=list, max_length=11)
    require_contract: bool = Field(default=False, strict=True)
    before_sequence: int | None = Field(default=None, ge=1, le=2**63 - 1, strict=True)
    limit: int = Field(default=15, ge=1, le=20, strict=True)

    @model_validator(mode="after")
    def known_entities(self):
        if not all(map(_known_entity, self.entities)):
            raise ValueError("Unknown catalog entity filter.")
        return self


class PortfolioItem(_Scope):
    database_label: str
    schema_name: str
    table_name: str
    event: Event


class Portfolio(_Model):
    items: list[PortfolioItem]
    next_before_sequence: int | None = None
    kind: Literal["project_reviewed_metadata_not_query_evidence"] = "project_reviewed_metadata_not_query_evidence"


def _error():
    return DlcOperationError(code="CATALOG_KNOWLEDGE_CONFLICT",
                             message="目录、字段或口径版本已变更，或未获授权。请刷新后核对。", status_code=409)


def _scope(db, target, project):
    row = db.execute("""
        SELECT 1 FROM catalog_tables t
        JOIN database_resources d ON d.id=t.database_resource_id
        JOIN connection_profiles p ON p.id=d.connection_profile_id
        WHERE t.id=? AND d.id=? AND p.project_id=? AND d.catalog_revision=?
          AND d.status='active' AND p.status='active' AND d.catalog_source_version=?
          AND d.catalog_source_version=(p.connection_generation || ':' || d.resource_generation)
    """, (target.table_id, target.database_id, project, target.catalog_revision, target.resource_version)).fetchone()
    if not row:
        raise _error()
    return (target.database_id, target.resource_version, target.catalog_revision, target.table_id)


def _event(row, active, carried_from=None):
    return Event(sequence=row["seq"], revision=row["revision"], term=row["term"],
                 status=row["status"], recorded_at=row["recorded_at"],
                 definition=Definition.model_validate_json(row["body"]), active=active,
                 carried_from_sequence=carried_from)


_MATCH = "database_id=? AND source_version=? AND catalog_revision=? AND table_id=?"


def _shape_digest(db: sqlite3.Connection, table_id: str) -> str:
    # Comments, row estimates, and source contents can change independently of
    # schema shape. A shape match only permits human re-review, never auto-share.
    table = db.execute("SELECT object_type FROM catalog_tables WHERE id=?", (table_id,)).fetchone()
    columns = db.execute("""SELECT column_name,data_type,column_type,is_nullable,is_primary_key,
        is_foreign_key FROM catalog_columns WHERE table_id=? ORDER BY ordinal_position,column_name""", (table_id,))
    # Reflection order may change. Hash whole constraints, preserving repeated
    # pairs shared by two roles. A legacy ungrouped inventory cannot certify
    # that a later grouped inventory has the same shape.
    groups: dict[int | None, list[tuple]] = {}
    for row in db.execute("""SELECT constraint_index,column_name,referenced_schema,
            referenced_table,referenced_column FROM catalog_foreign_keys WHERE table_id=?""", (table_id,)):
        groups.setdefault(row[0], []).append(tuple(row[1:]))
    foreign = sorted((index is None, sorted(pairs)) for index, pairs in groups.items())
    payload = (table[0], [tuple(row) for row in columns], foreign)
    return sha256(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def _review(db, target: Review, project, *, carried_from=None):
    scope = _scope(db, target, project)
    term = _fold(target.term)
    if not 0 < len(term) <= 64:
        raise _error()
    previous = db.execute(f"SELECT * FROM catalog_claims_v1 WHERE {_MATCH} AND term=? "
                          "ORDER BY revision DESC LIMIT 1", (*scope, term)).fetchone()
    if (previous["revision"] if previous else 0) != target.expected_revision:
        raise _error()
    if target.action == "propose":
        body = target.definition
        status = "candidate"
    else:
        if not previous or previous["status"] == "withdrawn":
            raise _error()
        if target.action == "confirm" and previous["status"] != "candidate":
            raise _error()
        body = Definition.model_validate_json(previous["body"])
        status = "confirmed" if target.action == "confirm" else "withdrawn"
    assert body is not None  # Enforced by Review.transition for proposals.
    expires = body.expires_on.isoformat() if body.expires_on else "9999-12-31"
    if status != "withdrawn":
        columns = {r[0] for r in db.execute(
            "SELECT column_name FROM catalog_columns WHERE table_id=?", (target.table_id,))}
        if not set(body.fields.values()) <= columns or expires <= _today():
            raise _error()
    if previous:
        # A conflicting correction removes old search hints immediately.
        db.execute("DELETE FROM catalog_terms_v1 WHERE table_id=? AND seq=?",
                   (target.table_id, previous["seq"]))
    seq = db.execute("""
        INSERT INTO catalog_claims_v1
        (database_id,source_version,catalog_revision,table_id,term,revision,status,recorded_at,body)
        VALUES (?,?,?,?,?,?,?,?,?)
        """, (*scope, term, target.expected_revision + 1, status,
              datetime.now(UTC).isoformat(), body.model_dump_json())).lastrowid
    if previous and target.action != "propose":
        binding = db.execute("SELECT carried_from FROM catalog_claim_bindings_v1 WHERE seq=?",
                             (previous["seq"],)).fetchone()
        carried_from = binding[0] if binding else None
    db.execute("INSERT INTO catalog_claim_bindings_v1(seq,shape_sha256,carried_from) VALUES(?,?,?)",
               (seq, _shape_digest(db, target.table_id), carried_from))
    if status == "confirmed":
        aliases = ([body.entity.removeprefix("project:")] if body.entity.startswith("project:")
                   else vocabulary()["entities"][body.entity]["aliases"])
        terms = {term, body.entity, *aliases, *body.fields, *body.aliases}
        db.executemany("INSERT INTO catalog_terms_v1 (table_id,seq,alias,expires) VALUES (?,?,?,?)",
                       [(target.table_id, seq, a, expires) for a in sorted({_fold(t) for t in terms})])
        db.executemany("INSERT INTO catalog_phrase_terms_v1 (table_id,seq,alias) VALUES (?,?,?)",
                       [(target.table_id, seq, a) for a in sorted({_fold(t) for t in (term, *body.aliases)})])
    return _event(db.execute("SELECT * FROM catalog_claims_v1 WHERE seq=?", (seq,)).fetchone(),
                  status == "confirmed", carried_from)


def operations(store):
    def review(request, context):
        with store._connect() as db, db:
            db.execute("BEGIN IMMEDIATE")
            return _review(db, request, context.project_id)

    def carry(request, context):
        with store._connect() as db, db:
            db.execute("BEGIN IMMEDIATE")
            scope = _scope(db, request, context.project_id)
            old = request.previous_catalog_revision
            if old >= request.catalog_revision:
                raise _error()
            old_scope = (*scope[:2], old, scope[3])
            term = _fold(request.term)
            previous = db.execute(f"""
                SELECT c.*, b.shape_sha256 FROM catalog_claims_v1 c
                LEFT JOIN catalog_claim_bindings_v1 b ON c.seq=b.seq
                WHERE {_MATCH} AND term=? ORDER BY revision DESC LIMIT 1
            """, (*old_scope, term)).fetchone()
            if (not previous or previous["status"] != "confirmed"
                    or previous["revision"] != request.previous_revision
                    or previous["shape_sha256"] != _shape_digest(db, request.table_id)):
                raise _error()
            # Withdrawals and active proposals in later catalog revisions cannot
            # be evaded by cherry-picking an earlier historical confirmation.
            later = db.execute("""
                SELECT 1 FROM catalog_claims_v1 WHERE database_id=? AND source_version=?
                AND catalog_revision>? AND table_id=? AND term=? LIMIT 1
            """, (*old_scope, term)).fetchone()
            if later:
                raise _error()
            proposal = Review(**request.model_dump(exclude={"previous_catalog_revision", "previous_revision"}),
                              action="propose", expected_revision=0,
                              definition=Definition.model_validate_json(previous["body"]))
            return _review(db, proposal, context.project_id, carried_from=previous["seq"])

    def read(request, context):
        with store._connect() as db:
            db.execute("BEGIN")
            scope = _scope(db, request, context.project_id)
            if request.previous_catalog_revision is not None:
                if request.previous_catalog_revision >= request.catalog_revision:
                    raise _error()
                scope = (*scope[:2], request.previous_catalog_revision, scope[3])
            term = _fold(request.term) if request.term else None
            rows = db.execute(f"""
                SELECT c.*, (SELECT carried_from FROM catalog_claim_bindings_v1 b WHERE b.seq=c.seq) AS carried_from,
                EXISTS(SELECT 1 FROM catalog_terms_v1 a
                    WHERE a.table_id=c.table_id AND a.seq=c.seq AND a.expires>?) AS active
                FROM catalog_claims_v1 c WHERE {_MATCH}
                AND (? IS NULL OR term=?) AND (? IS NULL OR seq<?)
                ORDER BY seq DESC LIMIT 21""", (_today(), *scope, term, term,
                                                 request.before_sequence, request.before_sequence)).fetchall()
            earlier = [r[0] for r in db.execute("""
                SELECT DISTINCT catalog_revision FROM catalog_claims_v1
                WHERE database_id=? AND source_version=? AND catalog_revision<? AND table_id=?
                ORDER BY catalog_revision DESC LIMIT 20
            """, (request.database_id, request.resource_version, request.catalog_revision, request.table_id))]
            return History(**request.model_dump(exclude={"term", "before_sequence"}),
                           earlier_catalog_revisions=earlier,
                           events=[_event(r, request.previous_catalog_revision is None and bool(r["active"]),
                                          r["carried_from"]) for r in rows[:20]],
                           next_before_sequence=rows[19]["seq"] if len(rows) > 20 else None)

    def portfolio(request, context):
        # Catalog data only. The scoped Agent tool continues to inspect authorized
        # sources individually and revalidate live shape before using this metadata.
        with store._connect() as db, db:
            db.execute("BEGIN")
            selected = json.dumps(sorted(set(request.entities)))
            items = db.execute("""
                SELECT c.*, t.schema_name, t.table_name, d.display_name
                FROM catalog_claims_v1 c
                JOIN catalog_tables t ON t.id=c.table_id AND t.database_resource_id=c.database_id
                JOIN database_resources d ON d.id=c.database_id
                JOIN connection_profiles p ON p.id=d.connection_profile_id
                WHERE p.project_id=? AND p.status='active' AND d.status='active'
                AND c.source_version=d.catalog_source_version
                AND c.source_version=(p.connection_generation || ':' || d.resource_generation)
                AND c.catalog_revision=d.catalog_revision AND c.status='confirmed'
                AND (?=0 OR json_type(c.body,'$.analysis')='object')
                AND (? IS NULL OR c.seq<?)
                AND (?='[]' OR json_extract(c.body,'$.entity') IN (SELECT value FROM json_each(?)))
                AND EXISTS (SELECT 1 FROM catalog_terms_v1 a
                    WHERE a.table_id=c.table_id AND a.seq=c.seq AND a.expires>?)
                ORDER BY c.seq DESC LIMIT ?
            """, (context.project_id, request.require_contract, request.before_sequence,
                  request.before_sequence, selected, selected, _today(), request.limit + 1)).fetchall()
            return Portfolio(items=[PortfolioItem(
                database_id=row["database_id"], resource_version=row["source_version"],
                catalog_revision=row["catalog_revision"], table_id=row["table_id"],
                database_label=row["display_name"], schema_name=row["schema_name"],
                table_name=row["table_name"], event=_event(row, True),
            ) for row in items[:request.limit]],
                next_before_sequence=(items[request.limit - 1]["seq"] if len(items) > request.limit else None))

    return (
        DlcOperationSpec(name="catalog.review", input_model=Review, output_model=Event,
                         handler=review, scope="project"),
        DlcOperationSpec(name="catalog.carry_forward", input_model=CarryForward, output_model=Event,
                         handler=carry, scope="project"),
        DlcOperationSpec(name="catalog.knowledge", input_model=Read, output_model=History,
                         handler=read, scope="project"),
        DlcOperationSpec(name="catalog.domain_portfolio", input_model=PortfolioInput, output_model=Portfolio,
                         handler=portfolio, scope="project"),
    )


_HAN = re.compile(r"[\u3400-\u9fff]+")
_WORD = re.compile(r"[a-z0-9_]+")


def _alias_spans(query):
    """Bound indexed lookups; match complete Latin words and Han substrings.

    This is an explicit dictionary matcher, not retrieval from notes or a
    semantic embedding. A shared substring is only a hint for later inspection.
    """
    text = _fold(query)[:128]
    found = {text: 2}
    for run in _HAN.findall(text):
        for offset in range(len(run)):
            for end in range(offset + 2, min(len(run), offset + 16) + 1):
                found.setdefault(run[offset:end], 1)
    for run in _WORD.findall(text):
        if len(run) >= 3:
            found.setdefault(run, 1)
    for match in re.finditer(r"[a-z0-9_]+(?: +[a-z0-9_]+){1,5}", text):
        words = match.group().split()
        for start in range(len(words)):
            for end in range(start + 2, len(words) + 1):
                found.setdefault(" ".join(words[start:end]), 1)
    return list(found.items())


def rank_with_aliases(db, database_id, query, rows, limit, alias_score, *, distinct_tables=False):
    """Confirm matches by indexed alias lookup; do not search raw definitions."""
    matches = db.execute("""
        WITH hits AS (
        SELECT t.schema_name,t.table_name,CAST(json_extract(q.value,'$[1]') AS INTEGER) AS tier,
            length(a.alias) AS hint_length, c.term, c.revision, a.alias,
            ROW_NUMBER() OVER (PARTITION BY t.id ORDER BY json_extract(q.value,'$[1]') DESC,
                length(a.alias) DESC, c.seq DESC, a.alias) AS position
        FROM json_each(?) q
        JOIN catalog_terms_v1 a ON a.alias=json_extract(q.value,'$[0]')
        JOIN catalog_claims_v1 c ON c.seq=a.seq AND c.status='confirmed'
        JOIN catalog_tables t ON t.id=a.table_id
        WHERE t.database_resource_id=? AND a.expires>?
        AND (json_extract(q.value,'$[1]')=2 OR EXISTS(
            SELECT 1 FROM catalog_phrase_terms_v1 p
            WHERE p.table_id=a.table_id AND p.seq=a.seq AND p.alias=a.alias))
        ) SELECT * FROM hits WHERE position=1
        ORDER BY tier DESC, CASE WHEN tier=2 THEN 0 ELSE min(16,hint_length) END DESC,
                 schema_name,table_name LIMIT ?
    """, (json.dumps(_alias_spans(query), ensure_ascii=False), database_id, _today(), limit)).fetchall()
    if not matches:
        return rows
    by_table = {(r["schema_name"], r["table_name"]): r for r in rows if r["type"] == "table"}
    for row in matches:
        key = (row["schema_name"], row["table_name"])
        item = by_table.get(key)
        if item is None:
            item = {"type": "table", "schema_name": key[0], "table_name": key[1],
                    "name": key[1], "column_name": None, "score": 0, "reasons": [], "matched_fields": []}
            rows.append(item)
        exact = row["tier"] == 2
        score = alias_score if exact else alias_score / 3 + min(16, row["hint_length"])
        item["score"] = max(item["score"], float(score))
        item["reasons"].append("confirmed_alias_hint" if exact else "confirmed_alias_phrase_hint")
        item["matched_fields"].append("catalog_alias")
        item["confirmed_match"] = {"term": row["term"], "revision": row["revision"], "alias": row["alias"]}
    ranked = sorted(rows, key=lambda r: (-r["score"], r["schema_name"], r["name"], r["type"], r["table_name"]))
    if distinct_tables:
        # Alias and column evidence can compete for the same physical relation.
        winners = {}
        for item in ranked:
            winners.setdefault((item["schema_name"], item["table_name"]), item)
        ranked = list(winners.values())
    return ranked[:limit]

def active_reviews(db, database_id, version, revision, table_id, term=None, *, limit=5):
    """Only terms still shared for this exact inventory may participate in discovery."""
    return db.execute(f"""
        SELECT c.* FROM catalog_claims_v1 c WHERE {_MATCH} AND status='confirmed'
        AND (? IS NULL OR c.term=?)
        AND EXISTS(SELECT 1 FROM catalog_terms_v1 a WHERE a.table_id=c.table_id
            AND a.seq=c.seq AND a.expires>?)
        ORDER BY c.seq DESC LIMIT ?
    """, (database_id, version, revision, table_id, term, _fold(term) if term else None, _today(), limit)).fetchall()


def reviewed_keys(db, database_id, version, revision, table_id):
    keys = []
    for row in active_reviews(db, database_id, version, revision, table_id):
        definition = Definition.model_validate_json(row["body"])
        roles = {role: column for role, column in definition.fields.items() if column in definition.keys}
        if len(roles) == len(definition.keys) and set(roles.values()) == set(definition.keys):
            keys.append({"entity": definition.entity, "roles": roles, "term": row["term"],
                         "revision": row["revision"], "unit": definition.unit, "time_basis": definition.time_basis,
                         "grain": definition.grain, "applies_when": definition.applies_when,
                         "analysis": definition.analysis})
    return keys


def inspected_knowledge(store, handle, revision, tables, term=None):
    """Recheck the registered shape against live inspection, never against a name alone."""
    if not revision or not tables:
        return None
    with store._connect() as db:
        db.execute("BEGIN")
        before = search_clock(db, handle.id)
        found = []
        for table in tables:
            row = db.execute("""SELECT id, object_type FROM catalog_tables
                WHERE database_resource_id=? AND schema_name=? AND table_name=?""",
                (handle.id, table.schema_name, table.name)).fetchone()
            if not row or row["object_type"] != table.type:
                continue
            scope = _Scope(database_id=handle.id, resource_version=handle.scope_version,
                           catalog_revision=revision, table_id=row["id"])
            _scope(db, scope, handle.project_id)
            entries = active_reviews(db, handle.id, handle.scope_version, revision, row["id"], term)
            if not entries:
                continue
            columns = db.execute("""SELECT column_name,data_type,is_nullable,is_primary_key
                FROM catalog_columns WHERE table_id=? ORDER BY ordinal_position""", (row["id"],))
            if [tuple(c) for c in columns] != [(c.name, c.type, c.nullable, c.primary_key) for c in table.columns]:
                continue
            for entry in entries:
                event = _event(entry, True)
                found.append({"schema": table.schema_name, "table": table.name,
                              "term": event.term, "revision": event.revision,
                              "recorded_at": event.recorded_at, "definition": event.definition.model_dump(mode="json")})
        db.commit()
        if found:
            _scope(db, scope, handle.project_id)
            if before != search_clock(db, handle.id):
                raise _error()
            return {"resource_version": handle.scope_version, "catalog_revision": revision,
                    "kind": "user_confirmed_metadata_not_query_evidence",
                    "truncated": len(found) > 4, "items": found[:4]}
    return None
