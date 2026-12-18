"""Bind a model-authored domain Tool call to exact Project Resource authority."""

from __future__ import annotations

from typing import Any

from engine.agent.resource_refs import ProjectResourceDescriptor
from engine.errors import ToolInputError
from engine.resource import ResourceScopeRef
from engine.tools.runtime.base import BaseTool


def bind_tool_invocation_resources(
    tool: BaseTool[Any, Any],
    authorized_input: dict[str, Any],
    *,
    discovered: tuple[ProjectResourceDescriptor, ...],
    explicit_authority: tuple[ResourceScopeRef, ...] = (),
    artifact_authority: dict[str, tuple[ResourceScopeRef, ...]] | None = None,
) -> tuple[ResourceScopeRef, ...]:
    """Resolve only the resources required by one Invocation.

    Discovery controls Tool availability, not authority. A selector in the
    validated Tool input chooses an exact identity. Selector-free requirements
    are valid only when the Project exposes one unambiguous resource of that
    kind (for example one logical Music Library or one Workspace root).
    """

    discovered_by_kind: dict[str, list[ProjectResourceDescriptor]] = {}
    for descriptor in discovered:
        discovered_by_kind.setdefault(descriptor.kind, []).append(descriptor)
    explicit_by_kind: dict[str, list[ResourceScopeRef]] = {}
    for ref in explicit_authority:
        explicit_by_kind.setdefault(ref.kind, []).append(ref)

    bound: list[ResourceScopeRef] = []
    artifact_authority = artifact_authority or {}
    for requirement in tool.execution.required_resources:
        candidates = discovered_by_kind.get(requirement.kind, [])
        explicit = explicit_by_kind.get(requirement.kind, [])
        if requirement.require_explicit_scope:
            candidates = [item for item in candidates if item.to_scope_ref() in explicit]
            if not candidates:
                raise ToolInputError(f"Select a current {requirement.kind} resource for this run.")
        selector = authorized_input.get(requirement.selector_field) if requirement.selector_field else None
        # The tool's validated input may select several identities of the same kind.
        # Never expand an empty/partial selection or fall back to ambient authority.
        if isinstance(selector, list):
            if (not selector or len(selector) > 8
                    or any(not isinstance(item, str) or not item.strip() for item in selector)
                    or len(set(selector)) != len(selector)):
                raise ToolInputError("Select one to eight distinct resource IDs.")
            current_refs = {item.id: item.to_scope_ref() for item in candidates}
            if any(item not in current_refs for item in selector):
                raise ToolInputError("A selected project resource is unavailable.")
            bound.extend(current_refs[item] for item in selector)
            continue
        selected_id = str(selector or "").strip()
        if requirement.artifact_selector_field is not None:
            artifact_refs = tuple(
                ref
                for ref in artifact_authority.get(
                    requirement.artifact_selector_field,
                    (),
                )
                if ref.kind == requirement.kind
            )
            if len(artifact_refs) != 1:
                raise ToolInputError(
                    f"The referenced Artifact does not bind exactly one {requirement.kind} resource."
                )
            if not any(
                candidate.to_scope_ref() == artifact_refs[0]
                for candidate in candidates
            ):
                raise ToolInputError(
                    "The referenced Artifact resource is unavailable or its version has changed."
                )
            bound.append(artifact_refs[0])
            continue
        if selected_id:
            selected_descriptor = next(
                (candidate for candidate in candidates if candidate.id == selected_id),
                None,
            )
            if selected_descriptor is not None:
                bound.append(selected_descriptor.to_scope_ref())
                continue
            raise ToolInputError(
                f"Project resource {requirement.kind}:{selected_id} is unavailable."
            )

        # Explicit Input authority may disambiguate identity, but it can never
        # substitute for current Project membership or its canonical version.
        if len(explicit) == 1:
            current = next(
                (candidate for candidate in candidates if candidate.id == explicit[0].id),
                None,
            )
            if current is None:
                raise ToolInputError(
                    f"Project resource {requirement.kind}:{explicit[0].id} is unavailable."
                )
            bound.append(current.to_scope_ref())
            continue
        if len(candidates) == 1:
            bound.append(candidates[0].to_scope_ref())
            continue
        if not candidates:
            raise ToolInputError(
                f"This Project has no available {requirement.kind} resource."
            )
        if requirement.selector_field is None:
            raise ToolInputError(
                f"Tool {tool.name} cannot choose among multiple {requirement.kind} resources."
            )
        raise ToolInputError(
            f"{requirement.selector_field} is required because this Project has multiple "
            f"{requirement.kind} resources."
        )

    return tuple(bound)
