"""Read only release-owned data files. No caller-supplied paths or executable assets."""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, JsonValue
import yaml

from dbfox_dlc_api import DlcOperationSpec


Method = Literal["commerce-analysis", "commerce-modeling", "commerce-review",
                 "commerce-diagnostics", "commerce-quality"]
_ROOT = Path(__file__).resolve().parent / "commerce"
_DIGESTS = {
    "semantics.json": "619e4e5afab95da1f2997b5f57b6bef3805df9939d3229196f4be6c3169a2a0f",
    "skills/commerce-analysis/SKILL.md": "fd2f932db2cf75e1e4cc216675987a6823b42696efc4e3907b925165f337a6aa",
    "skills/commerce-modeling/SKILL.md": "3d15551341cecfd7006c0db34b4f07f19bce58291b9ebc8ec861065825b8175f",
    "skills/commerce-review/SKILL.md": "5c82ad8799f62f9ca952d491914b763a0e97198ea8dcf7b3e5795a9c721eee43",
    "skills/commerce-diagnostics/SKILL.md": "bcf1b353ef4e6cb90c1d17fd0115461e54a78e194ccc591ddc7a0b824c688828",
    "skills/commerce-quality/SKILL.md": "d6a3a1477d5899bb9ea20c81cf3bcbef3c9433b7866db2befed1c0b616e9131c",
}


def _content(name: str) -> str:
    expected = _DIGESTS[name]
    path = _ROOT / name
    if path.resolve() != path or not path.is_file() or path.stat().st_size > 16_384:
        raise ValueError("Unavailable catalog content")
    text = path.read_text(encoding="utf-8")
    if sha256(text.encode()).hexdigest() != expected:
        raise ValueError("Unexpected catalog content")
    return text


def vocabulary() -> dict:
    return json.loads(_content("semantics.json"))


def method(name: Method) -> dict:
    key = f"skills/{name}/SKILL.md"
    meta, body = _content(key).removeprefix("---\n").split("\n---\n", 1)
    header = yaml.safe_load(meta)
    return {"name": header["name"], "description": header["description"],
            "version": header["metadata"]["version"], "sha256": _DIGESTS[key],
            "body": body.strip()}


class _Request(BaseModel):
    model_config = ConfigDict(extra="forbid")
    method: Method | None = None


class _Contents(BaseModel):
    dictionary: dict[str, JsonValue]
    methods: list[dict[str, JsonValue]]


def pack_operation() -> DlcOperationSpec:
    def describe(request, _context):
        from typing import get_args

        if request.method:
            return _Contents(dictionary={}, methods=[method(request.method)])
        summaries = [{k: v for k, v in method(key).items() if k != "body"}
                     for key in get_args(Method)]
        return _Contents(dictionary=vocabulary(), methods=summaries)

    return DlcOperationSpec(name="catalog.methods", scope="project", input_model=_Request,
                            output_model=_Contents, handler=describe)
