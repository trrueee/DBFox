"""Bounded join navigation over one caller-authorized catalog snapshot."""
from __future__ import annotations

from collections import defaultdict, deque
from itertools import combinations, islice, product
import json
import re
import sqlite3

from .catalog_index import compact


_Table = tuple[str, str]
_MAX_TABLES = 6
_EDGE_BUDGET = 128


def _edges(db, database_id, frontier):
    # Restrict both ends. An omitted schema means the child's schema, never
    # the first table with a matching leaf name elsewhere in the catalog.
    values = ",".join("(?,?)" for _ in frontier)
    return db.execute(f"""
        WITH boundary(s,t) AS (VALUES {values})
        SELECT c.schema_name,c.table_name,p.schema_name,p.table_name,
               f.column_name,f.referenced_column,f.constraint_index
        FROM catalog_tables c
        JOIN catalog_foreign_keys f ON f.table_id=c.id
        JOIN catalog_tables p ON p.database_resource_id=c.database_resource_id
           AND p.schema_name=coalesce(nullif(f.referenced_schema,''),c.schema_name)
           AND p.table_name=f.referenced_table
        WHERE c.database_resource_id=? AND (
            (c.schema_name,c.table_name) IN boundary OR
            (p.schema_name,p.table_name) IN boundary)
        ORDER BY 1,2,3,4,7,5,6 LIMIT ?
    """, [*(part for table in sorted(frontier) for part in table), database_id, _EDGE_BUDGET + 1]).fetchall()


def _shortest(graph, start, end):
    # Keep a concrete alternative without enumerating a dense graph.
    queue = deque([start])
    paths = {start: [[]]}
    while queue:
        node = queue.popleft()
        depth = len(paths[node][0])
        if depth >= 3:
            continue
        for neighbor, step in graph[node]:
            if neighbor not in paths:
                paths[neighbor] = []
                queue.append(neighbor)
            routes = paths[neighbor]
            if not routes or len(routes[0]) == depth + 1:
                routes.extend([*path, step] for path in paths[node][:2 - len(routes)])
    return paths.get(end, [])


def _primary_keys(db, database_id, names):
    keys = defaultdict(list)
    if not names:
        return keys
    slots = ",".join("(?,?)" for _ in names)
    rows = db.execute(f"""
        WITH wanted(s,t) AS (VALUES {slots}), ranked AS (
            SELECT s,t,c.column_name,row_number() OVER (
                PARTITION BY a.id ORDER BY c.ordinal_position) AS number
            FROM wanted JOIN catalog_tables a ON a.schema_name=s AND a.table_name=t
            JOIN catalog_columns c ON c.table_id=a.id
            WHERE a.database_resource_id=? AND c.is_primary_key=1)
        SELECT s,t,column_name FROM ranked WHERE number<=17 ORDER BY s,t,number
    """, [*(part for table in sorted(names) for part in table), database_id])
    for schema, table, column in rows:
        keys[schema, table].append(column)
    return keys


_KEY_SUFFIX = re.compile(r"(.+?)(id|key|code|uuid|编号|编码|标识)$")
_GENERIC = {"row", "record", "line", "seq", "source", "external"}


def _family(dtype):
    # Group integer and text variants without coercing text into numbers.
    name = (dtype or "").casefold().split("(")[0].strip()
    if name in {"smallint", "int", "integer", "bigint", "int2", "int4", "int8", "int32", "int64", "long"}:
        return "int"
    if name in {"char", "varchar", "nvarchar", "character varying", "string", "text", "character"}:
        return "text"
    return name


