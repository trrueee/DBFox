"""Bounded join navigation over one caller-authorized catalog snapshot."""
from __future__ import annotations

from collections import defaultdict, deque
from itertools import combinations, groupby, islice, product
import json
import re
import sqlite3

from .catalog_index import compact, identifier_parts
from .catalog_knowledge import reviewed_keys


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
        indexed = set()
        for label in (name, col.get("comment")):
            if not label or (label != name and (len(label) > 64 or not _KEY_SUFFIX.fullmatch(compact(label)))):
                continue
            # Keep role boundaries: billingCustomerId and shipping_customer_id
            # are two distinct alternatives.
            words = identifier_parts(label)
            for i in range(min(4, len(words))):
                token = compact("".join(words[i:]))
                if i and not _KEY_SUFFIX.fullmatch(token):
                    continue
                role = compact("".join(words[:i]))
                if (role, token) not in indexed:
                    aliases[token].append((role, name, label != name))
                    indexed.add((role, token))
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
            choices = [(role, name, key, note) for role, name, note in aliases.get(token, ())
                       if types[name] == kind and (not inferred or name not in child_pk)]
            if not choices:
                break
            parts.append(choices)
        if len(parts) != len(target):
            continue
        # A shared tenant plus a role-specific member is valid. Mixing two
        # different role prefixes would fabricate a composite key.
        for role in dict.fromkeys(r for choices in parts for r, *_ in choices):
            groups = [[(n, k, note) for r, n, k, note in choices if r == role] or
                      [(n, k, note) for r, n, k, note in choices if not r] for choices in parts]
            for combination in islice(product(*(group[:2] for group in groups)), 4):
                pairs = tuple((n, k) for n, k, _ in combination)
                if len({n for n, _ in pairs}) == len(target):
                    basis = "entity_identifier" if inferred else "primary_key_match"
                    yield "column_comment" if any(note for _, _, note in combination) else basis, pairs


def _links(left, right, fields):
    seen = set()
    for child, parent in ((left, right), (right, left)):
        for evidence, pairs in _direct(child, parent, fields):
            signature = frozenset(pairs if child == left else ((b, a) for a, b in pairs))
            if signature in seen:
                continue
            seen.add(signature)
            if evidence != "column_comment" and all(a == b for a, b in pairs):
                evidence = "same_name_type"
            yield evidence, {"from": list(child), "to": list(parent), "columns": [list(p) for p in pairs]}
            if len(seen) == 4:
                return
    if seen:
        return
    # Two facts may share a non-unique ID. Avoid arbitrary row IDs and
    # partial composite primary keys. This is not evidence of cardinality.
    for source, target in ((left, right), (right, left)):
        for basis, name, candidate in _shared_fields(source, target, fields):
            pair = (name, candidate) if source == left else (candidate, name)
            if pair not in seen:
                seen.add(pair)
                yield basis, {"from": list(left), "to": list(right), "columns": [list(pair)]}


def _shared_fields(left, right, fields):
    lpk, types, _ = fields[left]
    rpk, other, aliases = fields[right]
    for name, kind in types.items():
        token = compact(name)
        match = _KEY_SUFFIX.fullmatch(token)
        if (not kind or not match or match[1] in _GENERIC or name in lpk
                or (match[2] == "id" and not re.search(r"(?:[_ .-]id|Id|ID|[\u3400-\u9fff]id)$", name))):
            continue
        for role, candidate, note in aliases.get(token, ()):
            if role or candidate in rpk or other[candidate] != kind:
                continue
            basis = "same_name_type" if name == candidate else "normalized_identifier"
            yield "column_comment" if note else basis, name, candidate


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


def _bridge_pairs(grain, edges):
    """Two complete parent references must explain the entire bridge grain."""
    for p, q in combinations(edges, 2):
        a, b = p["steps"][0], q["steps"][0]
        x, y = ({col for col, _ in step["columns"]} for step in (a, b))
        if a["to"] != b["to"] and x - y and y - x and x | y == grain:
            yield {"verified": False, "evidence": "bridge_primary_key",
                   "ambiguous": p["ambiguous"] or q["ambiguous"], "steps": [a, b]}


