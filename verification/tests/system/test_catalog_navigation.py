import pytest

from dbfox_dlc_api import ToolInputError
from engine.tools.runtime.observation import safe_observation_facts
from verification.tests.system.test_catalog_knowledge import Catalog
from verification.tests.system.test_dbfox_data_domain_model import _data_tool


def test_live_pages_cover_wide_table_and_reject_drift(tmp_path):
    fields = [f"measurement_{i}" for i in range(520)]
    catalog = Catalog(tmp_path, "CREATE TABLE sensors(" + ",".join(fields) + ")", "sensors")
    first = catalog.inspect()
    assert first["database_id"] == catalog.db
    assert first["resource_version"] == catalog.refs[0].version
    facts = first
    seen = []
    while True:
        assert safe_observation_facts(facts) == facts
        item, = facts["inspections"]
        assert item["section_counts"]["columns"] == len(fields)
        seen.extend(c["name"] for c in item["details"]["columns"])
        if "next_cursor" not in item:
            break
        assert item["next_cursor"]["offset"] == len(seen)
        facts = catalog.inspect(cursor=item["next_cursor"])
    assert seen == fields
    catalog.execute("ALTER TABLE sensors ADD COLUMN extra")
    with pytest.raises(ToolInputError, match="changed"):
        catalog.inspect(cursor=first["inspections"][0]["next_cursor"])


def test_two_roles_share_tenant_pair_without_collapsing_paths(tmp_path):
    catalog = Catalog(tmp_path, """
        CREATE TABLE people(tenant INTEGER, person INTEGER, PRIMARY KEY(tenant, person));
        CREATE TABLE transfers(tenant INTEGER, sender INTEGER, recipient INTEGER,
           FOREIGN KEY(tenant,sender) REFERENCES people(tenant,person),
           FOREIGN KEY(tenant,recipient) REFERENCES people(tenant,person));
    """, "transfers")
    result = catalog.call("schema_search", queries=["transfers", "people"])
    assert "sql_validate_input" not in result
    assert {tuple(sorted(pair[0] for pair in path["steps"][0]["columns"]))
            for path in result["join_paths"] if path["verified"]} == {
                ("recipient", "tenant"), ("sender", "tenant")}
    edges = catalog.inspect()["inspections"][0]["details"]["foreign_keys_out"]
    assert len(edges) == 4 and len({e["constraint_index"] for e in edges}) == 2


def test_existing_inventory_retains_metadata_without_inventing_groups(tmp_path):
    catalog = Catalog(tmp_path, """
        CREATE TABLE parent(id INTEGER PRIMARY KEY);
        CREATE TABLE child(ref INTEGER REFERENCES parent(id));
    """, "child")
    store = _data_tool(catalog.registry, "schema_search")._store
    with store._connect() as db:
        db.executescript("""
            DROP TABLE catalog_docs_v1;
            DROP TABLE catalog_grams_v1;
            CREATE TABLE old_keys AS SELECT table_id, column_name, referenced_schema,
                referenced_table, referenced_column FROM catalog_foreign_keys;
            DROP TABLE catalog_foreign_keys;
            ALTER TABLE old_keys RENAME TO catalog_foreign_keys;
            PRAGMA user_version = 6;
        """)
    store._initialize()
    store._initialize()
    with store._connect() as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 7
        assert db.execute("PRAGMA foreign_key_check").fetchone() is None
        assert db.execute("SELECT COUNT(*) FROM catalog_docs_v1").fetchone()[0] == 4
    facts = catalog.call("schema_search", queries=["parent", "child"])
    assert facts["returned_count"] == 2 and not facts.get("join_paths")
    assert any("Refresh" in hint for hint in facts["hints"])
    catalog.refresh()
    with store._connect() as db:
        assert db.execute("SELECT COUNT(*) FROM catalog_grams_v1").fetchone()[0] == 4
    facts = catalog.call("schema_search", queries=["parent", "child"])
    assert facts["join_paths"][0]["verified"]
    validator = _data_tool(catalog.registry, "sql_validate").input_model
    assert set(facts["sql_validate_input"]) == {"database_id", "profile"}
    request = validator.model_validate(facts["sql_validate_input"])
    assert request.profile.left.columns == ["ref"] and request.profile.right.columns == ["id"]
    profile = validator.model_json_schema()["properties"]["profile"]
    assert profile["type"] == "object" and profile["properties"]["right"]["type"] == "object"

def test_profile_drafts_for_both_sides_of_an_undeclared_bridge(tmp_path):
    catalog = Catalog(tmp_path, """
        CREATE TABLE customers(id INTEGER PRIMARY KEY);
        CREATE TABLE campaigns(id INTEGER PRIMARY KEY);
        CREATE TABLE x29(customer_id INTEGER, campaign_id INTEGER, PRIMARY KEY(customer_id, campaign_id));
    """, "customers")
    result = catalog.call("schema_search", queries=["customers", "campaigns"])
    assert "sql_validate_input" not in result
    assert safe_observation_facts(result) == result
    validator = _data_tool(catalog.registry, "sql_validate").input_model
    legs = result["edge_profiles"]
    assert [(item["path_index"], item["step_index"]) for item in legs] == [(0,0), (0,1)]
    profiles = [validator.model_validate(item["sql_validate_input"]).profile for item in legs]
    assert {tuple(item.left.columns) for item in profiles} == {("customer_id",), ("campaign_id",)}
    assert all(p.left.table.endswith("x29") and p.right.columns == ["id"] for p in profiles)
