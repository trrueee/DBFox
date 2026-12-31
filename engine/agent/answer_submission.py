"""Untrusted, structured answer input for the native submit_answer function.

Only the model-to-Runtime boundary uses this contract. Evidence remains owned
by Terminalizer, including optional coordinates in the evidence locator.
"""

from __future__ import annotations

from collections.abc import Iterable
from decimal import Decimal
import re
from typing import Annotated

from pydantic import Field, model_validator

from engine.agent.artifact_embed import ARTIFACT_EMBED_PATTERN
from engine.tools.runtime.base import ToolInputModel


_NUMBER = r"^-?[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]{1,4})?$"


class ResultCell(ToolInputModel):
    row: int = Field(ge=1, strict=True, description="1-based row in the live result sample.")
    column: str = Field(min_length=1, max_length=256, description="Exact result column name.")
    value: str = Field(max_length=128, pattern=_NUMBER, description="Exact numeric value as a string. Round in the query.")


class ObservedNumbers:
    """One live run only. Never rebuild observations by re-executing mutable sources."""

    def __init__(self) -> None:
        self._cells: dict[tuple[str, int, str], Decimal] = {}

    def observe(self, artifact_id: str, rows: Iterable[object]) -> None:
        for index, row in enumerate(rows, 1):
            if not isinstance(row, dict):
                continue
            for column, value in row.items():
                if isinstance(value, str) and len(value) <= 128 and re.fullmatch(_NUMBER, value):
                    self._cells[artifact_id, index, column] = Decimal(value)

    def matches(self, artifact_id: str, cell: ResultCell) -> bool:
        return self._cells.get((artifact_id, cell.row, cell.column)) == Decimal(cell.value)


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

    result_cell: ResultCell | None = Field(default=None, description=(
        "For a key computed number, cite one live result sample and put {{value}} once in text. "
        "The runtime checks the submitted number against the observed cell before delivery."))

    @property
    def claim(self) -> str:
        return self.text.replace("{{value}}", self.result_cell.value) if self.result_cell else self.text

    def render(self) -> str:
        if not self.citations:
            return self.text
        # Generated citation markup must not invalidate a standalone embed or
        # turn a closing Markdown fence into code. Preserve the original claim.
        line = self.claim.rsplit("\n", 1)[-1].strip()
        block = ARTIFACT_EMBED_PATTERN.fullmatch(line) or re.fullmatch(r"`{3,}|~{3,}", line)
        return self.claim + ("\n" if block else "") + "".join("{{cite:" + uid + "}}" for uid in self.citations)

    @model_validator(mode="after")
    def validate_references(self) -> AnswerPart:
        if self.result_cell and (len(self.citations) != 1 or self.text.count("{{value}}") != 1):
            raise ValueError("A result cell requires one citation and one {{value}} in text.")
        if self.result_cell and re.search(r"[0-9.+−-]\{\{value\}\}|\{\{value\}\}(?:[0-9]|[.,][0-9]|[Ee][+-]?[0-9])", self.text):
            raise ValueError("Keep the result value separate from adjacent digits and signs.")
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
        if sum(len(part.claim) for part in self.parts) > 32_000:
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

    def unmatched_cells(self, numbers: ObservedNumbers | None) -> list[int]:
        return [i for i, part in enumerate(self.parts, 1) if part.result_cell
                and (numbers is None or not numbers.matches(part.citations[0], part.result_cell))]

    def unavailable_citations(self, available: set[str]) -> list[str]:
        """Locate stale references without disclosing any inaccessible artifact metadata."""
        return [f"{i}/{j}" for i, part in enumerate(self.parts, 1)
                for j, uid in enumerate(part.citations, 1) if uid not in available]

    @property
    def citation_parts(self) -> list[AnswerPart]:
        """Exact submitted fragment for each generated citation, in render order."""
        return [part for part in self.parts for _ in part.citations]
