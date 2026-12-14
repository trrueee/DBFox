from __future__ import annotations

import json
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519

from engine.dlc.package_builder import (
    build_dlc_package,
    build_dlc_package_from_source,
    collect_payload_files,
    read_manifest_template,
    write_keypair,
)
from engine.dlc.registry import InstalledDlcRegistry
from engine.dlc.system_bundle import (
    SystemDlcBundleManifest,
    SystemDlcPackagePin,
    bootstrap_system_dlcs,
)
from engine.dlc.trust import DlcTrustStore, public_key_to_base64
from engine.runtime_composition import initialize_runtime_snapshot, set_active_runtime_snapshot
from scripts.build_system_dlc_bundle import (
    SYSTEM_DLC_SOURCES,
    _development_version,
    build_system_dlc_bundle,
)

REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
WORKSPACE_DLC_SOURCE = REPOSITORY_ROOT / "dlcs" / "dbfox.workspace"


@pytest.fixture(autouse=True)
def _restore_artifact_contract_registry():
    from engine.agent.artifact import artifact_payload_contracts

    original_contracts = dict(artifact_payload_contracts._contracts)
    original_frozen = artifact_payload_contracts._frozen
    artifact_payload_contracts._frozen = False
    artifact_payload_contracts._contracts = {
        key: validator
        for key, validator in artifact_payload_contracts._contracts.items()
        if not key[0].startswith("dbfox.workspace.")
    }
    yield
    artifact_payload_contracts._contracts = original_contracts
    artifact_payload_contracts._frozen = original_frozen


def _workspace_bundle(tmp_path: Path) -> tuple[Path, Path]:
    private_key = ed25519.Ed25519PrivateKey.generate()
    built = build_dlc_package_from_source(
        WORKSPACE_DLC_SOURCE,
        private_key=private_key,
    )
    package_root = tmp_path / "system-dlcs"
    package_root.mkdir()
    filename = "dbfox.workspace.dbfox-dlc"
    (package_root / filename).write_bytes(built.archive_bytes)
    manifest = SystemDlcBundleManifest(
        publisher_public_key=public_key_to_base64(private_key.public_key()),
        packages=(
            SystemDlcPackagePin(
                dlc_id=built.manifest.id,
                version=built.manifest.version,
                filename=filename,
                package_digest=built.package_digest,
            ),
        ),
    )
    manifest_path = tmp_path / "embedded-system-dlcs.json"
    manifest_path.write_text(
        json.dumps(manifest.model_dump(mode="json")),
        encoding="utf-8",
    )
    return package_root, manifest_path


def test_product_loads_builtins_without_installed_packages(tmp_path: Path) -> None:
    storage = tmp_path / "dlcs"
    try:
        snapshot = initialize_runtime_snapshot(storage, builtin_modules=True)
    finally:
        set_active_runtime_snapshot(None)
    assert {item.dlc_id for item in snapshot.active_dlcs if item.builtin} == {
        "dbfox.data", "dbfox.visualization", "dbfox.workspace",
    }
    assert not snapshot.activation_failures
    assert {"sql_validate", "file_read", "visualization_create"} <= {item.tool.name for item in snapshot.tools}
    assert all(item.owner_id != "dbfox.ecommerce" for item in snapshot.tools)
    assert not (storage / "registry.json").exists()
    assert not (storage / "packages").exists()


def _versioned_single_package_bundle(
    tmp_path: Path,
    private_key: ed25519.Ed25519PrivateKey,
    version: str,
    *,
    development: bool,
    source_root: Path = WORKSPACE_DLC_SOURCE,
) -> tuple[Path, Path, str]:
    manifest_data = read_manifest_template(source_root)
    manifest_data["version"] = version
    built = build_dlc_package(
        manifest_data,
        collect_payload_files(source_root),
        private_key=private_key,
    )
    package_root = tmp_path / "system-dlcs"
    package_root.mkdir(parents=True)
    filename = f"{built.manifest.id}.dbfox-dlc"
    (package_root / filename).write_bytes(built.archive_bytes)
    manifest = SystemDlcBundleManifest(
        development=development,
        publisher_public_key=public_key_to_base64(private_key.public_key()),
        packages=(
            SystemDlcPackagePin(
                dlc_id=built.manifest.id,
                version=built.manifest.version,
                filename=filename,
                package_digest=built.package_digest,
            ),
        ),
    )
    manifest_path = tmp_path / "embedded-system-dlcs.json"
    manifest_path.write_text(
        json.dumps(manifest.model_dump(mode="json")),
        encoding="utf-8",
    )
    return package_root, manifest_path, built.package_digest


