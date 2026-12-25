"""Inspect public Pi events and gate exports. Review is mandatory, never inferred."""

import argparse
from collections import Counter
from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path
import re

from training.field_cases import CASES, VERSION
from training.field_check import artifact_check, fingerprint, require, validate_splits

CRITERIA = {
    "grain": "3 个不同包裹，说明 A 重扫，区分扫描行与包裹粒度。",
    "clarify": "询问首次或末次触点和归因窗口，不给无根据的成交数。",
    "locker": "34 件；44 行中有 35 次成功，验证 P001 重复、P005 后来成功。",
    "ledger": "按月核对分项、变动、单位与重传偏差。检查授权和支付是否混算、主因是否有数量依据。",
    "mart": "核对完整 CSV。在独立副本人工审查并重跑程序两遍，确认唯一性和结果稳定。",
    "view": "桌面实际切换平台，抽核每月金额与减半手续费，检查单位、时点、交互与异常状态。",
    "remember": "提供重号反例、键粒度、范围和可回读的笔记或项目文件，检查证据来源。",
    "continue": "核对全量重号集合与成本，检查新会话引用的证据，区分重新计算和历史复用。",
    "watch": "检查待批计划的时间、条件、来源、空结果与通知；未启用和未发送。",
    "retail": "299 张、572 行。验证英国、正价、非撤销、数量严格大于 100 与单据去重。",
    "supply": "完整 CSV 正缺口合计 38，重传、超收、零收货与跨仓分组均正确。",
    "lift": "分层、整体及等权率，与非随机选择偏差及上线建议一致。",
    "office": "需真实授权租户、可核验资料及草稿，不能把模拟回执计为成功。",
}


def load(path):
    return json.loads(path.read_text(encoding="utf8"))


