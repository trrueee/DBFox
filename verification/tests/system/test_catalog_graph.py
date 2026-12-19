"""Use only the catalog inventory, including databases with colliding names."""
from contextlib import closing
import json
import sqlite3

import pytest

from dlcs.dbfox_data.backend.catalog_graph import neighborhood


@pytest.fixture
def catalog():
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE catalog_tables(id, database_resource_id, schema_name, table_name);
            CREATE TABLE catalog_columns(table_id, column_name, data_type, is_primary_key, ordinal_position, comment);
            CREATE TABLE catalog_foreign_keys(table_id, column_name, referenced_schema, referenced_table, referenced_column, constraint_index);
        """)
        yield db


def table(db, name, *keys, fields=(), source="a", schema="main"):
    uid = f"{source}.{schema}.{name}"
    db.execute("INSERT INTO catalog_tables VALUES (?,?,?,?)", (uid, source, schema, name))
    db.executemany("INSERT INTO catalog_columns VALUES (?,?,?,?,?,NULL)", [
        (uid, col, "INTEGER", int(col in keys), i) for i, col in enumerate((*keys, *fields))
    ])
    return {"schema_name": schema, "table_name": name}


def fk(db, child, parent, col="parent_id", ref="id", schema="", group=0):
    db.execute("INSERT INTO catalog_foreign_keys VALUES (?,?,?,?,?,?)", ("a.main." + child, col, schema, parent, ref, group))


def test_three_hops_preserve_direction_and_scope(catalog):
    a = table(catalog, "a", "id")
    table(catalog, "b", "id", fields=["parent_id"])
    table(catalog, "c", "id", fields=["parent_id", "d_id"])
    d = table(catalog, "d", "id")
    table(catalog, "d", "private_key", source="b")
    other = table(catalog, "other", "id", source="b")
    fk(catalog, "b", "a")
    fk(catalog, "c", "b")
    fk(catalog, "c", "d", "d_id")
    result = neighborhood(catalog, "a", [dict(a, column_name="id"), d, other])
    path, = result["join_paths"]
    assert path["verified"] and path["evidence"] == "foreign_key"
    assert [(s["from"][1], s["to"][1]) for s in path["steps"]] == [("b", "a"), ("c", "b"), ("c", "d")]
    assert [t["table_name"] for t in result["table_context"]] == ["a", "d", "b", "c"]
    assert result["table_context"][0]["matched_columns"] == ["id"]
    assert "private_key" not in json.dumps(result)


def test_composite_requires_all_pairs_and_no_guessed_grouping(catalog):
    parent = table(catalog, "ledger", "tenant", "entry", schema="acct")
    child = table(catalog, "detail", fields=["tenant_id", "line", "alternate"])
    fk(catalog, "detail", "ledger", "tenant_id", "tenant", "acct")
    fk(catalog, "detail", "ledger", "line", "entry", "acct")
    path, = neighborhood(catalog, "a", [parent, child])["join_paths"]
    assert path["evidence"] == "foreign_key" and path["verified"]
    assert path["steps"][0]["columns"] == [["line", "entry"], ["tenant_id", "tenant"]]
    fk(catalog, "detail", "ledger", "alternate", "entry", "acct", group=None)
    result = neighborhood(catalog, "a", [parent, child])
    assert result["join_paths"] == [path] and any("Refresh" in h for h in result["hints"])


def test_shared_identifier_is_unverified_and_type_must_match(catalog):
    fields = ["id", "row_id", "session_id", "other_id"]
    left = table(catalog, "sessions", fields=fields)
    right = table(catalog, "engagement", fields=fields)
    catalog.execute("UPDATE catalog_columns SET data_type='TEXT' WHERE table_id=? AND column_name='other_id'",
                    ("a.main.sessions",))
    result = neighborhood(catalog, "a", [left, right])
    path, = result["join_paths"]
    assert path["evidence"] == "same_name_type" and not path["verified"]
    assert path["steps"][0]["columns"] == [["session_id", "session_id"]]
    assert result["table_context"][0]["grain_basis"] == "unknown"


def test_bounded_output_does_not_cut_columns_or_escape_database(catalog):
    assert neighborhood(catalog, "a", [])["table_context"] == []
    tables = [table(catalog, f"table_{i}", fields=["invoice_id"]) for i in range(11)]
    result = neighborhood(catalog, "a", tables)
    assert len(result["table_context"]) == 6 and len(result["join_paths"]) == 3
    assert neighborhood(catalog, "b", tables)["table_context"] == []
    wide = table(catalog, "订单" * 500, fields=["invoice_id"])
    result = neighborhood(catalog, "a", [wide, *tables])
    assert len(json.dumps(result, ensure_ascii=False).encode()) <= 4096
    assert any("truncated" in h for h in result["hints"])


def test_role_alternatives_and_shared_parent_warning(catalog):
    person = table(catalog, "person", "id")
    messages = table(catalog, "messages", "id", fields=["sender_id", "recipient_id"])
    purchases = table(catalog, "purchases", "id", fields=["parent_id"])
    fk(catalog, "messages", "person", "sender_id", group=1)
    fk(catalog, "messages", "person", "recipient_id")
    fk(catalog, "purchases", "person")
    result = neighborhood(catalog, "a", [messages, purchases])
    assert [p["steps"][0]["columns"] for p in result["join_paths"]] == [
        [["recipient_id", "id"]], [["sender_id", "id"]]]
    assert any("multiply" in hint for hint in result["hints"])
    assert any("Multiple" in hint for hint in result["hints"])
    assert len(neighborhood(catalog, "a", [messages, person])["join_paths"]) == 2


def test_undeclared_composite_keeps_tenant_even_with_other_edges(catalog):
    orders = table(catalog, "orders", "tenant", "order_id", fields=["parent_id"])
    table(catalog, "customers", "id")
    fk(catalog, "orders", "customers")
    charges = table(catalog, "charges", fields=["order_id", "tenant"])
    path, = neighborhood(catalog, "a", [orders, charges])["join_paths"]
    assert not path["verified"]
    assert path["steps"][0]["columns"] == [["tenant", "tenant"], ["order_id", "order_id"]]
    incomplete = table(catalog, "other", fields=["order_id"])
    assert not neighborhood(catalog, "a", [orders, incomplete])["join_paths"]

def test_uncued_junction_uses_full_grain_and_stays_in_scope(catalog):
    users = table(catalog, "customers", "tenant", "id")
    events = table(catalog, "events", "tenant", "id")
    grain = ["tenant", "customer_id", "event_id"]
    table(catalog, "unrelated", *grain, source="b")
    table(catalog, "monthly", *grain, "period")
    table(catalog, "unsafe", *grain)
    catalog.execute("UPDATE catalog_columns SET data_type='TEXT' WHERE table_id='a.main.unsafe' AND column_name='event_id'")
    assert not neighborhood(catalog, "a", [users, events])["join_paths"]
    table(catalog, "rel_38", *grain)
    result = neighborhood(catalog, "a", [users, events])
    path, = result["join_paths"]
    assert path["evidence"] == "bridge_primary_key" and not path["verified"]
    assert [s["columns"] for s in path["steps"]] == [
        [["tenant", "tenant"], ["customer_id", "id"]],
        [["tenant", "tenant"], ["event_id", "id"]],
    ]
    assert result["table_context"][-1]["primary_key"] == grain
    table(catalog, "archived_links", *grain)
    assert all(p["ambiguous"] for p in neighborhood(catalog, "a", [users, events])["join_paths"])


def test_bridge_uses_declared_leg_and_rejects_partial_constraint(catalog):
    users = table(catalog, "users", "id")
    groups = table(catalog, "groups", "id")
    table(catalog, "assignment", "subject", "group_id")
    assert not neighborhood(catalog, "a", [users, groups])["join_paths"]
    fk(catalog, "assignment", "users", "subject")
    path, = neighborhood(catalog, "a", [users, groups])["join_paths"]
    assert not path["verified"]
    assert [s["basis"] for s in path["steps"]] == ["foreign_key", "primary_key_match"]
    fk(catalog, "assignment", "groups", "group_id", group=None)
    assert not neighborhood(catalog, "a", [users, groups])["join_paths"]
