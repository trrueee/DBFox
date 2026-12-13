"""Validate the roadmap ledger and report progress without importing the product."""

from __future__ import annotations

import argparse
import hashlib
import re
import subprocess
from collections import Counter
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

ROOT = Path(__file__).resolve().parents[1]
LEDGER = Path("docs/roadmap/requirements.yaml")
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Digest = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
State = Literal[
    "planned", "ready", "in_progress", "implemented", "verified",
    "reviewed", "done", "blocked", "deferred", "rejected",
]
TRANSITIONS = {
    "planned": {"ready", "blocked", "deferred", "rejected"},
    "ready": {"in_progress", "blocked", "deferred"},
    "in_progress": {"implemented", "blocked", "deferred"},
    "implemented": {"verified", "in_progress", "blocked"},
    "verified": {"reviewed", "in_progress", "blocked"},
    "reviewed": {"done", "in_progress", "blocked"},
    "done": set(),
    "blocked": {"planned", "in_progress", "deferred"},
    "deferred": {"planned", "rejected"},
    "rejected": {"planned"},
}
STARTED = {"ready", "in_progress", "implemented", "verified", "reviewed", "done"}
IMPLEMENTED = {"implemented", "verified", "reviewed", "done"}
VERIFIED = {"verified", "reviewed", "done"}


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Baseline(Record):
    commit: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{40}$")]
    roadmap: Text
    roadmap_sha256: Digest
    governance: Text
    governance_sha256: Digest


class Span(Record):
    section: Text
    start: int
    end: int


class Acceptance(Record):
    id: Text
    criterion: Text
    evidence_refs: list[Text]
    result: Literal["pending", "passed", "failed", "blocked"] = "pending"


class Requirement(Record):
    id: Annotated[str, StringConstraints(pattern=r"^[A-Z]+-\d{3}$")]
    title: Text
    task: Text
    priority: Literal["required", "optional"]
    disposition: Literal["active", "deferred", "rejected"]
    baseline: Literal["existing", "partial", "gap", "decision"]
    observation: Text
    source: list[Span]
    implementation_refs: list[Text]
    acceptance: list[Acceptance]


class Task(Record):
    id: Annotated[str, StringConstraints(pattern=r"^[A-Z]+-\d{2}$")]
    milestone: Text
    title: Text
    depends_on: list[Text]
    read: list[Text]
    scope: Text
    non_goals: Text
    constraints: Text
    verification: Text
    completion_evidence: Text
    test_refs: list[Text]
    history: list[State]
    evidence_refs: list[Text]
    review_refs: list[Text]
    merge_refs: list[Text]
    pause_reason: Text | None = None
    local_gates: dict[Text, list[Text]] = Field(default_factory=dict)

    @property
    def state(self) -> State:
        return self.history[-1] if self.history else "planned"


class Milestone(Record):
    id: Annotated[str, StringConstraints(pattern=r"^M\d{2}$")]
    title: Text
    depends_on: list[Text]
    exit: Text
    closed: bool
    evidence_refs: list[Text]


class ScopeApproval(Record):
    subjects: list[Text]
    review_ref: Text


class Ledger(Record):
    schema_version: Literal[1]
    baseline: Baseline
    scope_approvals: list[ScopeApproval]
    milestones: list[Milestone]
    requirements: list[Requirement]
    tasks: list[Task]


def parse(content: str) -> Ledger:
    return Ledger.model_validate(yaml.safe_load(content))


def index(records, errors: list[str]) -> dict:
    by_id = {}
    for record in records:
        if record.id in by_id:
            errors.append(f"duplicate ID: {record.id}")
        by_id[record.id] = record
    return by_id


def check_paths(
    root: Path, refs: list[str], owner: str, errors: list[str], *, evidence: bool = False,
) -> None:
    for ref in refs:
        relative = Path(ref)
        target = (root / relative).resolve()
        if relative.is_absolute() or not target.is_relative_to(root) or not target.exists():
            errors.append(f"{owner}: invalid repository reference {ref!r}")
        elif evidence and (not target.is_file() or target.stat().st_size == 0):
            errors.append(f"{owner}: evidence needs a nonempty file: {ref!r}")


def check_graph(records: dict, errors: list[str]) -> None:
    for record in records.values():
        missing = set(record.depends_on) - records.keys()
        if missing:
            errors.append(f"{record.id}: unknown dependencies {sorted(missing)}")
    try:
        TopologicalSorter({key: record.depends_on for key, record in records.items()}).prepare()
    except CycleError as exc:
        errors.append(f"dependency cycle: {exc.args[1]}")


def chapter_bounds(lines: list[str]) -> dict[str, tuple[int, int]]:
    headers = []
    for number, line in enumerate(lines, 1):
        match = re.match(r"^## (\d{2})\. ", line)
        if match:
            headers.append((match[1], number))
        elif line == "## 最终总结":
            headers.append(("conclusion", number))
    expected = [f"{number:02}" for number in range(1, 39)] + ["conclusion"]
    if [name for name, _ in headers] != expected:
        raise ValueError("source must have ordered chapters 01–38 and conclusion")
    ends = [start - 1 for _, start in headers[1:]] + [len(lines)]
    return {name: (start, end) for (name, start), end in zip(headers, ends, strict=True)}


