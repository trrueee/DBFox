"""Declared and tentative links. Profile observed keys without materializing a joined table."""
from collections import defaultdict
import re
import unicodedata

import duckdb

from sources import quote, snapshot_path


def fold(s):
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", s).casefold())


def key_like(token):
    return token != "id" and token.endswith(("id", "code", "sku", "编号", "编码", "单号", "货号"))


def family(dtype):
    if dtype in {"TINYINT", "SMALLINT", "INTEGER", "BIGINT", "HUGEINT",
                 "UTINYINT", "USMALLINT", "UINTEGER", "UBIGINT"}:
        return "integer"
    return dtype


def candidates(source_id, table, target_id, target):
    """Do not join by a generic 'id' or assume a price or a date is a key."""
    def identifiers(meta):
        index = defaultdict(list)
        for field in meta["columns"]:
            token = fold(field["name"])
            if token == "id" and meta["keys"] == [field["name"]]:
                token = fold(meta["table"].split(".")[-1]).removesuffix("s") + "id"
            if key_like(token):
                index[(token, family(field["type"]))].append(field["name"])
        return index

    known = set()
    for reverse, left, right in ((False, table, target), (True, target, table)):
        if reverse and table is target:
            continue
        for link in left["relations"]:
            if link["source_id"] != (source_id if reverse else target_id):
                continue
            if link["table"].casefold() != right["table"].casefold():
                continue
            col, other = link["column"], link["target_column"]
            if reverse:
                col, other = other, col
            known.add((col.casefold(), other.casefold()))
            yield dict(column=col, source_id=target_id, table=target["table"], target_column=other,
                       kind="referenced_by" if reverse else "foreign_key",
                       constraint=link.get("constraint", (col, other)),
                       reason="对方声明外键" if reverse else "数据库声明外键")
    if table is target:
        return
    src, dst = identifiers(table), identifiers(target)
    for key in sorted(src.keys() & dst.keys()):
        for col in src[key]:
            for other in dst[key]:
                if (col.casefold(), other.casefold()) in known:
                    continue
                yield dict(column=col, source_id=target_id, table=target["table"], target_column=other,
                           kind="candidate", reason="键名和类型相符" if fold(col) == fold(other) else "表名和主键相符")


def profile(con, paths, links):
    """SQL equality semantics: null keys have no match, repeated keys multiply rows."""
    def counts(side):
        fields = ", ".join(f"{quote(link[side])} AS k{i}" for i, link in enumerate(links))
        return f"SELECT {fields}, count(*) AS n FROM read_parquet(?) GROUP BY ALL"

    keys = [f"k{i}" for i in range(len(links))]
    null = " OR ".join(k + " IS NULL" for k in keys)
    # Summarize per-key frequencies first, then count matched pairs by multiplication.
    sql = f"""
        WITH a AS ({counts("column")}), b AS ({counts("target_column")})
        SELECT coalesce(sum(a.n) FILTER (WHERE {null}), 0),
               coalesce(sum(b.n) FILTER (WHERE {null}), 0),
               coalesce(sum(a.n) FILTER (WHERE b.n IS NULL AND NOT ({null})), 0),
               coalesce(sum(b.n) FILTER (WHERE a.n IS NULL AND NOT ({null})), 0),
               count(*) FILTER (WHERE a.n > 1 AND NOT ({null})),
               count(*) FILTER (WHERE b.n > 1 AND NOT ({null})),
               coalesce(sum(a.n::HUGEINT * b.n), 0),
               coalesce(sum(a.n), 0), coalesce(sum(b.n), 0)
        FROM a FULL JOIN b USING ({", ".join(keys)})
    """
    ln, rn, lo, ro, ld, rd, pairs, left, right = con.execute(sql, paths).fetchone()
    shape = ("many" if ld else "one") + "-to-" + ("many" if rd else "one")
    return dict(left_rows=left, right_rows=right, left_nulls=ln, right_nulls=rn,
                left_unmatched=lo, right_unmatched=ro, left_duplicate_keys=ld, right_duplicate_keys=rd,
                inner_rows=pairs if pairs < 2**53 else str(pairs), cardinality=shape if pairs else "no-match")


def profile_links(tables, origin, links):
    groups = defaultdict(list)
    for link in links:
        target = link["source_id"], link["table"]
        constraint = link.get("constraint", (link["column"], link["target_column"]))
        groups[target, link["kind"], constraint].append(link)
    paths = {}
    with duckdb.connect() as con:
        for (target, _, _), group in groups.items():
            for key in (origin, target):
                if key not in paths:
                    paths[key] = str(snapshot_path(*tables[key]))
            stats = profile(con, [paths[origin], paths[target]], group)
            for link in group:
                link["profile"] = stats