def test_bootstrap_installs_enables_and_preserves_explicit_disable(tmp_path: Path) -> None:
    package_root, manifest_path = _workspace_bundle(tmp_path)
    storage_root = tmp_path / "installed"

    result = bootstrap_system_dlcs(
        storage_root,
        package_root,
        manifest_path=manifest_path,
    )
    registry = InstalledDlcRegistry(storage_root)
    installed = registry.get_installed_dlc("dbfox.workspace")

    assert result.dlc_ids == ("dbfox.workspace",)
    assert installed is not None
    assert installed.desired_enabled is True

    registry.set_desired_enabled("dbfox.workspace", False)
    bootstrap_system_dlcs(
        storage_root,
        package_root,
        manifest_path=manifest_path,
    )

    preserved = registry.get_installed_dlc("dbfox.workspace")
    assert preserved is not None
    assert preserved.desired_enabled is False


def test_development_bootstrap_rotates_package_bytes_and_preserves_owned_data(
    tmp_path: Path,
) -> None:
    private_key = ed25519.Ed25519PrivateKey.generate()
    first_root, first_manifest, first_digest = _versioned_single_package_bundle(
        tmp_path / "first",
        private_key,
        "2.1.0-dev.000000000001",
        development=True,
    )
    storage_root = tmp_path / "installed"
    bootstrap_system_dlcs(storage_root, first_root, manifest_path=first_manifest)
    registry = InstalledDlcRegistry(storage_root)
    registry.set_desired_enabled("dbfox.workspace", False)
    owned_data = storage_root / "data" / "dbfox.workspace" / "sentinel.txt"
    owned_data.parent.mkdir(parents=True)
    owned_data.write_text("preserved", encoding="utf-8")

    second_root, second_manifest, second_digest = _versioned_single_package_bundle(
        tmp_path / "second",
        private_key,
        "2.1.0-dev.000000000002",
        development=True,
    )
    bootstrap_system_dlcs(storage_root, second_root, manifest_path=second_manifest)

    installed = registry.get_installed_dlc("dbfox.workspace")
    assert installed is not None
    assert installed.selected_digest == second_digest
    assert installed.desired_enabled is False
    assert [item.package_digest for item in installed.installed_versions] == [
        second_digest
    ]
    assert first_digest != second_digest
    assert owned_data.read_text(encoding="utf-8") == "preserved"


def test_development_version_is_reproducible_and_content_addressed() -> None:
    manifest = {"version": "2.1.0", "id": "dbfox.probe"}
    first = _development_version(manifest, {"backend/entry.py": b"one"})
    repeated = _development_version(manifest, {"backend/entry.py": b"one"})
    changed = _development_version(manifest, {"backend/entry.py": b"two"})

    assert first == repeated
    assert first.startswith("2.1.0-dev.")
    assert changed != first


def test_bootstrap_rejects_package_bytes_outside_the_embedded_digest(tmp_path: Path) -> None:
    package_root, manifest_path = _workspace_bundle(tmp_path)
    (package_root / "dbfox.workspace.dbfox-dlc").write_bytes(b"tampered")
    storage_root = tmp_path / "installed"

    with pytest.raises(RuntimeError, match="digest mismatch"):
        bootstrap_system_dlcs(
            storage_root,
            package_root,
            manifest_path=manifest_path,
        )

    assert InstalledDlcRegistry(storage_root).list_installed_dlcs() == []


def test_runtime_compiles_bootstrapped_workspace_through_installed_snapshot(
    tmp_path: Path,
) -> None:
    package_root, manifest_path = _workspace_bundle(tmp_path)
    storage_root = tmp_path / "installed"
    try:
        snapshot = initialize_runtime_snapshot(
            storage_root,
            system_dlc_dir=package_root,
            system_dlc_manifest=manifest_path,
        )
    finally:
        set_active_runtime_snapshot(None)

    assert [item.dlc_id for item in snapshot.active_dlcs] == ["dbfox.workspace"]
    assert snapshot.activation_failures == ()


