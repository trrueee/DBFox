"""A shared key or an identical list of FK pairs cannot certify grain."""
import pytest

from dbfox_dlc_api import DlcOperationError
from dlcs.dbfox_data.backend.catalog_graph import cross_source_paths
from dlcs.dbfox_data.backend.catalog_knowledge import AnalysisContract
from verification.tests.system.test_catalog_knowledge import Catalog, definition
from verification.tests.system.test_dbfox_data_domain_model import _invoke


def test_same_pairs_new_constraint_group_requires_fresh_review(tmp_path):
    parent = "CREATE TABLE accounts(a TEXT UNIQUE,b INTEGER UNIQUE,UNIQUE(a,b));"
    table = "CREATE TABLE incoming(ref TEXT, fee INTEGER, {});"
    single = ["FOREIGN KEY(ref) REFERENCES accounts(a)", "FOREIGN KEY(fee) REFERENCES accounts(b)"]
    ledger = Catalog(tmp_path, parent + table.format(",".join(single)), "incoming")
    old = ledger.publish(definition())
    previous = ledger.scope["catalog_revision"]

    def recreate(constraints):
        ledger.execute("DROP TABLE incoming;" + table.format(constraints))
        ledger.refresh()
        return _invoke(ledger.snapshot, "catalog.carry_forward", "ours", {
            **ledger.scope, "previous_catalog_revision": previous,
            "previous_revision": old.revision, "term": "交易口径",
        })

    with pytest.raises(DlcOperationError):
        recreate("FOREIGN KEY(ref, fee) REFERENCES accounts(a, b)")
    draft = recreate(",".join(reversed(single)))
    assert draft.status == "candidate" and draft.carried_from_sequence == old.sequence


def test_reviewed_key_comparison_reports_only_differences():
    contract = dict(grain_kind="event", time_role="created", grouping_roles=["device", "region"],
                    required_partitions=["device", "region"], measures={"amount": {"method": "sum_in_window"}})

    def source(name, analysis):
        review = dict(entity="project:device", grain="sensor", time_basis="UTC", unit="mm",
                      applies_when="active", term="site", revision=2, roles={"device": name},
                      analysis=AnalysisContract(**analysis) if analysis else None)
        return dict(database_id=name, table_name="readings", reviewed_keys=[review],
                    columns=[dict(column_name=name, data_type="TEXT")])

    def compare(other):
        link, = cross_source_paths([source("sensor", contract), source("gauge", other)])
        step, = link["steps"]
        assert not link["verified"] and link["ambiguous"] == bool(step["check_differences"])
        assert "analysis" not in step
        return set(step["check_differences"])

    assert not compare(dict(contract, grouping_roles=["region", "device"], required_partitions=["region", "device"]))
    assert compare(None) == {"missing_analysis"}
    assert compare(dict(contract, grain_kind="snapshot", time_role="observed", grouping_roles=["device"],
                        required_partitions=["device"], measures={"amount": {"method": "sum_at_as_of"}})) == {
        "grain_kind", "time_role", "measures", "grouping_roles", "required_partitions",
    }
