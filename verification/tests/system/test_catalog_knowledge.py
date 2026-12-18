"""Run through packaged operations and the same runtime registry used for DBFox tools."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import sqlite3

import pytest
from pydantic import ValidationError

from dbfox_dlc_api import DlcOperationError, ToolInputError
from engine.runtime_composition import build_attempt_resource_resolver, build_product_tool_registry
from engine.tools.runtime import ToolRunContext
from verification.tests.system.test_dbfox_data_domain_model import _data_tool, _invoke, _snapshot


class Catalog:
    def __init__(self, directory, sql, leaf):
        _, self.snapshot = _snapshot(directory)
        self.registry = build_product_tool_registry(self.snapshot)
        self.path = directory / "business.sqlite"
        self.execute(sql)
        self.db = _invoke(self.snapshot, "profiles.create", "ours", {
            "name": "work", "provider": "sqlite", "is_read_only": True,
            "initial_database_name": str(self.path),
        }).databases[0].id
        self.refs = tuple(d.to_scope_ref() for d in self.snapshot.resource_providers[0](None, "ours"))
        self.resources = build_attempt_resource_resolver(snapshot=self.snapshot).resolve(self.refs)
        self.leaf = leaf
        self.refresh()

    def refresh(self):
        overview = _invoke(self.snapshot, "catalog.refresh", "ours", {"database_id": self.db})
        tables = _invoke(self.snapshot, "catalog.tables", "ours", {"database_id": self.db})
        self.scope = {"database_id": self.db, "resource_version": self.refs[0].version,
                      "catalog_revision": overview.catalog_revision,
                      "table_id": next(t.table_id for t in tables.tables if t.table_name == self.leaf)}

    def execute(self, sql):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript(sql)

    def call(self, name, **args):
        tool = _data_tool(self.registry, name)
        ctx = ToolRunContext.for_invocation(request=None, tool_name=name, invocation_id="inspect",
                                            idempotency_key="inspect", scope_refs=self.refs, resources=self.resources)
        output = tool.run(tool.input_model.model_validate(args), ctx).model_dump(mode="json")
        return tool.project_observation(status="success", output=output, artifacts=[]).facts

    def search(self, query="实际收款"):
        return self.call("schema_search", queries=[query])["candidates"]

    def inspect(self, **options):
        return self.call("schema_inspect", targets=[self.leaf], **options)

    def review(self, state="propose", revision=0, term="交易口径", **options):
        return _invoke(self.snapshot, "catalog.review", "ours",
                       {**self.scope, "action": state, "expected_revision": revision, "term": term, **options})

    def publish(self, spec, term="交易口径"):
        self.review(term=term, definition=spec)
        return self.review("confirm", 1, term=term, share_with_agent=True)


def definition():
    return {"entity": "payment", "aliases": ["实际收款"], "grain": "每一行是一次已入账交易",
            "meaning": "仅确认已到账的金额，不代表利润", "keys": ["ref"],
            "fields": {"payment_id": "ref", "amount": "fee"},
            "applies_when": "CNY 且已到账；不含手续费", "time_basis": "银行入账日 UTC+08:00",
            "unit": "分", "source_id": "agreement:2026.1"}


@pytest.fixture()
def ledger(tmp_path):
    return Catalog(tmp_path, "CREATE TABLE incoming(ref TEXT PRIMARY KEY, fee INTEGER);", "incoming")


def test_lifecycle_including_history_and_no_silent_use_of_old_revision(ledger):
    draft = ledger.review(definition=definition())
    assert draft.status == "candidate" and not draft.active
    assert not ledger.search() and "catalog_knowledge" not in ledger.inspect()
    with pytest.raises(ValidationError):
        ledger.review("confirm", 1)  # Explicitly authorize disclosure.
    confirmed = ledger.review("confirm", 1, share_with_agent=True)
    assert confirmed.active
    assert ledger.search("实际收款")[0]["reasons"] == ["confirmed_alias_hint"]
    assert ledger.search("AMOUNT")[0]["table_name"] == ledger.leaf
    assert ledger.search("支付流水")
    note = ledger.inspect()["catalog_knowledge"]["items"][0]
    assert note["revision"] == 2 and note["definition"]["source_id"] == "agreement:2026.1"
    assert "catalog_knowledge" not in ledger.call("schema_inspect", targets=["incoming.ref"])
    changed = {**definition(), "meaning": "含支付服务费", "source_id": "agreement:2026.2", "aliases": ["日收款"]}
    ledger.review("propose", 2, definition=changed)
    assert not ledger.search() and "catalog_knowledge" not in ledger.inspect()
    with pytest.raises(DlcOperationError):
        ledger.review("confirm", 1, share_with_agent=True)
    ledger.review("confirm", 3, share_with_agent=True)
    assert not ledger.search() and ledger.search("日收款")
    assert ledger.inspect()["catalog_knowledge"]["items"][0]["definition"] == {**changed, "expires_on": None}
    history = _invoke(ledger.snapshot, "catalog.knowledge", "ours", ledger.scope)
    assert [event.revision for event in history.events] == [4, 3, 2, 1]
    assert [event.active for event in history.events] == [True, False, False, False]
    assert history.events[2].definition.meaning == definition()["meaning"]
    ledger.review("withdraw", 4)
    assert not ledger.search("日收款") and "catalog_knowledge" not in ledger.inspect()


def test_search_collapses_reviewed_table_and_column_without_reviving_old_alias(ledger):
    ledger.publish({**definition(), "aliases": ["fee_total"]})
    args = dict(queries=["fee_total"], distinct_tables=True)
    hit, = ledger.call("schema_search", **args)["candidates"]
    assert hit["name"] == "incoming" and "confirmed_alias_hint" in hit["reasons"]
    ledger.refresh()
    column, = ledger.call("schema_search", **args)["candidates"]
    assert column["name"] == "incoming.fee"
    assert "confirmed_alias_hint" not in column["reasons"]


def test_candidates_require_real_columns_keys_and_fresh_source(ledger):
    with pytest.raises(DlcOperationError):
        ledger.review(definition={**definition(), "fields": {"ref": "ref", "amount": "gross"}})
    with pytest.raises(DlcOperationError):
        ledger.review(definition={**definition(), "expires_on": "2000-01-01"})
    for invalid in ({"keys": ["other"]}, {"entity": "model_guess"}, {"raw_sql": "SELECT 1"}):
        with pytest.raises(ValidationError):
            ledger.review(definition={**definition(), **invalid})
    assert not _invoke(ledger.snapshot, "catalog.knowledge", "ours", ledger.scope).events


def test_project_specific_knowledge_is_reviewed_scoped_and_revocable(ledger):
    ledger.publish({
        "entity": "project:observation", "aliases": ["雨量记录"], "grain": "一次采样",
        "meaning": "整点降水量", "fields": {"sample": "ref", "rainfall": "fee"}, "keys": ["ref"],
        "applies_when": "仅有效采样", "time_basis": "UTC", "unit": "mm", "source_id": "lab.1",
    }, term="测站观测")
    assert ledger.search("observation")[0]["reasons"] == ["confirmed_alias_hint"]
    assert ledger.search("雨量记录")[0]["table_name"] == ledger.leaf
    assert ledger.inspect()["catalog_knowledge"]["items"][0]["definition"]["unit"] == "mm"
    assert _invoke(ledger.snapshot, "catalog.domain_portfolio", "ours", {
        "entities": ["project:observation"],
    }).items
    ledger.review("withdraw", 2, term="测站观测")
    assert not ledger.search("雨量记录")


def test_live_shape_catalog_refresh_and_project_authorization(ledger):
    ledger.publish(definition())
    before = ledger.scope
    for scope in ({**before, "resource_version": "9:8"}, {**before, "catalog_revision": 99}):
        with pytest.raises(DlcOperationError):
            _invoke(ledger.snapshot, "catalog.knowledge", "ours", scope)
    with pytest.raises(DlcOperationError):
        _invoke(ledger.snapshot, "catalog.knowledge", "other", before)
    with pytest.raises(ToolInputError):
        ledger.call("schema_inspect", database_id="not-authorized", targets=[ledger.leaf])
    ledger.execute("ALTER TABLE incoming ADD COLUMN change_marker TEXT;")
    assert "catalog_knowledge" not in ledger.inspect()
    ledger.refresh()
    assert not ledger.search() and not _invoke(ledger.snapshot, "catalog.knowledge", "ours", ledger.scope).events
    with pytest.raises(DlcOperationError):
        _invoke(ledger.snapshot, "catalog.knowledge", "ours", before)
    ledger.publish(definition())
    _invoke(ledger.snapshot, "databases.delete", "ours", {"database_id": ledger.db})
    with pytest.raises(ToolInputError):
        ledger.search()
    with pytest.raises(ToolInputError):
        ledger.inspect()


def test_competing_reviews_have_one_winner(ledger):
    def propose(source):
        try:
            return ledger.review(definition={**definition(), "source_id": source}).revision
        except DlcOperationError as e:
            return e.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert set(pool.map(propose, ["a", "b"])) == {1, "CATALOG_KNOWLEDGE_CONFLICT"}
    assert not ledger.search()


def test_different_shapes_and_grains_do_not_reuse_bindings(tmp_path):
    # Case A is one settled receipt per order. B groups captures using a composite key.
    one = Catalog(tmp_path / "a", "CREATE TABLE incoming(ref TEXT PRIMARY KEY, fee INTEGER);", "incoming")
    many = Catalog(tmp_path / "b", """
        CREATE TABLE ticket(shop TEXT, n INT, PRIMARY KEY(shop,n));
        CREATE TABLE captures(site TEXT, tid INT, batch INT, debit INTEGER, PRIMARY KEY(site,tid,batch),
                              FOREIGN KEY(site,tid) REFERENCES ticket(shop,n));""", "captures")
    one.publish(definition())
    assert not many.search()
    different = {**definition(), "keys": ["site", "tid", "batch"], "grain": "店铺内一次分批收款",
                 "fields": {"store": "site", "order": "tid", "capture": "batch", "amount": "debit"}}
    many.publish(different)
    for instance, column in [(one, "fee"), (many, "debit")]:
        assert instance.search()[0]["table_name"] == instance.leaf
        notes = instance.inspect()["catalog_knowledge"]
        assert notes["items"][0]["definition"]["fields"]["amount"] == column
        assert notes["resource_version"] == instance.scope["resource_version"]


def test_method_content_loaded_only_on_request(ledger):
    summaries = _invoke(ledger.snapshot, "catalog.methods", "ours", {})
    assert len(summaries.dictionary["entities"]) == 11
    entities = summaries.dictionary["entities"]
    assert all(set(item["links"]) <= entities.keys() for item in entities.values())
    assert len(summaries.methods) == 5 and all("body" not in item for item in summaries.methods)
    assert "method" not in ledger.inspect()
    for summary in summaries.methods:
        method = ledger.inspect(method=summary["name"])["method"]
        assert method["name"] == summary["name"] and method["body"] and method["sha256"] == summary["sha256"]
        assert method["body"] not in json.dumps(ledger.inspect(), ensure_ascii=False)
    with pytest.raises(ValidationError):
        ledger.inspect(method="../../unauthorized")


def test_catalog_reviewed_alias_matches_phrase_but_not_draft_or_latin_substring(ledger):
    spec = {**definition(), "aliases": ["实际收款", "posted sales"]}
    ledger.review(definition=spec)
    assert not ledger.search("看看本期实际收款情况")
    ledger.review("confirm", 1, share_with_agent=True)
    for phrase in ("看看本期实际收款情况", "compare posted sales month over month"):
        assert "confirmed_alias_phrase_hint" in ledger.search(phrase)[0]["reasons"]
    assert not ledger.search("repayment error")
    ledger.review("withdraw", 2)
    assert not ledger.search("看看本期实际收款情况")


def test_reviewed_knowledge_can_carry_forward_as_new_draft_with_lineage(ledger):
    old = ledger.publish(definition())
    old_scope = ledger.scope
    ledger.refresh()
    assert ledger.scope["catalog_revision"] > old_scope["catalog_revision"]
    current = _invoke(ledger.snapshot, "catalog.knowledge", "ours", ledger.scope)
    assert current.earlier_catalog_revisions == [old_scope["catalog_revision"]]
    old_selection = {**ledger.scope, "previous_catalog_revision": old_scope["catalog_revision"]}
    history = _invoke(ledger.snapshot, "catalog.knowledge", "ours", old_selection)
    assert history.events[0].sequence == old.sequence and not history.events[0].active
    request = {**old_selection, "term": "交易口径", "previous_revision": old.revision}
    with pytest.raises(DlcOperationError):
        _invoke(ledger.snapshot, "catalog.carry_forward", "other", request)
    copied = _invoke(ledger.snapshot, "catalog.carry_forward", "ours", request)
    assert copied.carried_from_sequence == old.sequence
    assert copied.revision == 1 and copied.status == "candidate" and not copied.active
    assert not ledger.search() and "catalog_knowledge" not in ledger.inspect()
    with pytest.raises(DlcOperationError):
        _invoke(ledger.snapshot, "catalog.carry_forward", "ours", request)
    confirmed = ledger.review("confirm", 1, share_with_agent=True)
    assert confirmed.carried_from_sequence == old.sequence and ledger.search()
    # A withdrawal in a newer catalog cannot be bypassed by copying an older claim.
    ledger.review("withdraw", 2)
    ledger.refresh()
    with pytest.raises(DlcOperationError):
        _invoke(ledger.snapshot, "catalog.carry_forward", "ours", {**request, **ledger.scope})


def test_carry_forward_does_not_assume_schema_equivalence(ledger):
    old = ledger.publish(definition())
    previous_catalog_revision = ledger.scope["catalog_revision"]
    ledger.execute("ALTER TABLE incoming ADD COLUMN new_type TEXT")
    ledger.refresh()
    with pytest.raises(DlcOperationError):
        _invoke(ledger.snapshot, "catalog.carry_forward", "ours", {
            **ledger.scope, "previous_catalog_revision": previous_catalog_revision,
            "previous_revision": old.revision, "term": "交易口径",
        })
    assert "catalog_knowledge" not in ledger.inspect()


def test_structured_knowledge_is_reviewed_and_scoped_to_database_and_roles(tmp_path):
    ledger = Catalog(tmp_path, "CREATE TABLE balances(ref TEXT PRIMARY KEY, fee INTEGER, observed_at TEXT);", "balances")
    stock = {
        **definition(), "entity": "stock",
        "fields": {"warehouse": "ref", "quantity": "fee", "timing": "observed_at"},
        "analysis": {"grain_kind": "snapshot", "time_role": "timing",
                     "grouping_roles": ["warehouse"], "required_partitions": ["warehouse"],
                     "measures": {"quantity": {"method": "sum_at_as_of"}}},
    }
    for changed in (
        {"time_role": "not_mapped"},
        {"required_partitions": ["quantity"]},
        {"measures": {"quantity": {"method": "sum_in_window"}}},
        {"measures": {"quantity": {"method": "recompute_ratio",
                                   "numerator_role": "warehouse", "denominator_role": "quantity"}}},
    ):
        with pytest.raises(ValidationError):
            ledger.review(definition={**stock, "analysis": {**stock["analysis"], **changed}})
    draft = ledger.review(definition=stock)
    assert draft.definition.analysis.grain_kind == "snapshot"
    assert "catalog_knowledge" not in ledger.inspect()
    kept = ledger.review("confirm", 1, share_with_agent=True)
    found = ledger.inspect()["catalog_knowledge"]["items"][0]["definition"]["analysis"]
    assert found["grain_kind"] == "snapshot" and found["required_partitions"] == ["warehouse"]
    assert found["measures"]["quantity"]["method"] == "sum_at_as_of"
    listing = _invoke(ledger.snapshot, "catalog.domain_portfolio", "ours", {
        "entities": ["stock"], "require_contract": True,
    })
    assert listing.kind == "project_reviewed_metadata_not_query_evidence"
    assert listing.items[0].event.sequence == kept.sequence
    assert listing.items[0].resource_version == ledger.scope["resource_version"]
    assert not _invoke(ledger.snapshot, "catalog.domain_portfolio", "other", {}).items
    ledger.refresh()
    assert not _invoke(ledger.snapshot, "catalog.domain_portfolio", "ours", {}).items
