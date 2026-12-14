"""Compose reusable, declarative views of one current, complete observation.

The Host resolves an Artifact and the official DataFrame operation. Only choices,
labels, version digests and read receipts enter this owner's SQLite state. A
report revision is not another query, copy of the data or piece of Evidence.
"""
from __future__ import annotations

from contextlib import closing
from hashlib import sha256
import json
import math
from pathlib import Path
import re
import sqlite3
from typing import Annotated, Literal

from dbfox_dlc_api import (
    ArtifactRepresentationResult, BaseModel, ConfigDict, DataFramePage,
    DlcOperationContext, DlcOperationError, DlcOperationSpec, Field, ToolInputError,
)
from pydantic import field_serializer, model_validator

from .contracts import (
    ChartBlock, MetricBlock, NAMED_DATASET, TableBlock, TextBlock,
    VisualizationArtifactPayloadV2, VisualizationBlock,
)
from .validation import validate_visualization_document


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Filter(Strict):
    column: int = Field(ge=0, le=11)
    # A row position in the *bound* observation, not a raw customer value.
    row: int = Field(ge=0, le=499)


Dimension = Annotated[int, Field(ge=0, le=11)]
PresetId = Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]


class Preset(Strict):
    id: PresetId
    name: str = Field(min_length=1, max_length=40, pattern=r"\S")
    selection: Filter | None = None
    dimensions: list[Dimension] | None = Field(default=None, min_length=1, max_length=12)


class Design(Strict):
    title: str = Field(min_length=1, max_length=96, pattern=r"\S")
    columns: Literal[1, 2]
    parts: list[Annotated[str, Field(pattern="^[a-z][a-z0-9_]{0,31}$")]] = Field(min_length=1, max_length=10)
    selection: Filter | None = None
    note: str = Field(default="", max_length=500)
    # Optional fields preserve all prior report revisions without migration.
    dimensions: list[Dimension] | None = Field(default=None, min_length=1, max_length=12)
    presets: list[Preset] = Field(default_factory=list, max_length=6)
    comparison: PresetId | None = None

    @model_validator(mode="after")
    def unique_parts(self) -> Design:
        if (len(set(self.parts)) != len(self.parts)
                or ("note" in self.parts) != bool(self.note.strip())):
            raise ValueError("Choose distinct parts and a note only for a text block.")
        if (len({p.id for p in self.presets}) != len(self.presets)
                or len({p.name.strip().casefold() for p in self.presets}) != len(self.presets)
                or self.comparison is not None and self.comparison not in {p.id for p in self.presets}):
            raise ValueError("Preset ids and names must be unique and comparison must be available.")
        return self


class Target(Strict):
    artifact_id: str = Field(min_length=1, max_length=128)
    artifact_version: int = Field(ge=1)


class Open(Target):
    revision: int | None = Field(default=None, ge=1)


class Save(Target):
    expected_head: int = Field(ge=0, le=100)
    based_on: int = Field(ge=0, le=100)
    binding: str = Field(pattern="^[0-9a-f]{64}$")
    command_id: str = Field(pattern="^[a-f0-9]{32}$")
    design: Design


class View(BaseModel):
    report_id: str
    artifact_id: str
    artifact_version: int
    session_id: str
    project_id: str
    run_id: str
    binding: str
    revision: int
    head: int
    based_on: int
    saved_at: str | None
    saved_read_id: str | None
    design: Design
    catalog: list[VisualizationBlock]
    read: ArtifactRepresentationResult
    # Representative row index for every original typed scalar. The JSON
    # transport can otherwise make an unsafe integer and literal text equal.
    filter_groups: list[list[int]]

    @field_serializer("design")
    def emit_design(self, design: Design) -> dict:
        result = design.model_dump()
        if design.dimensions is None and not design.presets and design.comparison is None:
            for key in ("dimensions", "presets", "comparison"):
                result.pop(key)
        return result


def _digest(value: object) -> str:
    raw = json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))
    return sha256(raw.encode()).hexdigest()


def _conflict() -> DlcOperationError:
    return DlcOperationError(code="REPORT_CHANGED", status_code=409,
                             message="数据或报告版本已变化，请核对当前结果。")


def _check_page(read: ArtifactRepresentationResult) -> DataFramePage:
    frame = DataFramePage.model_validate(read.payload)
    names = [f.name for f in frame.fields]
    if (frame.page != 1 or frame.has_next_page or frame.source_truncated
            or frame.row_count != frame.returned_row_count or not frame.row_count
            or not 1 <= len(names) <= 12 or len(set(names)) != len(names)
            or any(len(n) > 96 or n.strip() != n or n in {"__proto__", "prototype", "constructor"}
                   for n in names)
            or len(json.dumps(read.payload)) > 1_048_576):
        raise _conflict()
    for f in frame.fields:
        for v in f.values:
            if (v is not None and type(v) not in (int, float, str, bool)
                    or isinstance(v, float) and not math.isfinite(v)):
                raise _conflict()
    return frame