def test_host_trust_roots_extend_persisted_user_publishers(tmp_path: Path) -> None:
    host_key = ed25519.Ed25519PrivateKey.generate().public_key()
    user_key = ed25519.Ed25519PrivateKey.generate().public_key()
    persistent = DlcTrustStore(storage_root=tmp_path)
    user_fingerprint = persistent.add_trusted_key(public_key_to_base64(user_key))

    combined = DlcTrustStore(
        trusted_keys={"host": public_key_to_base64(host_key)},
        storage_root=tmp_path,
    )

    assert combined.is_trusted(user_fingerprint)
    assert len(combined.load()) == 2


def test_release_builder_emits_exact_first_party_capability_package_pins(
    tmp_path: Path,
) -> None:
    private_key = ed25519.Ed25519PrivateKey.generate()
    key_path = tmp_path / "release-key.pem"
    key_path.write_bytes(
        private_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )

    output_dir = tmp_path / "system-dlcs"
    manifest_path = build_system_dlc_bundle(output_dir, key_path)
    manifest = SystemDlcBundleManifest.model_validate_json(
        manifest_path.read_text(encoding="utf-8")
    )

    assert manifest.development is False
    assert [item.dlc_id for item in manifest.packages] == [
        "dbfox.data",
        "dbfox.workspace",
        "dbfox.visualization",
    ]
    assert all(item.default_enabled for item in manifest.packages)
    assert {path.name for path in output_dir.glob("*.dbfox-dlc")} == {
        item.filename for item in manifest.packages
    }

    storage_root = tmp_path / "installed-release-bundle"
    old_root, old_manifest, old_digest = _versioned_single_package_bundle(
        tmp_path / "previous-data",
        private_key,
        "2.3.1",
        development=False,
        source_root=REPOSITORY_ROOT / "dlcs" / "dbfox_data",
    )
    bootstrap_system_dlcs(storage_root, old_root, manifest_path=old_manifest)
    try:
        snapshot = initialize_runtime_snapshot(
            storage_root,
            system_dlc_dir=output_dir,
            system_dlc_manifest=manifest_path,
        )
    finally:
        set_active_runtime_snapshot(None)

    installed = {
        item.dlc_id: item
        for item in InstalledDlcRegistry(storage_root).list_installed_dlcs()
    }
    assert installed["dbfox.data"].desired_enabled is True
    assert installed["dbfox.data"].package_version == "2.3.2"
    assert installed["dbfox.data"].package_for_digest(old_digest) is not None
    assert installed["dbfox.data"].selected_digest != old_digest
    assert installed["dbfox.workspace"].desired_enabled is True
    assert installed["dbfox.visualization"].desired_enabled is True
    assert [item.dlc_id for item in snapshot.active_dlcs] == [
        "dbfox.data",
        "dbfox.visualization",
        "dbfox.workspace",
    ]
    assert snapshot.activation_failures == ()
    assert "sql_validate" in {item.tool.name for item in snapshot.tools}
    assert "file_read" in {item.tool.name for item in snapshot.tools}
    assert "visualization_create" in {item.tool.name for item in snapshot.tools}


