"""Regression coverage for the roadmap checks enforced in CI."""

import pytest

from scripts.check_roadmap import LEDGER, ROOT, ScopeApproval, compare, parse, validate
from scripts.ci_changed_paths import classify_changes


@pytest.fixture
def ledger():
    return parse((ROOT / LEDGER).read_text(encoding="utf-8"))


def test_committed_ledger_maps_numbered_chapters_and_conclusion(ledger):
    errors, sections = validate(ledger)
    assert not errors, errors
    assert sections == 39
    assert classify_changes([LEDGER.as_posix()])["python_quality"]


def test_detects_a_requirement_lost_inside_a_chapter(ledger):
    for req in ledger.requirements:
        req.source = [span for span in req.source if span.section != "33"]

    errors, _ = validate(ledger)

    assert "unmapped chapters: ['33']" in errors
    assert any("unmapped roadmap lines:" in error and "573" in error for error in errors)


def test_duplicate_or_unmapped_requirements_fail(ledger):
    ledger.requirements.append(ledger.requirements[0].model_copy())
    ledger.requirements[1].task = "GOV-99"

    errors, _ = validate(ledger)

    assert any("duplicate ID: GOV-001" in error for error in errors)
    assert any("missing task GOV-99" in error for error in errors)


def test_enforces_dependency_and_transition_rules(ledger):
    tasks = {task.id: task for task in ledger.tasks}
    tasks["GOV-01"].depends_on = ["GOV-02"]
    tasks["GOV-02"].depends_on = ["GOV-01"]
    tasks["QA-01"].depends_on = ["GOV-01"]
    tasks["QA-01"].history = ["planned", "done"]

    errors, _ = validate(ledger)

    assert any("dependency cycle" in error for error in errors)
    assert any("QA-01: illegal transition" in error for error in errors)
    assert any("QA-01: unsatisfied dependencies" in error for error in errors)


def test_local_gate_allows_work_without_allowing_task_closure(ledger):
    task = next(task for task in ledger.tasks if task.id == "QA-01")
    task.depends_on = ["GOV-01"]
    task.local_gates = {"GOV-01": ["GOV-001-A1"]}
    errors, _ = validate(ledger)
    assert not errors, errors

    task.history = ["planned", "ready", "in_progress", "implemented", "verified", "reviewed", "done"]
    errors, _ = validate(ledger)
    assert any("QA-01: unsatisfied dependencies" in error for error in errors)


def test_local_gate_rejects_other_owners_and_blocked_acceptance(ledger):
    task = next(task for task in ledger.tasks if task.id == "QA-01")
    task.depends_on = ["GOV-01"]
    task.local_gates = {"GOV-01": ["GOV-003-A1", "GOV-001-A1"]}
    ledger.requirements[0].acceptance[0].result = "blocked"

    errors, _ = validate(ledger)

    assert any("QA-01: invalid local acceptance gate" in error for error in errors)
    assert any("QA-01: unsatisfied dependencies" in error for error in errors)
    assert any("GOV-001-A1: verified task has an unpassed acceptance" in error for error in errors)


def test_stage_cannot_close_on_unverified_requirements(ledger):
    ledger.milestones[0].closed = True
    ledger.tasks[0].history = ["planned", "ready", "in_progress", "implemented", "verified"]
    ledger.tasks[0].evidence_refs.clear()
    ledger.requirements[0].acceptance[0].evidence_refs.clear()

    errors, _ = validate(ledger)

    assert any("GOV-01: missing verification evidence" in error for error in errors)
    assert any("GOV-001-A1: missing acceptance evidence" in error for error in errors)
    assert any("M00: cannot close" in error for error in errors)


def test_scope_changes_need_new_approval_and_preserve_old_ids(ledger):
    current = ledger.model_copy(deep=True)
    current.requirements[0].acceptance[0].criterion = "Changed acceptance"
    current.requirements.pop(1)
    current.tasks[0].history = ["planned"]

    errors = compare(ledger, current)

    assert any("IDs must remain traceable" in error and "GOV-002" in error for error in errors)
    assert any("scope change without" in error and "GOV-001" in error for error in errors)
    assert any("history was rewritten" in error for error in errors)


def test_scope_change_can_reference_a_new_approval(ledger):
    current = ledger.model_copy(deep=True)
    current.requirements[0].acceptance[0].criterion = "Updated criterion"
    current.scope_approvals.append(ScopeApproval(
        subjects=["GOV-001"], review_ref="docs/roadmap/evidence/m00.md",
    ))

    assert compare(ledger, current) == []


def test_rejects_unreviewed_source_change_and_invalid_refs(ledger):
    ledger.baseline.roadmap_sha256 = "0" * 64
    ledger.tasks[0].read.append("docs/nonexistent.md")
    ledger.tasks[0].evidence_refs.append("docs/roadmap/evidence")

    errors, _ = validate(ledger)

    assert any("unrecorded baseline change" in error for error in errors)
    assert any("invalid repository reference" in error for error in errors)
    assert any("evidence needs a nonempty file" in error for error in errors)