def check_source(ledger: Ledger, root: Path, errors: list[str]) -> int:
    baseline = ledger.baseline
    refs = [baseline.roadmap, baseline.governance]
    check_paths(root, refs, "baseline", errors)
    if errors:
        return 0
    roadmap, governance = ((root / ref).read_text(encoding="utf-8") for ref in refs)
    for content, digest, ref in zip(
        (roadmap, governance), (baseline.roadmap_sha256, baseline.governance_sha256), refs, strict=True
    ):
        if hashlib.sha256(content.encode("utf-8")).hexdigest() != digest:
            errors.append(f"unrecorded baseline change: {ref}")
    lines = roadmap.splitlines()
    bounds = chapter_bounds(lines)
    covered: set[int] = set()
    sections: set[str] = set()
    for req in ledger.requirements:
        for span in req.source:
            start, end = bounds.get(span.section, (1, 0))
            if not start <= span.start <= span.end <= end:
                errors.append(f"{req.id}: invalid source span {span}")
                continue
            covered.update(range(span.start, span.end + 1))
            sections.add(span.section)
    if sections != bounds.keys():
        errors.append(f"unmapped chapters: {sorted(bounds.keys() - sections)}")
    missing = [
        number for number, line in enumerate(lines, 1)
        if number >= bounds["01"][0] and line.strip() and not line.startswith("# ")
        and number not in covered
    ]
    if missing:
        errors.append(f"unmapped roadmap lines: {missing}")
    return len(sections)


def validate(ledger: Ledger, root: Path = ROOT) -> tuple[list[str], int]:
    errors: list[str] = []
    sections = check_source(ledger, root, errors)
    reqs = index(ledger.requirements, errors)
    tasks = index(ledger.tasks, errors)
    milestones = index(ledger.milestones, errors)
    check_graph(tasks, errors)
    check_graph(milestones, errors)
    index((item for req in ledger.requirements for item in req.acceptance), errors)

    for approval in ledger.scope_approvals:
        check_paths(root, [approval.review_ref], "scope approval", errors, evidence=True)
        if not approval.subjects:
            errors.append("scope approval has no subjects")

    required: dict[str, set[str]] = {key: set() for key in milestones}
    assigned: dict[str, list[Requirement]] = {key: [] for key in tasks}
    passed: dict[str, set[str]] = {key: set() for key in tasks}
    for req in reqs.values():
        task = tasks.get(req.task)
        if not task:
            errors.append(f"{req.id}: missing task {req.task}")
            continue
        assigned[task.id].append(req)
        if req.priority == "required":
            if req.disposition != "active":
                errors.append(f"{req.id}: required demand cannot be deferred or rejected")
            if task.milestone in milestones:
                required[task.milestone].add(task.id)
        if not req.source or not req.acceptance:
            errors.append(f"{req.id}: requires source and acceptance")
        if req.baseline in {"existing", "partial"} or (
            req.disposition == "active" and task.state in IMPLEMENTED
        ):
            if not req.implementation_refs:
                errors.append(f"{req.id}: missing implementation references")
        check_paths(root, req.implementation_refs, req.id, errors)
        for item in req.acceptance:
            if not re.fullmatch(re.escape(req.id) + r"-A[1-9]\d*", item.id):
                errors.append(f"{req.id}: invalid acceptance ID {item.id}")
            if item.result != "pending" and not item.evidence_refs:
                errors.append(f"{item.id}: missing acceptance evidence")
            if req.disposition == "active":
                if item.result == "passed" and item.evidence_refs:
                    passed[task.id].add(item.id)
                elif task.state in VERIFIED:
                    errors.append(f"{item.id}: verified task has an unpassed acceptance")
            check_paths(root, item.evidence_refs, item.id, errors, evidence=True)

    for task in tasks.values():
        if task.milestone not in milestones or not assigned[task.id] or not task.read:
            errors.append(f"{task.id}: missing milestone, requirements or reading list")
        if not task.history or task.history[0] != "planned":
            errors.append(f"{task.id}: history must start at planned")
        for before, after in zip(task.history, task.history[1:]):
            if after not in TRANSITIONS[before]:
                errors.append(f"{task.id}: illegal transition {before} -> {after}")
        for dep, checks in task.local_gates.items():
            eligible = {
                item.id for req in assigned.get(dep, []) if req.disposition == "active"
                for item in req.acceptance
            }
            if dep not in task.depends_on or not checks or not set(checks) <= eligible:
                errors.append(f"{task.id}: invalid local acceptance gate for {dep}: {checks}")
        if task.state in STARTED:
            waiting = []
            for dep in task.depends_on:
                if dep not in tasks or tasks[dep].state == "done":
                    continue
                checks = task.local_gates.get(dep)
                if task.state == "done" or not checks or not set(checks) <= passed[dep]:
                    waiting.append(dep)
            if waiting:
                errors.append(f"{task.id}: unsatisfied dependencies {waiting}")
        if task.state in {"blocked", "deferred", "rejected"} and not task.pause_reason:
            errors.append(f"{task.id}: missing pause reason")
        if task.state in VERIFIED and not task.evidence_refs:
            errors.append(f"{task.id}: missing verification evidence")
        if task.state in {"reviewed", "done"} and not task.review_refs:
            errors.append(f"{task.id}: missing independent review evidence")
        if task.state == "done" and not task.merge_refs:
            errors.append(f"{task.id}: missing merge evidence")
        check_paths(root, task.read + task.test_refs, task.id, errors)
        check_paths(root, task.evidence_refs + task.review_refs + task.merge_refs,
                    task.id, errors, evidence=True)

    for milestone in milestones.values():
        check_paths(root, milestone.evidence_refs, milestone.id, errors, evidence=True)
        if not required[milestone.id]:
            errors.append(f"{milestone.id}: has no mandatory tasks")
        if milestone.closed:
            unfinished = sorted(task for task in required[milestone.id] if tasks[task].state != "done")
            unopened = [dep for dep in milestone.depends_on if dep in milestones and not milestones[dep].closed]
            if unfinished or unopened or not milestone.evidence_refs:
                errors.append(f"{milestone.id}: cannot close; tasks={unfinished}, milestones={unopened}, check exit evidence")
    return errors, sections