@pytest.mark.parametrize(("retired_id", "artifact_type"), (
    ("dbfox.music", "dbfox.music.score_revision"),
    ("dbfox.ecommerce", "dbfox.ecommerce.target_comparison"),
))
def test_upgrade_retires_modules_without_erasing_history(
    tmp_path, monkeypatch, db_session, client, retired_id, artifact_type,
):
    from engine.agent.repositories.session import SessionRepository
    from engine.models import AgentArtifactRecord, Project

    key_path = tmp_path / "release-key.pem"
    write_keypair(key_path, password=None)
    old_bundle = tmp_path / "old-system-dlcs"
    retired_source = tmp_path / "legacy-package"
    (retired_source / "backend").mkdir(parents=True)
    manifest = read_manifest_template(WORKSPACE_DLC_SOURCE)
    manifest.update(id=retired_id, permissions=[], entrypoints={"backend": "backend/entry.py"})
    (retired_source / "manifest.template.json").write_text(json.dumps(manifest), encoding="utf-8")
    (retired_source / "backend" / "entry.py").write_text("def register(host):\n    pass\n", encoding="utf-8")
    old_manifest = build_system_dlc_bundle(
        old_bundle,
        key_path,
        source_roots=(
            *SYSTEM_DLC_SOURCES,
            retired_source,
        ),
    )
    storage_root = tmp_path / "installed"
    old_snapshot = initialize_runtime_snapshot(
        storage_root, system_dlc_dir=old_bundle, system_dlc_manifest=old_manifest
    )
    assert {retired_id} <= {item.dlc_id for item in old_snapshot.active_dlcs}
    registry = InstalledDlcRegistry(storage_root)
    legacy_record = registry.get_installed_dlc(retired_id)
    assert legacy_record is not None and legacy_record.desired_enabled
    legacy_data = storage_root / "data" / retired_id / "state.sqlite3"
    legacy_data.parent.mkdir(parents=True, exist_ok=True)
    legacy_data.write_bytes(b"historical private data")
    original_legacy_data = legacy_data.read_bytes()
    archive = old_bundle / f"{retired_id}.dbfox-dlc"
    release_key = SystemDlcBundleManifest.model_validate_json(old_manifest.read_text(encoding="utf-8"))
    DlcTrustStore(storage_root=storage_root).add_trusted_key(release_key.publisher_public_key)

    db_session.add(Project(id="old-project", name="Project from old app"))
    db_session.flush()
    sessions = SessionRepository(db_session)
    conversation = sessions.create(project_id="old-project", title="Historical conversation")
    run = sessions.admit(
        session_id=conversation.id, resource_refs=(), content="Keep this conversation",
        idempotency_key="historical-run", llm_credential_id=None, api_base=None,
        model_name=None, request_payload={},
    )
    historical_payload = ({"status": "blocked", "request": {"metric_label": "Sales"},
                "sources": [], "issues": [], "findings": [], "limitations": []}
               if retired_id == "dbfox.ecommerce" else {
                   "scoreId": "score-1", "revision": 1, "contentHash": "sha256:" + "0" * 64,
                   "title": "Historical score", "tempo": 120, "key": "C", "meter": "4/4", "measureCount": 1,
               })
    db_session.add(AgentArtifactRecord(
        id="historical-result", run_id=run.run_id, session_id=conversation.id,
        type=artifact_type, title="Historical score", summary="Saved by the old app",
        payload_json=json.dumps(historical_payload),
        presentation_json="{}",
    ))
    db_session.commit()

    upgraded = initialize_runtime_snapshot(storage_root, builtin_modules=True)
    monkeypatch.setattr("engine.api.dlc_lifecycle.private_runtime_dir", lambda _name: storage_root)

    assert {item.dlc_id for item in upgraded.active_dlcs} == {
        "dbfox.data", "dbfox.visualization", "dbfox.workspace",
    }
    assert retired_id in upgraded.retired_dlc_ids
    assert "dbfox.ecommerce" in upgraded.retired_dlc_ids
    assert upgraded.activation_failures == ()
    assert not any(item.owner_id in upgraded.retired_dlc_ids for item in upgraded.tools)
    assert registry.get_installed_dlc(retired_id) == legacy_record
    assert legacy_data.read_bytes() == original_legacy_data

    listed = client.get("/api/v1/dlcs")
    assert listed.status_code == 410
    activation = client.get("/api/v1/dlcs/activation")
    assert activation.status_code == 200
    assert {item["dlc_id"] for item in activation.json()["active_dlcs"] if item["builtin"]} == {
        "dbfox.data", "dbfox.visualization", "dbfox.workspace",
    }
    assert legacy_record.selected_digest not in {
        item["package_digest"] for item in activation.json()["active_dlcs"]
    }
    paths = (
        ("get", f"/api/v1/dlcs/{retired_id}", None),
        ("post", f"/api/v1/dlcs/{retired_id}/enable", {}),
        ("post", "/api/v1/dlcs/packages/inspect", {"archive_path": str(archive)}),
        ("post", "/api/v1/dlcs/install", {"archive_path": str(archive)}),
    )
    for method, path, payload in paths:
        response = client.request(method, path, json=payload)
        assert response.status_code == 410, response.text

    detail = client.get(f"/api/v1/conversations/{conversation.id}")
    assert detail.status_code == 200
    artifacts = client.get(f"/api/v1/conversations/{conversation.id}/runs/{run.run_id}/artifacts")
    assert artifacts.status_code == 200
    assert [(item["type"], item["summary"]) for item in artifacts.json()] == [
        (artifact_type, "Saved by the old app"),
    ]
    assert artifacts.json()[0]["payload"] == historical_payload
    views = client.get(
        "/api/v1/artifacts/historical-result/representations",
        params={"session_id": conversation.id},
    )
    assert views.status_code == 200
    assert views.json() == []
