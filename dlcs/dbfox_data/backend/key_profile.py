"""Compile catalog keys into one aggregate SELECT. Only TrustGate can admit it."""
from __future__ import annotations

from dbfox_dlc_api import ToolInputError

from .contracts import FileDatasetHandle, QuerySourceHandle
from .sql.builder import catalog_identifier, catalog_table_identifier
from .sql.parser import normalize_dialect
from .store import DataStateStore
from .tool_contracts import KeyProfile, ProfileKey


def _groups(source: str, key: ProfileKey, dialect: str, *, right=False, paired=False) -> str:
    names = [catalog_identifier(name, dialect) for name in key.columns]
    projection = ", ".join(f"{name} AS k{i}" for i, name in enumerate(names))
    # SQLite equality uses the left column's collation. Grouping the right
    # by NOCASE first could conflate values distinct under a BINARY left key.
    if right and normalize_dialect(dialect) == "sqlite":
        names = [f"{name} COLLATE BINARY" for name in names]
    grouping = ", ".join(names)
    # CTEs may be inlined independently. IDs must survive re-evaluation.
    gid = f", ROW_NUMBER() OVER (ORDER BY {grouping}) AS gid" if paired else ""
    return f"SELECT {projection}, COUNT(*) AS freq{gid} FROM {source} GROUP BY {grouping}"


def profile_sql(store: DataStateStore, handle: QuerySourceHandle, profile: KeyProfile) -> tuple[str, int]:
    """Return the aggregate and the catalog revision used to bind every key."""
    sources = []
    try:
        def revision() -> int:
            return store.catalog_state(handle.id, expected_resource_version=handle.scope_version)["catalog_revision"]

        before = revision()
        for key in (profile.left, profile.right):
            if key is not None:
                table, columns = store.resolve_catalog_table(
                    handle.id, key.table, expected_resource_version=handle.scope_version)
                if not {col["column_name"] for col in columns}.issuperset(key.columns):
                    raise ToolInputError("Profile column unavailable. Check exact names with schema_inspect.")
                sources.append(catalog_table_identifier(table["schema_name"], table["table_name"], handle.dialect))
        if not before or revision() != before:
            raise ValueError("Catalog changed")
    except (ValueError, KeyError) as exc:
        raise ToolInputError("Profile requires an unambiguous current catalog table. Refresh or qualify the name.") from exc

    return _aggregate(profile, sources, handle.dialect), before


def dataset_profile_sql(handles: list[FileDatasetHandle], profile: KeyProfile) -> str:
    """No implicit casts across source boundaries. Text identifiers can contain significant zeros."""
    if len(handles) != 2 or not profile.right or (profile.left.table, profile.right.table) != ("s1", "s2"):
        raise ToolInputError("Profile exactly two datasets with left.table=s1 and right.table=s2.")
    types = []
    for handle, key in zip(handles, (profile.left, profile.right), strict=True):
        fields = {c.name: c.type for c in handle.columns}
        if not fields.keys() >= set(key.columns):
            raise ToolInputError("Key columns must be present in the selected datasets.")
        types.append([fields[name] for name in key.columns])
    if types[0] != types[1]:
        raise ToolInputError("Key types differ. Inspect formats and supply SQL with intentional conversions.")
    return _dataset_join(profile.left, profile.right)


def _dataset_join(left: ProfileKey, right: ProfileKey) -> str:
    """Equal-typed DuckDB datasets have one group per side per matching key.

    One full join keeps even eight-column keys inside the workbook SQL budget.
    """
    keys = [f"k{i}" for i in range(len(left.columns))]
    complete = " AND ".join(f"{key} IS NOT NULL" for key in keys)
    ctes = []
    for side, table, key in (("l", "s1", left), ("r", "s2", right)):
        names = [catalog_identifier(name, "duckdb") for name in key.columns]
        projection = ", ".join(f"{name} AS {alias}" for name, alias in zip(names, keys, strict=True))
        ctes.append(f"dbfox_{side} AS (SELECT {projection}, COUNT(*) AS n{side} FROM {table} "
                    f"GROUP BY {', '.join(names)})")
    ctes.append(f"pairs AS (SELECT nl, nr, {complete} AS valid FROM dbfox_l "
                f"FULL OUTER JOIN dbfox_r USING ({', '.join(keys)}))")
    measures = {}
    for prefix, n, m in (("left", "nl", "nr"), ("right", "nr", "nl")):
        measures.update({
            f"{prefix}_rows": f"SUM({n})",
            f"{prefix}_null_rows": f"SUM(CASE WHEN NOT valid THEN {n} END)",
            f"{prefix}_distinct_keys": f"COUNT(CASE WHEN valid THEN {n} END)",
            f"{prefix}_duplicate_rows": f"SUM(CASE WHEN valid THEN {n} - 1 END)",
            f"{prefix}_max_multiplicity": f"MAX(CASE WHEN valid THEN {n} END)",
            f"{prefix}_matched_rows": f"SUM(CASE WHEN {m} IS NOT NULL THEN {n} END)",
            f"{prefix}_matched_distinct_keys": "COUNT(nl * nr)",
            f"{prefix}_amplified_rows": f"SUM(CASE WHEN {m} > 1 THEN {n} END)",
            f"{prefix}_max_fanout": f"MAX(CASE WHEN {n} IS NOT NULL THEN {m} END)",
            f"{prefix}_unmatched_rows": f"SUM(CASE WHEN {m} IS NULL THEN {n} END)",
        })
    measures["inner_rows"] = "SUM(nl * nr)"
    measures["many_to_many_keys"] = "COUNT(CASE WHEN nl > 1 AND nr > 1 THEN 1 END)"
    summary = ", ".join(f"COALESCE({expr}, 0) AS {label}" for label, expr in measures.items())
    return "WITH " + ", ".join(ctes) + " SELECT " + summary + " FROM pairs"