def _numeric_projection(frame: DataFramePage) -> DataFramePage:
    """SQLite has no cursor type codes. Only offer explicit, reversible integer projections.

    Non-canonical text (e.g. a SKU with leading zeros) never becomes a measure.
    The original field types and values remain the table, filter and binding authority.
    """
    fields = []
    for field in frame.fields:
        values = [v for v in field.values if v is not None]
        if field.type in ("integer", "string", "number", "unknown") and values and all(
            type(v) is int or type(v) is str and re.fullmatch(r"0|-?[1-9][0-9]{0,39}", v)
            for v in values
        ):
            field = field.model_copy(update={"type": "integer", "values": [
                int(v) if v is not None else None for v in field.values
            ]})
        fields.append(field)
    return frame.model_copy(update={"fields": fields})


def _catalog(frame: DataFramePage) -> dict[str, VisualizationBlock]:
    """Field-bound primitives. No business templates, row literals or user grammar."""
    items: list[VisualizationBlock] = [
        TableBlock(id="rows", kind="table", title="明细", fields=[f.name for f in frame.fields],
                   limit=min(100, frame.returned_row_count)),
        TextBlock(id="note", kind="text", title="备注", text="用户备注"),
    ]
    # Only chart literal field names; no Vega path notation. A unique category
    # prevents marks for duplicate keys from being stacked or overlaid.
    def flat(name: str) -> bool:
        return bool(re.fullmatch(r"[\w -]{1,64}", name))

    axes = [(i, f.name) for i, f in enumerate(frame.fields)
            if flat(f.name) and f.type in ("date", "datetime", "string")
            and all(type(v) is str and v.strip() for v in f.values)
            and len(set(f.values)) == len(f.values)]
    for j, field in enumerate(frame.fields):
        name = field.name
        items.append(MetricBlock(id=f"n{j}", kind="metric", label=f"{name} · 非空数",
                                 field=name, aggregation="count", format="integer"))
        values = [v for v in field.values if v is not None]
        if field.type == "integer" and values and all(
            type(v) is int or type(v) is str and re.fullmatch(r"-?[0-9]{1,40}", v)
            for v in values
        ):
            items.append(MetricBlock(id=f"s{j}", kind="metric", label=f"{name} · 按整数合计",
                                     field=name, aggregation="sum", format="integer"))
        if (field.type not in ("integer", "number") or not values or not flat(name)
                or not all(type(v) in (int, float) and abs(v) < 2**53 for v in values)):
            continue
        for i, axis in axes:
            for mark, label in (("bar", "柱形"), ("line", "折线")):
                items.append(ChartBlock(
                    id=f"{mark}_{i}_{j}", kind="chart", title=f"{label} · {axis} / {name}",
                    spec={"data": {"name": NAMED_DATASET}, "mark": {"type": mark, "tooltip": True},
                          "encoding": {"x": {"field": axis, "type": "nominal", "sort": None},
                                       "y": {"field": name, "type": "quantitative"}}},
                ))
    return {block.id: block for block in items}


def _validate(
    item: Target, design: Design, catalog: dict[str, VisualizationBlock], frame: DataFramePage,
    consistency: str,
) -> None:
    if (design.presets or design.comparison is not None or design.dimensions is not None) and consistency != "durable_snapshot":
        raise _conflict()
    for view in (design, *design.presets):
        selection, dims = view.selection, view.dimensions
        if (selection and (selection.column >= len(frame.fields) or selection.row >= frame.returned_row_count)
                or dims and (len(set(dims)) != len(dims) or max(dims) >= len(frame.fields))):
            raise _conflict()
    if any(key not in catalog for key in design.parts):
        raise _conflict()
    parts = [catalog[k] if k != "note" else catalog[k].model_copy(update={"text": design.note})
             for k in design.parts]
    doc = VisualizationArtifactPayloadV2.model_validate({
        "title": design.title, "insight": "用户组合的视图，不是新增的分析证据。",
        "source": {"kind": "artifact", "artifactId": item.artifact_id},
        "layout": {"columns": design.columns}, "blocks": parts,
    })
    validate_visualization_document(doc, frame.fields)


def _filter_groups(frame: DataFramePage) -> list[list[int]]:
    groups = []
    for field in frame.fields:
        first: dict[tuple[type, object], int] = {}
        groups.append([first.setdefault((type(value), value), row) for row, value in enumerate(field.values)])
    return groups


def _transport(read: ArtifactRepresentationResult, frame: DataFramePage) -> ArtifactRepresentationResult:
    # Preserve exact integer cells across JS; sum with BigInt in the existing view.
    fields = [f.model_copy(update={"values": [str(v) if type(v) is int and abs(v) >= 2**53 else v
                                              for v in f.values]}) for f in frame.fields]
    payload = frame.model_copy(update={"fields": fields}).model_dump(mode="json")
    return read.model_copy(update={"payload": payload})


