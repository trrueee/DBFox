from types import SimpleNamespace

import pytest

from engine.agent.answer_submission import AnswerSubmission
from engine.pi_host.surfaces import check_interactive_sources, interactive_sources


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