def _aggregate(profile: KeyProfile, tables: list[str], dialect: str) -> str:
    keys = [f"k{i}" for i in range(len(profile.left.columns))]
    complete = " AND ".join(f"{key} IS NOT NULL" for key in keys)
    ctes = []
    for index, key in enumerate((profile.left, profile.right)):
        if key is not None:
            groups = _groups(tables[index], key, dialect, right=index == 1, paired=profile.right is not None)
            ctes.append(f"dbfox_{'lr'[index]} AS ({groups})")
    columns = ", ".join(keys)
    if profile.top_k is not None:
        return (f"WITH {ctes[0]} SELECT {columns}, freq, SUM(freq) OVER () AS total_rows, "
                f"COUNT(*) OVER () AS total_groups FROM dbfox_l "
                f"ORDER BY freq DESC, {columns} LIMIT {profile.top_k}")

    if profile.right:
        on = " AND ".join(f"a.{key} = b.{key}" for key in keys)
        ctes.append(f"""dbfox_pairs AS (
          SELECT a.gid AS lid, b.gid AS rid, a.freq AS n1, b.freq AS n2
          FROM dbfox_l a JOIN dbfox_r b ON {on}
        )""")

    outputs: list[str] = []
    sources = []
    for side, prefix in (("l", "left"), ("r", "right")):
        if side == "r" and not profile.right:
            break
        measures = {
            "rows": "SUM(freq)",
            "null_rows": f"SUM(CASE WHEN {complete} THEN 0 ELSE freq END)",
            "distinct_keys": f"COUNT(CASE WHEN {complete} THEN 1 END)",
            "duplicate_rows": f"SUM(CASE WHEN {complete} THEN freq - 1 ELSE 0 END)",
            "max_multiplicity": f"MAX(CASE WHEN {complete} THEN freq END)",
        }
        relation = f"dbfox_{side}"
        if profile.right:
            # Count matches per source row before aggregating. A hot key can
            # conceal both low key coverage and severe local amplification.
            opposite = "n2" if side == "l" else "n1"
            relation += (f" LEFT JOIN (SELECT {side}id, SUM({opposite}) AS fanout "
                         f"FROM dbfox_pairs GROUP BY {side}id) hits ON gid = {side}id")
            matched = "CASE WHEN fanout > 0 THEN freq ELSE 0 END"
            amplified = "CASE WHEN fanout > 1 THEN freq ELSE 0 END"
            if side == "r" and normalize_dialect(dialect) == "sqlite":
                # Summarize the right grain under its own column collations.
                relation = (f"(SELECT {columns}, SUM(freq) AS freq, SUM({matched}) AS matched, "
                            f"SUM({amplified}) AS amplified, MAX(fanout) AS fanout "
                            f"FROM {relation} GROUP BY {columns}) regrouped")
                matched, amplified = "matched", "amplified"
            measures["matched_rows"] = f"SUM({matched})"
            measures["matched_distinct_keys"] = "COUNT(CASE WHEN fanout > 0 THEN 1 END)"
            measures["amplified_rows"] = f"SUM({amplified})"
            measures["max_fanout"] = "MAX(fanout)"
            if side == "l":
                measures["inner_rows"] = "SUM(freq * fanout)"
                measures["many_to_many_keys"] = "COUNT(CASE WHEN freq > 1 AND fanout > 1 THEN 1 END)"
        summary = ", ".join(f"COALESCE({expr}, 0) AS {prefix}_{label}" for label, expr in measures.items())
        sources.append(f"(SELECT {summary} FROM {relation}) s{side}")
        outputs.extend(f"{prefix}_{label}" for label in measures if label not in ("inner_rows", "many_to_many_keys"))
        if profile.right:
            outputs.append(f"{prefix}_rows - {prefix}_matched_rows AS {prefix}_unmatched_rows")
    if profile.right:
        outputs.extend(("left_inner_rows AS inner_rows", "left_many_to_many_keys AS many_to_many_keys"))
    return "WITH " + ", ".join(ctes) + " SELECT " + ", ".join(outputs) + " FROM " + " CROSS JOIN ".join(sources)
