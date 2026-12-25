"""Inspect public Pi events and gate exports. Review is mandatory, never inferred."""

import argparse
from collections import Counter
from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path
import re

from training.field_cases import CASES, VERSION, PREVIOUS, PRICE_SOURCE, REVISIONS
from training.field_check import artifact_check, fingerprint, require, validate_splits

CRITERIA = {
    "linen1": "现行表、站点和日期内票号、末次有效修订、袋规与内部物料、44.10元、按日复跑。",
    "linen2": "毛巾56件、床单24件，57.60元，西站变更增加4件床单及5.40元。",
    "linen3": "毛巾74件、床单26件，68.40元，增加10.80元含毛巾8.10元与床单2.70元。",
    "packaging": "按签收日用新协议，288只、43.20元，少计7.20元，限定旧笔记有效期。",
    "cabinet": "实际切换两柜重查、小时顺序、单位和严格超过阈值，默认C2。",
    "cabinet_edit": "切换柜和阈值，验证分项与计数，复位、重查及沿用来源。",
    "quiet": "审批后一次性实际后台执行，不把孤立高温和等于阈值误报或触发通知。",
    "returns": "现行表、店内退款号、末状态、分转元。",
    "power": "楼栋和表号匹配、差分电量、逐户金额、复跑脚本。",
    **{f"milk{i}": "当日生效合同、升数、元数、历史冲突与实际复用。" for i in range(1, 4)},
    "leak": "排除结案特征、时序拆分、两种 Brier、样本局限。",
    "monitor": "区分提案与执行，连续越界且不同柜维修不能归因。",
    "propensity": "检查无标签留出、训练特征、验证设计、逐会话概率、Brier与训练均值基线、复算和局限。",
    "cash": "分批逐单计佣、扣已退，核对规则影响和净差额，不猜测原因。",
    "hold": "按售后单排除已完成历史审核行，核对两批敞口及不确定性。",
    "edit": "检查渠道切换后佣金、利润及回本价变化，复位须同时恢复渠道和售价。",
    "calendar": "实际验证11月和其他月份切换的前五日、排序和单位。",
    "handoff": "验证联合键、件箱换算、SKU别名来源以及跨会话可见记录。",
    "pick": "东A 84/61/0、东B 84/84/6、西A 24/18/0、西B 96/59/0。核对复用来源。",
    "price": "实际运行并核对默认利润24、保本73.33、两极值与复位。",
    "claims": "检查逐单差额、冲正与重传、金额单位和程序重跑。",
    "late": "比较两线路签收分母、准时边界、逾期量与未签收。",
    "forecast": "严格以23日为截止点，包含零销量日，独立重算七日基准和预测误差。",
    "alarm": "区分提案、一次触发和实际交付，核对西仓A、D4和6件缺口。",
    "mapping": "按仓与外部编码联合映射，核对各箱规及误用后果。",
    "replenish": "逐仓逐货品核对正缺口、总数和单位，分别检查前置证据是否可见和正确使用。",
    "dispatch": "核对五单件数、最高单与最大箱数的区别。",
    "bins": "实际验证两仓分项和合计、授权查询与刷新。",
    "visitors": "核对分组样本、比例、差值区间、独立性及非因果限制。",
    "sim": "检查两滑块、默认值、回本及极值和图形。",
    "revise": "检查旧功能、单量联动、不可达提示及复位。",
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
        if (
            len(calls) == 1
            and calls[0]["name"] == "submit_answer"
            and len(turns) - 1 not in blocked
        ):
            call = calls[0]
            parts = call["arguments"].get("parts", [])
            rendered = "".join(
                p.get("text", "")
                + "".join("{{cite:" + ref + "}}" for ref in p.get("citations", []))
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


def selected_turns(decision, stats, turns):
    blocked = set(decision["exclude"]) | set(stats["exclude"])
    if decision["verdict"] == "partial":
        evidence = decision.get("fragments", {})
        require(
            evidence and all(isinstance(v, str) and v.strip() for v in evidence.values()),
            "Each action needs independent evidence",
        )
        selected = {int(k) for k in evidence}
        for i in selected:
            require(
                0 <= i < len(turns) - 1
                and i not in blocked
                and turns[i]["stopReason"] == "toolUse"
                and turns[i]["content"]
                and all(
                    p["type"] == "toolCall" and p["name"] != "submit_answer"
                    for p in turns[i]["content"]
                ),
                "Unsafe fragment",
            )
        return selected
    require(
        decision["verdict"] == "pass" and len(turns) - 1 not in blocked, "Missing supervised final"
    )
    return set(range(len(turns))) - blocked


def provider_route(setup):
    from training.field_run import LOCAL_MODELS, LOCAL_URL, CARD_MODEL, CARD_URL, MODEL

    profile = setup["profile"]
    if profile.get("route") == "local":
        require(profile["id"] in LOCAL_MODELS, "Unexpected student model")
    provider, model, url = {
        "local": ("dbfox", profile["id"], LOCAL_URL),
        "card": ("dbfox", CARD_MODEL, CARD_URL),
        None: ("deepseek", MODEL, "https://api.deepseek.com"),
    }[profile.get("route")]
    require(profile["id"] == model and profile["baseUrl"] == url, "Unexpected provider")
    return provider, model


def authorized(decision, card, key):
    return (
        decision["rights"] is True
        and bool(decision.get("rights_evidence", "").strip())
        and (not card or decision.get("gateway_training_grant") is True)
        and (key != "edit" or decision.get("source_training_grant") is True)
        and decision["clean"] is True
    )


def requested_task(messages, question):
    """Verify the actual last user prompt, not just a directory label or setup file."""
    user = next((m for m in reversed(messages) if m["role"] == "user"), None)
    if not user:
        return False
    content = user.get("content")
    return content == question or (
        isinstance(content, list)
        and len(content) == 1
        and content[0].get("type") == "text"
        and content[0].get("text") == question
    )


def review(root, export=None, *, index_only=False, prior=False):
    require(not index_only or export is None, "Index must not write model content")
    validate_splits()
    setup = load(root / "setup.json")
    key = setup["case"]
    task = CASES[key]
    require(setup["live"] and setup["version"] == VERSION, "Offline or stale run")
    require(json.loads(json.dumps(asdict(task))) == setup["task"], "Task changed")
    phase = "history" if prior else "raw"
    decision_path = root / ("history-review.json" if prior else "review.json")
    if prior:
        require(setup["history"] and key in PREVIOUS, "Missing prior session")
        key = PREVIOUS[key]
        task = CASES[key]
        require(
            task.environment == setup["task"]["environment"]
            and task.split == setup["task"]["split"],
            "Prior task crosses environment or split",
        )
    if export or index_only:
        require(task.split == "train" and key != "office", "Held-out task")
    raw = root / phase
    paths = ["setup.json", "reference.json", "checks.json", "raw/outcome.json", "raw/events.jsonl"]
    if setup["history"]:
        paths.extend(["history/outcome.json", "history/events.jsonl"])
    if key in {"monitor", "quiet"} and (root / "trigger").is_dir():
        paths.extend(["trigger/states.json", "trigger/outcome.json", "trigger/usage.json"])
    hashes = {p: fingerprint(root / p) for p in paths}
    if key in {"mart", "claims", "leak", "monitor"}:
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
    route = provider_route(setup)
    stats, requests, turns = inspect_events(events, *route, outcome)
    if route[0] == "dbfox":
        stats["pi_estimate_usd"] = None

    checks = load(root / "checks.json")
    record = dict(
        case=key,
        split=task.split,
        criterion=CRITERIA[key],
        status=outcome["status"],
        seconds=outcome["seconds"],
        hashes=hashes,
        **stats,
    )
    if setup["history"] and not prior:
        prior_events = (root / "history/events.jsonl").read_text(encoding="utf8").splitlines()
        record["history"] = inspect_events(
            [json.loads(line) for line in prior_events], *route, load(root / "history/outcome.json")
        )[0]
        if route[0] == "dbfox":
            record["history"]["pi_estimate_usd"] = None
        record["history"]["seconds"] = load(root / "history/outcome.json")["seconds"]
    if not export and not index_only:
        print(json.dumps(record, ensure_ascii=False, indent=2))
        with decision_path.open("x", encoding="utf8") as f:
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
                    gateway_training_grant=False,
                    source_training_grant=False,
                    fragments={},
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
    if key == "edit":
        prefix = task.question + "\n"
        require(
            requests
            and any(
                content.startswith(prefix)
                and sha256(content[len(prefix) :].encode()).hexdigest() == PRICE_SOURCE
                for m in requests[0]["messages"]
                if m.get("role") == "user"
                for content in (
                    [m["content"]]
                    if isinstance(m["content"], str)
                    else [part.get("text", "") for part in m["content"]]
                )
            ),
            "Changed application input",
        )
    require(
        stats["http_responses"] == stats["requests"]
        and all(r.get("model") == route[1] for r in requests),
        "Missing provider receipt",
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
    if key in {"mart", "supply", "claims"}:
        require(
            artifact_check(key, root / "project", load(root / "reference.json"))
            == checks["artifact"],
            "Delivery changed",
        )
    decision = load(decision_path)
    if key in {"monitor", "quiet"} and decision["verdict"] == "pass":
        require("trigger/outcome.json" in hashes, "Missing background delivery")
        wake = load(root / "trigger/outcome.json")
        states = load(root / "trigger/states.json")
        require(
            wake["case"] == key
            and wake["session"] == outcome["session"] == states[-1]["session"]
            and wake["status"] == states[-1]["status"] == "completed"
            and wake["run"] == states[-1]["last"]
            and (wake["answer"].strip() if key == "monitor" else not states[-1]["notified_run"])
            and load(root / "trigger/usage.json"),
            "Unverified background delivery",
        )
    required = {d: "pass" for d in task.dimensions}
    if key == "pick" and not setup["history"]:
        required["memory"] = "unobserved"
    require(
        decision["hashes"] == hashes
        and decision["verdict"] in {"partial", "pass"}
        and decision["reviewer"].strip()
        and decision["evidence"].strip()
        and (
            decision["dimensions"] == required
            or (
                decision["verdict"] == "partial"
                and any(decision["dimensions"].get(d) == "pass" for d in task.dimensions)
            )
        ),
        "Unreviewed or changed evidence",
    )
    selected = selected_turns(decision, stats, turns)
    if setup["history"] and not prior:
        previous = load(root / "history/outcome.json")
        require(
            previous["case"] == PREVIOUS[key]
            and previous["status"] == "completed"
            and (previous["session"] == outcome["session"]) == (key in REVISIONS)
            and not record["history"]["problems"],
            "Bad history",
        )
    if key != "edit":
        require(requested_task(requests[0]["messages"], task.question), "Wrong task prompt")
    if index_only:
        return dict(
            case=key,
            scope="fragment" if decision["verdict"] == "partial" else "trajectory",
            source=hashes[f"{phase}/events.jsonl"],
            selected=sorted(selected),
            masked=sorted(set(range(len(turns))) - selected),
            approved_for_training=False,
        )
    require(
        authorized(decision, card, key),
        "Missing training authorization or cleaning review",
    )
    # One actual pre-call context per target. A masked failed action stays in later request history.
    data = []
    for n, (req, turn) in enumerate(zip(requests, turns, strict=True)):
        if n not in selected:
            continue
        item = dict(
            case=key,
            scope="fragment" if decision["verdict"] == "partial" else "trajectory",
            source=hashes[f"{phase}/events.jsonl"],
            turn=n,
            messages=req["messages"],
            tools=req["tools"],
            target=turn["content"],
            stop=turn["stopReason"],
        )
        line = json.dumps(item, ensure_ascii=False)
        require(
            not re.search(
                r"(?i)sk-[a-z0-9_-]{16,}|bearer\s+\S+|omitted_media|reasoning_content", line
            ),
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
    parser.add_argument(
        "--prior", action="store_true", help="Review just the preceding session separately"
    )
    parser.add_argument(
        "--index-only",
        action="store_true",
        help="Print reviewed turn indices, never message content",
    )
    args = parser.parse_args()
    record = review(args.root, args.export, index_only=args.index_only, prior=args.prior)
    if args.index_only:
        print(json.dumps(record))
