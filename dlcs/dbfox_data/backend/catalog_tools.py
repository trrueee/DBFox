"""Catalog tools contributed by the dbfox.data System DLC."""

from __future__ import annotations

import hashlib
from itertools import zip_longest
import json
from typing import Any
from pydantic import ValidationError

from dbfox_dlc_api import (
    BaseTool,
    ExtensionToolRunContext,
    ToolExecutionSpec,
    ToolResourceRequirement,
    ToolInputError,
    ToolObservationProjection,
    ToolPolicy,
    ToolPresentation,
    ToolSemanticSpec,
)

from .catalog_graph import cross_source_paths
from .catalog_index import compact, fold, tokens as search_tokens
from .catalog_knowledge import inspected_knowledge, reviewed_keys, search_clock
from .catalog_notes import inspect_notes
from .catalog_pack import method
from .connection import DataConnectionBoundary
from .contracts import (
    ComputeBundleSource, ComputeResultSource, DatabaseHandle, FileDatasetHandle,
    ParquetExchangeSource, FlowPythonSource, PythonExchangeSource, ResultDatasetSource, TabularFileSource, WorkbookSource,
)
from .database_selection import select_database
from .inventory import InspectedTable
from .published_window import published_guide
from .resource_kind import DATABASE_RESOURCE_KIND
from .store import MAX_CATALOG_TOKENS, DataStateStore, current_catalog_revision
from .workbench import DataCatalogWorkbench
from .tool_contracts import (
    CatalogOverviewOutput,
    CatalogRefreshOutput,
    DatabaseTargetInput,
    InspectionCursor,
    SchemaDiscoverInput,
    SchemaDiscoverOutput,
    SchemaInspection,
    SchemaInspectInput,
    SchemaInspectOutput,
    SchemaListInput,
    SchemaListOutput,
    SchemaSearchInput,
    SchemaSearchOutput,
    SearchResultSet,
    SqlValidateInput,
)


