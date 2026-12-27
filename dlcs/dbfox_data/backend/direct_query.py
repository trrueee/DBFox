"""One-shot reads use the same validation and execution tools without publishing a Result."""
from __future__ import annotations

import re
from uuid import uuid4

from dbfox_dlc_api import (
    Artifact, BaseTool, Field, ToolExecutionSpec, ToolInputError, ToolObservationProjection,
    ToolPolicy, ToolPresentation, ToolResourceRequirement,
)

from .database_selection import select_database
from .resource_kind import DATABASE_RESOURCE_KIND as DATABASE
from .tool_contracts import DatabaseTargetInput, QueryResultOutput, SqlExecuteReadonlyInput, SqlValidateInput


class QueryInput(DatabaseTargetInput):
    sql: str = Field(min_length=1, max_length=50_000)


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


class QueryDataTool(BaseTool[QueryInput, QueryResultOutput]):
    name = "query_data"
    group = "query"
    description = (
        "Run one read-only SELECT with explicit columns for a small preview or aggregate. "
        "Returns bounded rows, no saved result. For approval, citations or snapshots use "
        "sql_validate then sql_execute_readonly."
    )
    input_model = QueryInput
    output_model = QueryResultOutput
    presentation = ToolPresentation(title="只读查询预览", category="query")
    policy = ToolPolicy(allowed_execution_modes=("user_requested_read", "agent_autonomous_read"))
    execution = ToolExecutionSpec(
        capabilities=("network", "filesystem_read"),
        required_resources=(ToolResourceRequirement(kind=DATABASE, selector_field="database_id"),),
    )

    def __init__(self, validator, executor):
        self.validator, self.executor = validator, executor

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
        return result

    def project_observation(self, *, status, output, artifacts):
        if status != "success":
            return ToolObservationProjection(summary="查询预览未完成。")
        facts = {k: output[k] for k in ("columns", "column_types", "warnings")}
        facts["returned_rows"] = len(output["rows"])
        facts["truncated"] = output["truncated"] or len(output["rows"]) < output["row_count"]
        return ToolObservationProjection(summary="只读查询预览（行值仅本次执行可见，恢复后需重新查询）", facts=facts,
                                         provider_payload={**facts, "rows": output["rows"],
                                                           "executed_sql": output["safe_sql"]})

    def stream(self, ref, handle, sql, invocation, cancelled, approve, consume, *, parameters=None):
        read = _Read(ref, handle, invocation, "agent_autonomous_read", cancelled, approve)
        validation = self.validator.validate(SqlValidateInput(database_id=ref.id, sql=sql), read, streaming=True, parameters=parameters)
        request = read.bind(validation)
        artifact = read.artifact(request.validation_artifact_id)
        provenance = {
            "dbfox.source_id": ref.id,
            "dbfox.source_version": str(ref.version),
            "dbfox.query_fingerprint": artifact.payload["queryFingerprint"],
        }
        return self.executor.execute(request, read, consume_cursor=lambda cursor: consume(cursor, provenance))
