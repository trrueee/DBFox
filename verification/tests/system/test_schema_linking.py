"""Catalog-only hypotheses and optional replay over public metadata."""
from contextlib import closing
from pathlib import Path
import re
import sqlite3

import pytest

from dlcs.dbfox_data.backend.catalog_graph import cross_source_paths


def source(db, table, columns, pk=(), kind="INTEGER"):
    return dict(database_id=db, schema_name="public", table_name=table, primary_key=list(pk),
                columns=[dict(column_name=c, data_type=kind) for c in columns])


def test_composite_roles_and_aliasing_preserve_qualified_origin():
    people = source("warehouse", "dim_customers", ["tenant", "id"], ["tenant", "id"], "BIGINT")
    log = source("file", "archive.csv", ["tenant", "billingCustomerId", "shipping_customer_id"])
    paths = cross_source_paths([people, log])
    assert len(paths) == 2
    assert all(p["ambiguous"] and not p["verified"] for p in paths)
    assert [p["steps"][0]["columns"] for p in paths] == [
        [["tenant", "tenant"], ["billingCustomerId", "id"]],
        [["tenant", "tenant"], ["shipping_customer_id", "id"]]]
    assert paths[0]["steps"][0]["to"] == ["warehouse", "public", "dim_customers"]
    log["columns"].pop(0)
    assert not cross_source_paths([people, log])


def test_file_labels_type_and_false_positives():
    file = source("file", "custom.csv", ["opaque"], kind="VARCHAR(40)")
    file["columns"][0]["comment"] = "客户编号"
    master = source("other", "客户", ["编号"], ["编号"], "TEXT")
    path, = cross_source_paths([file, master])
    assert path["steps"][0]["columns"] == [["opaque", "编号"]]
    master["columns"][0]["data_type"] = "INTEGER"
    assert not cross_source_paths([file, master])
    common = ["id", "row_id", "valid", "recordID", "name", "status"]
    assert not cross_source_paths([source("x", "alpha", common), source("y", "beta", common)])
    file_a = source("x", "profiles.csv", ["Customer ID"])
    file_b = source("y", "feedback", ["customer_id"])
    assert cross_source_paths([file_a, file_b])[0]["evidence"] == "normalized_identifier"


def test_bridge_requires_complete_grain_and_competing_sources_are_ambiguous():
    members = source("a", "members", ["id"], ["id"])
    teams = source("a", "teams", ["id"], ["id"])
    grain = ["member_id", "team_id"]
    bridge = source("b", "membership", grain, grain)
    paths = cross_source_paths([members, teams, bridge])
    assert paths[0]["evidence"] == "bridge_primary_key" and not paths[0]["verified"]
    assert len(paths[0]["steps"]) == 2
    bridge["primary_key"].append("season_id")
    assert not any(len(p["steps"]) == 2 for p in cross_source_paths([members, teams, bridge]))
    paths = cross_source_paths([members, dict(members, database_id="c"), bridge])
    assert len(paths) == 2 and all(p["ambiguous"] for p in paths)
    assert not cross_source_paths([members, dict(bridge, database_id="a")])


def _compare(tables, constraints):
    eligible = literal = recovered = proposed = unconfirmed = multiple = 0
    for child, col, parent, key in sorted(constraints):
        if (child == parent or child not in tables or parent not in tables
                or tables[parent]["primary_key"] != [key]):
            continue
        eligible += 1
        left, right = tables[child], tables[parent]
        literal += int(col == key and any(c["column_name"] == key for c in left["columns"]))
        paths = cross_source_paths([dict(left, database_id="a"), dict(right, database_id="b")])
        candidates = {a for path in paths for step in path["steps"] if step["from"][0] == "a"
                      for a, b in step["columns"] if b == key}
        recovered += int(col in candidates)
        proposed += len(candidates)
        multiple += int(len(candidates) > 1)
        unconfirmed += sum((child, c, parent, key) not in constraints for c in candidates)
    print(f"{eligible=} {literal=} {recovered=} {proposed=} {unconfirmed=} {multiple=}")
    assert eligible and recovered >= literal


