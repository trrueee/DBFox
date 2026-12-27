"""Blind UCI survey with the installed local model and the production Pi HTTP path.

Run via python -m verification.testkit.pi_professional_run --profile <local-model.json>.
The product sees only public data. No fixture tools, provided SQL or workspace grants.
"""
from __future__ import annotations

import argparse
from contextlib import closing
import json
import os
from pathlib import Path
from secrets import token_hex
import sqlite3
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi.testclient import TestClient

from verification.testkit.data_discovery_baseline import build_source, driver_profile
from verification.testkit.pi_chat_smoke import settled


def run(root: Path, profile: Path) -> None:
    os.environ.update(DBFOX_RUNTIME_DIR=str(root), DBFOX_PRODUCT_RUNTIME="1",
                      DBFOX_DATABASE_URL="", DBFOX_ENGINE_TOKEN=token_hex(32),
                      DBFOX_PI_SMOKE_WAIT_SECONDS="300", TEMP=str(root), TMP=str(root))
    from engine import main
    from engine.llm.local_model import ManagedLocalModel
    from engine.pi_host.transport import Host

    source = root / "survey.sqlite"
    build_source(source)
    with closing(sqlite3.connect(source)) as db, db:
        for name in ("invoices", "line_items", "sessions", "engagement"):
            db.execute(f'ALTER TABLE "{name}" RENAME TO "t_{token_hex(6)}"')
    for fields in (("market", "units"), ("purchased", "product_pages")):
        print("Independent reference", driver_profile(source, fields), flush=True)

    local = ManagedLocalModel(profile)
    for name in ("state", "scratch"):
        (root / name).mkdir()
    local.profile = local.require_profile().model_copy(update={
        "state_dir": root / "state", "scratch_dir": root / "scratch",
    })
    calls = []
    receive = Host.receive

    def observe(host, deadline):
        event = receive(host, deadline)
        if event["type"] == "turn":
            print("turn", [t["name"] for t in event["calls"]], flush=True)
        elif event["type"] == "invoke":
            calls.append(event["name"].split("__")[-1])
            print("invoked", calls[-1], flush=True)
        elif event["type"] == "text_delta":
            print(event["delta"], end="", flush=True)
        return event

    with patch.object(main, "ManagedLocalModel", return_value=local), patch.object(Host, "receive", observe), TestClient(
        main.app, headers={"X-Local-Token": main.LOCAL_SECURE_TOKEN}
    ) as client:
        def post(path, **data):
            return client.post("/api/v1/" + path, json=data).raise_for_status().json()

        project = post("projects", name="Survey", idempotency_key="survey")["id"]
        prefix = "dlcs/dbfox.data/operations/"
        data = post(prefix + f"profiles.create?project_id={project}", name="Survey",
                    provider="sqlite", environment="test", is_read_only=True,
                    initial_database_name=str(source), initial_database_display_name="Survey")
        database = data["databases"][0]["id"]
        post(prefix + f"catalog.refresh?project_id={project}", database_id=database)
        local.endpoint()
        print("Local model", local.profile.model_name, local.loaded_context, flush=True)
        for question in (
            "初次接手这个库。哪些表可能相关，组合时哪里会重复计数？请用实际数字说明并保留不确定性。",
            "这里能否将浏览行为和零售交易直接归因到同一个客户？请给出数据依据和局限。",
        ):
            calls.clear()
            session = post("conversations", project_id=project, resource_intents=[
                {"kind": "dbfox.data.database", "id": database}
            ])["session"]["id"]
            path = "conversations/" + session
            print(question, flush=True)
            rid = post(path + "/inputs", content=question, idempotency_key=token_hex(12))["run_id"]
            result = settled(client, "/api/v1/" + path, rid)
            print(json.dumps({"status": result["status"], "calls": calls}, ensure_ascii=False), flush=True)
            if result["status"] != "completed":
                raise RuntimeError("Model run did not complete")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", type=Path, required=True)
    args = parser.parse_args()
    parent = Path(__file__).resolve().parents[2] / ".dbfox" / "professional-real"
    parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=parent) as temp:
        run(Path(temp), args.profile)
