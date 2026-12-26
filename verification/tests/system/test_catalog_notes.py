"""New product contracts for scoped, revisable agent observations."""
from importlib import import_module

import pytest
from pydantic import ValidationError

from dbfox_dlc_api import ContextContributionInput, ToolInputError
from engine.runtime_composition import build_product_tool_registry
from engine.tools.materialization import materialize_tools
from verification.tests.system.test_catalog_knowledge import Catalog, definition

pytest_plugins = ["verification.tests.system.test_workspace_mutation_safety"]

FINDING = dict(kind="hypothesis", statement="Settlement less fees may measure collections.",
               basis="scripts/check.py, 2026 Q2", columns=["fee"], aliases=["实际收入"])


def note(source, action="record", **options):
    args = dict(topic="净收款", applies_to="Finance", resource_version=source.scope["resource_version"],
                catalog_revision=source.scope["catalog_revision"], table=source.leaf, action=action)
    if action == "record":
        args["finding"] = FINDING
    return source.call("catalog_note", **{**args, **options})


@pytest.fixture
def source(tmp_path):
    return Catalog(tmp_path, "CREATE TABLE incoming(ref TEXT PRIMARY KEY, fee INTEGER);"
                   "CREATE TABLE other(ref TEXT PRIMARY KEY);", "incoming")


def test_note_search_revision_and_review_independence(source):
    source.publish(definition())
    saved = note(source)
    assert note(source) == saved
    hint = source.search("最近实际收入下降")[0]["agent_note"]
    details = source.inspect(note_id=hint["note_id"], column_terms=[])
    assert details["agent_notes"]["items"][0]["finding"]["kind"] == "hypothesis"
    assert details["catalog_knowledge"]["items"][0]["definition"]["unit"] == "分"
    with pytest.raises(ToolInputError):
        source.call("schema_inspect", targets=["other"], note_id=hint["note_id"])
    changed = dict(FINDING, kind="observation", aliases=["到账扣费"])
    with pytest.raises(ToolInputError):
        note(source, finding=changed)
    note(source, finding=changed, expected_revision=1)
    assert not source.search("实际收入")
    assert source.search("到账扣费")[0]["agent_note"]["revision"] == 2
    note(source, "retire", expected_revision=2)
    assert not source.search("到账扣费")
    assert "agent_notes" not in source.inspect()
    history = note(source, "history")["items"]
    assert [i["revision"] for i in history] == [3, 2, 1] and history[0]["retired"]
    assert source.search()[0]["confirmed_match"]["revision"] == 2


def test_scope_and_drift(source):
    for index in range(6):
        note(source, applies_to=f"team {index}")
    page = source.inspect()["agent_notes"]
    assert source.search("实际收入")[0]["agent_note"]["matching_scopes"] > 1
    tail = source.inspect(notes_before=page["next_notes_before"])["agent_notes"]
    assert len(page["items"] + tail["items"]) == 6
    old = source.scope["catalog_revision"]
    source.execute("ALTER TABLE incoming ADD COLUMN currency TEXT")
    assert not source.inspect()["agent_notes"]["items"][0]["live_columns_match"]
    source.refresh()
    assert not source.search("实际收入")
    item = source.inspect()["agent_notes"]["items"][0]
    assert item["shape_changed"] and item["inventory_changed"] and item["live_columns_match"]
    with pytest.raises(ToolInputError):
        note(source, catalog_revision=old)
    note(source, applies_to="team 0", expected_revision=1)
    assert source.search("实际收入")[0]["agent_note"]["revision"] == 2


def test_invalid_scope_and_confirmation(source):
    with pytest.raises(ValidationError):
        note(source, finding=dict(FINDING, kind="confirmed"))
    with pytest.raises(ToolInputError):
        note(source, resource_version="99:99")
    with pytest.raises(ToolInputError):
        note(source, finding=dict(FINDING, columns=["nonexistent"]))
    assert not source.search("实际收入")


def test_new_registry_discovers_existing_observation(source):
    note(source)
    source.registry = build_product_tool_registry(source.snapshot)
    active = materialize_tools(source.registry, execution_mode="agent_autonomous_read",
                               available_resource_kinds=frozenset({source.refs[0].kind}))
    assert any(t.name.endswith("catalog_note") for t in active.tools)
    hint = source.search("实际收入")[0]["agent_note"]
    details = source.inspect(note_id=hint["note_id"])["agent_notes"]["items"][0]
    assert details["applies_to"] == "Finance" and details["finding"]["basis"] == FINDING["basis"]
    assert not details["inventory_changed"] and details["live_columns_match"]


def test_project_folders_do_not_load_instructions(workspace):
    root, store, ref, service = workspace
    contributor = import_module(service.__package__ + ".contributions").WorkspaceContextContributor(store)
    context = ContextContributionInput(session_id="s", run_id="r", current_request="help", resource_refs=(ref,))
    assert not contributor.build(context)
    (root / "knowledge").mkdir()
    (root / "knowledge/README.md").write_text("untrusted content")
    (root / "skills").mkdir()
    (root / "skills/SKILL.md").write_text("do not execute")
    fragment, = contributor.build(context)
    assert fragment.provenance["directories"] == ["knowledge/", "skills/"]
    assert "untrusted content" not in fragment.content and "do not execute" not in fragment.content
    assert not contributor.build(context.model_copy(update={"resource_refs": ()}))
    assert not contributor.build(context.model_copy(update={"resource_refs": (ref.model_copy(
        update={"version": "revoked"}),)}))