def _encoded(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()


def _scope(output):
    return {key: output[key] for key in ("database_id", "resource_version", "catalog_revision")}


class _CatalogTool:
    def __init__(
        self,
        store: DataStateStore,
        connection: DataConnectionBoundary,
    ) -> None:
        self._store = store
        self._connection = connection
        self._workbench = DataCatalogWorkbench(store, connection)

    def cancel(self, invocation_id: str) -> None:
        self._connection.cancel(invocation_id)


class CatalogToolOverview(CatalogOverviewOutput):
    dataset: dict[str, Any] | None = None


def _dataset_info(handle: FileDatasetHandle) -> dict[str, Any]:
    source = handle.source
    info: dict[str, Any] = dict(created_at=handle.created_at, row_count=handle.row_count,
                                column_count=handle.catalog_table()["columns_count"])
    if isinstance(source, ComputeBundleSource):
        info.update(prepared=True, input_ids=[item.resource.id for item in source.inputs])
        return info
    info["table"] = "main.data"
    if isinstance(source, (WorkbookSource, TabularFileSource)):
        info.update(attachment_id=source.attachment_id, content_sha256=source.content_sha256)
        if isinstance(source, WorkbookSource):
            info.update(sheet=source.sheet, header_row=source.header_row)
    if isinstance(source, ResultDatasetSource):
        info["result_artifact_id"] = source.result_artifact_id
    if isinstance(source, (ParquetExchangeSource, FlowPythonSource, PythonExchangeSource)):
        info.update(verification=source.verification, input_ids=[item.resource.id for item in source.inputs])
    if isinstance(source, ParquetExchangeSource):
        info.update(filename=source.filename, parquet_sha256=source.parquet_sha256)
    if isinstance(source, ComputeResultSource):
        info["input_ids"] = [item.resource.id for item in source.computation.inputs]
    return info


class CatalogOverviewTool(
    _CatalogTool,
    BaseTool[DatabaseTargetInput, CatalogToolOverview],
):
    name = "catalog_overview"
    group = "catalog"
    description = (
        "Return a bounded overview of the selected database catalog, including "
        "resource version, supported source operations, refresh state, revision, "
        "table count, and schema summaries. For saved datasets, see row count, creation time "
        "and available source references including imported Parquet fingerprints."
    )
    input_model = DatabaseTargetInput
    output_model = CatalogToolOverview
    version = "3"
    policy = ToolPolicy(risk_level="safe")
    execution = ToolExecutionSpec(
        recovery="retry_safe",
        capabilities=("filesystem_read",),
        required_resources=(ToolResourceRequirement(kind=DATABASE_RESOURCE_KIND, selector_field="database_id"),),
        concurrency="parallel_safe",
    )
    semantics = ToolSemanticSpec(
        produces=("dbfox.data.environment_profile", "dbfox.data.schema_metadata")
    )
    presentation = ToolPresentation(title="了解数据库目录", category="explore")

    def run(
        self,
        tool_input: DatabaseTargetInput,
        context: ExtensionToolRunContext,
    ) -> CatalogToolOverview:
        _ref, handle = select_database(context, tool_input.database_id)
        overview = self._workbench.overview(handle)
        return CatalogToolOverview(**overview.model_dump(),
                                   dataset=_dataset_info(handle) if isinstance(handle, FileDatasetHandle) else None)

    def project_observation(self, *, status, output, artifacts):
        if status != "success":
            return ToolObservationProjection(summary="数据库目录概览获取失败。")
        return ToolObservationProjection(
            summary=f"数据库目录概览已获取，共 {int(output.get('table_count') or 0)} 张表。",
            facts={
                "database_name": output.get("database_name"),
                **({"dataset": output["dataset"]} if output.get("dataset") else {}),
                "database_id": output.get("database_id"),
                "resource_version": output.get("resource_version"),
                "dialect": output.get("dialect"),
                "capabilities": output.get("capabilities"),
                "catalog_status": output.get("catalog_status"),
                "table_count": output.get("table_count"),
                "catalog_revision": output.get("catalog_revision"),
                "schemas": list(output.get("schemas") or [])[:30],
            },
        )


class CatalogRefreshTool(
    _CatalogTool,
    BaseTool[DatabaseTargetInput, CatalogRefreshOutput],
):
    name = "catalog_refresh"
    group = "catalog"
    description = (
        "Read the selected database metadata and atomically replace DBFox's local "
        "catalog. This never modifies the remote database."
    )
    input_model = DatabaseTargetInput
    output_model = CatalogRefreshOutput
    version = "2"
    policy = ToolPolicy(risk_level="safe")
    execution = ToolExecutionSpec(
        timeout_seconds=120,
        recovery="retry_safe",
        capabilities=("network", "filesystem_read"),
        required_resources=(ToolResourceRequirement(kind=DATABASE_RESOURCE_KIND, selector_field="database_id"),),
    )
    semantics = ToolSemanticSpec(
        produces=("dbfox.data.environment_profile", "dbfox.data.schema_metadata")
    )
    presentation = ToolPresentation(
        title="刷新数据库目录",
        category="explore",
        progress="indeterminate",
    )

    def run(
        self,
        tool_input: DatabaseTargetInput,
        context: ExtensionToolRunContext,
    ) -> CatalogRefreshOutput:
        _ref, handle = select_database(context, tool_input.database_id)
        if context.is_cancelled():
            raise ToolInputError("Catalog refresh was cancelled.")
        try:
            return self._workbench.refresh(
                handle,
                invocation_id=context.invocation_id,
                cancellation_probe=context.is_cancelled,
            )
        except ToolInputError:
            raise
        except Exception as exc:
            raise ToolInputError("Database catalog refresh failed.") from exc

    def project_observation(self, *, status, output, artifacts):
        if status != "success":
            return ToolObservationProjection(summary="数据库目录刷新失败。")
        return ToolObservationProjection(
            summary=f"数据库目录已刷新，共 {int(output.get('table_count') or 0)} 张表。",
            facts={
                "database_id": output.get("database_id"),
                "status": output.get("status"),
                "refreshed_at": output.get("refreshed_at"),
                "table_count": output.get("table_count"),
                "schema_count": output.get("schema_count"),
                "catalog_revision": output.get("catalog_revision"),
            },
        )


class SchemaListTool(
    _CatalogTool,
    BaseTool[SchemaListInput, SchemaListOutput],
):
    name = "schema_list"
    group = "catalog"
    description = (
        "Browse bounded table summaries from the local catalog with a stable cursor."
    )
    input_model = SchemaListInput
    output_model = SchemaListOutput
    version = "2"
    policy = ToolPolicy(risk_level="safe")
    execution = ToolExecutionSpec(
        recovery="retry_safe",
        capabilities=("filesystem_read",),
        required_resources=(ToolResourceRequirement(kind=DATABASE_RESOURCE_KIND, selector_field="database_id"),),
        concurrency="parallel_safe",
    )
    semantics = ToolSemanticSpec(produces=("dbfox.data.schema_metadata",))
    presentation = ToolPresentation(title="浏览数据表", category="explore")

    def run(
        self,
        tool_input: SchemaListInput,
        context: ExtensionToolRunContext,
    ) -> SchemaListOutput:
        _ref, handle = select_database(context, tool_input.database_id)
        return self._workbench.list_tables(handle, tool_input)

    def project_observation(self, *, status, output, artifacts):
        if status != "success":
            return ToolObservationProjection(summary="数据表目录浏览失败。")
        return ToolObservationProjection(
            summary=f"已浏览 {int(output.get('returned_count') or 0)} 张表。",
            facts={
                "tables": list(output.get("tables") or []),
                "returned_count": output.get("returned_count"),
                "next_cursor": output.get("next_cursor"),
                "has_more": output.get("has_more"),
                "catalog_revision": output.get("catalog_revision"),
            },
        )


class SchemaSearchTool(
    _CatalogTool,
    BaseTool[SchemaSearchInput, SchemaSearchOutput],
):
    name = "schema_search"
    group = "catalog"
    description = (
        "Search names, comments, shared aliases and unverified project notes. "
        "Use schema_inspect(note_id) for agent_note hits. "
        "For more hits repeat one expression from queries[query_index] with its cursor. "
        "Combine co-occurring fields in a query, separate independent concepts. "
        "Measure key multiplicity with sql_validate(profile) then sql_execute_readonly before joining."
    )
    input_model = SchemaSearchInput
    output_model = SchemaSearchOutput
    version = "8"
    policy = ToolPolicy(risk_level="safe")
    execution = ToolExecutionSpec(
        recovery="retry_safe",
        capabilities=("filesystem_read",),
        required_resources=(ToolResourceRequirement(kind=DATABASE_RESOURCE_KIND, selector_field="database_id"),),
        concurrency="parallel_safe",
    )
    semantics = ToolSemanticSpec(produces=("dbfox.data.schema_metadata",))
    presentation = ToolPresentation(title="查找相关表和字段", category="explore")

    def run(
        self,
        tool_input: SchemaSearchInput,
        context: ExtensionToolRunContext,
    ) -> SchemaSearchOutput:
        ref, handle = select_database(context, tool_input.database_id)
        if ref.version != handle.scope_version:
            raise ToolInputError("Database scope changed before catalog search.")
        queries = [(query, search_tokens(query, MAX_CATALOG_TOKENS, distinct_tables=tool_input.distinct_tables))
                   for query in tool_input.queries]
        try:
            revision, batches, graph = self._store.search_catalog(
                handle.id,
                queries,
                tool_input.limit_per_query,
                cursor=tool_input.cursor,
                distinct_tables=tool_input.distinct_tables,
                expected_resource_version=handle.scope_version,
            )
        except ValueError as exc:
            raise ToolInputError("Search scope or version changed, or cursor is invalid. Check the source and repeat without cursor.") from exc
        searches: list[SearchResultSet] = []
        candidates: dict[tuple[str, str, str, str], dict[str, Any]] = {}
        for (query, tokens), results in zip(queries, batches, strict=True):
            searches.append(
                SearchResultSet(
                    query=query,
                    engine="sqlite_catalog",
                    tokens=list(tokens),
                    results=results,
                    returned_count=len(results),
                )
            )
            for item in results:
                key = (
                    str(item.get("type") or ""),
                    str(item.get("schema_name") or ""),
                    str(item.get("table_name") or ""),
                    str(item.get("column_name") or ""),
                )
                candidate = candidates.get(key)
                if candidate is None:
                    candidate = dict(item)
                    candidate["matched_queries"] = [query]
                    candidates[key] = candidate
                else:
                    candidate["matched_queries"].append(query)
                    if item.get("confirmed_match"):
                        candidate["confirmed_match"] = item["confirmed_match"]
                    if item.get("agent_note"):
                        candidate.setdefault("agent_note", item["agent_note"])
                    if item.get("matched_terms"):
                        candidate["matched_terms"] = list(dict.fromkeys(
                            [*candidate.get("matched_terms", []), *item["matched_terms"]]))[:8]
                    if item.get("term_variants"):
                        candidate["term_variants"] = {**candidate.get("term_variants", {}), **item["term_variants"]}
                    for field in ("matched_fields", "reasons"):
                        candidate[field] = list(dict.fromkeys([*candidate[field], *item[field]]))
                    candidate["score"] = max(
                        float(candidate.get("score") or 0),
                        float(item.get("score") or 0),
                    )
        ranked = sorted(
            candidates.values(),
            key=lambda item: (
                -float(item.get("score") or 0),
                str(item.get("schema_name") or ""),
                str(item.get("name") or ""),
            ),
        )
        return SchemaSearchOutput(
            database_id=handle.id, resource_version=handle.scope_version,
            searches=searches,
            **graph,
            unmatched_queries=[s.query for s in searches if not s.returned_count],
            candidates=ranked,
            returned_count=len(ranked),
            catalog_revision=revision,
        )

    def project_observation(self, *, status, output, artifacts):
        if status != "success":
            return ToolObservationProjection(summary="数据库对象搜索失败。")
        candidates = list(output.get("candidates") or [])
        facts = {
            **_scope(output),
            "returned_count": len(candidates),
            **{key: output[key] for key in ("table_context", "join_paths", "hints", "unmatched_queries", "continuations")
               if output.get(key)},
        }
        paths = output.get("join_paths") or []
        if paths:
            facts["relationship_scope"] = "verified refers to declared constraints only. No row or business checks."
        if paths and len(output["searches"]) > 1:
            drafts = []
            for index, path in enumerate(paths):
                for leg, step in enumerate(path["steps"]):
                    # Dotted identifiers cannot be faithfully flattened into the profile contract.
                    if any("." in part for end in ("from", "to") for part in step[end]):
                        continue
                    profile = {
                        side: {"table": ".".join(filter(None, step[end])),
                               "columns": [pair[i] for pair in step["columns"]]}
                        for i, (side, end) in enumerate((("left", "from"), ("right", "to")))
                    }
                    try:
                        draft = SqlValidateInput.model_validate({"database_id": output["database_id"], "profile": profile})
                    except ValidationError:
                        continue  # Never suggest a partial composite key.
                    proposal = {"path_index": index, "step_index": leg,
                                "sql_validate_input": draft.model_dump(mode="json", exclude_defaults=True)}
                    if len(_encoded([*drafts, proposal])) <= 4800:
                        drafts.append(proposal)
            if drafts:
                if len(paths) == 1 and len(paths[0]["steps"]) == 1:
                    facts["sql_validate_input"] = drafts[0]["sql_validate_input"]
                else:
                    facts["edge_profiles"] = drafts
                facts["hints"] = [*facts.get("hints", []),
                    "Each sql_validate_input measures only one edge. Path and step indexes are zero-based. "
                    "Use sql_validate then sql_execute_readonly with its validation_artifact_id. "
                    "Coverage and fanout do not prove business roles or whole-path grain."]
        # Preserve each query's actual leader even when a merged score came from a different intent.
        leaders = {(hit["schema_name"], hit["name"], hit["type"])
                   for group in output["searches"] for hit in group["results"][:1]}
        selected = []
        omitted = set()
        remaining = 30_000 - len(_encoded(facts))
        for candidate in sorted(candidates, key=lambda c: (c["schema_name"], c["name"], c["type"]) not in leaders):
            size = len(_encoded(candidate)) + 1
            if size <= remaining:
                selected.append(candidate)
                remaining -= size
            else:
                omitted.update(candidate["matched_queries"])
        if omitted:
            repeat = [i for i, group in enumerate(output["searches"]) if group["query"] in omitted]
            facts["repeat_in_schema_search"] = repeat
            facts["continuations"] = [p for p in facts.get("continuations", []) if p["query_index"] not in repeat]
        return ToolObservationProjection(
            summary=f"数据库对象搜索完成，得到 {len(candidates)} 个候选项。",
            facts={
                **facts,
                "candidates": [c for c in candidates if c in selected],
                "projection_truncated": len(candidates) > len(selected),
            },
        )


class SchemaDiscoverTool(_CatalogTool, BaseTool[SchemaDiscoverInput, SchemaDiscoverOutput]):
    name = "schema_discover"
    group = "catalog"
    description = (
        "Compare the same concepts across 2-8 selected databases or prepared files. Returns per-source "
        "matches, field types, query indexes (zero based) and tentative cross-source key pairs. "
        "No source rows read. Narrow with schema_search and verify with schema_inspect. "
        "Cross-source hypotheses do not prove identity, coverage or cardinality."
    )
    input_model = SchemaDiscoverInput
    output_model = SchemaDiscoverOutput
    version = "4"
    policy = ToolPolicy(risk_level="safe")
    execution = ToolExecutionSpec(
        recovery="retry_safe", capabilities=("filesystem_read",), concurrency="parallel_safe",
        required_resources=(ToolResourceRequirement(kind=DATABASE_RESOURCE_KIND, selector_field="database_ids"),),
    )
    semantics = ToolSemanticSpec(produces=("dbfox.data.schema_metadata",))
    presentation = ToolPresentation(title="跨来源查找数据", category="explore")

    def run(self, tool_input: SchemaDiscoverInput, context: ExtensionToolRunContext) -> SchemaDiscoverOutput:
        selected = [select_database(context, uid) for uid in tool_input.database_ids]
        queries = [(q, search_tokens(q, MAX_CATALOG_TOKENS, distinct_tables=tool_input.distinct_tables))
                   for q in tool_input.queries]
        tables, sources = [], []
        matched = set()
        # Reserve space for links and give each source an independent share of the observation.
        budget = (25_000 - 2 * len(_encoded(tool_input.queries))) // len(selected)
        with self._store._connect() as db:
            def stamp(ref, handle):
                if ref.version != handle.scope_version or ref.id != handle.id:
                    raise ToolInputError("Resource changed before discovery.")
                if isinstance(handle, FileDatasetHandle):
                    if self._store.get_file_dataset(ref.id) != handle:
                        raise ToolInputError("Prepared dataset changed during discovery.")
                    return 1, None
                return current_catalog_revision(db, ref.id, ref.version), search_clock(db, ref.id)

            try:
                before = [stamp(*pair) for pair in selected]
                for (ref, handle), (revision, _) in zip(selected, before, strict=True):
                    if context.is_cancelled():
                        raise ToolInputError("Discovery cancelled.")
                    current, batches, page = self._store.search_catalog(
                        ref.id, queries, 4, expected_resource_version=ref.version, include_neighborhood=False,
                        distinct_tables=tool_input.distinct_tables,
                    )
                    if current != revision:
                        raise ValueError("Catalog changed")
                    hits: list[dict] = []
                    source = dict(database_id=ref.id, resource_version=ref.version, catalog_revision=current,
                                  dialect=handle.dialect, matches=hits, truncated=bool(page.get("continuations")))
                    # Reserve cursor bytes before spending this source's share on matches.
                    if page.get("continuations"):
                        source["continuations"] = page["continuations"]
                    if not current:
                        source["needs_refresh"] = True
                    sources.append(source)
                    omitted = set()
                    local: dict[tuple[str, str], dict[str, str | None]] = {}
                    for group in zip_longest(*batches):
                        for index, hit in enumerate(group):
                            if hit is None:
                                continue
                            matched.add(index)
                            if index in omitted:
                                continue
                            schema, name = hit["schema_name"], hit["table_name"]
                            key = schema, name
                            if key not in local:
                                if len(local) >= min(6, 24 // len(selected)):
                                    source["truncated"] = True
                                    omitted.add(index)
                                    continue
                                table, columns = self._store.resolve_catalog_table(
                                    ref.id, name, exact_schema=schema, expected_resource_version=ref.version,
                                )
                                local[key] = {c["column_name"]: c["data_type"] for c in columns}
                                reviews = reviewed_keys(db, ref.id, ref.version, revision, table["id"])
                                tables.append(dict(database_id=ref.id, schema_name=schema, table_name=name,
                                                   columns=columns, reviewed_keys=reviews))
                            column = hit.get("column_name")
                            entry = dict(query=index, schema_name=schema, table_name=name, reasons=hit["reasons"])
                            for field in ("confirmed_match", "agent_note", "matched_terms", "primary_key_member",
                                          "foreign_key_member", "captured_rows", "row_count_estimate"):
                                if field in hit:
                                    entry[field] = hit[field]
                            if note := hit.get("column_comment" if column else "table_comment"):
                                entry["comment"] = note
                            if hit.get("term_variants"):
                                entry["term_variants"] = hit["term_variants"]
                            if column:
                                entry.update(column_name=column, data_type=local[key].get(column))
                            if hit.get("related_columns"):
                                entry["related_columns"] = hit["related_columns"]
                            hits.append(entry)
                            if len(_encoded(source)) > budget:
                                hits.pop()
                                source["truncated"] = True
                                omitted.add(index)
                    # A compact comparison can omit even a first-page row. A
                    # continuation past it would silently skip that candidate.
                    if omitted:
                        source["repeat_in_schema_search"] = sorted(omitted)
                    more = [p for p in page.get("continuations", []) if p["query_index"] not in omitted]
                    if more:
                        source["continuations"] = more
                    else:
                        source.pop("continuations", None)
                paths = cross_source_paths(tables)
                db.execute("BEGIN")
                if [stamp(*pair) for pair in selected] != before:
                    raise ValueError("Catalog changed")
            except (ValueError, KeyError) as exc:
                raise ToolInputError("Catalog changed or table name is ambiguous. Check the selected sources.") from exc
        return SchemaDiscoverOutput(
            queries=tool_input.queries, sources=sources, cross_source_paths=paths,
            unmatched_queries=[q for i, q in enumerate(tool_input.queries) if i not in matched],
        )

    def project_observation(self, *, status, output, artifacts):
        if status != "success":
            return ToolObservationProjection(summary="跨来源查找失败。")
        return ToolObservationProjection(summary=f"已比较 {len(output['sources'])} 个来源。", facts=output)


def _inspection_page(item: SchemaInspection, scope: dict, cursor: InspectionCursor | None,
                     budget: int, terms: list[str] | None = None) -> SchemaInspection:
    """Page after checking knowledge against the complete live shape, before runtime size checks."""
    if terms is None and cursor is None and len(item.model_dump_json().encode()) <= budget:
        return item
    table = item.details
    if not isinstance(table, InspectedTable):
        if terms is not None:
            raise ToolInputError("Use column_terms on a table, not an individual column.")
        if cursor:
            raise ToolInputError("Inspection cursor requires a table.")
        return item
    digest = hashlib.sha256(_encoded([scope, terms]) + item.model_dump_json().encode()).hexdigest()
    if terms is not None:
        needles = [(fold(word.strip()), compact(word)) for word in terms]
        if any(not text for text, _ in needles):
            raise ToolInputError("Column terms must not be blank.")

        def relevant(column):
            name = compact(column.name)
            fields = [fold(v) for v in (column.name, column.type, column.comment or "")]
            return any((key and key in name) or any(text in field for field in fields)
                       for text, key in needles)

        columns = [c for c in table.columns if relevant(c)] if needles else []
        selection = dict(total=len(table.columns), matched=len(columns), terms=terms)
        if len(columns) < len(table.columns):
            selection["omitted_by_filter"] = len(table.columns) - len(columns)
            selection["scope_note"] = (
                "Filtered metadata cannot establish that a column is absent. "
                "Omit column_terms to inspect all columns, following any next_cursor."
            )
        table = table.model_copy(update={"columns": columns})
        item = item.model_copy(update={"details": table, "column_scope": selection})
        if cursor is None and len(item.model_dump_json().encode()) <= budget:
            return item
    sections = ("primary_key", "columns", "foreign_keys_out", "foreign_keys_in", "indexes")
    counts = {key: len(getattr(table, key)) for key in sections}
    if cursor and (cursor.fingerprint != digest or cursor.offset >= counts[cursor.section]):
        raise ToolInputError("Inspection changed or cursor is invalid. Inspect the table again without cursor.")
    page: dict[str, list[Any]] = {key: [] for key in sections}
    header = item.model_copy(update={"details": table.model_copy(update=page)})
    remaining = budget - len(header.model_dump_json().encode()) - 400
    start = sections.index(cursor.section) if cursor else 0
    next_cursor = None
    for key in sections[start:]:
        offset = cursor.offset if cursor and key == cursor.section else 0
        values = getattr(table, key)
        for index in range(offset, len(values)):
            value = values[index]
            size = len(_encoded(value) if isinstance(value, str) else value.model_dump_json().encode()) + 1
            if size > remaining:
                if not any(page.values()):
                    raise ToolInputError("Metadata entry too large. Inspect a single table or named column.")
                next_cursor = InspectionCursor(fingerprint=digest, section=key, offset=index)
                break
            page[key].append(value)
            remaining -= size
        if next_cursor:
            break
    return item.model_copy(update={"details": table.model_copy(update=page),
                                   "section_counts": counts, "next_cursor": next_cursor})


class SchemaInspectTool(
    _CatalogTool,
    BaseTool[SchemaInspectInput, SchemaInspectOutput],
):
    name = "schema_inspect"
    group = "catalog"
    description = (
        "Live-inspect one to five authorized database tables or columns, including "
        "keys, indexes, and relationships. Narrow wide tables using column_terms. "
        "Continue with one target and its next_cursor before assuming a field or constraint is absent."
    )
    input_model = SchemaInspectInput
    output_model = SchemaInspectOutput
    version = "8"
    policy = ToolPolicy(risk_level="safe")
    execution = ToolExecutionSpec(
        recovery="retry_safe",
        capabilities=("network", "filesystem_read"),
        required_resources=(ToolResourceRequirement(kind=DATABASE_RESOURCE_KIND, selector_field="database_id"),),
    )
    semantics = ToolSemanticSpec(produces=("dbfox.data.schema_metadata",))
    presentation = ToolPresentation(title="检查数据库对象", category="explore")

    def run(
        self,
        tool_input: SchemaInspectInput,
        context: ExtensionToolRunContext,
    ) -> SchemaInspectOutput:
        ref, handle = select_database(context, tool_input.database_id)
        if ref.id != handle.id or ref.version != handle.scope_version:
            raise ToolInputError("Database scope changed before schema inspection.")
        try:
            if isinstance(handle, DatabaseHandle):
                current = self._store.resolve_project_database(handle.project_id, handle.id)
                if (current.scope_version != handle.scope_version or current.database.status != "active"
                        or current.profile.status != "active"):
                    raise ToolInputError("Database scope changed before schema inspection.")
            output = self._workbench.inspect(
                handle,
                tool_input,
                invocation_id=context.invocation_id,
                cancellation_probe=context.is_cancelled,
            )
            if context.is_cancelled():
                raise ToolInputError("Inspection cancelled.")
            extra = {}
            if isinstance(handle, DatabaseHandle):
                tables = [i.details for i in output.inspections if isinstance(i.details, InspectedTable)]
                guide = published_guide(self._store, handle, tables)
                if guide is not None:
                    extra["published_guide"] = guide
                notes = inspected_knowledge(self._store, handle, output.catalog_revision, tables,
                                            tool_input.knowledge_term)
                if notes is not None:
                    extra["catalog_knowledge"] = notes
                if not tool_input.cursor or tool_input.note_id or tool_input.notes_before:
                    reports = inspect_notes(self._store, handle, output.catalog_revision, tables,
                                            tool_input.note_id, tool_input.notes_before)
                    if reports:
                        extra["agent_notes"] = reports
            if tool_input.method:
                extra["method"] = method(tool_input.method)
            scope = {"database_id": handle.id, "resource_version": handle.scope_version,
                     "catalog_revision": output.catalog_revision}
            omitted = []
            # Preserve at least half of the observation for structure. Never split a reviewed definition.
            selected_notes = tool_input.note_id or tool_input.notes_before
            optional = (("catalog_knowledge", "agent_notes") if selected_notes
                        else ("agent_notes", "catalog_knowledge"))
            for key in ("method", "published_guide", *optional):
                if len(_encoded(extra)) > 14_000 and key in extra:
                    del extra[key]
                    omitted.append(key)
            budget = (30_000 - len(_encoded(extra))) // len(output.inspections)
            pages = [_inspection_page(item, scope, tool_input.cursor, budget, tool_input.column_terms)
                     for item in output.inspections]
            return output.model_copy(update={**extra, "inspections": pages, "omitted_context": omitted})
        except ToolInputError:
            raise
        except Exception as exc:
            raise ToolInputError("Database object inspection failed.") from exc

    def project_observation(self, *, status, output, artifacts):
        if status != "success":
            return ToolObservationProjection(summary="数据库对象结构检查失败。")
        inspections = list(output.get("inspections") or [])
        return ToolObservationProjection(
            summary=f"已检查 {len(inspections)} 个数据库对象。",
            facts={
                **{key: output[key] for key in ("method", "catalog_knowledge", "published_guide", "agent_notes")
                   if output.get(key)},
                "inspections": inspections,
                "inspection_count": len(inspections),
                **_scope(output),
                "omitted_context": output["omitted_context"],
            },
        )
