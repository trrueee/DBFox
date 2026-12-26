from types import SimpleNamespace

import pytest

from engine.agent.answer_submission import AnswerSubmission
from engine.pi_host import interaction
from engine.pi_host.surfaces import check_interactive_sources, interactive_sources


@pytest.mark.parametrize("approved", [False, True])
def test_preview_requires_matching_one_time_decision(approved):
    run = "isolated-preview"

    def decide():
        host.control.checkpoint = lambda: None
        prompt = interaction.current(run)
        assert prompt.preview.actions[0].expect_text == "42"
        assert not interaction.respond(run, "expired", True, "report")
        assert not interaction.respond(run, prompt.id, True)
        assert not interaction.respond(run, prompt.id, False, "report")
        assert interaction.respond(run, prompt.id, approved, "report" if approved else None)
        assert not interaction.respond(run, prompt.id, True, "replay")

    host = SimpleNamespace(control=SimpleNamespace(checkpoint=decide),
                           closed=SimpleNamespace(is_set=lambda: False))
    result = interaction.preview(run, host, dict(message="demo.md", source="{}\n<button>Go</button>",
                                                 width=390, actions=[dict(target="Go", expect_text="42")]))
    assert interaction.current(run) is None
    if approved:
        assert result == {"untrusted_preview": "report"}
    else:
        assert "error" in result and "untrusted_preview" not in result


def test_mixed_documents_only_bind_exact_inspected_citation():
    text = """
```dbfox-ui
{"title":"自由绘图"}
<svg></svg>
```
```dbfox-app
{"title":"独立程序"}
<canvas></canvas>
```
```dbfox-ui
{"title":"带数据","source":1,"version":4,"fields":["amount"]}
<output data-each="rows" data-text="datum.amount"></output>
```
"""
    answer = AnswerSubmission.model_validate({"parts": [
        {"text": "来源", "citations": ["artifact_a"]}, {"text": text}]})
    binding, = interactive_sources(answer.text)
    snapshots = {"artifact_a": SimpleNamespace(version=4, payload={"columns": ["amount"]})}
    check_interactive_sources(answer, [binding], snapshots)
    with pytest.raises(ValueError):
        check_interactive_sources(answer, [binding], {})
    for change in ({"source": True}, {"source": 2}, {"version": 5}, {"fields": ["private"]}):
        with pytest.raises(ValueError):
            check_interactive_sources(answer, [{**binding, **change}], snapshots)