def _implicit_bridges(db, database_id, missing, fields, graph, declared, keys):
    """Find bridges not retrieved by name. Scan key metadata once for all missing pairs.

    No source rows, partial keys, or inferred legs overriding a declared constraint.
    A tenant column can belong to both references but cannot stand in for either.
    """
    eligible = [(a, b) for a, b in missing if 0 < len(keys[a]) <= 8 and 0 < len(keys[b]) <= 8]
    if not eligible:
        return
    parents = list(dict.fromkeys(p for pair in eligible for p in pair))
    widths = {w for a, b in eligible for w in range(max(len(keys[a]), len(keys[b])) + 1,
                                                   len(keys[a]) + len(keys[b]) + 1)}
    rows = db.execute("""
        SELECT t.schema_name,t.table_name,c.column_name,c.data_type,c.comment
          FROM catalog_tables t JOIN catalog_columns c ON c.table_id=t.id
         WHERE t.database_resource_id=? AND c.is_primary_key=1
         ORDER BY t.schema_name,t.table_name,c.ordinal_position
    """, (database_id,))
    for child, group in groupby(rows, lambda row: tuple(row[:2])):
        columns = [{"column_name": row[2], "data_type": row[3], "comment": row[4]} for row in islice(group, 17)]
        if len(columns) not in widths:
            continue
        pk = [col["column_name"] for col in columns]
        grain = set(pk)
        local = {**fields, child: _fields({"primary_key": pk, "columns": columns})}
        edges = defaultdict(list)
        for parent in parents:
            if parent == child or len(keys[parent]) >= len(pk):
                continue
            if (child, parent) in declared:
                steps = [dict(step, basis="foreign_key") for target, step in graph[child]
                         if target == parent and tuple(step["from"]) == child
                         and {b for _, b in step["columns"]} == set(keys[parent])]
            else:
                steps = [{"from": list(child), "to": list(parent), "columns": list(map(list, pairs)),
                          "basis": evidence} for evidence, pairs in _direct(child, parent, local)]
            edges[parent] = [{"steps": [step], "ambiguous": len(steps) > 1} for step in steps]
        for a, b in eligible:
            for path in _bridge_pairs(grain, edges[a] + edges[b]):
                keys[child] = pk
                yield path


def _candidate_links(left, right, fields, reviews):
    links = list(islice(_reviewed_links(left, right, fields, reviews), 4))
    reviewed = {frozenset(map(tuple, step["columns"])) for _, step in links}
    for evidence, step in islice(_links(left, right, fields), 4):
        signature = frozenset((a, b) if tuple(step["from"]) == left else (b, a)
                              for a, b in step["columns"])
        if signature not in reviewed:
            links.append((evidence, step))
    return links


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
        links = _candidate_links(left, right, fields, reviews)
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
        # A junction may be stored next to one parent. Include a local
        # leg only in a genuinely cross-source route, never as a direct hit.
        for parent in fields:
            if parent == child or parent[0] != child[0] or not fields[parent][0]:
                continue
            direct = list(_direct(child, parent, fields))
            for evidence, pairs in direct:
                step = {"from": list(child), "to": list(parent), "columns": list(map(list, pairs)),
                        "basis": evidence}
                edges.append({"steps": [step], "ambiguous": len(direct) > 1})
        for route in _bridge_pairs(grain, edges):
            if any(step["to"][0] != child[0] for step in route["steps"]):
                bridges.append(route)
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


def neighborhood(connection: sqlite3.Connection, database_id: str, candidates: list[dict],
                 *, knowledge_scope=None) -> dict:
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
                notes.add("Relationships cover only leading tables. Search specific names together for other pairs.")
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

    fields, reviews = {}, {}
    anchors = list(tables)
    if len(anchors) == 1:
        anchors.extend(dict.fromkeys(other for other, _ in graph[anchors[0]] if other != anchors[0]))
    paths = []
    missing = []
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
                        SELECT column_name, data_type, comment FROM catalog_columns
                        WHERE table_id=? ORDER BY ordinal_position
                    """, (tables[node],))
                    columns = [dict(row) for row in rows]
                    columns.sort(key=lambda c: c["column_name"] not in matches[node])
                    fields[node] = _fields({"primary_key": keys[node], "columns": columns})
                    reviews[node] = (reviewed_keys(connection, database_id, *knowledge_scope, tables[node])
                                     if knowledge_scope else [])
            missing.append((left, right))
            links = _candidate_links(left, right, fields, reviews)
            if links:
                notes.add("Inferred links require checking uniqueness, nulls and overlap.")
                if len(links) > 1:
                    notes.add("Multiple plausible keys. Inspect roles before joining.")
                for evidence, step in links[:2]:
                    paths.append({"evidence": evidence, "verified": False, "steps": [step],
                                  "ambiguous": len(links) > 1 or bool(step.get("check_differences"))})
    if missing and not blocked:
        bridges = list(islice(_implicit_bridges(connection, database_id, missing, fields, graph, declared, keys), 4))
        if bridges:
            notes.add("Possible junction. Measure both edges and verify business roles before joining.")
            if len(bridges) > 1:
                notes.add("Multiple possible junctions. Check scope and roles.")
                for bridge in bridges:
                    bridge["ambiguous"] = True
            paths.extend(bridges)
    if disconnected:
        notes.add("No declared path within three hops for some matches.")
    selected = list(tables)
    for path in sorted(paths, key=lambda p: (not p["verified"], p["evidence"] != "reviewed_key_roles",
                                             p["evidence"] == "same_name_type", len(p["steps"]))):
        involved = [tuple(step[k]) for step in path["steps"] for k in ("from", "to")]
        selected = list(dict.fromkeys([*selected, *involved]))[:_MAX_TABLES]
        append("join_paths", path)
        if len(result["join_paths"]) == 3:
            if len(paths) > 3:
                notes.add("Additional paths omitted. Narrow the table selection or inspect adjacent keys.")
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
