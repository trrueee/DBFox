"""Conformance for ConnectionProfile -> DatabaseResource separation."""

from __future__ import annotations

from pathlib import Path
import sqlite3

import pytest
from sqlalchemy.orm import sessionmaker

from engine.dlc import BuiltinContributionSet, ContributionCompiler, DlcPackageService
from engine.dlc.api import (
    DATAFRAME_REPRESENTATION_TYPE,
    ArtifactRepresentationContext,
    ArtifactRepresentationRequest,
    DataFrameFilter,
    DataFramePage,
    DataFrameSort,
    DlcOperationContext,
    ResourceScopeRef,
)
from engine.agent.artifact import Artifact, ArtifactRelation, ArtifactRelationType
from engine.agent.repositories.artifact import ArtifactRepository
from engine.models import AgentRun, CredentialLeaseRecord, Project
from engine.runtime_composition import (
    build_attempt_resource_resolver,
    build_dlc_action_runs_host,
    build_product_tool_registry,
    set_active_runtime_snapshot,
)
from engine.security.credential_lease import CredentialLeaseSaga, CredentialLeaseStatus
from engine.security.credential_vault import CredentialKind, InMemoryCredentialVault
from engine.tools.runtime import ToolKey, ToolRunContext
from engine.tools.runtime.admission import ToolAdmissionContext
from scripts.build_dbfox_data_dlc_fixture import SOURCE_ROOT, build_dbfox_data_dlc_fixture


def _data_tool(registry, local_name: str):
    return registry.require_key(ToolKey(owner_id="dbfox.data", local_name=local_name))


def _invoke(snapshot, name: str, project_id: str, payload: dict):
    contribution = snapshot.get_operation("dbfox.data", name)
    assert contribution is not None
    result = contribution.spec.handler(
        contribution.spec.input_model.model_validate(payload),
        DlcOperationContext(
            dlc_id="dbfox.data",
            operation_name=name,
            project_id=project_id,
        ),
    )
    return contribution.spec.output_model.model_validate(result)


def _snapshot(tmp_path: Path):
    built = build_dbfox_data_dlc_fixture(tmp_path / "archives")
    service = DlcPackageService(tmp_path / "runtime" / "dlcs")
    service.trust_publisher_from_file(
        built.archive,
        expected_package_digest=built.package_digest,
        expected_publisher_key_id=built.publisher_fingerprint,
    )
    service.install_from_file(built.archive)
    service.set_desired_enabled("dbfox.data", True)
    snapshot = ContributionCompiler(service.storage_root).compile(
        built_ins=BuiltinContributionSet()
    )
    assert snapshot.activation_failures == ()
    return service, snapshot


def test_data_source_uses_only_public_extension_api() -> None:
    for source in sorted((SOURCE_ROOT / "backend").rglob("*.py")):
        value = source.read_text(encoding="utf-8")
        assert "from engine" not in value
        assert "import engine" not in value


def test_data_package_declares_the_hosted_resource_connector(tmp_path: Path) -> None:
    _service, snapshot = _snapshot(tmp_path)
    active = next(item for item in snapshot.active_dlcs if item.dlc_id == "dbfox.data")
    assert active.frontend_entrypoint == "frontend/index.js"
    assert (SOURCE_ROOT / "frontend" / "index.js").is_file()
    assert (SOURCE_ROOT / "frontend" / "index.css").is_file()


def test_data_package_owns_query_result_completion_semantics(tmp_path: Path) -> None:
    _service, snapshot = _snapshot(tmp_path)
    assert [
        (item.owner_id, item.constraint.id)
        for item in snapshot.completion_constraints
    ] == [("dbfox.data", "dbfox.data.result_citation")]
    assert [
        (item.owner_id, item.support.id)
        for item in snapshot.completion_supports
    ] == [("dbfox.data", "dbfox.data.query_result")]
    assert [
        (item.owner_id, item.spec.id, item.spec.version)
        for item in snapshot.capability_guidance
    ] == [
        ("dbfox.data", "flat_file_analysis", "1"),
        ("dbfox.data", "conversation_workbooks", "1"),
        ("dbfox.data", "workbook_analysis", "1"),
        ("dbfox.data", "analytical_work", "2"),
    ]


def test_data_package_owns_namespaced_artifact_payload_contracts(tmp_path: Path) -> None:
    _service, snapshot = _snapshot(tmp_path)
    assert [
        (item.owner_id, item.artifact_type, item.schema_version)
        for item in snapshot.artifact_contracts
    ] == [
        ("dbfox.data", "dbfox.data.tabular_file", 1),
        ("dbfox.data", "dbfox.data.workbook", 1),
        ("dbfox.data", "dbfox.data.sql", 1),
        ("dbfox.data", "dbfox.data.safety", 1),
        ("dbfox.data", "dbfox.data.result_view", 1),
        ("dbfox.data", "dbfox.data.snapshot", 1),
        ("dbfox.data", "dbfox.data.result_view", 2),
        ("dbfox.data", "dbfox.data.snapshot", 2),
    ]
    dataframe = snapshot.get_artifact_representation(
        "dbfox.data.result_view",
        DATAFRAME_REPRESENTATION_TYPE,
    )
    assert dataframe is not None
    assert dataframe.owner_id == "dbfox.data"
    assert all(item.tool.name != "chart_create" for item in snapshot.tools)


