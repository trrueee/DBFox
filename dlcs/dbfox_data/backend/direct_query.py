"""One-shot reads use the same validation and execution tools without publishing a Result."""
from __future__ import annotations

import re
from uuid import uuid4
from pydantic import ConfigDict, TypeAdapter
from sqlglot.errors import SqlglotError

from dbfox_dlc_api import (
    Artifact, BaseTool, Field, ToolExecutionSpec, ToolInputError, ToolObservationProjection,
    ToolPolicy, ToolPresentation, ToolResourceRequirement,
)

from .database_selection import select_database
from .contracts import DatabaseHandle
from .catalog_memory import preview_leads
from .resource_kind import DATABASE_RESOURCE_KIND as DATABASE
from .sql.bound_parameters import bind_values
from .tool_contracts import DatabaseTargetInput, JsonObject, QueryResultOutput, SqlExecuteReadonlyInput, SqlValidateInput


class QueryInput(DatabaseTargetInput):
    sql: str = Field(min_length=1, max_length=50_000)


_VALUES = TypeAdapter(dict[str, str | int | float | bool | None], config=ConfigDict(strict=True, allow_inf_nan=False))


class PreviewOutput(QueryResultOutput):
    related_notes: list[JsonObject] = Field(default_factory=list)


class _Read:
    """Private, single-invocation artifact graph. No external Artifact IDs accepted."""

    def __init__(self, ref, handle, invocation, mode, cancelled, approve=None):
        self.ref, self.handle = ref, handle
        self.invocation_id, self.execution_mode = invocation, mode
        self.is_cancelled, self.approve = cancelled, approve
        self._artifacts = {}

    def scopes(self, kind):
        return (self.ref,) if kind == DATABASE else ()

    def resource(self, ref):
        if ref != self.ref or self.is_cancelled():
            raise ToolInputError("Data access was revoked or cancelled.")
        return self.handle

    def bind(self, outcome):
        if not outcome.output.can_execute:
            output = outcome.output
            reason = "SQL rejected: " + ", ".join(output.blocked_reasons)
            if "select_star" in output.blocked_reasons:
                reason += ". Name the projected columns explicitly, even with LIMIT."
            for code in ("function_unavailable", "projection_mismatch"):
                if code in output.blocked_reasons:
                    prefix = f"EXPLAIN dry-run failed ({code}): "
                    reason += ". " + " ".join(m[len(prefix):] for m in output.messages if m.startswith(prefix))
            if "schema_error" in output.blocked_reasons:
                for message in output.messages:
                    missing = re.fullmatch(
                        r"EXPLAIN dry-run failed \(schema_error\): Unknown (column|table) ([\w.]{1,128})\.",
                        message,
                    )
                    if missing and missing[2] in output.original_sql:
                        reason += f". Unknown {missing[1]} {missing[2]}"
                reason += ". Check table aliases and the columns projected by each subquery."
            raise ToolInputError(reason)
        if outcome.output.requires_confirmation and self.approve is None:
            raise ToolInputError("Approval required. Use sql_validate then sql_execute_readonly.")
        ids = {}
        for draft in outcome.artifacts:
            uid = "artifact_" + uuid4().hex
            self._artifacts[uid] = Artifact(
                id=uid, session_id=self.invocation_id, run_id=self.invocation_id,
                type=draft.type, title=draft.title, payload=draft.payload, resource_refs=draft.resource_refs,
                relations=[{"relation": edge.relation, "artifact_id": ids[edge.draft_key]}
                           for edge in draft.relations],
            )
            ids[draft.key] = uid
        return SqlExecuteReadonlyInput(database_id=self.ref.id, validation_artifact_id=ids["sql"])

    def artifact(self, artifact_id):
        return self._artifacts[artifact_id]

    def artifacts_relating_to(self, artifact_id, relation):
        return tuple(a for a in self._artifacts.values() if any(
            edge.relation == relation and edge.artifact_id == artifact_id for edge in a.relations))

    def approval_authorizes(self, subject, ref):
        return (ref == self.ref and self.approve is not None
                and self.approve(subject["safety"]["safeSql"]) and not self.is_cancelled())


class QueryDataTool(BaseTool[QueryInput, PreviewOutput]):
    name = "query_data"
    group = "query"
    description = (
        "Run one read-only SELECT with explicit columns for a small preview or aggregate. "
        "Returns bounded rows, no saved result. For approval, citations or snapshots use "
        "sql_validate then sql_execute_readonly. related_notes are unverified pointers from matching "
        "physical inputs. Inspect with schema_inspect(note_id). Check prior claims against live results."
    )
    input_model = QueryInput
    output_model = PreviewOutput
    presentation = ToolPresentation(title="只读查询预览", category="query")
    policy = ToolPolicy(allowed_execution_modes=("user_requested_read", "agent_autonomous_read"))
    execution = ToolExecutionSpec(
        capabilities=("network", "filesystem_read"),
        required_resources=(ToolResourceRequirement(kind=DATABASE, selector_field="database_id"),),
    )

    def __init__(self, validator, executor, store):
        self.validator, self.executor, self.store = validator, executor, store

    def cancel(self, invocation_id):
        self.executor.cancel(invocation_id)

    def run(self, tool_input, context):
        ref, handle = select_database(context, tool_input.database_id)
        read = _Read(ref, handle, context.invocation_id, context.execution_mode, context.is_cancelled)
        validation = self.validator.run(SqlValidateInput(database_id=ref.id, sql=tool_input.sql), read)
        result = self.executor.run(read.bind(validation), read).output
        if any(c["rule"] in ("auto_limit", "limit_hard_cap")
               for c in validation.output.execution_safety_decision["guardrail"]["checks"]):
            result = result.model_copy(update={"warnings": [*result.warnings, "Server applied a preview LIMIT."]})
        leads = preview_leads(self.store, ref, handle.dialect, result.safe_sql) if isinstance(handle, DatabaseHandle) else []
        return PreviewOutput(**result.model_dump(), related_notes=leads)

    def project_observation(self, *, status, output, artifacts):
        if status != "success":
            return ToolObservationProjection(summary="查询预览未完成。")
        facts = {k: output[k] for k in ("columns", "column_types", "warnings")}
        facts["returned_rows"] = len(output["rows"])
        facts["truncated"] = output["truncated"] or len(output["rows"]) < output["row_count"]
        hints = {"related_notes": output["related_notes"]} if output.get("related_notes") else {}
        return ToolObservationProjection(summary="只读查询预览（行值仅本次执行可见，恢复后需重新查询）", facts=facts,
                                         provider_payload={**facts, **hints, "rows": output["rows"],
                                                           "executed_sql": output["safe_sql"]})

    def stream(self, ref, handle, sql, invocation, cancelled, approve, consume, *, parameters=None):
        read = _Read(ref, handle, invocation, "agent_autonomous_read", cancelled, approve)
        if parameters is not None:
            try:
                sql, parameters = bind_values(sql, _VALUES.validate_python(parameters), handle.dialect)
            except (ValueError, SqlglotError) as exc:
                raise ToolInputError("Supply scalar values matching the named SQL placeholders.") from exc
        validation = self.validator.validate(SqlValidateInput(database_id=ref.id, sql=sql), read, streaming=True, parameters=parameters)
        request = read.bind(validation)
        artifact = read.artifact(request.validation_artifact_id)
        provenance = {
            "dbfox.source_id": ref.id,
            "dbfox.source_version": str(ref.version),
            "dbfox.query_fingerprint": artifact.payload["queryFingerprint"],
        }
        return self.executor.execute(request, read, consume_cursor=lambda cursor: consume(cursor, provenance))