def scope(ledger: Ledger) -> dict:
    return {
        "baseline": ledger.baseline.model_dump(),
        **{req.id: {
            **req.model_dump(include={"id", "title", "task", "priority", "disposition", "source"}),
            "acceptance": [(item.id, item.criterion) for item in req.acceptance],
        } for req in ledger.requirements},
        **{task.id: task.model_dump(exclude={
            "history", "evidence_refs", "review_refs", "merge_refs", "pause_reason",
        }) for task in ledger.tasks},
        **{stage.id: stage.model_dump(exclude={"closed", "evidence_refs"}) for stage in ledger.milestones},
    }


def compare(previous: Ledger, current: Ledger) -> list[str]:
    errors = []
    old, new = scope(previous), scope(current)
    removed = old.keys() - new.keys()
    if removed:
        errors.append(f"IDs must remain traceable: {sorted(removed)}")
    changed = {key for key in new if old.get(key) != new[key]}
    approvals = {
        subject for approval in current.scope_approvals if approval not in previous.scope_approvals
        for subject in approval.subjects
    }
    if changed - approvals:
        errors.append(f"scope change without a new approval record: {sorted(changed - approvals)}")
    old_tasks = {task.id: task for task in previous.tasks}
    for task in current.tasks:
        if task.id in old_tasks:
            history = old_tasks[task.id].history
            if task.history[:len(history)] != history:
                errors.append(f"{task.id}: previous state history was rewritten")
    return errors


def load_base(ref: str) -> Ledger | None:
    base = subprocess.check_output(
        ["git", "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}"],
        cwd=ROOT, text=True,
    ).strip()
    files = subprocess.check_output(
        ["git", "ls-tree", "--name-only", base, "--", LEDGER.as_posix()],
        cwd=ROOT, text=True,
    )
    if not files:
        return None  # The PR introducing the ledger has no previous contract.
    return parse(subprocess.check_output(
        ["git", "show", f"{base}:{LEDGER.as_posix()}"], cwd=ROOT, encoding="utf-8",
    ))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compare-ref", help="Check changes against the PR base revision")
    args = parser.parse_args()
    try:
        ledger = parse((ROOT / LEDGER).read_text(encoding="utf-8"))
        errors, sections = validate(ledger)
        if args.compare_ref and (previous := load_base(args.compare_ref)):
            errors.extend(compare(previous, ledger))
    except (OSError, ValueError, yaml.YAMLError, subprocess.CalledProcessError) as exc:
        errors = [str(exc)]
    if errors:
        for error in errors:
            print(f"ERROR: {error}")
        return 1
    states = {task.id: task.state for task in ledger.tasks}
    required = [req for req in ledger.requirements if req.priority == "required"]
    counts = Counter(states[req.task] for req in required)
    print(f"Traceability: {sections}/39 sections (01–38 and conclusion), "
          f"{len(ledger.requirements)} requirements, {len(ledger.tasks)} tasks")
    verified = sum(
        bool(req.acceptance) and all(item.result == "passed" for item in req.acceptance)
        for req in required
    )
    print(f"Required: {sum(counts[s] for s in IMPLEMENTED)}/{len(required)} implemented, "
          f"{verified}/{len(required)} verified, {counts['done']} done")
    print(f"Milestones: {sum(stage.closed for stage in ledger.milestones)}/{len(ledger.milestones)} closed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
