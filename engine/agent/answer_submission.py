"""Untrusted, structured answer input for the native submit_answer function.

Only the model-to-Runtime boundary uses this contract. Evidence remains owned
by Terminalizer; the durable Markdown/Evidence and frontend contracts are unchanged.
"""

from __future__ import annotations

import re
from typing import Annotated

from pydantic import Field, model_validator

from engine.agent.artifact_embed import ARTIFACT_EMBED_PATTERN
from engine.tools.runtime.base import ToolInputModel


class AnswerPart(ToolInputModel):
    text: str = Field(
        min_length=1, max_length=32_000,
        description="Markdown fragment. Parts are concatenated verbatim; include needed newlines.",
    )
    citations: list[Annotated[str, Field(pattern=r"^artifact_[A-Za-z0-9_-]+$", max_length=128)]] = Field(
        default_factory=list, max_length=8,
        description=(
            "JSON array of exact observed Artifact ID strings supporting this fragment. "
            "Put source IDs here, not in text. Use [] only for a fragment without source claims. "
            "Not Evidence IDs, filenames, paths or permissions."
        ),
    )

    def render(self) -> str:
        if not self.citations:
            return self.text
        # Generated citation markup must not invalidate a standalone embed or
        # turn a closing Markdown fence into code. Preserve the original claim.
        line = self.text.rsplit("\n", 1)[-1].strip()
        block = ARTIFACT_EMBED_PATTERN.fullmatch(line) or re.fullmatch(r"`{3,}|~{3,}", line)
        return self.text + ("\n" if block else "") + "".join("{{cite:" + uid + "}}" for uid in self.citations)

    @model_validator(mode="after")
    def validate_references(self) -> AnswerPart:
        if "{{cite:" in self.text:
            raise ValueError("Put Artifact IDs in citations instead of writing citation markup")
        if len(set(self.citations)) != len(self.citations):
            raise ValueError("Each fragment must cite an Artifact at most once")
        if self.citations and not self.text.strip():
            raise ValueError("Citations must accompany a non-blank claim")
        return self


class AnswerSubmission(ToolInputModel):
    parts: list[AnswerPart] = Field(
        min_length=1, max_length=64,
        description=(
            "JSON array of objects, each with text and citations. "
            'Shape: [{"text":"Supported finding.","citations":["<exact observed Artifact ID>"]}]. '
            "Use actual observed IDs, never the example placeholder. "
            "The complete answer in reading order; not a JSON-encoded string."
        ),
    )

    @model_validator(mode="after")
    def validate_size(self) -> AnswerSubmission:
        if not any(part.text.strip() for part in self.parts):
            raise ValueError("The answer must contain non-blank text")
        if sum(len(part.text) for part in self.parts) > 32_000:
            raise ValueError("The answer text exceeds its size limit")
        if sum(len(part.citations) for part in self.parts) > 64:
            raise ValueError("The answer exceeds its citation limit")
        return self

    @property
    def text(self) -> str:
        return "".join(part.render() for part in self.parts)

    @property
    def cited_artifact_ids(self) -> set[str]:
        return {artifact_id for part in self.parts for artifact_id in part.citations}

    def unavailable_citations(self, available: set[str]) -> list[str]:
        """Locate stale references without disclosing any inaccessible artifact metadata."""
        return [f"{i}/{j}" for i, part in enumerate(self.parts, 1)
                for j, uid in enumerate(part.citations, 1) if uid not in available]

    @property
    def citation_claims(self) -> list[str]:
        """Exact submitted fragment for each generated citation, in render order."""
        return [part.text.strip()[:1_000] for part in self.parts for _ in part.citations]