class Reports:
    def __init__(self, root: Path):
        self.path = root / "composed-views.sqlite3"

    def _connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=3)
        db.row_factory = sqlite3.Row
        db.execute("""CREATE TABLE IF NOT EXISTS report_versions (
            session_id TEXT NOT NULL, report_id TEXT NOT NULL, rev INTEGER NOT NULL,
            binding TEXT NOT NULL, based_on INTEGER NOT NULL, design TEXT NOT NULL,
            saved_at TEXT NOT NULL, read_id TEXT NOT NULL, command_id TEXT NOT NULL, intent TEXT NOT NULL,
            PRIMARY KEY (report_id,rev), UNIQUE(report_id,command_id))""")
        return db

    def retire(self, session_id: str) -> None:
        if self.path.exists():
            with closing(self._connect()) as db, db:
                db.execute("DELETE FROM report_versions WHERE session_id=?", (session_id,))

    def handle(self, item: Open | Save, ctx: DlcOperationContext) -> View:
        source = ctx.frame
        if (not source or not ctx.session_id or not ctx.project_id
                or item.artifact_id != source.artifact_id or item.artifact_version != source.artifact_version):
            raise _conflict()
        try:
            read = source.read
            frame = _check_page(read)
            report = _digest(["report-v1", ctx.project_id, ctx.session_id, source.run_id, source.artifact_type,
                              source.schema_version, item.artifact_id, item.artifact_version])
            binding = _digest([report, read.consistency, read.source_version, read.source_fingerprint,
                               frame.model_dump(mode="json", exclude={"latency_ms"})])
            projected = _numeric_projection(frame)
            catalog = _catalog(projected)
            # Validate every published primitive through the existing authority.
            for block in catalog.values():
                if block.kind == "chart":
                    _validate(item, Design(title="预览", columns=1, parts=[block.id]), catalog, projected, read.consistency)
            with closing(self._connect()) as db, db:
                db.execute("BEGIN IMMEDIATE" if isinstance(item, Save) else "BEGIN")
                head_row = db.execute("SELECT rev,binding FROM report_versions WHERE report_id=? "
                                      "ORDER BY rev DESC LIMIT 1", (report,)).fetchone()
                head = head_row["rev"] if head_row else 0
                if head_row and head_row["binding"] != binding:
                    raise _conflict()
                if isinstance(item, Save):
                    _validate(item, item.design, catalog, projected, read.consistency)
                    command = item.model_dump()
                    # Preserve idempotency digests written by the pre-preset
                    # implementation for equivalent no-preset submissions.
                    if item.design.dimensions is None and not item.design.presets and item.design.comparison is None:
                        for key in ("dimensions", "presets", "comparison"):
                            command["design"].pop(key)
                    intent = _digest(command)
                    same = db.execute("SELECT intent,rev FROM report_versions WHERE report_id=? AND command_id=?",
                                      (report, item.command_id)).fetchone()
                    if item.binding != binding or same and same["intent"] != intent:
                        raise _conflict()
                    if not same:
                        if head >= 100 or item.expected_head != head or not int(head > 0) <= item.based_on <= head:
                            raise _conflict()
                        head += 1
                        db.execute("INSERT INTO report_versions VALUES(?,?,?,?,?,?,?,?,?,?)",
                                   (ctx.session_id, report, head, binding, item.based_on, item.design.model_dump_json(),
                                    read.read_at, read.read_id, item.command_id, intent))
                    rev = same["rev"] if same else head
                else:
                    rev = item.revision or head
                row = db.execute("SELECT * FROM report_versions WHERE report_id=? AND rev=?", (report, rev)).fetchone()
                if rev and (not row or row["binding"] != binding or row["session_id"] != ctx.session_id):
                    raise _conflict()
                design = (Design.model_validate_json(row["design"]) if row else
                          Design(title="结果分析", columns=2, parts=["n0", "rows"]))
                _validate(item, design, catalog, projected, read.consistency)
                return View(
                    report_id=report, artifact_id=item.artifact_id, artifact_version=item.artifact_version,
                    session_id=ctx.session_id, project_id=ctx.project_id, run_id=source.run_id,
                    binding=binding, revision=rev, head=head, based_on=row["based_on"] if row else 0,
                    saved_at=row["saved_at"] if row else None, saved_read_id=row["read_id"] if row else None,
                    design=design, catalog=list(catalog.values()), read=_transport(read, frame), filter_groups=_filter_groups(frame),
                )
        except (ValueError, ToolInputError, sqlite3.Error, OSError):
            raise _conflict() from None


def register_reports(host) -> None:
    reports = Reports(host.runtime_info.data_path)
    host.resources.register_session_provider(lambda _ctx: (), retire=reports.retire)
    for name, model in (("report.open", Open), ("report.save", Save)):
        host.operations.register(DlcOperationSpec(
            name=name, scope="session", handler=reports.handle, input_model=model, output_model=View,
            capabilities=("session_dataframe", "filesystem_read", "filesystem_write"),
            frame_sources=(("dbfox.data.result_view", 2), ("dbfox.data.snapshot", 2)),
            max_output_bytes=2 * 1024 * 1024,
        ))
