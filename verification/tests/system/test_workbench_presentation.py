"""Workbench delivery uses one live Invocation and one scoped receipt."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event
from time import monotonic, sleep

import pytest
from pydantic import ValidationError
from engine.main import app
from engine.tools.builtin.workbench import OpenArtifactTool, OpenUrlInput, OpenUrlTool
from engine.workbench_presentations import WorkbenchPresentation, WorkbenchPresentationBroker, WorkbenchPresentationReceipt


def _target():
    return {"artifact_id": "result", "conversation_id": "source", "title": "Report"}


def _claim(broker: WorkbenchPresentationBroker, invocation_id: str):
    deadline = monotonic() + 2
    while monotonic() < deadline:
        claimed = broker.claim("source", invocation_id)
        if claimed is not None:
            return claimed
        sleep(0.01)
    raise AssertionError("The Workbench did not receive a live request")


def test_http_receipt_is_scoped_to_a_single_claim(client, monkeypatch):
    broker = WorkbenchPresentationBroker()
    monkeypatch.setattr(app.state, "workbench_presentations", broker, raising=False)
    path = "/api/v1/conversations/source/workbench-presentations/invocation"
    wrong_path = path.replace("/source/", "/other/")

    with ThreadPoolExecutor(max_workers=1) as executor:
        result = executor.submit(broker.present, **_target(), invocation_id="invocation",
                                 project_id="p1", cancelled=lambda: False, deadline=None)
        assert client.post(f"{wrong_path}/claim").json() is None
        assert client.post(f"{path}/receipt", json={"outcome": "opened"}).status_code == 404
        deadline = monotonic() + 2
        while monotonic() < deadline:
            claim = client.post(f"{path}/claim")
            assert claim.status_code == 200
            if claim.json() is not None:
                break
            sleep(0.01)
        assert claim.json()["artifact_id"] == "result"
        assert client.post(f"{path}/claim").json() is None
        assert client.post(f"{wrong_path}/receipt", json={"outcome": "opened"}).status_code == 404
        assert client.post(f"{path}/receipt", json={"outcome": "opened"}).status_code == 204
        assert result.result(timeout=2) == "opened"
    assert client.post(f"{path}/receipt", json={"outcome": "opened"}).status_code == 404


def test_cancellation_after_claim_does_not_report_opened_or_redeliver():
    broker = WorkbenchPresentationBroker()
    cancel = Event()
    with ThreadPoolExecutor(max_workers=1) as executor:
        result = executor.submit(broker.present, **_target(), invocation_id="claimed",
                                 project_id="p1", cancelled=cancel.is_set, deadline=None)
        assert _claim(broker, "claimed").artifact_id == "result"
        OpenArtifactTool(broker).cancel("claimed")
        cancel.set()
        assert not broker.acknowledge("source", "claimed", WorkbenchPresentationReceipt(outcome="opened"))
        assert result.result(timeout=2) == "unconfirmed"
    assert broker.claim("source", "claimed") is None
    assert not broker.acknowledge("source", "claimed", WorkbenchPresentationReceipt(outcome="opened"))

    outcome = broker.present(**_target(), invocation_id="expired", project_id="p1",
                             cancelled=lambda: False, deadline=monotonic() - 1)
    assert outcome == "not_opened"


def test_webpage_target_uses_the_same_single_use_receipt_without_claiming_verification():
    broker = WorkbenchPresentationBroker()
    url = OpenUrlInput(url="http://localhost:5173/report").url
    assert OpenUrlTool.policy.requires_approval
    assert not OpenUrlTool.semantics.contributes_progress
    with ThreadPoolExecutor(max_workers=1) as executor:
        result = executor.submit(broker.present, invocation_id="web", conversation_id="source",
                                 project_id="p1", title="Report", url=url, cancelled=lambda: False, deadline=None)
        claim = _claim(broker, "web")
        assert claim.url == url and claim.artifact_id is None
        assert broker.claim("source", "web") is None
        assert broker.acknowledge("source", "web", WorkbenchPresentationReceipt(outcome="opened"))
        assert result.result(timeout=2) == "opened"
    assert "尚未验证" in OpenUrlTool(broker).project_observation(
        status="success", output={"outcome": "opened"}, artifacts=(),
    ).summary


@pytest.mark.parametrize("url", ["file:///secret", "javascript:alert(1)", "https://user:password@example.com"])
def test_webpage_targets_reject_privileged_schemes_and_credentials(url):
    with pytest.raises(ValidationError):
        OpenUrlInput(url=url)


def test_presentation_requires_one_content_target():
    with pytest.raises(ValidationError):
        WorkbenchPresentation(invocation_id="web", conversation_id="source", project_id="p1",
                              artifact_id="result", url="https://example.com", title="Report", expires_at_ms=1)
