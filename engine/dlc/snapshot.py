"""Immutable Runtime Contribution Snapshot and composition identity."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel
from sqlalchemy.orm import Session

from engine.agent.context_fragment import ContextContributor
from engine.agent.completion import CompletionConstraint, CompletionSupport
from engine.agent.guidance import CapabilityGuidanceContribution
from engine.agent.resource_refs import ProjectResourceProvider
from engine.dlc.api import DlcOperationSpec, ExtensionSessionResourceProvider
from engine.dlc.compat import CURRENT_DBFOX_VERSION
from engine.dlc.integrity import canonical_json_bytes
from engine.representation import ArtifactRepresentationProvider
from engine.dlc.trust import DlcTrustStatus
from engine.tools.runtime.base import BaseTool


@dataclass(frozen=True)
class ActivatedDlcIdentity:
    """Minimal immutable identity of an active DLC participating in the runtime."""

    dlc_id: str
    package_version: str
    package_digest: str
    publisher_key_id: str | None = None
    trust_status: DlcTrustStatus | None = DlcTrustStatus.TRUSTED_SIGNED
    frontend_entrypoint: str | None = None
    permissions: tuple[str, ...] = ()
    system_pinned: bool = False
    builtin: bool = False


@dataclass(frozen=True)
class ToolContribution:
    """A tool contribution bound to its capability owner and implementation digest."""

    tool: BaseTool[Any, Any]
    owner_id: str
    package_digest: str | None = None
    provider_name: str | None = None
    host_supervised_process: bool = False
    host_computer: bool = False


@dataclass(frozen=True)
class ResourceResolverContribution:
    """A resource resolver contribution bound to its capability owner and platform binding."""

    kind: str
    resolver: Any
    owner_id: str
    binding: Literal["scope_only", "metadata_session"] = "scope_only"


@dataclass(frozen=True)
class ArtifactContractContribution:
    """An Artifact payload contract contribution bound to its capability owner."""

    artifact_type: str
    schema_version: int
    validator: type[BaseModel]
    owner_id: str


@dataclass(frozen=True)
class ArtifactRepresentationContribution:
    """A namespaced Artifact representation bound to its capability owner."""

    artifact_type: str
    representation_type: str
    provider: ArtifactRepresentationProvider
    owner_id: str
    session_scoped: bool = False
    requires_current_resources: bool = True


@dataclass(frozen=True)
class CompletionConstraintContribution:
    """A completion constraint bound to its capability owner."""

    constraint: CompletionConstraint
    owner_id: str


@dataclass(frozen=True)
class CompletionSupportContribution:
    """A durable-evidence support rule bound to its capability owner."""

    support: CompletionSupport
    owner_id: str


@dataclass(frozen=True)
class CredentialReferenceProbeContribution:
    """A read-only credential ownership probe bound to its capability owner."""

    probe: Callable[[Session, frozenset[str]], bool]
    owner_id: str


@dataclass(frozen=True)
class DlcOperationContribution:
    """A registered typed operation bound to a DLC."""

    dlc_id: str
    spec: DlcOperationSpec


@dataclass(frozen=True)
class DlcActivationFailure:
    """Bounded diagnostic for a DLC that failed pre-verification or activation."""

    dlc_id: str
    error_code: str
    message: str = ""


@dataclass(frozen=True)
class BuiltinContributionSet:
    """Immutable platform contribution inputs supplied to compilation.

    Contribution families used by policy or conflict admission carry their
    authoritative owner in the corresponding contribution value.
    """

    identifiers: tuple[str, ...] = ()
    tools: tuple[ToolContribution, ...] = ()
    resource_providers: tuple[ProjectResourceProvider, ...] = ()
    resource_resolvers: tuple[ResourceResolverContribution, ...] = ()
    context_contributors: tuple[Callable[[Session], ContextContributor], ...] = ()
    completion_constraints: tuple[CompletionConstraintContribution, ...] = ()
    completion_supports: tuple[CompletionSupportContribution, ...] = ()
    capability_guidance: tuple[CapabilityGuidanceContribution, ...] = ()
    credential_reference_probes: tuple[CredentialReferenceProbeContribution, ...] = ()


@dataclass(frozen=True)
class RuntimeDlcActivationProjection:
    """Wire-safe projection of active DLCs for future R3 Rust asset serving."""

    snapshot_id: str
    active_dlcs: tuple[dict[str, Any], ...]


@dataclass(frozen=True)
class SessionResourceContribution:
    owner_id: str
    provider: ExtensionSessionResourceProvider
    retire: Callable[[str], None] | None = None


@dataclass(frozen=True)
class RuntimeContributionSnapshot:
    """The central immutable composition result of all active built-in and DLC contributions.

    This snapshot represents the process-level runtime composition truth for the current
    engine process. It is NOT a database table or persistent domain model.
    """

    snapshot_id: str
    active_dlcs: tuple[ActivatedDlcIdentity, ...]
    tools: tuple[ToolContribution, ...]
    resource_providers: tuple[ProjectResourceProvider, ...]
    resource_resolvers: tuple[ResourceResolverContribution, ...]
    context_contributors: tuple[Callable[[Session], ContextContributor], ...]
    completion_constraints: tuple[CompletionConstraintContribution, ...]
    completion_supports: tuple[CompletionSupportContribution, ...]
    artifact_contracts: tuple[ArtifactContractContribution, ...]
    operations: tuple[DlcOperationContribution, ...]
    capability_guidance: tuple[CapabilityGuidanceContribution, ...] = ()
    artifact_representations: tuple[ArtifactRepresentationContribution, ...] = ()
    credential_reference_probes: tuple[CredentialReferenceProbeContribution, ...] = ()
    activation_failures: tuple[DlcActivationFailure, ...] = ()
    session_resource_contributions: tuple[SessionResourceContribution, ...] = ()
    retired_dlc_ids: frozenset[str] = frozenset()


    def derive_r3_projection(self) -> RuntimeDlcActivationProjection:
        """Derive the wire-safe projection for future R3 Rust asset protocol handoff."""
        return RuntimeDlcActivationProjection(
            snapshot_id=self.snapshot_id,
            active_dlcs=tuple(
                {
                    "dlc_id": d.dlc_id,
                    "package_version": d.package_version,
                    "package_digest": d.package_digest,
                    "frontend_entrypoint": d.frontend_entrypoint,
                    "system_pinned": d.system_pinned,
                    "builtin": d.builtin,
                }
                for d in self.active_dlcs
            ),
        )

    def get_operation(self, dlc_id: str, operation_name: str) -> DlcOperationContribution | None:
        """Look up a registered operation by DLC id and operation name."""
        for op in self.operations:
            if op.dlc_id == dlc_id and op.spec.name == operation_name:
                return op
        return None

    def get_artifact_contract(
        self,
        artifact_type: str,
        schema_version: int,
    ) -> ArtifactContractContribution | None:
        for contribution in self.artifact_contracts:
            if (
                contribution.artifact_type == artifact_type
                and contribution.schema_version == schema_version
            ):
                return contribution
        return None

    def get_artifact_representation(
        self,
        artifact_type: str,
        representation_type: str,
    ) -> ArtifactRepresentationContribution | None:
        for contribution in self.artifact_representations:
            if (
                contribution.artifact_type == artifact_type
                and contribution.representation_type == representation_type
            ):
                return contribution
        return None

    def artifact_representations_for(
        self,
        artifact_type: str,
    ) -> tuple[ArtifactRepresentationContribution, ...]:
        return tuple(
            contribution
            for contribution in self.artifact_representations
            if contribution.artifact_type == artifact_type
        )


def compute_snapshot_id(
    active_dlcs: tuple[ActivatedDlcIdentity, ...],
    built_in_identifiers: tuple[str, ...] = (
        "dbfox.core",
        "dbfox.conversation",
    ),
) -> str:
    """Deterministically compute the runtime snapshot ID from composition identity."""
    sorted_dlc_payload = [
        {
            "dlc_id": d.dlc_id,
            "package_digest": d.package_digest,
            "package_version": d.package_version,
        }
        for d in sorted(active_dlcs, key=lambda x: x.dlc_id)
    ]
    identity_payload = {
        "dbfox_version": CURRENT_DBFOX_VERSION,
        "built_ins": sorted(set(built_in_identifiers)),
        "active_dlcs": sorted_dlc_payload,
    }
    canonical_bytes = canonical_json_bytes(identity_payload)
    return f"snap_{hashlib.sha256(canonical_bytes).hexdigest()}"
