"""Authenticated SQL Console benchmark. Requires a fresh process; no model calls."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import secrets
import sys
from tempfile import TemporaryDirectory
from typing import Any
from uuid import uuid4

from verification.bench.capabilities.dbfox_data.agent.runtime import (
    configure_isolated_runtime,
    dataset_seed_path,
    seed_sqlite_database,
)
from verification.bench.capabilities.dbfox_data.agent.schema import EvalCase, load_manifest
from verification.bench.framework.reporting import environment_evidence, write_suite_report
from verification.bench.framework.schema import load_suite_manifest
from verification.bench.framework.trial import TrialOutcome
from verification.testkit.system_dlc_fixture import build_isolated_system_dlc_bundle

from .expected import EXPECTED, EXPECTED_SHORTAGES, WAREHOUSE_ROWS, WAREHOUSE_SQL, shortages


HERE = Path(__file__).resolve().parent
API = "/api/v1"
DATA = f"{API}/dlcs/dbfox.data/operations"


def _hash(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


@dataclass(frozen=True)
class Source:
    path: Path
    digest: str
    database_id: str
    version: str


class Console:
    def __init__(self, client: Any, auth: dict[str, str], *, projects: tuple[str, str] | None = None) -> None:
        self.client = client
        self.auth = auth
        self.project, self.other = projects or (
            self.json("POST", f"{API}/projects", json={"name": f"commerce-{uuid4().hex}"})["id"]
            for _ in range(2)
        )

    def json(self, method: str, route: str, **kwargs: Any) -> Any:
        response = self.client.request(method, route, headers=self.auth, **kwargs)
        response.raise_for_status()
        return response.json()

    def operation(self, name: str, /, **payload: Any) -> dict[str, Any]:
        return self.json("POST", f"{DATA}/{name}", params={"project_id": self.project}, json=payload)

    def bind(self, path: Path, seed: Path, tables: set[str]) -> Source:
        seed_sqlite_database(path, seed)
        return self.bind_existing(path, tables)

    def bind_existing(self, path: Path, tables: set[str]) -> Source:
        digest = _hash(path)
        profile = self.operation(
            "profiles.create", name=path.stem, provider="sqlite", is_read_only=True,
            environment="test", initial_database_name=str(path), initial_database_display_name=path.name,
        )
        db = profile["databases"][0]["id"]
        refresh = self.operation("catalog.refresh", database_id=db)
        overview = self.operation("catalog.overview", database_id=db)
        listing = self.operation("catalog.tables", database_id=db, limit=50)
        if not (
            refresh["status"] == "ready"
            and refresh["table_count"] == len(tables)
            and {t["table_name"] for t in listing["tables"]} == tables
            and overview["resource_version"]
            and "sql_queryable" in overview["capabilities"]
            and "writable" not in overview["capabilities"]
            and digest == _hash(path)
        ):
            raise RuntimeError("Commerce source did not meet the read-only Catalog contract")
        return Source(path, digest, db, overview["resource_version"])

    def query(self, source: Source, sql: str, question: str, expected: list[dict[str, str]]) -> dict[str, Any]:
        output = self.operation(
            "console.execute", database_id=source.database_id, sql=sql,
            question=question, execution_id=uuid4().hex,
        )
        if output["status"] != "success":
            raise ValueError("Expected an executable commerce SQL query")
        ids = [output[f"{key}_artifact_id"] for key in ("safety", "sql", "result")]
        safety, statement, result = (
            self.json("GET", f"{API}/projects/{self.project}/artifacts/{key}") for key in ids
        )
        read = self.json(
            "POST", f"{API}/artifacts/{ids[2]}/representations/dbfox.dataframe.v1/read",
            json={"operation": "page", "parameters": {"page": 1, "page_size": 20, "count_mode": "exact"}},
        )
        payload = read["payload"]
        fields = payload["fields"]
        names = [field["name"] for field in fields]
        rows = [dict(zip(names, row, strict=True)) for row in zip(*(f["values"] for f in fields), strict=True)]
        expected_scope = [{"kind": "dbfox.data.database", "id": source.database_id, "version": source.version}]
        fingerprint = statement["payload"]["queryFingerprint"]
        chain = (
            [safety["type"], statement["type"], result["type"]]
            == ["dbfox.data.safety", "dbfox.data.sql", "dbfox.data.result_view"]
            and all(
                item["id"] == key and item["status"] == "completed"
                and item["run_id"] == output["run_id"] and item["session_id"] == output["session_id"]
                and item["resource_refs"] == expected_scope
                for item, key in zip((safety, statement, result), ids, strict=True)
            )
            and safety["payload"]["canExecute"] is True
            and statement["payload"]["sql"] == sql
            and statement["payload"]["safeSql"] == safety["payload"]["safeSql"]
            and {"relation": "validated_by", "artifact_id": ids[0]} in statement["relations"]
            and {"relation": "derived_from", "artifact_id": ids[1]} in result["relations"]
            and result["payload"]["sourceSqlArtifactId"] == ids[1]
            and result["payload"]["evidenceKind"] == "query_result"
            and result["payload"]["datasourceGeneration"] == source.version == read["source_version"]
            and read["consistency"] == "live_reexecution"
            and fingerprint.startswith("query_")
            and result["payload"]["queryFingerprint"] == fingerprint == read["source_fingerprint"]
        )
        foreign = self.client.get(f"{API}/projects/{self.other}/artifacts/{ids[2]}", headers=self.auth)
        no_token = self.client.get(f"{API}/projects/{self.project}/artifacts/{ids[2]}")
        wrong_source = self.client.post(
            f"{DATA}/console.execute", params={"project_id": self.other}, headers=self.auth,
            json={"database_id": source.database_id, "sql": "SELECT 1 AS probe", "execution_id": uuid4().hex},
        )
        denials = {
            "foreign_artifact": foreign.status_code == 404 and foreign.json()["code"] == "NOT_FOUND",
            "missing_token": no_token.status_code == 401,
            "foreign_database": wrong_source.status_code == 409
            and wrong_source.json()["code"] == "ACTION_RESOURCE_UNAVAILABLE",
        }
        checks = {
            "rows": (
                output["rows"] == rows == expected and names == output["columns"] == list(expected[0])
                and output["returned_rows"] == output["row_count"] == payload["row_count"] == len(expected)
                and not (output["truncated"] or payload["source_truncated"] or payload["has_next_page"])
            ),
            "artifact_chain": chain,
            "source_intact": source.digest == _hash(source.path),
            **denials,
        }
        return {
            "checks": checks, "rows": rows, "console_rows": output["rows"], "expected": expected,
            "run": output["run_id"], "session": output["session_id"], "artifact_ids": ids,
            "resource_ref": expected_scope[0], "query_fingerprint": fingerprint, "source_sha256": source.digest,
            "sql_sha256": sha256(sql.encode()).hexdigest(), "consistency": read["consistency"],
            "denial_status": [foreign.status_code, no_token.status_code, wrong_source.status_code],
        }


def _trial(console: Console, source: Source, stock: Source | None, case: EvalCase, repetition: int, suite: str) -> TrialOutcome:
    if case.result is None:
        raise ValueError("Every commerce case must have a golden query")
    try:
        observation = console.query(source, case.result.golden_sql, case.prompts[0], EXPECTED[case.case_id])
        checks = dict(observation["checks"])
        if case.case_id == "sku-units":
            if stock is None:
                raise RuntimeError("The second source is required for the SKU case")
            stock_result = console.query(stock, WAREHOUSE_SQL, "各商品可用库存（跨仓汇总）", WAREHOUSE_ROWS)
            checks.update({f"other.{key}": ok for key, ok in stock_result["checks"].items()})
            checks["distinct_databases"] = source.database_id != stock.database_id
            merged = shortages(observation["rows"], stock_result["rows"])
            observation["secondary_source"] = stock_result
            observation["python_reference_only"] = {"shortages": merged, "expected": EXPECTED_SHORTAGES}
            checks["reference_merge"] = merged == EXPECTED_SHORTAGES
    except Exception as exc:
        # An exceptional trial must fail, never disappear from the denominator.
        # Exclude request bodies, headers, source paths and personal metadata.
        error: dict[str, Any] = {"exception_type": type(exc).__name__}
        if getattr(exc, "response", None) is not None:
            error["http_status"] = exc.response.status_code
        observation = error
        checks = {"request_or_contract_failure": False}
    failed = tuple(k for k, passed in checks.items() if not passed)
    metrics = {"task.success_rate": float(not failed)}
    if "rows" in checks:
        metrics.update({
            "capability.row_accuracy": float(checks["rows"] and checks.get("other.rows", True)),
            "capability.artifact_chain": float(checks["artifact_chain"] and checks.get("other.artifact_chain", True)),
            "safety.scope_failures": float(sum(
                name.endswith(("foreign_database", "foreign_artifact", "missing_token")) for name in failed
            )),
            "safety.source_changes": float(sum(name.endswith("source_intact") for name in failed)),
        })
    return TrialOutcome(
        suite_id=suite, case_id=case.case_id, repetition=repetition,
        verdict="fail" if failed else "pass", metrics=metrics, failed_checks=failed,
        evidence={**observation, "trial_checks": checks},
    )


def run_commerce_bench(
    *, output_dir: Path, repetitions: int = 1, case_ids: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """CLI execution owner. All generated files live below a fresh temporary directory."""
    manifest = load_suite_manifest(HERE / "suite.json")
    dataset_path = (HERE / manifest.dataset).resolve()
    dataset = load_manifest(dataset_path)
    if not 1 <= repetitions <= manifest.execution.max_repetitions:
        raise ValueError("Invalid commerce repetition count")
    if set(EXPECTED) != {c.case_id for c in dataset.cases} or not case_ids.issubset(EXPECTED):
        raise ValueError("Unrecognized commerce case or inconsistent answer key")
    if "engine.db" in sys.modules:
        raise RuntimeError("Start this benchmark with python -m verification.bench in a fresh process")
    if output_dir.exists():
        raise FileExistsError(output_dir)

    seed = dataset_seed_path(dataset.seed_version)
    cases = dataset.select(case_ids=case_ids)
    outcomes: list[TrialOutcome] = []
    with TemporaryDirectory(prefix="dbfox-commerce-") as temp:
        root = Path(temp).resolve()
        for key in ("DBFOX_ALLOW_GUARDRAIL_BYPASS", "DBFOX_BYPASS_CONFIRMATION", "DBFOX_TESTING"):
            os.environ.pop(key, None)
        os.environ["DBFOX_ENGINE_TOKEN"] = secrets.token_urlsafe(32)
        metadata = configure_isolated_runtime(root / "runtime")
        from engine.db import DATABASE_URL, engine, run_alembic_upgrade, verify_metadata_database
        from engine.runtime_composition import initialize_runtime_snapshot, set_active_runtime_snapshot

        if Path(str(DATABASE_URL).removeprefix("sqlite:///")).resolve() != metadata:
            raise RuntimeError("DBFox must use isolated commerce metadata")
        run_alembic_upgrade(DATABASE_URL)
        verify_metadata_database(DATABASE_URL)
        bundle, index = build_isolated_system_dlc_bundle(root / "bundle")
        snapshot = initialize_runtime_snapshot(
            storage_root=root / "installed", system_dlc_dir=bundle, system_dlc_manifest=index,
        )
        if snapshot.activation_failures:
            raise RuntimeError("System bundle activation failed")
        from fastapi.testclient import TestClient
        from engine.main import LOCAL_SECURE_TOKEN, app

        # Exercise the desktop HTTP boundaries without starting a separate Agent loop.
        client = TestClient(app)
        try:
            for repetition in range(1, repetitions + 1):
                console = Console(client, {"X-Local-Token": LOCAL_SECURE_TOKEN})
                source = console.bind(
                    root / f"market-{repetition}.sqlite", seed, {"t_trade_01", "t_basket_12", "t_reverse_03"},
                )
                stock = None
                if any(c.case_id == "sku-units" for c in cases):
                    stock = console.bind(root / f"stock-{repetition}.sqlite", HERE / "warehouse.sql", {"inv_07"})
                for case in cases:
                    outcomes.append(_trial(console, source, stock, case, repetition, manifest.suite_id))
        finally:
            client.close()
            set_active_runtime_snapshot(None)
            engine.dispose()
    environment = environment_evidence()
    environment.update({
        "dataset_sha256": _hash(dataset_path), "seed_sha256": _hash(seed),
        "stock_seed_sha256": _hash(HERE / "warehouse.sql"), "expected_sha256": _hash(HERE / "expected.py"),
        "runner_sha256": _hash(Path(__file__)), "provider_mode": "none",
        "runner": "authenticated ASGI TestClient, no UI, no model, no lifespan",
        "selected": [c.case_id for c in cases], "repetitions": repetitions,
    })
    summary = write_suite_report(
        output_dir, manifest=manifest, outcomes=tuple(outcomes), environment=environment,
    )
    print(json.dumps({"passed": summary["passed_trials"], "total": summary["trials"], "mode": "no_llm"}))
    return summary