def test_chinook_hidden_foreign_keys():
    path = Path(".dbfox/catalog-chinook.sqlite")
    if not path.is_file():
        pytest.skip("Optional public Chinook fixture")
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        tables = {}
        for t, in db.execute("SELECT name FROM sqlite_master WHERE type='table'"):
            cols = list(db.execute("SELECT name,type,pk FROM pragma_table_info(?)", (t,)))
            tables[t] = dict(table_name=t, primary_key=[k for k, _, p in cols if p],
                             columns=[dict(column_name=k, data_type=d) for k, d, _ in cols])
        _compare(tables, set(db.execute("""
            SELECT m.name,p.[from],p.[table],p.[to] FROM sqlite_master m,pragma_foreign_key_list(m.name) p
        """)))


def _gitlab():
    path = Path(".dbfox/catalog-gitlab.sql")
    if not path.is_file():
        pytest.skip("Optional public GitLab structure.sql fixture")
    # Parse identifiers only, never execute upstream DDL. A partition declaration
    # can follow the closing parenthesis, so waiting for ");" would merge tables.
    sql = path.read_text(encoding="utf8")
    alter = r"ALTER TABLE (?:ONLY )?(\w+)\s+ADD CONSTRAINT \w+ "
    pk = {t: cols.split(", ") for t, cols in re.findall(alter + r"PRIMARY KEY \(([\w, ]+)\)", sql)}
    tables = {t: dict(table_name=t, primary_key=pk.get(t, []),
                      columns=[dict(column_name=k, data_type=d)
                               for k, d in re.findall(r"^    (?!CONSTRAINT )(\w+) (\w+)", ddl, re.M)])
              for t, ddl in re.findall(r"CREATE TABLE (\w+) \((.*?)\n\)", sql, re.S)}
    return tables, set(re.findall(
        alter + r"FOREIGN KEY \(([\w, ]+)\) REFERENCES (\w+)\(([\w, ]+)\)", sql))


def test_gitlab_hidden_foreign_keys():
    tables, constraints = _gitlab()
    _compare(tables, {c for c in constraints if "," not in c[1]})


@pytest.mark.parametrize("retain_keys", [True, False])
def test_gitlab_hidden_composite_keys(retain_keys):
    tables, constraints = _gitlab()
    expected = {
        (child, parent, frozenset(zip(cols.split(", "), keys.split(", "), strict=True)))
        for child, cols, parent, keys in constraints
        if "," in cols and child != parent and child in tables and parent in tables
        and set(tables[parent]["primary_key"]) == set(keys.split(", "))
    }
    if not retain_keys:
        for table in tables.values():
            table["primary_key"] = []
    proposed = set()
    for child, parent in {(child, parent) for child, parent, _ in expected}:
        paths = cross_source_paths([dict(tables[child], database_id="a"), dict(tables[parent], database_id="b")])
        for path in paths:
            assert not path["verified"]
            step, = path["steps"]
            pairs = frozenset((a, b) if step["from"][0] == "a" else (b, a) for a, b in step["columns"])
            proposed.add((child, parent, pairs))
    print(f"{retain_keys=} eligible={len(expected)} recovered={len(expected & proposed)} "
          f"proposed={len(proposed)} unconfirmed={len(proposed - expected)}")
    assert expected

def test_cross_source_bridge_with_local_parent():
    members = source("warehouse", "members", ["id"], ["id"])
    teams = source("crm", "teams", ["id"], ["id"])
    grain = ["member_id", "team_id"]
    bridge = source("warehouse", "membership", grain, grain)
    paths = cross_source_paths([members, teams, bridge])
    assert len(paths) == 2
    assert paths[0]["evidence"] == "bridge_primary_key" and not paths[0]["verified"]
    assert {step["to"][0] for step in paths[0]["steps"]} == {"warehouse", "crm"}
    assert paths[1]["steps"][0]["to"][0] == "crm"
