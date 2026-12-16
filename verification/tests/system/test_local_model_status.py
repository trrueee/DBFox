"""Read-only model status must not restart an unavailable local runtime."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from engine.llm.endpoint_policy import ResolvedLlmEndpoint
from engine.llm.local_model import LocalModelProfile, ManagedLocalModel


@pytest.mark.parametrize(("context", "output"), [(8192, 2048), (16384, 4096), (32768, 8192)])
def test_local_output_reserve_supports_file_generation_and_smaller_existing_profiles(tmp_path, context, output):
    profile = LocalModelProfile(
        model_name="verification:local", model_digest="a" * 64, model_size_bytes=1,
        executable=tmp_path / "ollama.exe", models_dir=tmp_path, state_dir=tmp_path,
        scratch_dir=tmp_path, context_length=context,
    )
    assert profile.output_token_limit == output


def test_pi_uses_installed_local_profile_and_rejects_changed_weights(tmp_path, monkeypatch):
    from engine.llm.config import LlmConfigurationError
    from engine.pi_host.session import provider

    profile = LocalModelProfile(
        model_name="verification:local", model_digest="a" * 64, model_size_bytes=1,
        executable=tmp_path / "ollama.exe", models_dir=tmp_path, state_dir=tmp_path,
        scratch_dir=tmp_path, context_length=32768,
    )
    model = ManagedLocalModel(tmp_path / "local-model.json")
    model.configured = True
    monkeypatch.setattr(model, "require_profile", lambda: profile)
    monkeypatch.setattr(model, "endpoint", lambda: SimpleNamespace(api_base="http://127.0.0.1:10001/v1"))
    run = SimpleNamespace(request_json=json.dumps({"model_digest": profile.model_digest}), model_name=profile.model_name)
    target = provider(run, model)
    assert target["context"] == 32768 and target["tokens"] == 8192
    assert target["api"] == "openai-responses" and target["model"] == profile.model_name
    run.request_json = json.dumps({"model_digest": "b" * 64})
    with pytest.raises(LlmConfigurationError) as error:
        provider(run, model)
    assert error.value.code == "LOCAL_MODEL_WEIGHTS_CHANGED"


@pytest.mark.parametrize(("has_process", "exit_code", "closed", "available"), [
    (False, None, False, False),
    (True, None, False, True),
    (True, 7, False, False),
    (True, 0, False, False),
    (True, None, True, False),
])
def test_model_status_never_launches_or_restarts_a_process(
    tmp_path: Path, monkeypatch, has_process, exit_code, closed, available,
):
    profile_path = tmp_path / "local-model.json"
    profile_path.write_text(json.dumps({
        "model_name": "verification:local", "model_digest": "a" * 64,
        "model_size_bytes": 1, "executable": str(tmp_path / "ollama.exe"),
        "models_dir": str(tmp_path), "state_dir": str(tmp_path),
        "scratch_dir": str(tmp_path), "context_length": 32768,
    }), encoding="utf-8")
    model = ManagedLocalModel(profile_path)
    endpoint = ResolvedLlmEndpoint("http://127.0.0.1:12345/v1", "http", "127.0.0.1", 12345, ("127.0.0.1",))
    model._endpoint = endpoint
    model._process = SimpleNamespace(root_exit_code=lambda: exit_code) if has_process else None
    model._closed = closed

    def forbid_start(*_args):
        pytest.fail("A read-only status probe attempted to start a local model")

    monkeypatch.setattr(model, "endpoint", forbid_start)
    monkeypatch.setattr(model, "_start", forbid_start)
    assert model.running_endpoint() == (endpoint if available else None)
