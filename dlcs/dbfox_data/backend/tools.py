"""Agent tools contributed by the dbfox.data System DLC."""

from __future__ import annotations

from datetime import UTC, datetime
from hashlib import sha256

from dbfox_dlc_api import (
    ArtifactDraft,
    ArtifactRelationDraft,
    ArtifactRelationType,
    ArtifactVisibility,
    BaseTool,
    ExtensionToolRunContext,
    ToolAdmissionContext,
    ToolAdmissionDecision,
    ToolExecutionSpec,
    ToolResourceRequirement,
    ToolInputError,
    ToolObservationProjection,
    ToolOutcome,
    ToolPolicy,
    ToolPresentation,
    ToolSemanticSpec,
)

from .artifact_contracts import (
    RESULT_VIEW_ARTIFACT_TYPE,
    SAFETY_ARTIFACT_TYPE,
    SQL_ARTIFACT_TYPE,
)
from .connection import DataConnectionBoundary
from .contracts import ComputeBundleSource, FileDatasetHandle
from .database_selection import select_database
from .resource_kind import DATABASE_RESOURCE_KIND
from .sql.dialect_context import canonical_sql_dialect
from .sql.guardrail import projection_star_locations
from .key_profile import profile_sql
from .dataset_compute import bound_program
from .query_identity import query_fingerprint
from .sql.safety_contracts import DatabaseSafetyScope, ExecutionPolicy
from .sql.row_serializer import serialize_rows
from .sql.schema_validation import CatalogSchemaValidator
from .sql.trust_gate import TrustGate
from .store import DataStateStore
from .sql_admission import admit_sql_execution, resolve_validated_sql_execution
from .tool_contracts import (
    QueryResultOutput,
    SqlExecuteReadonlyInput,
    SqlValidateInput,
    SqlValidateOutput,
)

_MAX_OBSERVED_SQL_CHARS = 2_048


