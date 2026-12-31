"""The untrusted answer boundary is domain-neutral and does not grant success."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from engine.agent.answer_submission import AnswerSubmission, ObservedNumbers
from engine.agent.turn import ModelTurnResult, ModelToolCall, TurnTermination


def test_submission_preserves_markdown_and_explicit_claim_boundaries():
    answer = AnswerSubmission.model_validate({"parts": [
        {"text": "## Findings\n\n**Count: 12.**", "citations": ["artifact_one"]},
        {"text": "\n\n| Check | Outcome |\n|---|---|\n| tests | passed |\n"},
        {"text": "The file is ready.", "citations": ["artifact_two", "artifact_one"]},
    ]})
    assert answer.text == (
        "## Findings\n\n**Count: 12.**{{cite:artifact_one}}"
        "\n\n| Check | Outcome |\n|---|---|\n| tests | passed |\n"
        "The file is ready.{{cite:artifact_two}}{{cite:artifact_one}}"
    )
    assert [part.claim for part in answer.citation_parts] == ["## Findings\n\n**Count: 12.**", "The file is ready.", "The file is ready."]
    assert answer.cited_artifact_ids == {"artifact_one", "artifact_two"}


@pytest.mark.parametrize("value", [
    {"parts": []},
    {"parts": [{"text": " "}]},
    {"parts": [{"text": " ", "citations": ["artifact_one"]}]},
    {"parts": [{"text": "Only {{cite:artifact_one}}"}]},
    {"parts": [{"text": "Answer", "citations": ["artifact_one", "artifact_one"]}]},
    {"parts": [{"text": "Answer", "citations": ["evidence_one"]}]},
    {"parts": [{"text": "Answer", "citations": ["artifact_bad???"]}]},
    {"parts": [{"text": "Answer", "citations": ["artifact_one"], "observed_at": "now"}]},
    {"parts": [{"text": "Answer"}], "success": True},
    {"parts": [{"text": "Answer"}], "evidence": []},
    {"parts": [{"text": "Answer"}], "run_id": "another-run"},
    {"parts": [{"text": "a" * 16_001}, {"text": "b" * 16_000}]},
])
def test_submission_rejects_invalid_or_authority_bearing_input(value):
    with pytest.raises(ValidationError):
        AnswerSubmission.model_validate(value)


def test_missing_reference_diagnostics_preserve_fragment_and_citation_order():
    answer = AnswerSubmission.model_validate({"parts": [
        {"text": "First claim.", "citations": ["artifact_current", "artifact_old"]},
        {"text": "Second claim.", "citations": ["artifact_old", "artifact_current"]},
    ]})
    assert answer.unavailable_citations({"artifact_current"}) == ["1/2", "2/1"]
    assert answer.unavailable_citations(answer.cited_artifact_ids) == []


@pytest.mark.parametrize("termination", list(TurnTermination))
def test_submission_cannot_promote_a_failed_or_pending_provider_turn(termination):
    answer = AnswerSubmission.model_validate({"parts": [{"text": "Explanation."}]})
    result = ModelTurnResult(submitted_answer=answer, termination=termination)
    assert result.has_completed_answer_candidate is (termination is TurnTermination.COMPLETED)
    pending = result.model_copy(update={"tool_calls": [ModelToolCall(id="pending", name="work", arguments={})]})
    assert not pending.has_completed_answer_candidate
    assert not result.messages  # No invented native assistant message.


@pytest.mark.parametrize("block", ["{{artifact:artifact_one}}", "```dbfox-ui\n{}\n<div>Test</div>\n```"])
def test_citation_cannot_break_trailing_block(block):
    from engine.agent.artifact_embed import has_invalid_artifact_embed_syntax
    text = "Finding.\n\n" + block
    answer = AnswerSubmission.model_validate({"parts": [{"text": text, "citations": ["artifact_one"]}]})
    assert answer.text == text + "\n{{cite:artifact_one}}"
    assert not has_invalid_artifact_embed_syntax(answer.text)
    assert [part.claim for part in answer.citation_parts] == [text]


def test_observed_value_is_bound_to_live_result_position_and_decimal_precision():
    numbers = ObservedNumbers()
    numbers.observe("artifact_one", [{"net": "9.5"}, {"net": "9007199254740993.10", "empty": None}])
    answer = AnswerSubmission.model_validate({"parts": [
        {"text": "Details. ", "citations": ["artifact_two", "artifact_one"]},
        {"text": "Margin **{{value}}**.", "citations": ["artifact_one"],
         "result_cell": {"column": "net", "row": 2, "value": "9007199254740993.1"}},
    ]})
    assert not answer.unmatched_cells(numbers)
    assert answer.unmatched_cells(None) == answer.unmatched_cells(ObservedNumbers()) == [2]
    assert answer.text.endswith("Margin **9007199254740993.1**.{{cite:artifact_one}}")
    assert answer.citation_parts[2].claim == "Margin **9007199254740993.1**."
    cell = answer.parts[1].result_cell
    assert not numbers.matches("artifact_two", cell)
    for change in ({"row": 1}, {"column": "empty"}, {"column": "Net"}, {"value": "9007199254740993.11"}):
        assert not numbers.matches("artifact_one", cell.model_copy(update=change))


@pytest.mark.parametrize("change", [
    {"citations": []}, {"citations": ["artifact_one", "artifact_two"]},
    {"text": "100"}, {"text": "{{value}} {{value}}"}, {"text": "1{{value}}"}, {"text": "{{value}}.99"},
    {"result_cell": {"column": "x", "row": 0, "value": "1"}},
    {"result_cell": {"column": "x", "row": 1, "value": "NaN"}},
    {"result_cell": {"column": "x", "row": 1, "value": "{{cite:artifact_two}}"}},
])
def test_invalid_result_cell_cannot_be_submitted(change):
    part = {"text": "{{value}}", "citations": ["artifact_one"],
            "result_cell": {"column": "x", "row": 1, "value": "1"}}
    with pytest.raises(ValidationError):
        AnswerSubmission.model_validate({"parts": [{**part, **change}]})