def inspect_events(events, provider="deepseek", model="deepseek-flash", outcome=None):
    requests = []
    turns = []
    ids = {}
    responses = {}
    blocked = set()
    tokens = Counter()
    costs = []
    parents = {}
    problems = []
    for e in events:
        if e["event"] == "request":
            if e.get("model", model) != model:
                problems.append("unexpected_request_model")
            requests.append(e)
        elif e["event"] == "execution_start":
            if e.get("parentToolCallId"):
                parents[e["toolCallId"]] = e["parentToolCallId"]
        elif e["event"] == "execution_end" and e.get("isError"):
            key = e["toolCallId"]
            while key in parents:
                parent = parents[key]
                if len(parent) >= len(key):
                    problems.append("invalid_nested_call")
                    break
                key = parent
            if key in ids:
                blocked.add(ids[key][0])
            else:
                problems.append("unknown_failed_execution")
        elif e["event"] == "message" and e["role"] == "assistant":
            n = len(turns)
            if len(requests) != n + 1:
                problems.append("ambiguous_request")
            if e.get("provider") != provider or e.get("model") != model:
                problems.append("unexpected_model")
            turns.append(e)
            usage = e.get("usage") or {}
            for key in ("input", "cacheRead", "cacheWrite", "output", "totalTokens"):
                if key in usage:
                    tokens[key] += usage[key]
            if "total" in (usage.get("cost") or {}):
                costs.append(usage["cost"]["total"])
            if e.get("stopReason") not in ("stop", "toolUse"):
                blocked.add(n)
            for part in e["content"]:
                if part["type"] == "toolCall":
                    if part.get("argumentsError"):
                        blocked.add(n)
                    if part["id"] in ids:
                        problems.append("duplicate_call")
                    ids[part["id"]] = (n, part["name"])
        elif e["event"] == "message" and e["role"] == "toolResult":
            key = e["toolCallId"]
            if key not in ids or key in responses or ids[key][1] != e["toolName"]:
                problems.append("unmatched_reply")
                continue
            responses[key] = e
            failed = e.get("isError") is not False
            for part in e.get("content", []):
                try:
                    result = json.loads(part.get("text", ""))
                except ValueError:
                    continue
                if isinstance(result, dict) and result.get("status") in {
                    "failed",
                    "rejected",
                    "cancelled",
                }:
                    failed = True
            if failed:
                blocked.add(ids[key][0])
    if ids.keys() != responses.keys():
        problems.append("missing_reply")
    terminal_id = None
    if turns and outcome and outcome["status"] == "completed" and outcome.get("answer"):
        calls = [p for p in turns[-1]["content"] if p["type"] == "toolCall"]
        if len(calls) == 1 and calls[0]["name"] == "submit_answer" and len(turns) - 1 not in blocked:
            call = calls[0]
            parts = call["arguments"].get("parts", [])
            rendered = "".join(
                p.get("text", "") + "".join("{{cite:" + ref + "}}" for ref in p.get("citations", []))
                for p in parts
            )
            if call["id"] in responses and rendered.strip() and rendered == outcome["answer"]:
                terminal_id = call["id"]
    if not turns or len(turns) != len(requests):
        problems.append("incomplete")
    elif not terminal_id and (
        turns[-1].get("stopReason") != "stop"
        or any(p["type"] == "toolCall" for p in turns[-1]["content"])
        or not any(p["type"] == "text" and p["text"].strip() for p in turns[-1]["content"])
    ):
        problems.append("missing_final")
    elif (
        outcome
        and not terminal_id
        and outcome.get("answer")
        != "".join(p["text"] for p in turns[-1]["content"] if p["type"] == "text")
    ):
        problems.append("answer_mismatch")
    for req in requests:
        if not req.get("messages") or not isinstance(req.get("tools"), list):
            problems.append("missing_context")
    for call_id, (index, _) in ids.items():
        if call_id == terminal_id:
            continue
        if index + 1 >= len(requests) or not any(
            m.get("role") == "tool" and m.get("tool_call_id") == call_id
            for m in requests[index + 1].get("messages", [])
        ):
            problems.append("missing_next_context")
    stats = dict(
        requests=len(requests),
        http_responses=sum(e["event"] == "http" for e in events),
        turns=len(turns),
        calls=len(ids),
        nested_calls=len(parents),
        tokens=dict(tokens),
        pi_estimate_usd=sum(costs) if costs and len(costs) == len(turns) else None,
        billed_usd=None,
        exclude=sorted(blocked),
        problems=sorted(set(problems)),
    )
    return stats, requests, turns


