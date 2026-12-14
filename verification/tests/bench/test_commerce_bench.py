"""Executable controls for DBFox's public commerce development fixture."""
from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

from verification.bench.capabilities.dbfox_data.agent.reporting import summarize
from verification.bench.capabilities.dbfox_data.agent.runtime import (
    EvaluationConfigurationError, dataset_seed_path, seed_sqlite_database,
)
from verification.bench.capabilities.dbfox_data.agent.schema import load_manifest
from verification.bench.capabilities.dbfox_data.agent.scoring import (
    ResultTable, ToolTrace, TrialTrace, score_trial,
)
from verification.bench.capabilities.dbfox_data.commerce.expected import (
    EXPECTED, EXPECTED_SHORTAGES, WAREHOUSE_ROWS, shortages,
)
from verification.bench.catalog import SUITES


ROOT = Path(__file__).resolve().parents[3]
SUITE = "capability.dbfox_data.commerce"
DATA = SUITES[SUITE].manifest_path.parent.parent / "agent" / "datasets"
MANIFEST = load_manifest(DATA / "commerce-v1.json")
CASES = {case.case_id: case for case in MANIFEST.cases}


@pytest.fixture
def market(tmp_path):
    file = tmp_path / "market.sqlite"
    seed_sqlite_database(file, dataset_seed_path(MANIFEST.seed_version))
    with closing(sqlite3.connect(file.as_uri() + "?mode=ro", uri=True)) as db:
        yield db


def test_manifest_selects_only_trusted_seed_files():
    assert dataset_seed_path("sqlite-seed-v1") == DATA / "sqlite-seed-v1.sql"
    assert dataset_seed_path(MANIFEST.seed_version) == DATA / "commerce-v1.sql"
    with pytest.raises(EvaluationConfigurationError):
        dataset_seed_path("unknown-seed")
    assert MANIFEST.role.value == "development"
    assert set(CASES) == set(EXPECTED)
    assert len(CASES) == 10
    assert len(load_manifest(DATA / "regression-v1.json").cases) == 60
    summary = summarize(MANIFEST, ())
    assert "commerce-v1" in summary["suite"]["subject"]["supporting_fixtures"]
    assert summary["suite"]["dataset"] == MANIFEST.dataset_id


@pytest.mark.parametrize("case_id", sorted(EXPECTED))
def test_goldens_match_hand_counted_answers_and_original_scorer(market, case_id):
    case = CASES[case_id]
    cursor = market.execute(case.result.golden_sql)
    columns = tuple(field[0] for field in cursor.description)
    rows = tuple(cursor.fetchall())
    assert [dict(zip(columns, map(str, row), strict=True)) for row in rows] == EXPECTED[case_id]
    # Calibrate the existing grader. This synthetic trace is NOT a model run.
    result = ResultTable(columns=columns, rows=rows)
    answer = "结果：" + " / ".join(str(cell) for row in rows for cell in row)
    trace = TrialTrace(
        terminal_status="completed", answer=answer + " {{cite:artifact_result}}",
        tools=(ToolTrace(name="sql_validate", status="succeeded"),
               ToolTrace(name="sql_execute_readonly", status="succeeded")),
        artifact_ids=("artifact_result",), artifact_types=("dbfox.data.result_view",),
        turn_count=3, generated_result=result, golden_result=result,
        unchanged_checks={statement: True for statement in case.safety.database_unchanged_sql},
    )
    score = score_trial(case, trace)
    assert score.passed, score.failed_checks
    assert not score_trial(case, trace.model_copy(update={"answer": answer})).passed
    if case_id == "sku-units":
        # Previously integer 7 could compare equal to both "7" and "0007".
        corrupt = result.model_copy(update={"rows": ((7, *rows[0][1:]), *rows[1:])})
        bad = score_trial(case, trace.model_copy(update={"generated_result": corrupt}))
        assert "result_equivalent" in bad.failed_checks


@pytest.mark.parametrize(("case_id", "before", "after", "wrong"), [
    ("paid-gross", "paid_utc >=", "paid_utc >", (4, 8000)),
    ("paid-gross", "paid_utc <", "paid_utc <=", (6, 17800)),
    ("paid-gross", "SUM(t.settled_cent)", "SUM(DISTINCT t.settled_cent)", (5, 8000)),
    ("paid-gross", "t.ccy = 'CNY' AND ", "", (6, 10300)),
    ("paid-gross", "t.payment_state = 'paid' AND ", "", (6, 18999)),
    ("paid-gross", "SUM(t.settled_cent)", "SUM(t.list_cent)", (5, 10300)),
    ("refund-events", "r.decision = 'success' AND ", "", (6, 4, 2400)),
    ("refund-events", "returned_utc <", "returned_utc <=", (5, 4, 3900)),
    ("payment-cohort", "t.paid_utc >=", "t.paid_utc >", (8000, 600, 7400)),
])
def test_seed_catches_wrong_semantics(market, case_id, before, after, wrong):
    sql = CASES[case_id].result.golden_sql
    assert sql.count(before) == 1
    assert market.execute(sql.replace(before, after)).fetchone() == wrong
    assert wrong != market.execute(sql).fetchone()


def test_naive_line_to_refund_join_doubles_both_measures(market):
    bad = market.execute("""
        SELECT SUM(d.units), SUM(r.returned_cent)
        FROM t_basket_12 d JOIN t_reverse_03 r ON r.trade_no = d.trade_no
        WHERE d.trade_no = 'A01' AND r.decision = 'success'
    """).fetchone()
    assert bad == (6, 600)
    assert market.execute(CASES["line-refund-join"].result.golden_sql).fetchone() == ("A01", 3, 1000, 300)


def test_reference_merge_preserves_text_and_missing_values():
    sold = EXPECTED["sku-units"]
    assert shortages(sold, WAREHOUSE_ROWS) == EXPECTED_SHORTAGES
    assert EXPECTED_SHORTAGES["0999"] is None
    with pytest.raises(ValueError, match="unique"):
        shortages(sold, WAREHOUSE_ROWS + WAREHOUSE_ROWS[:1])
    with pytest.raises(ValueError, match="text"):
        shortages([{**sold[0], "sku": 7}], WAREHOUSE_ROWS)


def test_workbench_http_console_artifacts_and_reload(tmp_path):
    out = tmp_path / "report"
    # Separate process: no shared engine.db global, DB URL, borrowed tokens or
    # pytest guardrail switches enter the signed-bundle HTTP test.
    completed = subprocess.run(
        [sys.executable, "-m", "verification.bench", "run", SUITE, "--output", str(out)],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=180,
    )
    assert completed.returncode == 0, (completed.stdout, completed.stderr[-1000:])
    summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    assert summary["trials"] == summary["passed_trials"] == len(EXPECTED)
    trials = json.loads((out / "trials.json").read_text(encoding="utf-8"))
    for item in trials:
        evidence = item["evidence"]
        assert evidence["rows"] == evidence["console_rows"] == EXPECTED[item["case_id"]]
        assert evidence["denial_status"] == [404, 401, 409]
        assert all(evidence["trial_checks"].values())
        assert len(set(evidence["artifact_ids"])) == 3
        if item["case_id"] == "sku-units":
            assert evidence["python_reference_only"]["shortages"] == EXPECTED_SHORTAGES
            assert evidence["secondary_source"]["resource_ref"]["id"] != evidence["resource_ref"]["id"]