def _fields(table):
    columns = table["columns"]
    primary = table.get("primary_key") or [c["column_name"] for c in columns if c.get("is_primary_key")]
    types = {}
    aliases = defaultdict(list)
    for col in columns:
        name = col["column_name"]
        types[name] = _family(col.get("data_type"))
        for label in (name, col.get("comment")):
            if not label or (label != name and (len(label) > 64 or not _KEY_SUFFIX.fullmatch(compact(label)))):
                continue
            # Keep role boundaries: billingCustomerId and shipping_customer_id
            # are two distinct alternatives.
            words = re.findall(r"[^\W_]+", re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", label))
            for i in range(min(4, len(words))):
                token = compact("".join(words[i:]))
                if i and not _KEY_SUFFIX.fullmatch(token):
                    continue
                aliases[token].append((compact("".join(words[:i])), name))
    return primary, types, aliases


def _entity(table):
    name = re.sub(r"\.(?:csv|parquet|xlsx|tsv)$", "", table[-1], flags=re.I)
    noun = compact(re.sub(r"^(dim|fact|tbl)_", "", name, flags=re.I))
    if noun.endswith("ies"):
        return noun[:-3] + "y"
    return noun[:-1] if noun.endswith("s") and not noun.endswith(("ss", "us")) else noun


def _direct(child, parent, fields):
    child_pk, types, aliases = fields[child]
    pk, parent_types, _ = fields[parent]
    if not parent_types or len(pk) > 8:
        return
    inferred = not pk
    # Without a PK, accept only explicit entity identifiers. No bare id=id.
    if inferred:
        entity = _entity(parent)
        identifiers = {entity + suffix for suffix in ("id", "key", "code", "编号", "编码")}
        targets = [[name] for name in parent_types if compact(name) in identifiers]
        if not targets:
            targets = [[name] for name in parent_types if compact(name) == "id"]
    else:
        targets = [pk]
    for target in targets:
        parts = []
        for key in target:
            kind = parent_types.get(key)
            if not kind:
                break
            token = compact(key)
            if token in {"id", "key", "code", "uuid", "编号", "编码"}:
                token = _entity(parent) + token
            elif len(target) == 1 and not _KEY_SUFFIX.fullmatch(token):
                break
            if token in {"rowid", "recordid"}:
                break
            choices = [(role, name, key) for role, name in aliases.get(token, ())
                       if types[name] == kind and (not inferred or name not in child_pk)]
            if not choices:
                break
            parts.append(choices)
        if len(parts) != len(target):
            continue
        # A shared tenant plus a role-specific member is valid. Mixing two
        # different role prefixes would fabricate a composite key.
        for role in sorted({r for choices in parts for r, _, _ in choices})[:4]:
            groups = [[(n, k) for r, n, k in choices if r == role] or
                      [(n, k) for r, n, k in choices if not r] for choices in parts]
            for pairs in islice(product(*(group[:2] for group in groups)), 4):
                if len({n for n, _ in pairs}) == len(target):
                    yield "entity_identifier" if inferred else "primary_key_match", pairs


def _links(left, right, fields):
    seen = set()
    for child, parent in ((left, right), (right, left)):
        for evidence, pairs in _direct(child, parent, fields):
            signature = frozenset(pairs if child == left else ((b, a) for a, b in pairs))
            if signature in seen:
                continue
            seen.add(signature)
            if all(a == b for a, b in pairs):
                evidence = "same_name_type"
            yield evidence, {"from": list(child), "to": list(parent), "columns": [list(p) for p in pairs]}
            if len(seen) == 4:
                return
    if seen:
        return
    # Two facts may share a non-unique ID. Avoid arbitrary row IDs and
    # partial composite primary keys. This is not evidence of cardinality.
    lpk, types, _ = fields[left]
    rpk, other, aliases = fields[right]
    for name, kind in types.items():
        token = compact(name)
        match = _KEY_SUFFIX.fullmatch(token)
        if (not kind or not match or match[1] in _GENERIC or name in lpk
                or (match[2] == "id" and not re.search(r"(?:[_ .-]id|Id|ID|[\u3400-\u9fff]id)$", name))):
            continue
        for role, candidate in aliases.get(token, ()):
            if role or candidate in rpk or other[candidate] != kind:
                continue
            yield "same_name_type" if name == candidate else "normalized_identifier", {
                "from": list(left), "to": list(right), "columns": [[name, candidate]]}


def _reviewed_links(left, right, fields, reviews):
    """Roles can link opaque physical names. Agreement does not imply compatible populations."""
    for a, b in product(reviews[left], reviews[right]):
        if a["entity"] != b["entity"] or a["roles"].keys() != b["roles"].keys():
            continue
        pairs = [[column, b["roles"][role]] for role, column in a["roles"].items()]
        differences = [key for key in ("unit", "time_basis", "grain", "applies_when") if a[key] != b[key]]
        x_contract, y_contract = a.get("analysis"), b.get("analysis")
        if x_contract and y_contract:
            for key in ("grain_kind", "time_role", "measures"):
                if getattr(x_contract, key) != getattr(y_contract, key):
                    differences.append(key)
            for key in ("grouping_roles", "required_partitions"):
                if set(getattr(x_contract, key)) != set(getattr(y_contract, key)):
                    differences.append(key)
        elif x_contract or y_contract:
            differences.append("missing_analysis")
        if any(not fields[left][1].get(x) or fields[left][1][x] != fields[right][1].get(y)
               for x, y in pairs):
            differences.append("key_type")
        yield "reviewed_key_roles", {
            "from": list(left), "to": list(right), "columns": pairs, "entity": a["entity"],
            "reviews": [[item["term"], item["revision"]] for item in (a, b)],
            "check_differences": differences,
        }


def cross_source_paths(tables: list[dict]) -> list[dict]:
    """Caller supplies authorized metadata. This function never opens a source."""
    fields, reviews = {}, {}
    for table in tables[:24]:
        identity = (table["database_id"], table.get("schema_name") or "", table["table_name"])
        fields[identity] = _fields(table)
        reviews[identity] = table.get("reviewed_keys", [])
    paths = []
    targets = defaultdict(set)
    for left, right in combinations(fields, 2):
        if left[0] == right[0]:
            continue
        links = list(islice(_reviewed_links(left, right, fields, reviews), 4))
        reviewed = {frozenset(map(tuple, step["columns"])) for _, step in links}
        for evidence, step in islice(_links(left, right, fields), 4):
            signature = frozenset((a, b) if tuple(step["from"]) == left else (b, a)
                                  for a, b in step["columns"])
            if signature not in reviewed:
                links.append((evidence, step))
        for evidence, step in links[:3]:
            source = (tuple(step["from"]), tuple(a for a, _ in step["columns"]))
            targets[source].add(tuple(step["to"]))
            paths.append({"verified": False, "evidence": evidence,
                          "ambiguous": len(links) > 1 or bool(step.get("check_differences")), "steps": [step]})
    outgoing = defaultdict(list)
    for path in paths:
        step = path["steps"][0]
        child = tuple(step["from"])
        if len(targets[child, tuple(a for a, _ in step["columns"])]) > 1:
            path["ambiguous"] = True
        parent_key = fields[tuple(step["to"])][0]
        if parent_key and [b for _, b in step["columns"]] == parent_key:
            outgoing[child].append(path)
    # Only a complete declared grain connecting two distinct parent keys is
    # bridge evidence. Two arbitrary columns on a fact table are insufficient.
    bridges = []
    for child, edges in outgoing.items():
        grain = set(fields[child][0])
        if len(grain) < 2:
            continue
        for p, q in combinations(edges, 2):
            a, b = p["steps"][0], q["steps"][0]
            x, y = ({col for col, _ in s["columns"]} for s in (a, b))
            if a["to"] != b["to"] and x - y and y - x and x | y == grain:
                bridges.append({"verified": False, "evidence": "bridge_primary_key",
                                "ambiguous": p["ambiguous"] or q["ambiguous"], "steps": [a, b]})
                break
    result: list[dict] = []
    # Full primary-key targets should not be crowded out by weaker shared
    # fact-table identifiers. Preserve retrieval order within each group.
    ranked = sorted(paths, key=lambda p: (p["evidence"] != "reviewed_key_roles",
                                          not fields[tuple(p["steps"][0]["to"])][0]))
    for path in [*bridges, *ranked]:
        if len(json.dumps([*result, path], ensure_ascii=False).encode()) <= 4096:
            result.append(path)
        if len(result) == 6:
            break
    return result


def neighborhood(connection: sqlite3.Connection, database_id: str, candidates: list[dict]) -> dict:
    """Describe likely table grain and paths. No source connection or row sampling."""
    tables: dict[_Table, str] = {}
    matches: dict[_Table, list[str]] = defaultdict(list)
    notes: set[str] = set()
    for candidate in candidates:
        name = candidate.get("table_name")
        if not name:
            continue
        table = (candidate.get("schema_name") or "", name)
        if table not in tables:
            if len(tables) >= _MAX_TABLES:
                continue
            row = connection.execute(
                "SELECT id FROM catalog_tables WHERE database_resource_id=? AND schema_name=? AND table_name=?",
                (database_id, *table),
            ).fetchone()
            if row is None:
                continue
            tables[table] = row[0]
        column = candidate.get("column_name")
        if column and column not in matches[table] and len(matches[table]) < 5:
            matches[table].append(column)

    frontier, visited = set(tables), set()
    grouped = defaultdict(set)
    declared = set()
    blocked = set()
    for _ in range(2 if len(tables) > 1 else 1):
        # Expanding two hops from both ends covers every path of length <= 3.
        if not frontier:
            break
        rows = _edges(connection, database_id, frontier)
        visited.update(frontier)
        frontier = set()
        if len(rows) > _EDGE_BUDGET:
            notes.add("Neighborhood truncated. Inspect targets for additional relationships.")
            # A cut through a multi-column constraint must never yield a partial key.
            blocked.add((tuple(rows[-1][:2]), tuple(rows[-1][2:4])))
        for s, t, ps, pt, col, parent_col, constraint in rows[:_EDGE_BUDGET]:
            child, parent = (s, t), (ps, pt)
            declared.add((child, parent))
            if constraint is None:
                notes.add("Refresh catalog to recover foreign key groups before joining.")
                continue
            grouped[child, parent, constraint].add((col, parent_col))
            frontier.update({child, parent} - visited)

    graph = defaultdict(list)
    keys = _primary_keys(connection, database_id, visited | frontier)

    for (child, parent, _), pairs in sorted(grouped.items()):
        if (child, parent) in blocked:
            continue
        step = {"from": list(child), "to": list(parent), "columns": [list(p) for p in sorted(pairs)]}
        graph[child].append((parent, step))
        graph[parent].append((child, step))

    result: dict[str, list] = {"table_context": [], "join_paths": [], "hints": []}

    def append(field, value):
        result[field].append(value)
        if len(json.dumps(result, ensure_ascii=False).encode()) > 3480:
            result[field].pop()
            notes.add("Context truncated. Inspect named targets separately.")

    fields = {}
    anchors = list(tables)
    if len(anchors) == 1:
        anchors.extend(dict.fromkeys(other for other, _ in graph[anchors[0]] if other != anchors[0]))
    paths = []
    disconnected = False
    for left, right in combinations(anchors[:6], 2):
        if left not in tables:
            continue
        routes = _shortest(graph, left, right)
        if len(routes) > 1:
            notes.add("Multiple shortest paths. Inspect alternatives before choosing.")
        for steps in routes:
            if any(a["to"] == b["to"] for a, b in zip(steps, steps[1:])):
                notes.add("Shared parent can multiply child rows. Profile keys or aggregate each child first.")
            paths.append({"evidence": "foreign_key", "verified": True, "steps": steps})
        if routes:
            continue
        disconnected = True
        if (left, right) not in declared and (right, left) not in declared:
            for node in (left, right):
                if node not in fields:
                    rows = connection.execute("""
                        SELECT column_name, data_type FROM catalog_columns
                        WHERE table_id=? ORDER BY is_primary_key DESC,
                            (lower(column_name) GLOB '*id' OR lower(column_name) GLOB '*key'
                            OR lower(column_name) GLOB '*code') DESC, ordinal_position LIMIT 257
                    """, (tables[node],))
                    columns = [{"column_name": name, "data_type": dtype} for name, dtype in rows]
                    if len(columns) > 256:
                        notes.add("Wide table: inferred links consider only 256 prioritized columns.")
                    fields[node] = _fields({"primary_key": keys[node], "columns": columns[:256]})
            links = list(islice(_links(left, right, fields), 3))
            if links:
                notes.add("Inferred links require checking uniqueness, nulls and overlap.")
                if len(links) > 1:
                    notes.add("Multiple plausible keys. Inspect roles before joining.")
                for evidence, step in links[:2]:
                    paths.append({"evidence": evidence, "verified": False, "steps": [step]})
    if disconnected:
        notes.add("No declared path within three hops for some matches.")
    selected = list(tables)
    for path in sorted(paths, key=lambda p: (not p["verified"], p["evidence"] == "same_name_type", len(p["steps"]))):
        involved = [tuple(step[k]) for step in path["steps"] for k in ("from", "to")]
        selected = list(dict.fromkeys([*selected, *involved]))[:_MAX_TABLES]
        append("join_paths", path)
        if len(result["join_paths"]) == 3:
            break
    for table in selected:
        key = keys[table]
        if len(key) > 16:
            notes.add("Wide primary key omitted. Inspect this table separately.")
            key = []
        append("table_context", {"schema_name": table[0], "table_name": table[1], "primary_key": key,
                                 "matched_columns": matches[table], "grain_basis": "primary_key" if key else "unknown"})
    result["hints"] = sorted(notes)
    while len(json.dumps(result, ensure_ascii=False).encode()) > 4096:
        (result["table_context"] or result["join_paths"]).pop()
        notes.add("Context truncated. Inspect named targets separately.")
        result["hints"] = sorted(notes)
    return result
