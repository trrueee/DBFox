"""Pi credentials are account-bound, out of the generic API-key namespace."""

import json
import re
import subprocess
import tempfile
from functools import lru_cache
from contextlib import contextmanager
from threading import Lock
from weakref import WeakValueDictionary
from pathlib import Path
from threading import RLock
from typing import Any
from uuid import uuid4

from engine.llm.config import LlmConfigurationError
from engine.pi_host.transport import node_path, private_env
from engine.security.credential_vault import CredentialKind, KeyringCredentialVault


class PiVault(KeyringCredentialVault):
    service_name = "com.dbfox.desktop.pi"


vault = PiVault()
lock = RLock()
kind = CredentialKind.LLM_API_KEY
prefix = "cred_llm_api_key_pi_"


def auth_process(directory: str) -> subprocess.Popen[bytes]:
    node = node_path()
    return subprocess.Popen(
        [node, str(Path(__file__).with_name("auth.mjs"))], cwd=directory,
        env=private_env(node, directory), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


@lru_cache(maxsize=1)
def providers() -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as directory, auth_process(directory) as child:
        try:
            data, _ = child.communicate(b'{"type":"catalog"}\n', timeout=60)
        except subprocess.TimeoutExpired:
            child.kill()
            raise
        return {p["id"]: p for p in json.loads(data)["providers"]}


def manifest(ref: str) -> dict[str, Any]:
    if re.fullmatch(prefix + "[a-f0-9]{32}", ref):
        raw = vault.get(ref, expected_kind=kind)
        if raw:
            return json.loads(raw)
    raise LlmConfigurationError("Pi login required", code="NO_LLM_CREDENTIAL")


def remove_chunks(record: dict[str, Any]) -> None:
    for i in range(record["count"]):
        vault.delete(f"{record['key']}_{i}")


def save(provider: str, credential: dict[str, Any], ref: str = "", previous: str = "") -> str:
    # Windows Credential Manager stores at most 2560 bytes per entry. Commit
    # a generation only after all of its UTF-16 chunks have been stored.
    with lock:
        old = manifest(ref) if ref else None
        if old and (old["provider"] != provider or old["key"] != previous):
            raise ValueError("Pi authorization changed")
        ref = ref or prefix + uuid4().hex
        data = json.dumps(credential, ensure_ascii=True)
        record = {"key": prefix + uuid4().hex, "provider": provider, "count": 0}
        try:
            for i in range(0, len(data), 1100):
                vault.put(kind=kind, secret="!" + data[i:i+1100] + "!",
                          credential_id=f"{record['key']}_{i//1100}")
                record["count"] += 1
            vault.put(kind=kind, secret=json.dumps(record), credential_id=ref)
        except Exception:
            remove_chunks(record)
            raise
        if old:
            remove_chunks(old)
        return ref


def revoke(ref: str) -> None:
    with lock:
        record = manifest(ref)
        vault.delete(ref)
        remove_chunks(record)


def native_model(provider: str, model: str, ref: str) -> dict[str, Any]:
    with lock:
        record = manifest(ref)
        if record["provider"] != provider:
            raise LlmConfigurationError("Pi provider mismatch", code="NO_LLM_CREDENTIAL")
        chunks = [vault.get(f"{record['key']}_{i}", expected_kind=kind) for i in range(record["count"])]
    entry = next((m for m in providers().get(provider, {}).get("models", []) if m["id"] == model), None)
    if not entry or not all(chunks):
        raise LlmConfigurationError("Pi model unavailable", code="MODEL_PROVIDER_UNSUPPORTED")
    return dict(native=True, provider=provider, url=provider, model=model, api=entry["api"],
                generation=record["key"], credential=json.loads("".join(c[1:-1] for c in chunks if c)))


_sessions: WeakValueDictionary = WeakValueDictionary()


@contextmanager
def account_session(target, ref, control):
    # Native OAuth refresh can rotate a single-use token. Serialize only
    # sessions with the same OAuth account, never unrelated API key requests.
    if target.get("credential", {}).get("type") != "oauth":
        yield
        return
    with lock:
        mutex = _sessions.setdefault(ref, Lock())
    while not mutex.acquire(timeout=0.1):
        control.checkpoint()
    try:
        target.update(native_model(target["provider"], target["model"], ref))
        yield
    finally:
        mutex.release()


def rotation_handler(target, ref):
    generation = target.pop("generation")

    def rotate(event):
        nonlocal generation
        if event["provider"] != target["provider"] or event["credential"]["type"] != "oauth":
            raise ValueError("Pi account changed")
        with lock:
            save(event["provider"], event["credential"], ref, generation)
            generation = manifest(ref)["key"]
    return rotate
