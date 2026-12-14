"""Human-reviewed catalog knowledge in the existing Data store.

Only project management operations mutate state. The model sees scoped hints
and can inspect confirmed definitions, not draft text or mutation handles.
"""
from __future__ import annotations

from datetime import UTC, date, datetime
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
    db.execute("CREATE INDEX IF NOT EXISTS ix_claim_alias ON catalog_terms_v1(alias,table_id)")
    db.execute("CREATE INDEX IF NOT EXISTS ix_claim_clock ON catalog_claims_v1(database_id,seq)")


def clock(db, database_id):
    return db.execute("SELECT max(seq) FROM catalog_claims_v1 WHERE database_id=?",
                      (database_id,)).fetchone()[0]


def _fold(text):
    return unicodedata.normalize("NFKC", text).strip().casefold()


def _today():
    return datetime.now(UTC).date().isoformat()


Word = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[^\x00-\x1f]+$")]
Note = Annotated[str, Field(min_length=1, max_length=160, pattern=r"^[^\x00-\x1f]+$")]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Definition(_Model):
    entity: Word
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

    @model_validator(mode="after")
    def check(self):
        if (self.entity not in vocabulary()["entities"] or len(set(self.keys)) != len(self.keys)
                or not set(self.keys) <= set(self.fields.values())):
            raise ValueError("Unknown entity, duplicate key, or key outside mapped columns.")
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


class Event(_Model):
    sequence: int
    revision: int
    term: str
    status: Literal["candidate", "confirmed", "withdrawn"]
    recorded_at: str
    definition: Definition
    active: bool


class History(_Scope):
    events: list[Event]
    next_before_sequence: int | None = None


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


def _event(row, active):
    return Event(sequence=row["seq"], revision=row["revision"], term=row["term"],
                 status=row["status"], recorded_at=row["recorded_at"],
                 definition=Definition.model_validate_json(row["body"]), active=active)


_MATCH = "database_id=? AND source_version=? AND catalog_revision=? AND table_id=?"


def _review(db, target: Review, project):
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
    if status == "confirmed":
        aliases = vocabulary()["entities"][body.entity]["aliases"]
        terms = {term, body.entity, *aliases, *body.fields, *body.aliases}
        db.executemany("INSERT INTO catalog_terms_v1 (table_id,seq,alias,expires) VALUES (?,?,?,?)",
                       [(target.table_id, seq, a, expires) for a in sorted({_fold(t) for t in terms})])
    return _event(db.execute("SELECT * FROM catalog_claims_v1 WHERE seq=?", (seq,)).fetchone(),
                  status == "confirmed")


def operations(store):
    def review(request, context):
        with store._connect() as db, db:
            db.execute("BEGIN IMMEDIATE")
            return _review(db, request, context.project_id)

    def read(request, context):
        with store._connect() as db:
            db.execute("BEGIN")
            scope = _scope(db, request, context.project_id)
            term = _fold(request.term) if request.term else None
            rows = db.execute(f"""
                SELECT c.*, EXISTS(SELECT 1 FROM catalog_terms_v1 a
                    WHERE a.table_id=c.table_id AND a.seq=c.seq AND a.expires>?) AS active
                FROM catalog_claims_v1 c WHERE {_MATCH}
                AND (? IS NULL OR term=?) AND (? IS NULL OR seq<?)
                ORDER BY seq DESC LIMIT 21""", (_today(), *scope, term, term,
                                                 request.before_sequence, request.before_sequence)).fetchall()
            return History(**request.model_dump(exclude={"term", "before_sequence"}),
                           events=[_event(r, bool(r["active"])) for r in rows[:20]],
                           next_before_sequence=rows[19]["seq"] if len(rows) > 20 else None)

    return (
        DlcOperationSpec(name="catalog.review", input_model=Review, output_model=Event,
                         handler=review, scope="project"),
        DlcOperationSpec(name="catalog.knowledge", input_model=Read, output_model=History,
                         handler=read, scope="project"),
    )


def rank_with_aliases(db, database_id, query, rows, limit, alias_score):
    """Exact, reviewed hints only. No definitions in the offline search index."""
    matches = db.execute("""
        SELECT DISTINCT t.schema_name,t.table_name
        FROM catalog_terms_v1 a JOIN catalog_tables t ON t.id=a.table_id
        WHERE t.database_resource_id=? AND a.alias=? AND a.expires>?
        ORDER BY t.schema_name,t.table_name LIMIT ?
    """, (database_id, _fold(query), _today(), limit)).fetchall()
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
        item["score"] = max(item["score"], float(alias_score))
        item["reasons"].append("confirmed_alias_hint")
        item["matched_fields"].append("catalog_alias")
    return sorted(rows, key=lambda r: (-r["score"], r["schema_name"], r["name"], r["type"]))[:limit]


def inspected_knowledge(store, handle, revision, tables):
    """Recheck the registered shape against live inspection, never against a name alone."""
    if not revision or not tables:
        return None
    with store._connect() as db:
        db.execute("BEGIN")
        before = clock(db, handle.id)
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
            entries = db.execute(f"""
                SELECT c.* FROM catalog_claims_v1 c WHERE {_MATCH}
                AND EXISTS(SELECT 1 FROM catalog_terms_v1 a WHERE a.table_id=c.table_id
                    AND a.seq=c.seq AND a.expires>?)
                ORDER BY c.seq DESC LIMIT 5
            """, (handle.id, handle.scope_version, revision, row["id"], _today())).fetchall()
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
            if before != clock(db, handle.id):
                raise _error()
            return {"resource_version": handle.scope_version, "catalog_revision": revision,
                    "kind": "user_confirmed_metadata_not_query_evidence",
                    "truncated": len(found) > 4, "items": found[:4]}
    return None
