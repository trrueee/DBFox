"""Exercise actual authenticated Catalog HTTP routes without any real data/model."""
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from secrets import token_hex
from tempfile import TemporaryDirectory
import os
import sqlite3

from fastapi.testclient import TestClient
from verification.bench.capabilities.dbfox_data.commerce.runtime import Console, DATA

CASES = {
    "refund": {
        "term": "成功退款额", "grain_kind": "event", "key_columns": ["row_id"],
        "time_basis": "成功退款时点", "applies_when": "只纳入成功的退款，提前接单不计。",
        "dimensions": {"currency": "currency_code"},
        "measure_columns": {"amount": ("value_a", "sum_in_window")},
    },
    "stock": {
        "term": "仓库可售库存", "grain_kind": "snapshot", "key_columns": ["row_id"],
        "time_basis": "快照日期", "applies_when": "同一时点内比较，缺报不补零。",
        "dimensions": {"warehouse": "warehouse_key"},
        "measure_columns": {"available": ("value_a", "sum_at_as_of")},
    },
    "campaign": {
        "term": "点击转化率", "grain_kind": "interval", "key_columns": ["row_id"],
        "time_basis": "日报区间边界", "applies_when": "观察窗、渠道和归因口径一致；不能直接平均转化率。",
        "dimensions": {"channel": "channel_key"},
        "measure_columns": {"clicks": ("value_a", "sum_in_window"),
                            "conversions": ("value_b", "sum_in_window"),
                            "rate": ("precalc", "recompute_ratio")},
    },
}


def seed(path):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""CREATE TABLE ledger (
            row_id TEXT PRIMARY KEY, observed_at TEXT, warehouse_key TEXT, channel_key TEXT,
            currency_code TEXT, value_a INTEGER, value_b INTEGER, precalc REAL)""")
    return sha256(path.read_bytes()).hexdigest()


def run(root):
    for name in ("DBFOX_TESTING", "DBFOX_BYPASS_CONFIRMATION", "DBFOX_ALLOW_GUARDRAIL_BYPASS",
                 "DBFOX_SYSTEM_DLC_DIR", "DBFOX_SYSTEM_DLC_MANIFEST"):
        os.environ.pop(name, None)
    os.environ.update(DBFOX_ENGINE_TOKEN=token_hex(32), DBFOX_RUNTIME_DIR=str(root / "runtime"),
                      DBFOX_PI_CHAT="0", DBFOX_PRODUCT_RUNTIME="1", DBFOX_DATABASE_URL="")
    from engine import main

    sources, scopes, events = {}, {}, {}
    with TestClient(main.app) as client:
        auth = {"X-Local-Token": main.LOCAL_SECURE_TOKEN}
        console = Console(client, auth)
        for entity, case in CASES.items():
            path = root / f"{entity}.sqlite"
            sources[path] = seed(path)
            source = console.bind_existing(path, {"ledger"})
            table = console.operation("catalog.tables", database_id=source.database_id)
            scope = scopes[entity] = dict(database_id=source.database_id, resource_version=source.version,
                                          catalog_revision=table["catalog_revision"],
                                          table_id=table["tables"][0]["table_id"])
            fields = {**case["dimensions"], "identity": "row_id", "time": "observed_at"}
            fields.update({r: col for r, (col, _) in case["measure_columns"].items()})
            rules = {r: {"method": rule} for r, (_, rule) in case["measure_columns"].items()}
            if entity == "campaign":
                rules["rate"].update(numerator_role="conversions", denominator_role="clicks")
            proposal = console.operation("catalog.review", **scope, term=case["term"], action="propose",
                expected_revision=0, definition={
                    "entity": entity, "grain": entity, "meaning": case["term"],
                    "fields": fields, "keys": case["key_columns"], "source_id": f"spec:{entity}",
                    "applies_when": case["applies_when"], "time_basis": case["time_basis"], "unit": "fixture",
                    "analysis": {
                        "grain_kind": case["grain_kind"], "time_role": "time", "grouping_roles": list(case["dimensions"]),
                        "required_partitions": list(case["dimensions"]), "measures": rules,
                    },
                })
            assert not proposal["active"]
            assert not console.operation("catalog.domain_portfolio", entities=[entity])["items"]
            events[entity] = console.operation("catalog.review", **scope, term=case["term"], action="confirm",
                expected_revision=proposal["revision"], share_with_agent=True)
        first = console.operation("catalog.domain_portfolio", require_contract=True, limit=2)
        second = console.operation("catalog.domain_portfolio", require_contract=True, limit=2,
                                   before_sequence=first["next_before_sequence"])
        found = {x["event"]["definition"]["entity"]: x for x in first["items"] + second["items"]}
        assert set(found) == CASES.keys() and second["next_before_sequence"] is None
        for entity, record in found.items():
            assert record["event"]["sequence"] == events[entity]["sequence"]
            assert record["resource_version"] == scopes[entity]["resource_version"]
            assert record["event"]["definition"]["analysis"]["grain_kind"] == CASES[entity]["grain_kind"]
        foreign = client.post(f"{DATA}/catalog.domain_portfolio", params={"project_id": console.other},
                              headers=auth, json={})
        assert foreign.status_code == 200 and foreign.json()["items"] == []
        selected = console.operation("catalog.domain_portfolio", entities=["stock"], require_contract=True)
        assert [x["event"]["definition"]["entity"] for x in selected["items"]] == ["stock"]
        console.operation("catalog.refresh", database_id=scopes["stock"]["database_id"])
        assert not console.operation("catalog.domain_portfolio", entities=["stock"])["items"]
        console.operation("catalog.review", **scopes["refund"], term=CASES["refund"]["term"], action="withdraw",
                          expected_revision=events["refund"]["revision"])
        assert not console.operation("catalog.domain_portfolio", entities=["refund"])["items"]
        assert all(sha256(path.read_bytes()).hexdigest() == digest for path, digest in sources.items())
    print("PASS: 3-domain approved portfolio (refund, inventory, acquisition); paging, isolation, expiry by refresh/withdrawal, source hashes unchanged")


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        run(Path(tmp))
