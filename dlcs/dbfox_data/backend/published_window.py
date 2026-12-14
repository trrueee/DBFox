"""Bounded date/measure views of explicitly registered, sealed SQL results.

No HTTP endpoint creates a binding, chooses a file, executes SQL or supplies rows.
A trusted local publisher installs an identity-only receipt after checking the
Job and the ordinary SQL Console Artifact chain. The DataFrame endpoint is the
single source of live values. The saved state is only a presentation choice.
"""
from __future__ import annotations

from datetime import date, timedelta
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import re
import sqlite3
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from dbfox_dlc_api import (
    Artifact, ArtifactRepresentationError, ArtifactRepresentationResult,
    DlcOperationContext, DlcOperationError, DlcOperationSpec,
)

from .connection_primitives import existing_regular_file
from .contracts import DatabaseHandle
from .inventory import InspectedTable
from .resource_kind import DATABASE_RESOURCE_KIND
from .store import DataStateStore


OPERATION = "published.window"
_ID = r"^artifact_[a-f0-9]{32}$"
Hash = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Identifier = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")]
IsoDay = Annotated[str, Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")]
_SMALL_ERRORS = (KeyError, ValueError, OSError, sqlite3.Error, TypeError, OverflowError)


def _digest(value: Any) -> str:
    text = json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return sha256(text.encode()).hexdigest()


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Measure(_Model):
    field: Identifier
    label: str = Field(min_length=1, max_length=32)
    meaning: str = Field(min_length=1, max_length=180)


class _PublishedGuide(_Model):
    """A trusted publisher's optional data dictionary, never executable instructions."""

    format: Literal["published_guide_v1"]
    status: Literal["synthetic_checked"]
    artifact_id: str = Field(pattern=_ID)
    binding_sha256: Hash
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    name: str = Field(pattern=r"^[a-z][a-z0-9-]{0,47}$")
    version: str = Field(pattern=r"^[0-9]+[.][0-9]+[.][0-9]+$", max_length=24)
    description: str = Field(min_length=1, max_length=128)
    method: str = Field(min_length=1, max_length=700)


class Selection(_Model):
    start: IsoDay
    end: IsoDay
    measure: Identifier


class Binding(_Model):
    format: Literal["published_calendar_v1"]
    job_id: str = Field(pattern=r"^job_[a-f0-9]{64}$")
    job_project: str = Field(min_length=1, max_length=128)
    asset: Identifier
    model_sha256: Hash
    inputs: dict[Identifier, Hash] = Field(min_length=1, max_length=12)
    projection_sha256: Hash
    rows_sha256: Hash
    project_id: str = Field(min_length=1, max_length=128)
    database_id: str = Field(min_length=1, max_length=128)
    resource_version: str = Field(pattern=r"^[0-9]+:[0-9]+$")
    query_fingerprint: str = Field(pattern=r"^query_[a-f0-9]{64}$")
    artifact_id: str = Field(pattern=_ID)
    artifact_version: int = Field(ge=1)
    session_id: str = Field(min_length=1, max_length=128)
    run_id: str = Field(min_length=1, max_length=128)
    sql_artifact_id: str = Field(pattern=_ID)
    day_field: Identifier
    start: IsoDay
    end: IsoDay
    offset: str = Field(pattern=r"^[+-][0-9]{2}:[0-9]{2}$")
    unit: str = Field(min_length=1, max_length=12)
    measures: list[Measure] = Field(min_length=1, max_length=6)

    def validate_window(self, choice: Selection) -> None:
        first, last = date.fromisoformat(self.start), date.fromisoformat(self.end)
        names = {m.field for m in self.measures}
        if not (0 <= (last - first).days < 366
                and first <= date.fromisoformat(choice.start) <= date.fromisoformat(choice.end) <= last
                and choice.measure in names and len(names) == len(self.measures)
                and self.day_field not in names):
            raise ValueError("Unsupported window")


class SaveWindow(_Model):
    artifact_id: str = Field(pattern=_ID)
    binding_sha256: Hash
    revision: int = Field(ge=0, le=2_147_483_646)
    selection: Selection


def _receipt(store: DataStateStore, artifact_id: str) -> Path:
    if not re.fullmatch(_ID, artifact_id):
        raise ValueError("Invalid Artifact")
    parent = store.database_path.parent / "published-windows-v1"
    path = parent / (artifact_id + ".json")
    if parent.is_symlink() or path.is_symlink():
        raise ValueError("Receipt is not local")
    return path


def _binding(store: DataStateStore, artifact_id: str) -> tuple[Binding, str]:
    path = _receipt(store, artifact_id)
    if not path.is_file() or not 1 <= path.stat().st_size <= 16_384:
        raise ValueError("Binding missing")
    record = json.loads(path.read_bytes())
    if not isinstance(record, dict) or set(record) != {"binding", "binding_sha256"}:
        raise ValueError("Unexpected binding")
    binding = Binding.model_validate(record["binding"])
    key = _digest(binding.model_dump())
    if binding.artifact_id != artifact_id or record["binding_sha256"] != key:
        raise ValueError("Binding changed")
    return binding, key


def _matched(store: DataStateStore, artifact: Artifact) -> tuple[Binding, str]:
    binding, key = _binding(store, artifact.id)
    ref, = artifact.resource_refs
    if (artifact.session_id != binding.session_id or artifact.run_id != binding.run_id
            or artifact.version != binding.artifact_version or ref.kind != DATABASE_RESOURCE_KIND
            or ref.id != binding.database_id or ref.version != binding.resource_version
            or not isinstance(artifact.payload, dict)
            or artifact.payload.get("queryFingerprint") != binding.query_fingerprint
            or artifact.payload.get("sourceSqlArtifactId") != binding.sql_artifact_id
            or artifact.payload.get("datasourceGeneration") != binding.resource_version
            or artifact.payload.get("truncated") is not False):
        raise ValueError("Result changed")
    binding.validate_window(Selection(start=binding.start, end=binding.end, measure=binding.measures[0].field))
    return binding, key


def supports(store: DataStateStore, artifact: Artifact) -> bool:
    if artifact.schema_version != 2 or not re.fullmatch(_ID, artifact.id):
        return False
    try:
        if not _receipt(store, artifact.id).is_file():
            return False
        _matched(store, artifact)  # No data file read or SQL during discovery.
        return True
    except _SMALL_ERRORS:
        return False


def _verify_source(store: DataStateStore, binding: Binding) -> None:
    handle = store.resolve_project_database(binding.project_id, binding.database_id)
    if (handle.profile.status != "active" or handle.database.status != "active"
            or handle.scope_version != binding.resource_version or not handle.is_read_only
            or handle.dialect != "sqlite"):
        raise ValueError("Source changed")
    name = handle.database.database_name
    path = existing_regular_file(name, label="Published result")
    if (path != Path(name) or path.name != "projection.sqlite"
            or not re.fullmatch(binding.job_id + "_[0-9a-f]{32}", path.parent.name)
            or not 0 < path.stat().st_size <= 32 * 1024 * 1024
            or any(os.path.lexists(str(path) + suffix) for suffix in ("-wal", "-shm", "-journal"))):
        raise ValueError("Unsealed projection")
    with path.open("rb") as stream:
        if file_digest(stream, "sha256").hexdigest() != binding.projection_sha256:
            raise ValueError("Projection changed")


def _current(db: sqlite3.Connection, binding: Binding, key: str) -> SaveWindow:
    if db.execute("SELECT 1 FROM retired_dataset_sessions WHERE id=?", (binding.session_id,)).fetchone():
        raise ValueError("Conversation retired")
    row = db.execute("SELECT binding_sha256, revision, selection FROM published_window_settings "
                     "WHERE artifact_id=?", (binding.artifact_id,)).fetchone()
    if row and row["binding_sha256"] != key:
        raise ValueError("Saved window no longer matches")
    selection = (Selection.model_validate_json(row["selection"]) if row else
                 Selection(start=binding.start, end=binding.end, measure=binding.measures[0].field))
    binding.validate_window(selection)
    return SaveWindow(artifact_id=binding.artifact_id, binding_sha256=key,
                      revision=row["revision"] if row else 0, selection=selection)


def published_guide(store: DataStateStore, handle: DatabaseHandle,
                    tables: list[InspectedTable]) -> dict[str, Any] | None:
    """Return project metadata only for the exact live-inspected, sealed table.

    Receipt and publisher are private, trusted host files. The guide is neither
    query evidence nor a way to access the originating conversation or its data.
    """
    if not tables or handle.dialect != "sqlite" or not handle.is_read_only:
        return None
    folder = store.database_path.parent / "published-guides-v1"
    path = folder / (_digest([handle.project_id, handle.id, handle.scope_version]) + ".json")
    try:
        if (folder.is_symlink() or path.is_symlink() or not path.is_file()
                or not 0 < path.stat().st_size <= 8_192):
            return None
        record = json.loads(path.read_bytes())
        if not isinstance(record, dict) or set(record) != {"guide", "guide_sha256"}:
            return None
        guide = _PublishedGuide.model_validate(record["guide"])
        if record["guide_sha256"] != _digest(guide.model_dump()):
            return None
        binding, key = _binding(store, guide.artifact_id)
        fields = {binding.day_field, *(m.field for m in binding.measures)}
        if (guide.binding_sha256 != key or binding.project_id != handle.project_id
                or binding.database_id != handle.id or binding.resource_version != handle.scope_version
                or not any(t.schema_name == "main" and t.type == "table" and t.name == binding.asset
                           and fields.issubset(c.name for c in t.columns) for t in tables)):
            return None
        _verify_source(store, binding)
        with store._connect() as db:
            _current(db, binding, key)  # Valid calendar and live issuing session.
        return {
            **guide.model_dump(exclude={"artifact_id"}), "guide_sha256": record["guide_sha256"],
            "job_id": binding.job_id, "model_sha256": binding.model_sha256,
            "resource_version": binding.resource_version, "table": binding.asset,
            "day_field": binding.day_field, "start_inclusive": binding.start, "end_inclusive": binding.end,
            "offset": binding.offset, "unit": binding.unit, "measures": [m.model_dump() for m in binding.measures],
        }
    except (*_SMALL_ERRORS, RecursionError):
        return None


def save_operation(store: DataStateStore) -> DlcOperationSpec:
    def save(item: SaveWindow, context: DlcOperationContext) -> SaveWindow:
        try:
            with store._connect() as db, db:
                # Generation changes and other saves use this same SQLite writer.
                db.execute("BEGIN IMMEDIATE")
                binding, key = _binding(store, item.artifact_id)
                if binding.project_id != context.project_id or binding.session_id != context.session_id:
                    raise DlcOperationError(code="WINDOW_UNAVAILABLE", message="此会话中没有该视图。", status_code=404)
                if item.binding_sha256 != key or item.revision != _current(db, binding, key).revision:
                    raise ValueError("Stale window")
                binding.validate_window(item.selection)
                _verify_source(store, binding)
                db.execute("INSERT INTO published_window_settings "
                           "(artifact_id, session_id, database_id, binding_sha256, revision, selection) "
                           "VALUES (?,?,?,?,?,?) ON CONFLICT(artifact_id) DO UPDATE SET "
                           "revision=excluded.revision, selection=excluded.selection",
                           (item.artifact_id, binding.session_id, binding.database_id, key,
                            item.revision + 1, item.selection.model_dump_json()))
                return _current(db, binding, key)
        except _SMALL_ERRORS:
            raise DlcOperationError(code="WINDOW_CONFLICT", message="日期、指标或来源版本已失效，请重新打开。",
                                    status_code=409) from None

    return DlcOperationSpec(name="published.save", scope="session", handler=save,
                            input_model=SaveWindow, output_model=SaveWindow,
                            capabilities=("filesystem_read", "filesystem_write"))


def checked_binding(store: DataStateStore, artifact: Artifact) -> tuple[Binding, str]:
    try:
        binding, key = _matched(store, artifact)
        _verify_source(store, binding)
        return binding, key
    except _SMALL_ERRORS:
        raise ArtifactRepresentationError(
            "SOURCE_CHANGED", "发布来源已变化，不能重开该版本。", status_code=409,
        ) from None


def window_page(store: DataStateStore, artifact: Artifact, original: tuple[Binding, str],
                result: ArtifactRepresentationResult) -> ArtifactRepresentationResult:
    try:
        binding, key = checked_binding(store, artifact)
        if original != (binding, key):
            raise ValueError("Binding changed during read")
        payload = result.payload
        names = [field["name"] for field in payload["fields"]]
        rows = [dict(zip(names, row, strict=True))
                for row in zip(*(field["values"] for field in payload["fields"]), strict=True)]
        start = date.fromisoformat(binding.start)
        duration = (date.fromisoformat(binding.end) - start).days + 1
        if (result.source_fingerprint != binding.query_fingerprint or result.source_version != binding.resource_version
                or result.consistency != "live_reexecution" or payload["source_truncated"] or payload["has_next_page"]
                or payload["row_count"] != len(rows) or len(rows) != duration or duration > 366
                or len(names) != len(set(names)) or _digest(rows) != binding.rows_sha256
                or any(row[binding.day_field] != (start + timedelta(days=i)).isoformat()
                       or any(not re.fullmatch(r"-?[0-9]{1,20}", str(row[m.field])) for m in binding.measures)
                       for i, row in enumerate(rows))):
            raise ValueError("Not a complete calendar")
        with store._connect() as db:
            state = _current(db, binding, key)
        return result.model_copy(update={"operation": OPERATION, "payload": {
            **payload, "binding": binding.model_dump(), **state.model_dump(),
        }})
    except _SMALL_ERRORS:
        raise ArtifactRepresentationError("SOURCE_CHANGED", "发布数据不完整或已变化。", status_code=409) from None
