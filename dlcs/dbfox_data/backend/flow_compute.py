"""Typed I/O for flow nodes. Only the supervised host may execute local code."""
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from dbfox_dlc_api import ATTACHMENT_RESOURCE_KIND, Field, RequestedResourceRef, ResourceScopeRef

from .contracts import ComputeInputBinding, FlowPythonSource
from .dataset_compute import DatasetRef, _authorized, _deny
from .dataset_materialization import publish_dataset
from .parquet_exchange import _copy, _import_table
from .resource_kind import DATABASE_RESOURCE_KIND
from .workbook_query import write_dataset_parquet
from .workbook_view import AttachmentViewInput, resolve_session_attachment


class ImportFile(AttachmentViewInput):
    sheet: str | None = Field(default=None, min_length=1, max_length=128)
    header_row: int = Field(default=1, ge=1, le=100001)


def prepare_file(store, req, context):
    source = resolve_session_attachment(req, context, error_code="FLOW_ATTACHMENT")
    args = dict(attachment_id=source.id)
    tool = "tabular_file_prepare"
    if source.display_name.lower().endswith(".xlsx"):
        if not req.sheet:
            _deny("FLOW_SHEET_REQUIRED")
        tool = "workbook_prepare"
        args.update(sheet=req.sheet, header_row=req.header_row)
    with context.require_action_runs().start(
        session_id=context.session_id, title="准备会话文件", question="保存所选文件并创建数据集",
        requested_resources=(RequestedResourceRef(kind=ATTACHMENT_RESOURCE_KIND, id=source.id),),
    ) as action:
        result = action.invoke(tool, args)
        if result.status != "success":
            _deny("FLOW_FILE_UNAVAILABLE")
        ref = DatasetRef(database_id=result.output["database_id"], resource_version=result.output["resource_version"])
        handle = _authorized(store, context, ref)
        if handle.source.attachment_id != source.id or handle.source.content_sha256 != req.source_hash:
            _deny("FLOW_ATTACHMENT")
        action.complete(summary="已将所选文件保存为当前会话的输入。")
        return ref


def execute_python(store, context, step, inputs, params):
    if context.run_python is None or not step.code.strip():
        _deny("FLOW_REVIEW_REQUIRED")
    bindings = []
    files = {}
    with TemporaryDirectory(prefix="dbfox-node-") as root:
        folder = Path(root)
        for item in inputs:
            handle = _authorized(store, context, item)
            if any(c.type.upper() in {"HUGEINT", "INTERVAL", "TIME WITH TIME ZONE"} for c in handle.columns):
                _deny("FLOW_CAST_REQUIRED")
            bindings.append(ComputeInputBinding(alias=item.alias,
                resource=ResourceScopeRef(kind=DATABASE_RESOURCE_KIND, id=handle.id, version=handle.scope_version),
                input_sha256=handle.file_sha256, input_rows=handle.row_count))
            name = f"input_{len(files)}.parquet"
            staged = handle.path.parent / f"dataset_{handle.file_sha256[:32]}.{uuid4().hex}.parquet"
            try:
                write_dataset_parquet(handle, staged, "SELECT * FROM main.data")
                with staged.open("rb") as reader, (folder / name).open("xb") as writer:
                    _copy(reader, writer, context)
            finally:
                staged.unlink(missing_ok=True)
            files[item.alias] = name
        environment = context.run_python(node=step.id, code=step.code, params=params,
                                         inputs=files, folder=folder, cancelled=context.is_cancelled)
        for item in inputs:
            _authorized(store, context, item)
        staged = store.file_dataset_root / f"dataset_{uuid4().hex}.{uuid4().hex}.parquet"
        try:
            with (folder / "result.parquet").open("rb") as reader, staged.open("xb") as writer:
                digest, _ = _copy(reader, writer, context)
            source = FlowPythonSource(inputs=tuple(bindings), environment=environment,
                program_sha256=sha256(step.code.encode()).hexdigest(), parquet_sha256=digest,
                parameters_sha256=sha256(json.dumps(params, sort_keys=True, allow_nan=False).encode()).hexdigest())
            handle = publish_dataset(store, source, identity=source.output_version(context.project_id, context.session_id),
                project_id=context.project_id, session_id=context.session_id, label=step.id,
                stage=lambda path, checkpoint: _import_table(staged, path, checkpoint),
                cancelled=context.is_cancelled, compute_program=step.code)
        finally:
            staged.unlink(missing_ok=True)
    return dict(output=DatasetRef(database_id=handle.id, resource_version=handle.scope_version),
                rows=handle.row_count, warnings=["本地 Python · " + environment])
