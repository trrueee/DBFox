"""Data-minimized Feishu card presentation and fixed follow-up commands."""
from dataclasses import dataclass


@dataclass(frozen=True)
class WorkResult:
    state: str
    answer: str = ""
    revision: str = ""
    artifacts: tuple[str, ...] = ()
    evidence_count: int = 0


ACTIONS = {
    "evidence": ("检查依据", "请复核这个分析结果的证据与数据口径，区分已验证结论和不确定性。"),
    "handoff": ("整理交接要点", "请为这个分析结果整理交接要点：结论、适用范围、限制和建议下一步。"),
}


def card(result: WorkResult, ticket: str, interactive: bool) -> dict:
    def text(value: str) -> dict:
        return {"tag": "div", "text": {"tag": "plain_text", "content": value}}

    elements = [
        text(result.answer[:3500]),
        text(f"工作台内保留 {len(result.artifacts)} 个成果引用和 {result.evidence_count} 条证据。"),
    ]
    if interactive:
        elements.extend([
            {"tag": "button", "type": "default", "text": {"tag": "plain_text", "content": label},
             "behaviors": [{"type": "callback",
                            "value": {"dbfox_ticket": ticket, "operation": operation}}]}
            for operation, (label, _) in ACTIONS.items()
        ])
        elements.append(text("如按钮不可用，回复本卡片：/dbfox evidence（检查依据）或 /dbfox handoff（整理交接要点）。"))
    return {
        "schema": "2.0",
        "config": {"enable_forward": False},
        "header": {"title": {"tag": "plain_text", "content": "DBFox 分析结果"}},
        "body": {"elements": elements},
    }