class SqlValidateTool(BaseTool[SqlValidateInput, SqlValidateOutput]):
    name = "sql_validate"
    group = "query"
    description = (
        "Validate one read-only query against the selected database dialect, "
        "safety rules, and an EXPLAIN dry-run. A successful call creates an "
        "immutable SQL Artifact for later execution. Supply sql OR profile OR prepared=true for dataset_compose. A profile measures "
        "nulls, distinct keys and duplicates. For full snapshots use for_dataset=true before execution, "
        "then dataset_materialize. Otherwise SQL preview may insert LIMIT 1000. Add top_k to see frequent tuples and coverage. "
        "With two keys in one database, check unmatched rows and join fanout before combining tables."
    )
    input_model = SqlValidateInput
    output_model = SqlValidateOutput
    version = "4"
    policy = ToolPolicy(risk_level="safe")
    execution = ToolExecutionSpec(
        recovery="retry_safe",
        capabilities=("network", "filesystem_read"),
        required_resources=(
            ToolResourceRequirement(kind=DATABASE_RESOURCE_KIND, selector_field="database_id"),
        ),
    )
    semantics = ToolSemanticSpec(produces=("dbfox.data.validated_query",))
    presentation = ToolPresentation(title="验证分析 SQL", category="query")

    def __init__(self, connection: DataConnectionBoundary, store: DataStateStore) -> None:
        self._connection = connection
        self._store = store

    def run(
        self,
        tool_input: SqlValidateInput,
        context: ExtensionToolRunContext,
    ) -> ToolOutcome[SqlValidateOutput]:
        return self.validate(tool_input, context, streaming=tool_input.for_dataset or tool_input.prepared)

    def validate(self, tool_input, context, *, streaming, parameters=None):
        resource_ref, handle = select_database(context, tool_input.database_id)
        if (tool_input.for_dataset or tool_input.prepared) and (
                not handle.is_read_only or handle.environment not in {"dev", "test"}):
            raise ToolInputError("Dataset reads require an authorized read-only dev/test source.")
        dialect = canonical_sql_dialect(handle.dialect)
        scope = DatabaseSafetyScope(
            resource_id=handle.id,
            exists=True,
            dialect=dialect,
            environment=handle.environment,
            is_read_only=handle.is_read_only,
            project_id=handle.project_id,
        )
        gate = TrustGate(
            streaming=streaming,
            schema_validator=CatalogSchemaValidator(
                dialect=dialect,
                lookup=lambda names: self._store.catalog_has_tables(
                    handle.id,
                    names,
                    expected_resource_version=handle.scope_version,
                    case_sensitive=handle.dialect == "postgresql",
                ),
            ),
            dry_run_validator=lambda sql, bound: self._connection.explain(handle, sql, bound) if bound else self._connection.explain(handle, sql),
        )
        policy: ExecutionPolicy = (
            "user_readonly"
            if context.execution_mode == "user_requested_read"
            else "agent_readonly"
        )
        sql = tool_input.sql
        expected = None
        profile_binding = {}
        if tool_input.prepared:
            sql, expected = bound_program(self._store, resource_ref)
        if tool_input.profile is not None:
            sql, revision = profile_sql(self._store, handle, tool_input.profile)
            profile_binding = {"keyProfile": {
                "catalogRevision": revision,
                **tool_input.profile.model_dump(mode="json", exclude_none=True),
            }}
        assert sql is not None
        decision = gate.execution_decision(
            scope,
            sql,
            policy=policy, parameters=parameters,
        )
        decision_payload = decision.model_dump(mode="json")
        safe_sql = str(decision.safe_sql or "")
        if expected and decision.can_execute and sha256(safe_sql.encode()).hexdigest() != expected:
            raise ToolInputError("Validated SQL differs from the bound program.")
        messages = list(decision.messages)
        if "select_star" in decision.blocked_reasons:
            program = (handle.compute_program if isinstance(handle, FileDatasetHandle)
                       and isinstance(handle.source, ComputeBundleSource) else sql)
            if program:
                locations = projection_star_locations(program, dialect)
                if locations:
                    messages.append("请逐处显式列出投影列（行:列）" + "、".join(locations) + "。保留 COUNT(*)。")
        output = SqlValidateOutput(
            can_execute=decision.can_execute,
            requires_confirmation=decision.requires_confirmation,
            safe_sql=safe_sql,
            original_sql=decision.original_sql,
            risk_level=decision.risk_level,
            blocked_reasons=list(decision.blocked_reasons),
            messages=messages,
            execution_safety_decision=decision_payload,
        )
        fingerprint = query_fingerprint(
            resource_ref,
            safe_sql or decision.original_sql,
            parameters,
        )
        safety = ArtifactDraft(
            key="safety",
            type=SAFETY_ARTIFACT_TYPE,
            title="SQL 安全检查",
            summary="可执行" if decision.can_execute else "查询被安全规则阻止",
            visibility=ArtifactVisibility.INTERNAL,
            payload={
                "canExecute": decision.can_execute,
                "requiresApproval": decision.requires_confirmation,
                "riskLevel": decision.risk_level,
                "blockedReasons": list(decision.blocked_reasons),
                "messages": list(decision.messages),
                "datasourceId": handle.id,
                "policy": decision.policy,
                "originalSql": decision.original_sql,
                "safeSql": safe_sql,
                "passed": decision.passed,
                "guardrail": decision.guardrail,
                "schemaWarnings": list(decision.schema_warnings),
                "scopeState": decision.scope_state,
            },
            resource_refs=(resource_ref,),
        )
        query = ArtifactDraft(
            key="sql",
            type=SQL_ARTIFACT_TYPE,
            title="分析 SQL",
            summary="已通过安全检查" if decision.can_execute else "未通过安全检查",
            visibility=ArtifactVisibility.SUPPORTING,
            payload={
                "sql": decision.original_sql,
                "safeSql": safe_sql,
                "dialect": dialect,
                "queryFingerprint": fingerprint,
                "parameters": dict(parameters or {}),
                **profile_binding,
                **({"unwindowed": True} if streaming else {}),
                **({"source": handle.source.model_dump(mode="json")} if handle.dialect == "duckdb" else {}),
            },
            resource_refs=(resource_ref,),
            relations=(
                ArtifactRelationDraft(
                    relation=ArtifactRelationType.VALIDATED_BY,
                    draft_key="safety",
                ),
            ),
        )
        return ToolOutcome(output=output, artifacts=(safety, query))

    def project_observation(self, *, status, output, artifacts):
        if status != "success":
            return ToolObservationProjection(summary="SQL校验未完成。")
        facts = {key: output.get(key) for key in (
            "can_execute", "requires_confirmation", "risk_level", "blocked_reasons", "messages",
        )}
        query = next((artifact for artifact in artifacts if artifact.type == SQL_ARTIFACT_TYPE), None)
        facts["validation_artifact_id"] = query.id if query is not None else None
        if output.get("can_execute") and query is not None:
            facts["query_fingerprint"] = query.payload["queryFingerprint"]
        return ToolObservationProjection(
            summary="SQL已通过校验；尚未执行。" if output.get("can_execute") else "SQL未通过校验。",
            facts=facts,
        )


