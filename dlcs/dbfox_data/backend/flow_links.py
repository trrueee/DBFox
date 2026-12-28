"""Project catalog roles onto simple SELECTs. Derived or ambiguous columns stay unknown."""
from sqlglot import exp
from sqlglot.errors import SqlglotError

from .catalog_graph import cross_source_paths
from .catalog_knowledge import reviewed_keys
from .catalog_memory import table_memory
from .contracts import DatabaseHandle
from .dataset_compute import _Request
from .sql.readonly_query import parse_single_readonly_query
from .store import current_catalog_revision


class Candidate(_Request):
    basis: str
    columns: list[tuple[str, str]]
    differences: list[str]
    ambiguous: bool


class Links(_Request):
    candidates: list[Candidate]


def _project(store, project, step, *, grain=False):
    if step.kind != "source":
        return None
    handle = store.resolve_project_database(project, step.database_id)
    if (not isinstance(handle, DatabaseHandle) or handle.scope_version != step.resource_version
            or handle.dialect not in {"sqlite", "mysql", "postgresql"}):
        return None
    tree = parse_single_readonly_query(step.code, handle.dialect)
    tables = list(tree.find_all(exp.Table))
    if not isinstance(tree, exp.Select) or len(tables) != 1 or tree.args.get("with_"):
        return None
    relation = tables[0]
    table, fields = store.resolve_catalog_table(handle.id, relation.name, exact_schema=relation.db or None,
                                                expected_resource_version=handle.scope_version)
    projection = {}
    for item in tree.expressions:
        col = item.this if isinstance(item, exp.Alias) else item
        if isinstance(col, exp.Column) and isinstance(col.this, exp.Identifier):
            projection[col.name] = item.alias_or_name
    if len({v.casefold() for v in projection.values()}) != len(projection):
        return None
    primary = [c["column_name"] for c in fields if c.get("is_primary_key")]
    if not grain and not projection.keys() >= set(primary):
        return None  # Never suggest a partial composite primary key.
    columns = [dict(c, column_name=projection[c["column_name"]]) for c in fields if c["column_name"] in projection]
    with store._connect() as db:
        revision = current_catalog_revision(db, handle.id, handle.scope_version)
        keys = reviewed_keys(db, handle.id, handle.scope_version, revision, table["id"])
    if grain:
        if not revision or tree.args.get("group") or tree.args.get("distinct") or tree.find(exp.AggFunc):
            return []
        candidates = []
        if primary:
            candidates.append(("physical", primary))
        for entry in table_memory(store, handle, revision, table["id"], keys_only=True):
            candidates.append((entry["kind"], entry["grain_keys"]))
        return [(basis, tuple(projection[n] for n in names)) for basis, names in candidates
                if projection.keys() >= set(names)]
    reviews = [dict(k, roles={role: projection[name] for role, name in k["roles"].items()})
               for k in keys if projection.keys() >= set(k["roles"].values())]
    return dict(database_id=handle.id, schema_name=table["schema_name"], table_name=table["table_name"],
                columns=columns, reviewed_keys=reviews)


def suggest(store, req, context):
    try:
        a, b = [_project(store, context.project_id, item) for item in req.sources]
    except (KeyError, ValueError, SqlglotError):
        return Links(candidates=[])
    candidates = []
    if a and b:
        for path in cross_source_paths([a, b]):
            edge = path["steps"][0]
            columns = edge["columns"]
            if edge["from"][0] != a["database_id"]:
                columns = [(r, l) for l, r in columns]
            candidates.append(Candidate(basis=path["evidence"], columns=columns,
                                        differences=edge.get("check_differences", []), ambiguous=path["ambiguous"]))
    return Links(candidates=candidates)