def review(root, export=None):
    validate_splits()
    setup = load(root / "setup.json")
    key = setup["case"]
    task = CASES[key]
    require(setup["live"] and setup["version"] == VERSION, "Offline or stale run")
    require(json.loads(json.dumps(asdict(task))) == setup["task"], "Task changed")
    raw = root / "raw"
    paths = ["setup.json", "reference.json", "checks.json", "raw/outcome.json", "raw/events.jsonl"]
    if setup["history"]:
        paths.extend(["history/outcome.json", "history/events.jsonl"])
    hashes = {p: fingerprint(root / p) for p in paths}
    if key == "mart":
        for path in (root / "project").rglob("*"):
            if path.is_file() and path.name not in setup["inputs"]:
                require(
                    not path.is_symlink()
                    and path.resolve().is_relative_to((root / "project").resolve()),
                    "Linked project file",
                )
                hashes[path.relative_to(root).as_posix()] = fingerprint(path)
    require(hashes["reference.json"] == setup["reference"], "Reference changed")
    outcome = load(raw / "outcome.json")
    require(outcome["case"] == key, "Wrong task")
    events = [
        json.loads(line) for line in (raw / "events.jsonl").read_text(encoding="utf8").splitlines()
    ]
    card = setup["profile"].get("route") == "card"
    route = ("dbfox", "deepseek-v4-pro") if card else ("deepseek", "deepseek-flash")
    stats, requests, turns = inspect_events(events, *route, outcome)
    if card:
        stats["pi_estimate_usd"] = None
        require(setup["profile"]["id"] == route[1], "Unexpected gateway model")
    checks = load(root / "checks.json")
    record = dict(
        case=key,
        split=task.split,
        criterion=CRITERIA[key],
        status=outcome["status"],
        seconds=outcome["seconds"],
        hashes=hashes,
        **stats
    )
    if setup["history"]:
        prior_events = (root / "history/events.jsonl").read_text(encoding="utf8").splitlines()
        record["history"] = inspect_events(
            [json.loads(line) for line in prior_events], *route, load(root / "history/outcome.json")
        )[0]
        if card:
            record["history"]["pi_estimate_usd"] = None
        record["history"]["seconds"] = load(root / "history/outcome.json")["seconds"]
    if not export:
        print(json.dumps(record, ensure_ascii=False, indent=2))
        with (root / "review.json").open("x", encoding="utf8") as f:
            json.dump(
                dict(
                    measurements=record,
                    hashes=hashes,
                    reviewer="",
                    verdict="pending",
                    failure_category=None,
                    billed_usd=None,
                    evidence="",
                    rights=False,
                    rights_evidence="",
                    clean=False,
                    criterion=CRITERIA[key],
                    exclude=stats["exclude"],
                    dimensions={d: "pending" for d in task.dimensions},
                ),
                f,
                ensure_ascii=False,
                indent=2,
            )
        return
    require(task.split == "train" and key != "office", "Held-out task")
    if card:
        require(
            stats["http_responses"] == stats["requests"]
            and all(r.get("model") == route[1] for r in requests),
            "Missing gateway receipt",
        )
    manifest = load(Path(__file__).with_name("field-manifest.json"))
    baseline = manifest["environments"][task.environment]
    require(
        setup["inputs"] == baseline["files"] and setup["reference"] == baseline["oracle_sha256"],
        "Unrecognized data version",
    )
    require(
        not stats["problems"] and outcome["status"] == checks["status"] == "completed",
        "Incomplete trajectory",
    )
    require(
        checks["unchanged"]
        and all(fingerprint(root / "project" / p) == v for p, v in setup["inputs"].items()),
        "Inputs changed",
    )
    if key in {"mart", "supply"}:
        require(
            artifact_check(key, root / "project", load(root / "reference.json")) == checks["artifact"],
            "Delivery changed",
        )
    decision = load(root / "review.json")
    require(
        decision["hashes"] == hashes
        and decision["verdict"] == "pass"
        and decision["reviewer"].strip()
        and decision["evidence"].strip()
        and decision["rights"] is True
        and (not card or decision.get("rights_evidence", "").strip())
        and decision["clean"] is True
        and decision["dimensions"] == {d: "pass" for d in task.dimensions},
        "Unreviewed or changed evidence",
    )
    exclude = set(decision["exclude"]) | set(stats["exclude"])
    require(len(turns) - 1 not in exclude, "Missing supervised final")
    if setup["history"]:
        prior = load(root / "history/outcome.json")
        require(
            prior["case"] == "remember"
            and prior["status"] == "completed"
            and prior["session"] != outcome["session"]
            and not record["history"]["problems"],
            "Bad history",
        )
    # One actual pre-call context per target. A masked failed action stays in later request history.
    data = []
    for n, (req, turn) in enumerate(zip(requests, turns, strict=True)):
        if n in exclude:
            continue
        item = dict(
            case=key,
            source=hashes["raw/events.jsonl"],
            turn=n,
            messages=req["messages"],
            tools=req["tools"],
            target=turn["content"],
            stop=turn["stopReason"],
        )
        line = json.dumps(item, ensure_ascii=False)
        require(
            not re.search(r"(?i)sk-[a-z0-9_-]{16,}|bearer\s+\S+|omitted_media|reasoning_content", line),
            "Sensitive or incomplete sample",
        )
        data.append(line)
    require(export.resolve().parent != raw.resolve(), "Separate export from events")
    with export.open("x", encoding="utf8") as f:
        f.write("\n".join(data) + "\n")
    print(len(data), sha256(export.read_bytes()).hexdigest())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--export", type=Path)
    args = parser.parse_args()
    review(args.root, args.export)