class SqlExecuteReadonlyTool(
    BaseTool[SqlExecuteReadonlyInput, QueryResultOutput]
):
    name = "sql_execute_readonly"
    group = "query"
    description = (
        "Execute the exact query bound to one immutable dbfox.data SQL Artifact. "
        "Use validation_artifact_id returned by sql_validate, not its safety Artifact ID. "
        "The Data capability rechecks the Artifact graph and frozen database "
        "authority immediately before opening a read-only transaction."
    )
    input_model = SqlExecuteReadonlyInput
    output_model = QueryResultOutput
    version = "2"
    policy = ToolPolicy(
        risk_level="safe",
        requires_admission=True,
        allowed_execution_modes=("user_requested_read", "agent_autonomous_read"),
    )
    execution = ToolExecutionSpec(
        recovery="retry_safe",
        capabilities=("network", "filesystem_read"),
        required_resources=(
            ToolResourceRequirement(kind=DATABASE_RESOURCE_KIND, selector_field="database_id"),
        ),
    )
    semantics = ToolSemanticSpec(produces=("dbfox.data.query_result",))
    presentation = ToolPresentation(title="执行只读查询", category="query")

    def __init__(
        self,
        connection: DataConnectionBoundary,
    ) -> None:
        self._connection = connection

    def admit(
        self,
        tool_input: SqlExecuteReadonlyInput,
        context: ToolAdmissionContext,
    ) -> ToolAdmissionDecision:
        return admit_sql_execution(
            tool_input,
            context,
            sql_artifact_type=SQL_ARTIFACT_TYPE,
            safety_artifact_type=SAFETY_ARTIFACT_TYPE,
            result_artifact_type=RESULT_VIEW_ARTIFACT_TYPE,
        )

    def cancel(self, invocation_id: str) -> None:
        self._connection.cancel(invocation_id)

    def run(
        self,
        tool_input: SqlExecuteReadonlyInput,
        context: ExtensionToolRunContext,
    ) -> ToolOutcome[QueryResultOutput]:
        return self.execute(tool_input, context)

    def execute(self, tool_input, context, *, consume_cursor=None):
        validated = resolve_validated_sql_execution(
            tool_input,
            context,
            sql_artifact_type=SQL_ARTIFACT_TYPE,
            safety_artifact_type=SAFETY_ARTIFACT_TYPE,
            result_artifact_type=RESULT_VIEW_ARTIFACT_TYPE,
        )
        resource_ref, handle = select_database(context, tool_input.database_id)
        if resource_ref != validated.resource_ref:
            raise ToolInputError(
                "The admitted SQL Artifact does not bind the selected database."
            )
        requires_approval = bool(
            validated.safety_artifact.payload.get("requiresApproval")
        )
        if requires_approval and not context.approval_authorizes(
            validated.approval_subject,
            resource_ref,
        ):
            raise ToolInputError(
                "This database read requires a current approval grant."
            )

        if consume_cursor is not None:
            return self._connection.execute_readonly(
                handle, validated.safe_sql, invocation_id=context.invocation_id,
                cancellation_probe=context.is_cancelled, consume_cursor=consume_cursor,
                parameters=validated.sql_artifact.payload.get("parameters") or None,
            )
        result = self._connection.execute_readonly(
            handle,
            validated.safe_sql,
            invocation_id=context.invocation_id,
            cancellation_probe=context.is_cancelled,
        )
        returned_rows = len(result.rows)
        latency_ms = sum(
            (
                result.connect_ms,
                result.execute_ms,
                result.fetch_ms,
                result.serialize_ms,
            )
        )
        fingerprint = str(
            validated.sql_artifact.payload.get("queryFingerprint") or ""
        )
        durable_result = ArtifactDraft(
            key="result",
            type=RESULT_VIEW_ARTIFACT_TYPE,
            schema_version=2,
            title="查询结果",
            summary=f"返回 {returned_rows} 行、{len(result.columns)} 列",
            payload={
                "backend": "sql_reexecution",
                "sourceSqlArtifactId": validated.sql_artifact.id,
                "queryFingerprint": fingerprint,
                "datasourceGeneration": resource_ref.version,
                "columns": result.columns,
                "rowCount": returned_rows,
                "returnedRows": returned_rows,
                "latencyMs": latency_ms,
                "executedAt": datetime.now(UTC).isoformat(),
                "truncated": result.truncated,
                "evidenceKind": "query_result",
                **({"source": handle.source.model_dump(mode="json")} if handle.dialect == "duckdb" else {}),
            },
            relations=(
                ArtifactRelationDraft(
                    relation=ArtifactRelationType.DERIVED_FROM,
                    artifact_id=validated.sql_artifact.id,
                ),
            ),
            resource_refs=(resource_ref,),
            select_if_none=True,
        )
        model_window = serialize_rows(
            result.rows[:20],
            result.columns,
            max_columns=50,
            max_cell_chars=2_000,
            max_response_bytes=24_000,
        )
        output = QueryResultOutput(
            status="success",
            success=True,
            row_count=returned_rows,
            columns=model_window.columns,
            column_types=result.column_types[:len(model_window.columns)],
            returned_rows=returned_rows,
            truncated=result.truncated or model_window.truncated,
            rows=model_window.rows,
            safe_sql=validated.safe_sql if len(validated.safe_sql) <= _MAX_OBSERVED_SQL_CHARS else "",
            execution_time_ms=latency_ms,
            warnings=(
                ["The database result exceeded the bounded transport window."]
                if result.truncated
                else []
            ),
            audit={
                "readonly": True,
                "resourceVersion": resource_ref.version,
                "responseBytes": result.response_bytes,
                "connectMs": result.connect_ms,
                "executeMs": result.execute_ms,
                "fetchMs": result.fetch_ms,
                "serializeMs": result.serialize_ms,
            },
            latency_ms=latency_ms,
        )
        return ToolOutcome(output=output, artifacts=(durable_result,))

    def project_observation(self, *, status, output, artifacts):
        if status != "success":
            return ToolObservationProjection(summary="只读查询执行失败。")
        result_artifact = next(
            (
                artifact
                for artifact in artifacts
                if str(getattr(artifact, "type", "")) == RESULT_VIEW_ARTIFACT_TYPE
            ),
            None,
        )
        rows = output.get("rows") or []
        row_count = int(output.get("row_count") or 0)
        returned_rows = len(rows)
        facts = {
            "artifact_id": str(getattr(result_artifact, "id", "") or "") or None,
            "source_sql_artifact_id": result_artifact.payload.get("sourceSqlArtifactId") if result_artifact is not None else None,
            "evidence_kind": "query_result",
            "row_count": row_count,
            "returned_rows": returned_rows,
            "columns": [str(column) for column in output.get("columns") or []],
            "latency_ms": output.get("latency_ms"),
            "truncated": bool(output.get("truncated")) or row_count > returned_rows,
        }
        summary = f"查询取得 {row_count} 行。"
        if row_count > returned_rows:
            summary = f"查询取得 {row_count} 行，当前回传 {returned_rows} 行供分析。"
        return ToolObservationProjection(
            summary=summary,
            facts=facts,
            provider_payload={**facts, "rows": rows, "executed_sql": output.get("safe_sql") or None},
        )