def test_data_sql_validate_uses_authorized_database_handle_and_emits_fenced_artifacts(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "billing.sqlite3"
    connection = sqlite3.connect(database_path)
    try:
        connection.execute("CREATE TABLE orders (id INTEGER PRIMARY KEY, total INTEGER)")
        connection.commit()
    finally:
        connection.close()

    _service, snapshot = _snapshot(tmp_path)
    created = _invoke(
        snapshot,
        "profiles.create",
        "project-a",
        {
            "name": "Billing SQLite",
            "provider": "sqlite",
            "initial_database_name": str(database_path),
            "initial_database_display_name": "Billing",
        },
    )
    database = created.databases[0]
    descriptor = snapshot.resource_providers[0](None, "project-a")[0]
    ref = descriptor.to_scope_ref()
    resolved = build_attempt_resource_resolver(snapshot=snapshot).resolve((ref,))
    context = ToolRunContext.for_invocation(
        request=None,
        idempotency_key="validate-sqlite",
        scope_refs=(ref,),
        resources=resolved,
    )
    registry = build_product_tool_registry(snapshot)
    tool = _data_tool(registry, "sql_validate")
    assert registry.owner_of_tool(tool) == "dbfox.data"

    outcome = tool.run(
        tool.input_model.model_validate(
            {"database_id": database.id, "sql": "SELECT id, total FROM orders"}
        ),
        context,
    )
    assert outcome.output.can_execute is True
    assert any(
        "EXPLAIN dry-run validated" in message
        for message in outcome.output.messages
    )
    assert [draft.type for draft in outcome.artifacts] == [
        "dbfox.data.safety",
        "dbfox.data.sql",
    ]
    assert all(draft.resource_refs == (ref,) for draft in outcome.artifacts)
    assert outcome.artifacts[1].relations[0].draft_key == "safety"
    assert outcome.artifacts[1].payload["queryFingerprint"].startswith("query_")

    rejected = tool.run(
        tool.input_model.model_validate(
            {"database_id": database.id, "sql": "SELECT id FROM missing_orders"}
        ),
        context,
    )
    assert rejected.output.can_execute is False
    assert "schema_error" in rejected.output.blocked_reasons


@pytest.mark.parametrize("row_count", [2, 27])
def test_data_sql_execute_rechecks_artifacts_and_reads_sqlite_in_dlc(
    tmp_path: Path,
    row_count: int,
) -> None:
    database_path = tmp_path / "execute.sqlite3"
    rows = [(index, 40 if index == 2 else 25) for index in range(1, row_count + 1)]
    connection = sqlite3.connect(database_path)
    try:
        connection.execute("CREATE TABLE orders (id INTEGER PRIMARY KEY, total INTEGER)")
        connection.executemany(
            "INSERT INTO orders (id, total) VALUES (?, ?)",
            [*rows, (row_count + 1, 7)],
        )
        connection.commit()
    finally:
        connection.close()

    _service, snapshot = _snapshot(tmp_path)
    created = _invoke(
        snapshot,
        "profiles.create",
        "project-a",
        {
            "name": "Executable SQLite",
            "provider": "sqlite",
            "environment": "dev",
            "initial_database_name": str(database_path),
        },
    )
    database = created.databases[0]
    ref = snapshot.resource_providers[0](None, "project-a")[0].to_scope_ref()
    resolved = build_attempt_resource_resolver(snapshot=snapshot).resolve((ref,))
    registry = build_product_tool_registry(snapshot)
    validate_tool = _data_tool(registry, "sql_validate")
    validation = validate_tool.run(
        validate_tool.input_model.model_validate(
            {
                "database_id": database.id,
                "sql": "SELECT id, total FROM orders WHERE total >= 25 ORDER BY id",
            }
        ),
        ToolRunContext.for_invocation(
            request=None,
            tool_name="sql_validate",
            idempotency_key="validate-before-execute",
            scope_refs=(ref,),
            resources=resolved,
        ),
    )
    safety_draft, sql_draft = validation.artifacts
    safety = Artifact(
        id="artifact-safety",
        session_id="session-data",
        run_id="run-data",
        type=safety_draft.type,
        title=safety_draft.title,
        payload=safety_draft.payload,
        resource_refs=safety_draft.resource_refs,
    )
    sql_artifact = Artifact(
        id="artifact-sql",
        session_id="session-data",
        run_id="run-data",
        type=sql_draft.type,
        title=sql_draft.title,
        payload=sql_draft.payload,
        resource_refs=sql_draft.resource_refs,
        relations=[
            ArtifactRelation(
                relation=ArtifactRelationType.VALIDATED_BY,
                artifact_id=safety.id,
            )
        ],
    )
    artifacts = {safety.id: safety, sql_artifact.id: sql_artifact}
    execute_tool = _data_tool(registry, "sql_execute_readonly")
    execute_input = execute_tool.input_model.model_validate(
        {
            "database_id": database.id,
            "validation_artifact_id": sql_artifact.id,
        }
    )
    admission = execute_tool.admit(
        execute_input,
        ToolAdmissionContext(
            session_id="session-data",
            run_id="run-data",
            resource_refs=(ref,),
            artifact_loader=artifacts.get,
            artifact_relation_loader=lambda _id, _relation: (),
        ),
    )
    assert admission.status == "allowed"

    outcome = execute_tool.run(
        execute_input,
        ToolRunContext.for_invocation(
            request=None,
            tool_name="sql_execute_readonly",
            invocation_id="invocation-execute-sqlite",
            idempotency_key="execute-sqlite",
            scope_refs=(ref,),
            resources=resolved,
            artifact_loader=artifacts.get,
            artifact_relation_loader=lambda _id, _relation: (),
        ),
    )
    assert outcome.output.rows == [
        {"id": str(row_id), "total": str(total)} for row_id, total in rows[:20]
    ]
    assert outcome.output.returned_rows == row_count
    assert outcome.artifacts[0].type == "dbfox.data.result_view"
    assert outcome.artifacts[0].schema_version == 2
    assert outcome.artifacts[0].payload_ref is None
    assert outcome.artifacts[0].relations[0].artifact_id == sql_artifact.id

    result_draft = outcome.artifacts[0]
    result_artifact = Artifact(
        id="artifact-query-result",
        session_id="session-data",
        run_id="run-data",
        type=result_draft.type,
        schema_version=result_draft.schema_version,
        title=result_draft.title,
        payload=result_draft.payload,
        payload_ref=result_draft.payload_ref,
        resource_refs=result_draft.resource_refs,
        relations=[
            ArtifactRelation(
                relation=ArtifactRelationType.DERIVED_FROM,
                artifact_id=sql_artifact.id,
            )
        ],
    )

    observation = execute_tool.project_observation(
        status="success", output=outcome.output.model_dump(mode="json"), artifacts=[result_artifact],
    )
    assert observation.facts["row_count"] == row_count
    assert observation.facts["returned_rows"] == len(observation.provider_payload["rows"]) == min(row_count, 20)
    assert observation.facts["truncated"] is (row_count > 20)
    assert observation.facts["source_sql_artifact_id"] == sql_artifact.id
    assert observation.provider_payload["executed_sql"] == sql_artifact.payload["safeSql"]
    assert "WHERE" in observation.provider_payload["executed_sql"]
    assert "executed_sql" not in observation.facts

    dataframe = snapshot.get_artifact_representation(
        result_artifact.type,
        DATAFRAME_REPRESENTATION_TYPE,
    )
    assert dataframe is not None
    page_result = dataframe.provider.execute(
        result_artifact,
        ArtifactRepresentationRequest(
            operation="page",
            parameters={
                "page": 1,
                "page_size": 1,
                "filters": [
                    DataFrameFilter(
                        field="total",
                        operator="gte",
                        value=25,
                    ).model_dump(mode="json")
                ],
                "sort": [
                    DataFrameSort(
                        field="total",
                        direction="desc",
                    ).model_dump(mode="json")
                ],
                "search": "",
                "count_mode": "exact",
            },
        ),
        ArtifactRepresentationContext(
            artifact_loader=lambda artifact_id: (
                sql_artifact if artifact_id == sql_artifact.id else None
            )
        ),
    )
    page = DataFramePage.model_validate(page_result.payload)
    assert page_result.consistency == "live_reexecution"
    assert page.fields[0].values == ["2"]
    assert page.fields[1].values == ["40"]
    assert page.row_count == row_count
    assert page.has_next_page is True
    assert "Re-executed" in page_result.notices[0]
    exported = dataframe.provider.execute(
        result_artifact,
        ArtifactRepresentationRequest(
            operation="export.csv",
            parameters={
                "filters": [
                    DataFrameFilter(
                        field="total",
                        operator="gt",
                        value=25,
                    ).model_dump(mode="json")
                ]
            },
        ),
        ArtifactRepresentationContext(
            artifact_loader=lambda artifact_id: (
                sql_artifact if artifact_id == sql_artifact.id else None
            )
        ),
    )
    assert exported.metadata["row-count"] == "1"
    assert "".join(exported.chunks) == "id,total\n2,40\n"

    def result_context(tool_name: str) -> ToolRunContext:
        return ToolRunContext.for_invocation(
            request=None,
            tool_name=tool_name,
            invocation_id=f"invocation-{tool_name}",
            idempotency_key=f"invoke-{tool_name}",
            scope_refs=(ref,),
            resources=resolved,
            artifact_loader=lambda artifact_id: (
                result_artifact
                if artifact_id == result_artifact.id
                else sql_artifact
                if artifact_id == sql_artifact.id
                else None
            ),
        )

    profile_tool = _data_tool(registry, "result_profile")
    profiled = profile_tool.run(
        profile_tool.input_model.model_validate(
            {
                "result_artifact_id": result_artifact.id,
                "columns": ["total"],
                "sample_size": 20,
            }
        ),
        result_context("result_profile"),
    )
    assert profiled.profiles[0]["kind"] == "number"
    assert profiled.profiles[0]["numeric"]["mean"] == sum(total for _, total in rows[:20]) / min(row_count, 20)

@pytest.mark.parametrize("operation", ["console.execute", "table.preview"])
def test_data_workbench_read_uses_durable_action_run_and_owned_tool_chain(
    tmp_path: Path,
    db_session,
    operation: str,
) -> None:
    database_path = tmp_path / "console.sqlite3"
    connection = sqlite3.connect(database_path)
    try:
        connection.executescript(
            """
            CREATE TABLE orders (id INTEGER PRIMARY KEY, total INTEGER NOT NULL);
            INSERT INTO orders (id, total) VALUES (1, 25), (2, 40);
            """
        )
        connection.commit()
    finally:
        connection.close()

    db_session.add(Project(id="project-console", name="Console Project", status="active"))
    db_session.commit()
    _service, snapshot = _snapshot(tmp_path)
    created = _invoke(
        snapshot,
        "profiles.create",
        "project-console",
        {
            "name": "Console SQLite",
            "provider": "sqlite",
            "initial_database_name": str(database_path),
        },
    )
    database = created.databases[0]
    if operation == "table.preview":
        _invoke(snapshot, "catalog.refresh", "project-console", {"database_id": database.id})
    contribution = snapshot.get_operation("dbfox.data", operation)
    assert contribution is not None
    factory = sessionmaker(bind=db_session.get_bind())
    action_runs = build_dlc_action_runs_host(
        dlc_id="dbfox.data",
        project_id="project-console",
        snapshot=snapshot,
        session_factory=factory,
    )
    set_active_runtime_snapshot(snapshot)
    try:
        result = contribution.spec.handler(
            contribution.spec.input_model.model_validate(
                {
                    "database_id": database.id,
                    "sql": "SELECT id, total FROM orders ORDER BY id",
                    "execution_id": "console-execution-1",
                } if operation == "console.execute" else {
                    "database_id": database.id,
                    "table": "main.orders",
                    "limit": 20,
                }
            ),
            DlcOperationContext(
                dlc_id="dbfox.data",
                operation_name=operation,
                project_id="project-console",
                action_runs=action_runs,
            ),
        )
    finally:
        set_active_runtime_snapshot(None)

    output = contribution.spec.output_model.model_validate(result)
    if operation == "console.execute":
        assert output.status == "success"
    assert output.rows == [
        {"id": "1", "total": "25"},
        {"id": "2", "total": "40"},
    ]
    assert output.result_artifact_id
    with factory() as db:
        run = db.get(AgentRun, output.run_id)
        assert run is not None
        assert run.status == "completed"
        artifacts = ArtifactRepository(db).list_for_run(output.run_id)
    assert sorted(artifact.type for artifact in artifacts) == sorted([
        "dbfox.data.safety",
        "dbfox.data.sql",
        "dbfox.data.result_view",
    ] if operation == "console.execute" else ["dbfox.data.sql", "dbfox.data.snapshot"])
    selected = next(artifact for artifact in artifacts if artifact.id == output.result_artifact_id)
    if operation == "table.preview":
        assert selected.payload["evidenceKind"] == "sample_rows"
        assert selected.payload_ref
        source = next(artifact for artifact in artifacts if artifact.type == "dbfox.data.sql")
        assert selected.payload["sourceSqlArtifactId"] == source.id
    else:
        assert selected.type == "dbfox.data.result_view"
    assert all(artifact.resource_refs[0].id == database.id for artifact in artifacts)


def test_data_sql_validate_requires_database_id_for_multi_database_authority(
    tmp_path: Path,
) -> None:
    paths = [tmp_path / "one.sqlite3", tmp_path / "two.sqlite3"]
    for path in paths:
        connection = sqlite3.connect(path)
        connection.close()

    _service, snapshot = _snapshot(tmp_path)
    created = _invoke(
        snapshot,
        "profiles.create",
        "project-a",
        {
            "name": "SQLite files",
            "provider": "sqlite",
            "initial_database_name": str(paths[0]),
            "initial_database_display_name": "One",
        },
    )
    second = _invoke(
        snapshot,
        "databases.add",
        "project-a",
        {
            "profile_id": created.profile.id,
            "database_name": str(paths[1]),
            "display_name": "Two",
        },
    )
    refs = tuple(
        descriptor.to_scope_ref()
        for descriptor in snapshot.resource_providers[0](None, "project-a")
    )
    resolved = build_attempt_resource_resolver(snapshot=snapshot).resolve(refs)
    context = ToolRunContext.for_invocation(
        request=None,
        idempotency_key="validate-two-sqlite",
        scope_refs=refs,
        resources=resolved,
    )
    tool = _data_tool(build_product_tool_registry(snapshot), "sql_validate")

    with pytest.raises(Exception, match="database_id is required"):
        tool.run(
            tool.input_model.model_validate({"sql": "SELECT 1"}),
            context,
        )
    selected = tool.run(
        tool.input_model.model_validate(
            {"database_id": second.id, "sql": "SELECT 1"}
        ),
        context,
    )
    assert selected.output.can_execute is True
    assert selected.artifacts[0].resource_refs[0].id == second.id


def test_data_catalog_refresh_browse_search_and_inspect_are_database_scoped(
    tmp_path: Path,
) -> None:
    first_path = tmp_path / "catalog-one.sqlite3"
    second_path = tmp_path / "catalog-two.sqlite3"
    first_connection = sqlite3.connect(first_path)
    try:
        first_connection.executescript(
            """
            CREATE TABLE customers (
                id INTEGER PRIMARY KEY,
                email TEXT NOT NULL
            );
            CREATE TABLE orders (
                id INTEGER PRIMARY KEY,
                customer_id INTEGER NOT NULL REFERENCES customers(id),
                total INTEGER
            );
            CREATE INDEX ix_orders_customer ON orders(customer_id);
            INSERT INTO customers (id, email) VALUES
                (1, 'alice@example.com'),
                (2, 'bob@example.com');
            INSERT INTO orders (id, customer_id, total) VALUES
                (10, 1, 25),
                (11, 2, 40);
            """
        )
        first_connection.commit()
    finally:
        first_connection.close()
    second_connection = sqlite3.connect(second_path)
    try:
        second_connection.execute("CREATE TABLE private_notes (id INTEGER PRIMARY KEY)")
        second_connection.commit()
    finally:
        second_connection.close()

    _service, snapshot = _snapshot(tmp_path)
    created = _invoke(
        snapshot,
        "profiles.create",
        "project-a",
        {
            "name": "Catalog SQLite files",
            "provider": "sqlite",
            "initial_database_name": str(first_path),
            "initial_database_display_name": "Commerce",
        },
    )
    first = created.databases[0]
    second = _invoke(
        snapshot,
        "databases.add",
        "project-a",
        {
            "profile_id": created.profile.id,
            "database_name": str(second_path),
            "display_name": "Private",
        },
    )
    refs = tuple(
        descriptor.to_scope_ref()
        for descriptor in snapshot.resource_providers[0](None, "project-a")
    )
    resolved = build_attempt_resource_resolver(snapshot=snapshot).resolve(refs)
    registry = build_product_tool_registry(snapshot)
    assert {
        name: registry.owner_of_tool(_data_tool(registry, name))
        for name in (
            "catalog_overview",
            "catalog_refresh",
            "schema_list",
            "schema_search",
            "schema_inspect",
            "result_inspect",
        )
    } == {
        "catalog_overview": "dbfox.data",
        "catalog_refresh": "dbfox.data",
        "schema_list": "dbfox.data",
        "schema_search": "dbfox.data",
        "schema_inspect": "dbfox.data",
        "result_inspect": "dbfox.data",
    }

    def context(tool_name: str, invocation_id: str) -> ToolRunContext:
        return ToolRunContext.for_invocation(
            request=None,
            tool_name=tool_name,
            invocation_id=invocation_id,
            idempotency_key=invocation_id,
            scope_refs=refs,
            resources=resolved,
        )

    overview_tool = _data_tool(registry, "catalog_overview")
    before = overview_tool.run(
        overview_tool.input_model.model_validate({"database_id": first.id}),
        context("catalog_overview", "catalog-overview-before"),
    )
    assert before.catalog_status == "uninitialized"
    assert before.table_count == 0
    assert before.resource_version == next(ref.version for ref in refs if ref.id == first.id)
    assert set(before.capabilities) == {
        "sql_queryable", "schema_discoverable", "tabular_readable", "exportable",
    }

    refresh_tool = _data_tool(registry, "catalog_refresh")
    refreshed = refresh_tool.run(
        refresh_tool.input_model.model_validate({"database_id": first.id}),
        context("catalog_refresh", "catalog-refresh-first"),
    )
    assert refreshed.status == "ready"
    assert refreshed.table_count == 2
    assert refreshed.catalog_revision == 1

    operation_overview = _invoke(
        snapshot,
        "catalog.overview",
        "project-a",
        {"database_id": first.id},
    )
    assert operation_overview.catalog_status == "ready"
    assert operation_overview.capabilities == before.capabilities
    assert operation_overview.resource_version == before.resource_version
    operation_tables = _invoke(
        snapshot,
        "catalog.tables",
        "project-a",
        {"database_id": first.id, "limit": 100},
    )
    assert [table.qualified_name for table in operation_tables.tables] == [
        "main.customers",
        "main.orders",
    ]
    operation_table = _invoke(
        snapshot,
        "catalog.table",
        "project-a",
        {"database_id": first.id, "table": "orders"},
    )
    assert operation_table.table["table_name"] == "orders"
    assert [column["column_name"] for column in operation_table.columns] == [
        "id",
        "customer_id",
        "total",
    ]
    with pytest.raises(Exception, match="unavailable in this Project"):
        _invoke(
            snapshot,
            "catalog.tables",
            "project-b",
            {"database_id": first.id, "limit": 100},
        )

    list_tool = _data_tool(registry, "schema_list")
    listed = list_tool.run(
        list_tool.input_model.model_validate(
            {"database_id": first.id, "limit": 1}
        ),
        context("schema_list", "catalog-list-first"),
    )
    assert [table.table_name for table in listed.tables] == ["customers"]
    assert listed.has_more is True
    assert listed.next_cursor is not None
    next_page = list_tool.run(
        list_tool.input_model.model_validate(
            {
                "database_id": first.id,
                "limit": 1,
                "cursor": listed.next_cursor.model_dump(),
            }
        ),
        context("schema_list", "catalog-list-second"),
    )
    assert [table.table_name for table in next_page.tables] == ["orders"]

    search_tool = _data_tool(registry, "schema_search")
    searched = search_tool.run(
        search_tool.input_model.model_validate(
            {"database_id": first.id, "queries": ["customer"]}
        ),
        context("schema_search", "catalog-search"),
    )
    assert {item["table_name"] for item in searched.candidates} >= {
        "customers",
        "orders",
    }

    inspect_tool = _data_tool(registry, "schema_inspect")
    inspected = inspect_tool.run(
        inspect_tool.input_model.model_validate(
            {"database_id": first.id, "targets": ["orders"]}
        ),
        context("schema_inspect", "catalog-inspect"),
    )
    details = inspected.inspections[0].details
    assert details.name == "orders"
    assert details.primary_key == ["id"]
    assert details.foreign_keys_out[0].references.table == "customers"
    assert details.indexes[0].name == "ix_orders_customer"

    preview_tool = _data_tool(registry, "data_preview")
    previewed = preview_tool.run(
        preview_tool.input_model.model_validate(
            {
                "database_id": first.id,
                "table": "customers",
                "columns": ["id", "email"],
                "where": {"column": "id", "op": ">=", "value": 1},
                "order_by": [{"column": "id", "direction": "DESC"}],
                "limit": 2,
            }
        ),
        context("data_preview", "data-preview"),
    )
    assert previewed.output.rows == [
        {"id": "2", "email": "[REDACTED]"},
        {"id": "1", "email": "[REDACTED]"},
    ]
    assert previewed.output.parameters == {"dbfox_p0": 1}
    assert previewed.output.column_summaries[1]["sensitive"] is True
    assert [draft.type for draft in previewed.artifacts] == [
        "dbfox.data.sql",
        "dbfox.data.snapshot",
    ]
    first_ref = next(ref for ref in refs if ref.id == first.id)
    assert all(draft.resource_refs == (first_ref,) for draft in previewed.artifacts)
    assert previewed.artifacts[1].payload_ref is not None

    from engine.agent.artifact import Artifact

    result_draft = previewed.artifacts[1]
    result_artifact = Artifact(
        id="artifact-result-preview",
        session_id="session-preview",
        run_id="run-preview",
        type=result_draft.type,
        title=result_draft.title,
        payload={
            **result_draft.payload,
            "sourceSqlArtifactId": "artifact-sql-preview",
        },
        payload_ref=result_draft.payload_ref,
        resource_refs=result_draft.resource_refs,
    )
    inspect_result_tool = _data_tool(registry, "result_inspect")

    def result_context(artifact: Artifact, invocation_id: str) -> ToolRunContext:
        return ToolRunContext.for_invocation(
            request=None,
            tool_name="result_inspect",
            invocation_id=invocation_id,
            idempotency_key=invocation_id,
            scope_refs=refs,
            resources=resolved,
            artifact_loader=lambda artifact_id: (
                artifact if artifact_id == artifact.id else None
            ),
        )

    # Result inspection is a snapshot read: changing the source cannot alter pages.
    changed_source = sqlite3.connect(first_path)
    try:
        changed_source.execute("DELETE FROM customers")
        changed_source.commit()
    finally:
        changed_source.close()
    first_page = inspect_result_tool.run(
        inspect_result_tool.input_model.model_validate(
            {"result_artifact_id": result_artifact.id, "page_size": 1}
        ),
        result_context(result_artifact, "result-inspect-page-one"),
    )
    second_page = inspect_result_tool.run(
        inspect_result_tool.input_model.model_validate(
            {
                "result_artifact_id": result_artifact.id,
                "page": 2,
                "page_size": 1,
            }
        ),
        result_context(result_artifact, "result-inspect-page-two"),
    )
    assert first_page.rows == [{"id": "2", "email": "[REDACTED]"}]
    assert second_page.rows == [{"id": "1", "email": "[REDACTED]"}]
    assert first_page.row_count == 2
    assert first_page.has_next_page is True
    assert second_page.has_next_page is False
    assert "immutable Data snapshot" in first_page.notices[0]

    second_ref = next(ref for ref in refs if ref.id == second.id)
    forged = result_artifact.model_copy(
        update={"id": "artifact-forged-database", "resource_refs": (second_ref,)}
    )
    with pytest.raises(Exception, match="DataFrame page is unavailable"):
        inspect_result_tool.run(
            inspect_result_tool.input_model.model_validate(
                {"result_artifact_id": forged.id}
            ),
            result_context(forged, "result-inspect-forged"),
        )
    differently_filtered = preview_tool.run(
        preview_tool.input_model.model_validate(
            {
                "database_id": first.id,
                "table": "customers",
                "columns": ["id"],
                "where": {"column": "id", "op": ">=", "value": 2},
            }
        ),
        context("data_preview", "data-preview-filter-identity"),
    )
    assert (
        differently_filtered.artifacts[0].payload["queryFingerprint"]
        != previewed.artifacts[0].payload["queryFingerprint"]
    )

    default_preview = preview_tool.run(
        preview_tool.input_model.model_validate(
            {"database_id": first.id, "table": "customers"}
        ),
        context("data_preview", "data-preview-default"),
    )
    assert default_preview.output.columns == ["id"]
    assert all("email" not in row for row in default_preview.output.rows)

    second_overview = overview_tool.run(
        overview_tool.input_model.model_validate({"database_id": second.id}),
        context("catalog_overview", "catalog-overview-second"),
    )
    assert second_overview.catalog_status == "uninitialized"
    assert second_overview.catalog_revision == 0
    refreshed_by_operation = _invoke(
        snapshot,
        "catalog.refresh",
        "project-a",
        {"database_id": second.id},
    )
    assert refreshed_by_operation.table_count == 1
    assert refreshed_by_operation.catalog_revision == 1
    with pytest.raises(Exception, match="database_id is required"):
        refresh_tool.run(
            refresh_tool.input_model.model_validate({}),
            context("catalog_refresh", "catalog-refresh-ambiguous"),
        )
    with pytest.raises(Exception, match="database_id is required"):
        preview_tool.run(
            preview_tool.input_model.model_validate({"table": "customers"}),
            context("data_preview", "data-preview-ambiguous"),
        )


def test_sqlite_backup_restore_is_isolated_version_fenced_and_data_owned(
    tmp_path: Path,
) -> None:
    source_path = tmp_path / "backup-source.sqlite3"
    connection = sqlite3.connect(source_path)
    try:
        connection.execute("CREATE TABLE orders (id INTEGER PRIMARY KEY, total INTEGER)")
        connection.execute("INSERT INTO orders (id, total) VALUES (1, 25)")
        connection.commit()
    finally:
        connection.close()

    _service, snapshot = _snapshot(tmp_path)
    created = _invoke(
        snapshot,
        "profiles.create",
        "project-a",
        {
            "name": "Backup SQLite",
            "provider": "sqlite",
            "initial_database_name": str(source_path),
        },
    )
    database = created.databases[0]
    initial_ref = snapshot.resource_providers[0](None, "project-a")[0].to_scope_ref()
    backup = _invoke(
        snapshot,
        "backups.create",
        "project-a",
        {"database_id": database.id, "label": "Before mutation"},
    )
    assert backup.status == "success"
    assert backup.backup_type == "sqlite_online_backup"
    assert backup.resource_version == initial_ref.version
    assert backup.file_size_bytes and backup.file_size_bytes > 0
    assert backup.checksum_sha256 and len(backup.checksum_sha256) == 64

    changed = sqlite3.connect(source_path)
    try:
        changed.execute("UPDATE orders SET total = 99 WHERE id = 1")
        changed.commit()
    finally:
        changed.close()
    restored = _invoke(
        snapshot,
        "backups.restore",
        "project-a",
        {
            "backup_id": backup.id,
            "expected_resource_version": str(initial_ref.version),
            "confirmation": "restore-to-isolated-database",
        },
    )
    assert restored.previous_resource_version == initial_ref.version
    assert restored.committed_resource_version != initial_ref.version
    assert restored.validated_table_count == 1
    assert Path(restored.target_database_name) != source_path
    isolated = sqlite3.connect(restored.target_database_name)
    try:
        assert isolated.execute("SELECT total FROM orders WHERE id = 1").fetchone()[0] == 25
    finally:
        isolated.close()
    original = sqlite3.connect(source_path)
    try:
        assert original.execute("SELECT total FROM orders WHERE id = 1").fetchone()[0] == 99
    finally:
        original.close()

    current_ref = snapshot.resource_providers[0](None, "project-a")[0].to_scope_ref()
    assert current_ref.version == restored.committed_resource_version
    listed = _invoke(snapshot, "backups.list", "project-a", {})
    assert [item.id for item in listed.backups] == [backup.id]
    with pytest.raises(Exception, match="version changed"):
        _invoke(
            snapshot,
            "backups.restore",
            "project-a",
            {
                "backup_id": backup.id,
                "expected_resource_version": str(initial_ref.version),
                "confirmation": "restore-to-isolated-database",
            },
        )


def test_network_backup_fails_closed_without_pinned_official_client(
    tmp_path: Path,
) -> None:
    _service, snapshot = _snapshot(tmp_path)
    created = _invoke(
        snapshot,
        "profiles.create",
        "project-a",
        {
            "name": "Network backup",
            "provider": "postgresql",
            "host": "db.internal",
            "username": "analyst",
            "password_credential_ref": "cred_datasource_password_backup",
            "initial_database_name": "billing",
        },
    )
    with pytest.raises(Exception, match="pinned official native client"):
        _invoke(
            snapshot,
            "backups.create",
            "project-a",
            {"database_id": created.databases[0].id},
        )


def test_data_artifact_contracts_are_explicitly_resolved_after_core_freeze(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from engine.agent.artifact import artifact_payload_contracts, validate_artifact_payload
    monkeypatch.setattr(artifact_payload_contracts, "_frozen", True)
    _service, snapshot = _snapshot(tmp_path)
    assert validate_artifact_payload(
        "dbfox.data.sql",
        {
            "sql": "SELECT 1",
            "safeSql": "SELECT 1",
            "dialect": "sqlite",
            "queryFingerprint": "fingerprint",
            "parameters": {},
        },
        schema_version=1,
        contract_resolver=lambda artifact_type, schema_version: (
            contribution.validator
            if (
                contribution := snapshot.get_artifact_contract(
                    artifact_type,
                    schema_version,
                )
            )
            is not None
            else None
        ),
    )["safeSql"] == "SELECT 1"


def test_data_package_owns_credential_reference_recovery_probe(
    tmp_path: Path,
) -> None:
    _service, snapshot = _snapshot(tmp_path)
    credential_ref = "cred_datasource_password_probe"
    _invoke(
        snapshot,
        "profiles.create",
        "project-a",
        {
            "name": "Recovery Probe",
            "provider": "mysql",
            "host": "db.internal",
            "username": "analyst",
            "password_credential_ref": credential_ref,
        },
    )

    assert [item.owner_id for item in snapshot.credential_reference_probes] == [
        "dbfox.data"
    ]
    probe = snapshot.credential_reference_probes[0].probe
    assert probe(None, frozenset({credential_ref})) is True
    assert probe(None, frozenset({"cred_datasource_password_other"})) is False
    assert probe(
        None,
        frozenset({credential_ref, "cred_datasource_password_other"}),
    ) is False


def test_data_package_probe_recovers_interrupted_core_credential_claim(
    tmp_path: Path,
    db_session,
) -> None:
    _service, snapshot = _snapshot(tmp_path)
    vault = InMemoryCredentialVault()
    credential_ref = vault.put(
        kind=CredentialKind.DATASOURCE_PASSWORD,
        secret="durable-secret",
    )
    saga = CredentialLeaseSaga(
        db_session,
        vault,
        reference_probes={
            item.owner_id: item.probe
            for item in snapshot.credential_reference_probes
        },
    )
    lease_id = saga.issue({credential_ref})
    db_session.commit()
    saga.claim(
        lease_id,
        {credential_ref},
        owner_id="dbfox.data",
        owner_operation="profiles.create",
        owner_project_id="project-a",
    )
    db_session.commit()

    _invoke(
        snapshot,
        "profiles.create",
        "project-a",
        {
            "name": "Recovered Profile",
            "provider": "mysql",
            "host": "db.internal",
            "username": "analyst",
            "password_credential_ref": credential_ref,
        },
    )
    saga.reconcile()

    lease = db_session.get(CredentialLeaseRecord, lease_id)
    assert lease is not None
    assert lease.status == CredentialLeaseStatus.COMMITTED.value
    assert vault.get(credential_ref) == "durable-secret"




def test_one_profile_owns_multiple_database_resources_and_only_databases_are_authority(
    tmp_path: Path,
) -> None:
    _service, snapshot = _snapshot(tmp_path)
    created = _invoke(
        snapshot,
        "profiles.create",
        "project-a",
        {
            "name": "Production MySQL",
            "provider": "mysql",
            "host": "db.internal",
            "port": 3306,
            "username": "analyst",
            "password_credential_ref": "credential:mysql-production",
            "is_read_only": True,
            "environment": "prod",
            "initial_database_name": "billing",
            "initial_database_display_name": "Billing",
        },
    )
    profile = created.profile
    billing = created.databases[0]
    analytics = _invoke(
        snapshot,
        "databases.add",
        "project-a",
        {
            "profile_id": profile.id,
            "database_name": "analytics",
            "display_name": "Analytics",
        },
    )

    groups = _invoke(snapshot, "profiles.list", "project-a", {})
    assert len(groups.profiles) == 1
    assert groups.profiles[0].profile.id == profile.id
    assert {item.database_name for item in groups.profiles[0].databases} == {
        "billing",
        "analytics",
    }

    descriptors = snapshot.resource_providers[0](None, "project-a")
    assert {(item.kind, item.id, item.version) for item in descriptors} == {
        ("dbfox.data.database", billing.id, "1:1"),
        ("dbfox.data.database", analytics.id, "1:1"),
    }
    assert profile.id not in {item.id for item in descriptors}

    refs = tuple(item.to_scope_ref() for item in descriptors)
    resolved = build_attempt_resource_resolver(snapshot=snapshot).resolve(refs)
    context = ToolRunContext.for_invocation(
        request=None,
        idempotency_key="two-databases",
        scope_refs=refs,
        resources=resolved,
    )
    assert {
        handle.database.database_name
        for handle in context.resources("dbfox.data.database")
    } == {"billing", "analytics"}
    with pytest.raises(RuntimeError, match="exactly one"):
        context.require_one("dbfox.data.database")

    resolver = snapshot.resource_resolvers[0]
    handle = resolver.resolver(
        ResourceScopeRef(
            kind="dbfox.data.database",
            id=analytics.id,
            version="1:1",
        )
    )
    assert handle.profile.id == profile.id
    assert handle.database.database_name == "analytics"
    assert handle.profile.password_credential_ref == "credential:mysql-production"


def test_profile_generation_fences_every_child_database_without_rewriting_children(
    tmp_path: Path,
) -> None:
    _service, snapshot = _snapshot(tmp_path)
    created = _invoke(
        snapshot,
        "profiles.create",
        "project-a",
        {
            "name": "Postgres",
            "provider": "postgresql",
            "host": "old.internal",
            "port": 5432,
            "username": "analyst",
            "password_credential_ref": "cred_datasource_password_postgres",
            "initial_database_name": "app",
        },
    )
    database = created.databases[0]
    old_ref = ResourceScopeRef(
        kind="dbfox.data.database",
        id=database.id,
        version="1:1",
    )
    resolver = snapshot.resource_resolvers[0].resolver
    assert resolver(old_ref).profile.host == "old.internal"

    updated = _invoke(
        snapshot,
        "profiles.update",
        "project-a",
        {
            "profile_id": created.profile.id,
            "expected_generation": 1,
            "name": "Postgres",
            "host": "new.internal",
            "port": 5432,
            "username": "analyst",
            "password_credential_ref": "cred_datasource_password_postgres",
            "is_read_only": False,
            "environment": "prod",
        },
    )
    assert updated.profile.connection_generation == 2
    assert updated.databases[0].resource_generation == 1
    with pytest.raises(ValueError, match="version"):
        resolver(old_ref)
    current = resolver(
        ResourceScopeRef(
            kind="dbfox.data.database",
            id=database.id,
            version="2:1",
        )
    )
    assert current.profile.host == "new.internal"


def test_project_boundary_and_cascade_are_enforced_in_dlc_state(tmp_path: Path) -> None:
    service, snapshot = _snapshot(tmp_path)
    created = _invoke(
        snapshot,
        "profiles.create",
        "project-a",
        {
            "name": "SQLite",
            "provider": "sqlite",
            "initial_database_name": "C:/data/local.db",
            "initial_database_display_name": "local.db",
        },
    )
    with pytest.raises(Exception):
        _invoke(
            snapshot,
            "databases.add",
            "project-b",
            {
                "profile_id": created.profile.id,
                "database_name": "foreign",
            },
        )
    deleted = _invoke(
        snapshot,
        "profiles.delete",
        "project-a",
        {"profile_id": created.profile.id},
    )
    assert deleted.deleted is True
    assert snapshot.resource_providers[0](None, "project-a") == ()
    state_path = service.storage_root / "data" / "dbfox.data" / "state.sqlite3"
    assert state_path.is_file()


def test_profile_validation_rejects_incomplete_or_mixed_connection_modes(
    tmp_path: Path,
) -> None:
    _service, snapshot = _snapshot(tmp_path)
    with pytest.raises(Exception, match="username"):
        _invoke(
            snapshot,
            "profiles.create",
            "project-a",
            {
                "name": "Incomplete MySQL",
                "provider": "mysql",
                "host": "db.internal",
                "password_credential_ref": "cred_datasource_password_incomplete",
            },
        )
    with pytest.raises(Exception, match="SQLite"):
        _invoke(
            snapshot,
            "profiles.create",
            "project-a",
            {
                "name": "Invalid SQLite",
                "provider": "sqlite",
                "host": "localhost",
                "initial_database_name": "C:/data/local.db",
            },
        )
    with pytest.raises(Exception, match="SSH"):
        _invoke(
            snapshot,
            "profiles.create",
            "project-a",
            {
                "name": "Invalid SSH",
                "provider": "postgresql",
                "host": "db.internal",
                "username": "analyst",
                "password_credential_ref": "cred_datasource_password_ssh",
                "ssh_enabled": True,
            },
        )


def test_database_identity_change_has_its_own_generation_fence(tmp_path: Path) -> None:
    _service, snapshot = _snapshot(tmp_path)
    created = _invoke(
        snapshot,
        "profiles.create",
        "project-a",
        {
            "name": "SQLite",
            "provider": "sqlite",
            "initial_database_name": "C:/data/old.db",
            "initial_database_display_name": "Old",
        },
    )
    database = created.databases[0]
    resolver = snapshot.resource_resolvers[0].resolver
    old_ref = ResourceScopeRef(
        kind="dbfox.data.database",
        id=database.id,
        version="1:1",
    )
    assert resolver(old_ref).database.database_name.endswith("old.db")

    updated = _invoke(
        snapshot,
        "databases.update",
        "project-a",
        {
            "database_id": database.id,
            "expected_generation": 1,
            "database_name": "C:/data/new.db",
            "display_name": "New",
        },
    )
    assert updated.resource_generation == 2
    with pytest.raises(ValueError, match="version"):
        resolver(old_ref)
    current = resolver(
        ResourceScopeRef(
            kind="dbfox.data.database",
            id=database.id,
            version="1:2",
        )
    )
    assert current.database.database_name.endswith("new.db")


def test_disabling_data_removes_capabilities_without_deleting_domain_state(
    tmp_path: Path,
) -> None:
    service, snapshot = _snapshot(tmp_path)
    created = _invoke(
        snapshot,
        "profiles.create",
        "project-a",
        {
            "name": "Local SQLite",
            "provider": "sqlite",
            "initial_database_name": str(tmp_path / "local.db"),
            "initial_database_display_name": "Local",
        },
    )

    service.set_desired_enabled("dbfox.data", False)
    disabled = ContributionCompiler(service.storage_root).compile(
        built_ins=BuiltinContributionSet()
    )
    assert disabled.active_dlcs == ()
    assert disabled.resource_providers == ()
    assert disabled.operations == ()
    assert disabled.completion_constraints == ()
    assert disabled.completion_supports == ()
    assert disabled.capability_guidance == ()
    assert disabled.credential_reference_probes == ()

    service.set_desired_enabled("dbfox.data", True)
    restored = ContributionCompiler(service.storage_root).compile(
        built_ins=BuiltinContributionSet()
    )
    groups = _invoke(restored, "profiles.list", "project-a", {})
    assert groups.profiles[0].profile.id == created.profile.id
    assert groups.profiles[0].databases[0].id == created.databases[0].id
