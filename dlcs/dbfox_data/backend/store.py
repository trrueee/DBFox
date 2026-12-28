from __future__ import annotations

from itertools import zip_longest
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import file_digest, sha256
import json
from pathlib import Path
import re
from time import time
from typing import Any
from uuid import uuid4

from dbfox_dlc_api import ATTACHMENT_RESOURCE_KIND, ProjectResourceDescriptor, ResourceScopeRef, json_dumps

from .connection_primitives import existing_regular_file
from .contracts import (
    BackupRecord,
    ConnectionProfile,
    ComputeBundleSource,
    ComputeResultSource,
    DatabaseHandle,
    DatabaseResource,
    FileDatasetHandle,
    ProfileWithDatabases,
    ManagedDatasetSource,
    FlowPythonSource, PythonExchangeSource,
    ParquetExchangeSource,
    ReconciledDatasetSource,
    ResultDatasetSource,
)
from . import catalog_graph, catalog_index, catalog_knowledge, catalog_notes
from .inventory import SchemaInventory, SyncResult
from .resource_kind import DATABASE_RESOURCE_KIND


MAX_CATALOG_TOKENS = catalog_index.MAX_CATALOG_TOKENS
_NETWORK_PROVIDERS = frozenset({"mysql", "postgresql"})
_FILE_DATASET_ID = re.compile(r"(?:wb|tab|dataset)_[a-f0-9]{32}")
_SNAPSHOT_FILE = re.compile(r"dataset_[a-f0-9]{32}(?:\.duckdb|\.[a-f0-9]{32}\.(?:tmp(?:\.wal)?|parquet))")


def _clean_optional(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = value.strip()
    return normalized or None


def _validated_profile_values(
    *,
    provider: str,
    host: str | None,
    port: int | None,
    username: str | None,
    password_credential_ref: str | None,
    ssh_enabled: bool,
    ssh_host: str | None,
    ssh_port: int | None,
    ssh_username: str | None,
    ssh_password_credential_ref: str | None,
    ssh_pkey_path: str | None,
    ssh_key_passphrase_credential_ref: str | None,
    ssl_enabled: bool,
    ssl_ca_path: str | None,
    ssl_cert_path: str | None,
    ssl_key_path: str | None,
    ssl_verify_identity: bool,
) -> dict[str, object]:
    values: dict[str, object] = {
        "host": _clean_optional(host),
        "port": port,
        "username": _clean_optional(username),
        "password_credential_ref": _clean_optional(password_credential_ref),
        "ssh_enabled": bool(ssh_enabled),
        "ssh_host": _clean_optional(ssh_host),
        "ssh_port": ssh_port,
        "ssh_username": _clean_optional(ssh_username),
        "ssh_password_credential_ref": _clean_optional(ssh_password_credential_ref),
        "ssh_pkey_path": _clean_optional(ssh_pkey_path),
        "ssh_key_passphrase_credential_ref": _clean_optional(ssh_key_passphrase_credential_ref),
        "ssl_enabled": bool(ssl_enabled),
        "ssl_ca_path": _clean_optional(ssl_ca_path),
        "ssl_cert_path": _clean_optional(ssl_cert_path),
        "ssl_key_path": _clean_optional(ssl_key_path),
        "ssl_verify_identity": bool(ssl_verify_identity),
    }
    if provider == "sqlite":
        forbidden = (
            "host", "port", "username", "password_credential_ref", "ssh_host",
            "ssh_port", "ssh_username", "ssh_password_credential_ref",
            "ssh_pkey_path", "ssh_key_passphrase_credential_ref", "ssl_ca_path",
            "ssl_cert_path", "ssl_key_path",
        )
        if values["ssh_enabled"] or values["ssl_enabled"] or any(values[key] is not None for key in forbidden):
            raise ValueError("SQLite connection profiles cannot contain network, SSH, TLS, or credential settings")
        return values
    if provider not in _NETWORK_PROVIDERS:
        raise ValueError("Unsupported database provider")
    if values["host"] is None:
        raise ValueError("Network connection profiles require a host")
    if values["username"] is None:
        raise ValueError("Network connection profiles require a username")
    if values["password_credential_ref"] is None:
        raise ValueError("Network connection profiles require a password credential reference")
    if port is None:
        values["port"] = 5432 if provider == "postgresql" else 3306
    if values["ssh_enabled"]:
        values["ssh_port"] = ssh_port or 22
        if values["ssh_host"] is None or values["ssh_username"] is None:
            raise ValueError("SSH-enabled profiles require an SSH host and username")
        if values["ssh_password_credential_ref"] is None and values["ssh_pkey_path"] is None:
            raise ValueError("SSH-enabled profiles require a password credential or private key")
    elif any(values[key] is not None for key in (
        "ssh_host", "ssh_port", "ssh_username", "ssh_password_credential_ref",
        "ssh_pkey_path", "ssh_key_passphrase_credential_ref",
    )):
        raise ValueError("SSH settings require ssh_enabled")
    if bool(values["ssl_cert_path"]) != bool(values["ssl_key_path"]):
        raise ValueError("TLS client certificate and key must be configured together")
    if not values["ssl_enabled"] and any(values[key] is not None for key in (
        "ssl_ca_path", "ssl_cert_path", "ssl_key_path",
    )):
        raise ValueError("TLS paths require ssl_enabled")
    return values


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _scope_version(profile_generation: int, resource_generation: int) -> str:
    return f"{profile_generation}:{resource_generation}"


@dataclass(frozen=True)
class StoredResultPage:
    result_id: str
    database_resource_id: str
    resource_version: str
    query_fingerprint: str
    columns: list[str]
    rows: list[dict[str, Any]]
    row_count: int
    source_truncated: bool


@dataclass(frozen=True)
class StoredBackup:
    record: BackupRecord
    file_name: str


def current_catalog_revision(connection: sqlite3.Connection, database_id: str, expected_resource_version: str) -> int:
    row = connection.execute(
        """
        SELECT d.catalog_revision, d.catalog_source_version
          FROM database_resources d
          JOIN connection_profiles p ON p.id = d.connection_profile_id
         WHERE d.id = ? AND d.status = 'active' AND p.status = 'active'
           AND (p.connection_generation || ':' || d.resource_generation) = ?
        """,
        (database_id, expected_resource_version),
    ).fetchone()
    if row is None:
        raise ValueError("Database resource version is unavailable")
    return int(row["catalog_revision"]) if row["catalog_source_version"] == expected_resource_version else 0


class DataStateStore:
    def __init__(self, data_path: Path) -> None:
        data_path.mkdir(parents=True, exist_ok=True)
        self.database_path = data_path / "state.sqlite3"
        self._initialize()
        self.collect_abandoned_snapshots()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.database_path, timeout=5.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            yield connection
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self._connect() as connection, connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS connection_profiles (
                    id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL,
                    name TEXT NOT NULL,
                    provider TEXT NOT NULL CHECK(provider IN ('mysql', 'postgresql', 'sqlite')),
                    host TEXT,
                    port INTEGER,
                    username TEXT,
                    password_credential_ref TEXT,
                    connection_mode TEXT NOT NULL DEFAULT 'direct',
                    is_read_only INTEGER NOT NULL DEFAULT 0,
                    environment TEXT NOT NULL DEFAULT 'dev',
                    ssh_enabled INTEGER NOT NULL DEFAULT 0,
                    ssh_host TEXT,
                    ssh_port INTEGER,
                    ssh_username TEXT,
                    ssh_password_credential_ref TEXT,
                    ssh_pkey_path TEXT,
                    ssh_key_passphrase_credential_ref TEXT,
                    ssl_enabled INTEGER NOT NULL DEFAULT 0,
                    ssl_ca_path TEXT,
                    ssl_cert_path TEXT,
                    ssl_key_path TEXT,
                    ssl_verify_identity INTEGER NOT NULL DEFAULT 1,
                    connection_generation INTEGER NOT NULL DEFAULT 1,
                    status TEXT NOT NULL DEFAULT 'active',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(project_id, name)
                );
                CREATE INDEX IF NOT EXISTS ix_connection_profiles_project
                    ON connection_profiles(project_id, created_at, id);

                CREATE TABLE IF NOT EXISTS database_resources (
                    id TEXT PRIMARY KEY,
                    connection_profile_id TEXT NOT NULL
                        REFERENCES connection_profiles(id) ON DELETE CASCADE,
                    database_name TEXT NOT NULL,
                    display_name TEXT NOT NULL,
                    resource_generation INTEGER NOT NULL DEFAULT 1,
                    catalog_revision INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'active',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(connection_profile_id, database_name)
                );
                CREATE TABLE IF NOT EXISTS published_window_settings (
                    artifact_id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    database_id TEXT NOT NULL REFERENCES database_resources(id) ON DELETE CASCADE,
                    binding_sha256 TEXT NOT NULL,
                    revision INTEGER NOT NULL CHECK(revision > 0),
                    selection TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS ix_database_resources_profile
                    ON database_resources(connection_profile_id, created_at, id);
                """
            )
            version = int(connection.execute("PRAGMA user_version").fetchone()[0])
            if version < 2:
                columns = {
                    str(row[1])
                    for row in connection.execute(
                        "PRAGMA table_info(database_resources)"
                    ).fetchall()
                }
                if "catalog_refreshed_at" not in columns:
                    connection.execute(
                        "ALTER TABLE database_resources ADD COLUMN catalog_refreshed_at TEXT"
                    )
                connection.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS catalog_tables (
                        id TEXT PRIMARY KEY,
                        database_resource_id TEXT NOT NULL
                            REFERENCES database_resources(id) ON DELETE CASCADE,
                        schema_name TEXT NOT NULL,
                        table_name TEXT NOT NULL,
                        object_type TEXT NOT NULL,
                        comment TEXT,
                        row_count_estimate INTEGER,
                        UNIQUE(database_resource_id, schema_name, table_name)
                    );
                    CREATE INDEX IF NOT EXISTS ix_catalog_tables_database_order
                        ON catalog_tables(database_resource_id, schema_name, table_name, id);

                    CREATE TABLE IF NOT EXISTS catalog_columns (
                        table_id TEXT NOT NULL
                            REFERENCES catalog_tables(id) ON DELETE CASCADE,
                        ordinal_position INTEGER NOT NULL,
                        column_name TEXT NOT NULL,
                        data_type TEXT,
                        column_type TEXT,
                        is_nullable INTEGER NOT NULL,
                        column_default TEXT,
                        is_primary_key INTEGER NOT NULL,
                        is_foreign_key INTEGER NOT NULL,
                        comment TEXT,
                        PRIMARY KEY(table_id, column_name)
                    );
                    CREATE INDEX IF NOT EXISTS ix_catalog_columns_name
                        ON catalog_columns(column_name, table_id);

                    CREATE TABLE IF NOT EXISTS catalog_foreign_keys (
                        table_id TEXT NOT NULL
                            REFERENCES catalog_tables(id) ON DELETE CASCADE,
                        column_name TEXT NOT NULL,
                        referenced_schema TEXT NOT NULL DEFAULT '',
                        referenced_table TEXT NOT NULL,
                        referenced_column TEXT NOT NULL,
                        PRIMARY KEY(
                            table_id, column_name, referenced_schema,
                            referenced_table, referenced_column
                        )
                    );
                    PRAGMA user_version = 2;
                    """
                )
            if version < 3:
                connection.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS query_results (
                        id TEXT PRIMARY KEY,
                        database_resource_id TEXT NOT NULL
                            REFERENCES database_resources(id) ON DELETE CASCADE,
                        resource_version TEXT NOT NULL,
                        query_fingerprint TEXT NOT NULL,
                        columns_json TEXT NOT NULL,
                        row_count INTEGER NOT NULL CHECK(row_count >= 0),
                        source_truncated INTEGER NOT NULL,
                        created_at TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS ix_query_results_database_created
                        ON query_results(database_resource_id, created_at, id);

                    CREATE TABLE IF NOT EXISTS query_result_rows (
                        result_id TEXT NOT NULL
                            REFERENCES query_results(id) ON DELETE CASCADE,
                        row_index INTEGER NOT NULL CHECK(row_index >= 0),
                        row_json TEXT NOT NULL,
                        PRIMARY KEY(result_id, row_index)
                    );
                    PRAGMA user_version = 3;
                    """
                )
            if version < 4:
                connection.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS backups (
                        id TEXT PRIMARY KEY,
                        project_id TEXT NOT NULL,
                        database_resource_id TEXT NOT NULL
                            REFERENCES database_resources(id) ON DELETE CASCADE,
                        resource_version TEXT NOT NULL,
                        label TEXT,
                        backup_type TEXT NOT NULL,
                        status TEXT NOT NULL,
                        file_name TEXT NOT NULL,
                        file_size_bytes INTEGER,
                        checksum_sha256 TEXT,
                        source_database_name TEXT NOT NULL,
                        started_at TEXT NOT NULL,
                        completed_at TEXT
                    );
                    CREATE INDEX IF NOT EXISTS ix_backups_project_created
                        ON backups(project_id, started_at, id);
                    CREATE INDEX IF NOT EXISTS ix_backups_database_created
                        ON backups(database_resource_id, started_at, id);

                    CREATE TABLE IF NOT EXISTS restore_operations (
                        id TEXT PRIMARY KEY,
                        backup_id TEXT NOT NULL REFERENCES backups(id) ON DELETE CASCADE,
                        database_resource_id TEXT NOT NULL
                            REFERENCES database_resources(id) ON DELETE CASCADE,
                        status TEXT NOT NULL,
                        source_database_name TEXT NOT NULL,
                        target_database_name TEXT NOT NULL,
                        previous_resource_version TEXT NOT NULL,
                        committed_resource_version TEXT NOT NULL,
                        validated_table_count INTEGER NOT NULL,
                        completed_at TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS ix_restore_operations_database
                        ON restore_operations(database_resource_id, completed_at, id);
                    PRAGMA user_version = 4;
                    """
                )
            if version < 5:
                # A pre-v5 catalog cannot prove which source generation it
                # describes. Leave the stamp NULL until a fenced refresh.
                connection.execute("BEGIN IMMEDIATE")
                if int(connection.execute("PRAGMA user_version").fetchone()[0]) < 5:
                    columns = {row[1] for row in connection.execute("PRAGMA table_info(database_resources)")}
                    if "catalog_source_version" not in columns:
                        connection.execute("ALTER TABLE database_resources ADD COLUMN catalog_source_version TEXT")
                    connection.execute("UPDATE database_resources SET catalog_revision = 0, catalog_refreshed_at = NULL, catalog_source_version = NULL")
                    connection.execute("DELETE FROM catalog_tables")
                    connection.execute("PRAGMA user_version = 5")
            if version > 7:
                raise RuntimeError("Data state schema is newer than this DBFox build")
            if version < 6:
                if not connection.in_transaction:
                    connection.execute("BEGIN IMMEDIATE")
                if int(connection.execute("PRAGMA user_version").fetchone()[0]) < 6:
                    connection.execute("""CREATE TABLE IF NOT EXISTS file_datasets (
                        id TEXT PRIMARY KEY, session_id TEXT NOT NULL, project_id TEXT NOT NULL,
                        handle_json TEXT NOT NULL
                    )""")
                    connection.execute("CREATE INDEX IF NOT EXISTS ix_file_datasets_session ON file_datasets(session_id)")
                    connection.execute("CREATE TABLE IF NOT EXISTS retired_dataset_sessions (id TEXT PRIMARY KEY)")
                    if connection.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'workbook_datasets'").fetchone():
                        connection.execute("INSERT INTO file_datasets SELECT id, session_id, project_id, handle_json FROM workbook_datasets")
                        connection.execute("DROP TABLE workbook_datasets")
                    connection.execute("PRAGMA user_version = 6")
            if version < 7:
                if not connection.in_transaction:
                    connection.execute("BEGIN IMMEDIATE")
                if int(connection.execute("PRAGMA user_version").fetchone()[0]) < 7:
                    # Two role-specific composite keys can share the same tenant column pair.
                    # Prior inventories lack grouping. Keep their rows for existing knowledge fingerprints.
                    connection.execute("""CREATE TABLE grouped_foreign_keys (
                        table_id TEXT NOT NULL REFERENCES catalog_tables(id) ON DELETE CASCADE,
                        column_name TEXT NOT NULL, referenced_schema TEXT NOT NULL DEFAULT '',
                        referenced_table TEXT NOT NULL, referenced_column TEXT NOT NULL,
                        constraint_index INTEGER,
                        UNIQUE(table_id, constraint_index, column_name)
                    )""")
                    connection.execute("""INSERT INTO grouped_foreign_keys
                        SELECT table_id, column_name, referenced_schema, referenced_table,
                               referenced_column, NULL FROM catalog_foreign_keys""")
                    connection.execute("DROP TABLE catalog_foreign_keys")
                    connection.execute("ALTER TABLE grouped_foreign_keys RENAME TO catalog_foreign_keys")
                    connection.execute("PRAGMA user_version = 7")
            from .analysis_plans import initialize as initialize_plans

            catalog_index.initialize(connection)
            catalog_knowledge.initialize(connection)
            catalog_notes.initialize(connection)
            initialize_plans(connection)
            from .engineering import initialize as initialize_flows
            initialize_flows(connection)
            connection.execute("""CREATE TABLE IF NOT EXISTS python_exchanges (
                id TEXT PRIMARY KEY, project_id TEXT NOT NULL, session_id TEXT NOT NULL,
                status TEXT NOT NULL CHECK (status IN ('waiting', 'cancelled', 'imported')),
                expires_at REAL NOT NULL, manifest TEXT NOT NULL
            )""")
            connection.execute("CREATE INDEX IF NOT EXISTS ix_python_exchanges_session ON python_exchanges(session_id, expires_at)")

    @staticmethod
    def _profile(row: sqlite3.Row) -> ConnectionProfile:
        return ConnectionProfile.model_validate(dict(row))

    @staticmethod
    def _database(row: sqlite3.Row) -> DatabaseResource:
        return DatabaseResource.model_validate({name: row[name] for name in DatabaseResource.model_fields})

    @staticmethod
    def _backup(row: sqlite3.Row) -> StoredBackup:
        values = dict(row)
        file_name = str(values.pop("file_name"))
        return StoredBackup(
            record=BackupRecord.model_validate(values),
            file_name=file_name,
        )

    def list_profiles(self, project_id: str) -> tuple[ConnectionProfile, ...]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM connection_profiles WHERE project_id = ? ORDER BY created_at, id",
                (project_id,),
            ).fetchall()
        return tuple(self._profile(row) for row in rows)

    def get_profile(self, profile_id: str) -> ConnectionProfile | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM connection_profiles WHERE id = ?", (profile_id,)
            ).fetchone()
        return self._profile(row) if row is not None else None

    def list_databases(self, profile_id: str) -> tuple[DatabaseResource, ...]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM database_resources WHERE connection_profile_id = ? ORDER BY created_at, id",
                (profile_id,),
            ).fetchall()
        return tuple(self._database(row) for row in rows)

    def get_database(self, database_id: str) -> DatabaseResource | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM database_resources WHERE id = ?", (database_id,)
            ).fetchone()
        return self._database(row) if row is not None else None

    def resolve_project_database(
        self,
        project_id: str,
        database_id: str,
    ) -> DatabaseHandle:
        """Resolve one DatabaseResource only when it belongs to the Project."""

        database = self.get_database(database_id)
        if database is None:
            raise KeyError("Database resource is unavailable")
        profile = self.get_profile(database.connection_profile_id)
        if profile is None or profile.project_id != project_id:
            raise KeyError("Database resource is unavailable in this Project")
        return DatabaseHandle(
            profile=profile,
            database=database,
            scope_version=_scope_version(
                profile.connection_generation,
                database.resource_generation,
            ),
        )

    def resolve_artifact_database(
        self,
        database_id: str,
        resource_version: str,
    ) -> DatabaseHandle | FileDatasetHandle:
        """Resolve the exact database generation already fenced by an Artifact."""

        workbook = self.get_file_dataset(database_id)
        if workbook is not None:
            if resource_version != workbook.scope_version:
                raise ValueError("Workbook source version has changed")
            self._check_dataset_scope(workbook)
            return workbook
        database = self.get_database(database_id)
        if database is None:
            raise KeyError("Database resource is unavailable")
        profile = self.get_profile(database.connection_profile_id)
        if profile is None:
            raise KeyError("Database connection profile is unavailable")
        current_version = _scope_version(
            profile.connection_generation,
            database.resource_generation,
        )
        if current_version != str(resource_version):
            raise ValueError("Database resource generation has changed")
        return DatabaseHandle(
            profile=profile,
            database=database,
            scope_version=current_version,
        )

    @staticmethod
    def _catalog_table_id(
        database_resource_id: str,
        schema_name: str,
        table_name: str,
    ) -> str:
        identity = "\x00".join((database_resource_id, schema_name, table_name))
        return f"catalog_table_{sha256(identity.encode('utf-8')).hexdigest()[:32]}"

    def replace_catalog(self, inventory: SchemaInventory, *, expected_resource_version: str) -> SyncResult:
        """Atomically replace one database catalog and advance its revision."""

        database_id = inventory.database_resource_id
        database = self.get_database(database_id)
        if database is None:
            raise KeyError("Database resource is unavailable")
        new_tables = {
            (table.table_schema, table.table_name)
            for table in inventory.tables
        }
        if len(new_tables) != len(inventory.tables):
            raise ValueError("Duplicate catalog table")
        new_columns = {
            (table.table_schema, table.table_name, column.column_name)
            for table in inventory.tables
            for column in table.columns
        }
        refreshed_at = _now()
        with self._connect() as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            current = connection.execute(
                """SELECT 1 FROM database_resources d
                     JOIN connection_profiles p ON p.id = d.connection_profile_id
                    WHERE d.id = ?
                      AND (p.connection_generation || ':' || d.resource_generation) = ?""",
                (database_id, expected_resource_version),
            ).fetchone()
            if current is None:
                raise ValueError("Database resource version changed during catalog refresh")
            previous = {
                (row["schema_name"], row["table_name"]): (row["id"], row["comment"])
                for row in connection.execute(
                    """
                    SELECT id, schema_name, table_name, comment
                      FROM catalog_tables
                     WHERE database_resource_id = ?
                    """,
                    (database_id,),
                ).fetchall()
            }
            old_tables = previous.keys()
            comments = {
                (row["schema_name"], row["table_name"], row["column_name"]): row["comment"]
                for row in connection.execute(
                    """
                    SELECT t.schema_name, t.table_name, c.column_name, c.comment
                      FROM catalog_columns c
                      JOIN catalog_tables t ON t.id = c.table_id
                     WHERE t.database_resource_id = ?
                    """,
                    (database_id,),
                ).fetchall()
            }
            old_columns = comments.keys()
            connection.executemany("DELETE FROM catalog_tables WHERE id=?",
                                   ((previous[key][0],) for key in old_tables - new_tables))
            # Retain only lexical postings. Reviewed terms belong to a specific
            # revision even when every physical name and comment is unchanged.
            for child in ("catalog_terms_v1", "catalog_foreign_keys", "catalog_columns"):
                connection.execute(f"DELETE FROM {child} WHERE table_id IN "
                                   "(SELECT id FROM catalog_tables WHERE database_resource_id=?)",
                                   (database_id,))
            connection.executemany("DELETE FROM catalog_docs_v1 WHERE table_id=? AND column_name=?",
                                   ((previous[(s, t)][0], c) for s, t, c in old_columns - new_columns))
            for table in inventory.tables:
                key = table.table_schema, table.table_name
                if key in previous:
                    table_id, old_comment = previous[key]
                    if old_comment != table.comment:
                        connection.execute("DELETE FROM catalog_docs_v1 WHERE table_id=? AND column_name IS NULL",
                                           (table_id,))
                    connection.executemany("DELETE FROM catalog_docs_v1 WHERE table_id=? AND column_name=?",
                                           ((table_id, c.column_name) for c in table.columns
                                            if comments.get((*key, c.column_name)) != c.column_comment))
                else:
                    table_id = self._catalog_table_id(database_id, *key)
                connection.execute(
                    """
                    INSERT INTO catalog_tables (
                        id, database_resource_id, schema_name, table_name,
                        object_type, comment, row_count_estimate
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(database_resource_id, schema_name, table_name) DO UPDATE SET
                        object_type=excluded.object_type, comment=excluded.comment,
                        row_count_estimate=excluded.row_count_estimate
                    """,
                    (
                        table_id,
                        database_id,
                        table.table_schema,
                        table.table_name,
                        table.table_type,
                        table.comment,
                        table.row_count_estimate,
                    ),
                )
                for position, column in enumerate(table.columns):
                    connection.execute(
                        """
                        INSERT INTO catalog_columns (
                            table_id, ordinal_position, column_name, data_type,
                            column_type, is_nullable, column_default,
                            is_primary_key, is_foreign_key, comment
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            table_id,
                            position,
                            column.column_name,
                            column.data_type,
                            column.column_type,
                            int(column.is_nullable),
                            column.column_default,
                            int(column.is_primary_key),
                            int(column.is_foreign_key),
                            column.column_comment,
                        ),
                    )
                for foreign_key in table.foreign_keys:
                    connection.execute(
                        """
                        INSERT INTO catalog_foreign_keys (
                            table_id, column_name, referenced_schema,
                            referenced_table, referenced_column, constraint_index
                        ) VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (
                            table_id,
                            foreign_key.column_name,
                            foreign_key.referenced_schema or "",
                            foreign_key.referenced_table,
                            foreign_key.referenced_column,
                            foreign_key.constraint_index,
                        ),
                    )
            catalog_index.index_database(connection, inventory.database_resource_id)
            cursor = connection.execute(
                """
                UPDATE database_resources
                   SET catalog_revision = catalog_revision + 1,
                       catalog_refreshed_at = ?, updated_at = ?, catalog_source_version = ?
                 WHERE id = ?
                """,
                (refreshed_at, refreshed_at, expected_resource_version, database_id),
            )
            if cursor.rowcount != 1:
                raise KeyError("Database resource became unavailable during refresh")
            revision = int(
                connection.execute(
                    "SELECT catalog_revision FROM database_resources WHERE id = ?",
                    (database_id,),
                ).fetchone()[0]
            )
        return SyncResult(
            database_resource_id=database_id,
            tables_created=len(new_tables - old_tables),
            tables_updated=len(new_tables & old_tables),
            tables_removed=len(old_tables - new_tables),
            columns_created=len(new_columns - old_columns),
            columns_updated=len(new_columns & old_columns),
            columns_removed=len(old_columns - new_columns),
            synced=True,
            catalog_revision=revision,
        )

    def catalog_state(self, database_id: str, *, expected_resource_version: str | None = None) -> dict[str, Any]:
        workbook = self.get_file_dataset(database_id)
        if workbook is not None:
            return {"database_id": workbook.id, "database_name": workbook.display_name, "dialect": "duckdb",
                    "catalog_revision": 1, "refreshed_at": workbook.created_at, "table_count": 1,
                    "schema_count": 1, "schemas": [{"name": "main", "table_count": 1}]}
        with self._connect() as connection:
            database = connection.execute(
                """
                SELECT d.catalog_revision, d.catalog_refreshed_at,
                       d.display_name, p.provider, d.catalog_source_version,
                       (p.connection_generation || ':' || d.resource_generation) AS source_version
                  FROM database_resources d
                  JOIN connection_profiles p ON p.id = d.connection_profile_id
                 WHERE d.id = ?
                """,
                (database_id,),
            ).fetchone()
            if database is None:
                raise KeyError("Database resource is unavailable")
            if expected_resource_version is not None and database["source_version"] != expected_resource_version:
                raise ValueError("Database resource version changed")
            ready = database["catalog_source_version"] == database["source_version"]
            counts = connection.execute(
                """
                SELECT COUNT(*) AS table_count,
                       COUNT(DISTINCT schema_name) AS schema_count
                  FROM catalog_tables
                 WHERE database_resource_id = ?
                """,
                (database_id,),
            ).fetchone()
            schemas = [
                {
                    "name": str(row["schema_name"]),
                    "table_count": int(row["table_count"]),
                }
                for row in connection.execute(
                    """
                    SELECT schema_name, COUNT(*) AS table_count
                      FROM catalog_tables
                     WHERE database_resource_id = ?
                     GROUP BY schema_name
                     ORDER BY schema_name
                    """,
                    (database_id,),
                ).fetchall()
            ]
        return {
            "database_id": database_id,
            "database_name": str(database["display_name"]),
            "dialect": str(database["provider"]),
            "catalog_revision": int(database["catalog_revision"] or 0) if ready else 0,
            "refreshed_at": database["catalog_refreshed_at"] if ready else None,
            "table_count": int(counts["table_count"] or 0) if ready else 0,
            "schema_count": int(counts["schema_count"] or 0) if ready else 0,
            "schemas": schemas if ready else [],
        }

    def list_catalog_tables(
        self,
        database_id: str,
        *,
        after: tuple[str, str, str] | None,
        limit: int,
        name_filter: str | None,
        expected_resource_version: str | None = None,
    ) -> tuple[list[dict[str, Any]], bool]:
        workbook = self.get_file_dataset(database_id)
        if workbook is not None:
            match = not after and (not name_filter or name_filter.casefold() in "data")
            return ([workbook.catalog_table()] if match else []), False
        clauses = ["t.database_resource_id = ?", """EXISTS (
            SELECT 1 FROM database_resources d JOIN connection_profiles p ON p.id = d.connection_profile_id
             WHERE d.id = t.database_resource_id
               AND d.catalog_source_version = (p.connection_generation || ':' || d.resource_generation)
               AND (? IS NULL OR d.catalog_source_version = ?))"""]
        parameters: list[object] = [database_id, expected_resource_version, expected_resource_version]
        if after is not None:
            schema_name, table_name, table_id = after
            clauses.append(
                "(t.schema_name > ? OR (t.schema_name = ? AND t.table_name > ?) "
                "OR (t.schema_name = ? AND t.table_name = ? AND t.id > ?))"
            )
            parameters.extend(
                (schema_name, schema_name, table_name, schema_name, table_name, table_id)
            )
        if name_filter:
            clauses.append("lower(t.table_name) LIKE ?")
            parameters.append(f"%{name_filter.casefold()}%")
        parameters.append(limit + 1)
        with self._connect() as connection:
            rows = connection.execute(
                f"""
                SELECT t.id, t.schema_name, t.table_name, t.object_type,
                       t.comment, t.row_count_estimate, COUNT(c.column_name) AS columns_count
                  FROM catalog_tables t
                  LEFT JOIN catalog_columns c ON c.table_id = t.id
                 WHERE {' AND '.join(clauses)}
                 GROUP BY t.id
                 ORDER BY t.schema_name, t.table_name, t.id
                 LIMIT ?
                """,
                tuple(parameters),
            ).fetchall()
        return [dict(row) for row in rows[:limit]], len(rows) > limit

    def resolve_catalog_table(
        self,
        database_id: str,
        name: str,
        *,
        expected_resource_version: str | None = None,
        exact_schema: str | None = None,
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        workbook = self.get_file_dataset(database_id)
        if workbook is not None:
            if name not in ("data", "main.data") or exact_schema not in (None, "main"):
                raise KeyError("Table is unavailable in this workbook dataset")
            return workbook.catalog_table(), workbook.catalog_columns()
        normalized = name if exact_schema is not None else name.strip()
        if not normalized or "\x00" in normalized:
            raise ValueError("A valid catalog table name is required")
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT *
                  FROM catalog_tables
                 WHERE database_resource_id = ?
                   AND EXISTS (
                       SELECT 1 FROM database_resources d
                         JOIN connection_profiles p ON p.id = d.connection_profile_id
                        WHERE d.id = catalog_tables.database_resource_id
                          AND d.catalog_source_version = (p.connection_generation || ':' || d.resource_generation)
                          AND (? IS NULL OR d.catalog_source_version = ?)
                   )
                   AND (
                       (? IS NOT NULL AND schema_name = ? AND table_name = ?)
                       OR (? IS NULL AND (table_name = ? OR schema_name || '.' || table_name = ?))
                   )
                 ORDER BY schema_name, table_name, id
                 LIMIT 2
                """,
                (database_id, expected_resource_version, expected_resource_version,
                 exact_schema, exact_schema, normalized, exact_schema, normalized, normalized),
            ).fetchall()
            if len(rows) > 1:
                raise ValueError(
                    "Ambiguous table name; use the qualified_name returned by schema_list"
                )
            if not rows:
                raise KeyError("Table is unavailable in the current catalog")
            table = dict(rows[0])
            columns = [
                dict(row)
                for row in connection.execute(
                    """
                    SELECT *
                      FROM catalog_columns
                     WHERE table_id = ?
                     ORDER BY ordinal_position, column_name
                    """,
                    (table["id"],),
                ).fetchall()
            ]
        return table, columns

    def catalog_has_tables(
        self,
        database_id: str,
        names: frozenset[str],
        *,
        expected_resource_version: str | None = None,
        case_sensitive: bool = False,
    ) -> set[str] | None:
        """Return which requested table names exist in a ready catalog.

        ``None`` means the catalog is not currently usable (not refreshed or a
        different resource generation), so callers must skip schema warnings
        instead of treating every table as unknown.
        """

        if not names:
            return set()
        workbook = self.get_file_dataset(database_id)
        if workbook is not None:
            workbook_table_names = {"data", "main.data"}
            return {name for name in names if name.casefold() in workbook_table_names}
        lookup_names = names if case_sensitive else frozenset(name.lower() for name in names)
        placeholders = ",".join("?" for _ in lookup_names)
        table_expression = "table_name" if case_sensitive else "lower(table_name)"
        qualified_expression = "schema_name || '.' || table_name"
        if not case_sensitive:
            qualified_expression = f"lower({qualified_expression})"
        with self._connect() as connection:
            database = connection.execute(
                """
                SELECT d.catalog_source_version,
                       (p.connection_generation || ':' || d.resource_generation) AS source_version
                  FROM database_resources d
                  JOIN connection_profiles p ON p.id = d.connection_profile_id
                 WHERE d.id = ?
                """,
                (database_id,),
            ).fetchone()
            if database is None:
                return None
            if (
                expected_resource_version is not None
                and database["source_version"] != expected_resource_version
            ):
                return None
            if database["catalog_source_version"] != database["source_version"]:
                return None
            rows = connection.execute(
                f"""
                SELECT schema_name, table_name
                  FROM catalog_tables
                 WHERE database_resource_id = ?
                   AND ({table_expression} IN ({placeholders})
                        OR {qualified_expression} IN ({placeholders}))
                """,
                (database_id, *lookup_names, *lookup_names),
            ).fetchall()
        available: set[str] = set()
        for row in rows:
            table_name = str(row["table_name"])
            available.update((table_name, f"{row['schema_name']}.{table_name}"))
        if case_sensitive:
            return set(names & available)
        lower_available = {name.lower() for name in available}
        return {name for name in names if name.lower() in lower_available}

    def search_catalog(
        self,
        database_id: str,
        queries: list[tuple[str, tuple[str, ...]]],
        limit: int,
        *,
        expected_resource_version: str,
        include_neighborhood: bool = True,
        distinct_tables: bool = False,
        cursor: str | None = None,
    ) -> tuple[int, list[list[dict[str, Any]]], dict[str, Any]]:
        """Search the whole batch against one authorized revision, not one per term."""
        batches, continuations = [], []

        def collect(query, revision, epoch, ranked, enrich):
            hits, more = catalog_index.page(
                query, scope=(database_id, expected_resource_version, revision, epoch, distinct_tables),
                cursor=cursor, limit=limit, budget=16_000 // len(queries), ranked=ranked, enrich=enrich,
            )
            if more:
                continuations.append({"query_index": len(batches), "cursor": more})
            batches.append(hits)

        workbook = self.get_file_dataset(database_id)
        if workbook is not None:
            if workbook.scope_version != expected_resource_version:
                raise ValueError("Dataset resource version changed")
            rows: list[tuple[str, str, str | None, str, str | None]] = [
                ("main", "data", None, workbook.display_name, None)
            ]
            columns = {str(c["column_name"]): c for c in workbook.catalog_columns()}
            rows.extend(("main", "data", name, str(c["comment"]), workbook.display_name)
                        for name, c in columns.items())
            for query, words in queries:
                collect(query, 1, None,
                        lambda n: catalog_index.rank_objects(rows, query, words, n, distinct_tables=distinct_tables),
                        lambda hit: catalog_index.describe(hit, words, column=columns.get(hit["column_name"]),
                                                           table_note=workbook.display_name))
                for hit in batches[-1]:
                    hit["captured_rows"] = workbook.row_count
            return 1, batches, {"continuations": continuations}

        with self._connect() as connection:
            connection.execute("BEGIN")
            current = current_catalog_revision(connection, database_id, expected_resource_version)
            if not current:
                if cursor:
                    raise ValueError("Catalog no longer available")
                return 0, [[] for _ in queries], {"hints": ["Catalog not ready. Use catalog_refresh before search."]}
            epoch = catalog_knowledge.search_clock(connection, database_id)
            for query, tokens in queries:
                def ranked(n):
                    results = self._rank_catalog(connection, database_id, query, tokens, n,
                                                 distinct_tables=distinct_tables)
                    if epoch[0] is not None:
                        results = catalog_knowledge.rank_with_aliases(
                            connection, database_id, query, results, n, 3 * catalog_index.STRIDE,
                            distinct_tables=distinct_tables,
                        )
                    if epoch[2] is not None:
                        results = catalog_notes.rank(connection, database_id, expected_resource_version,
                                                     current, query, results, n, distinct_tables)
                    return results

                collect(query, current, epoch, ranked,
                        lambda hit: catalog_index.describe_match(connection, database_id, hit, tokens))
            # Give each query an anchor before expanding a popular term.
            anchors = [item for group in zip_longest(*batches)
                       for item in group if item is not None]
            graph = {}
            if anchors and include_neighborhood:
                graph = catalog_graph.neighborhood(
                    connection, database_id, anchors,
                    knowledge_scope=(expected_resource_version, current) if epoch[0] is not None else None,
                )
            graph["continuations"] = continuations
            connection.commit()
            # A refresh or rebind may have committed while we read a WAL snapshot.
            if (current_catalog_revision(connection, database_id, expected_resource_version) != current
                    or epoch != catalog_knowledge.search_clock(connection, database_id)):
                raise ValueError("Catalog changed during search")
            return current, batches, graph

    _rank_catalog = staticmethod(catalog_index.rank)

    def save_query_result(
        self,
        *,
        database_resource_id: str,
        resource_version: str,
        query_fingerprint: str,
        columns: list[str],
        rows: list[dict[str, Any]],
        source_truncated: bool,
    ) -> str:
        """Persist an already-bounded execution result and return an opaque reference."""

        if self.get_database(database_resource_id) is None:
            raise KeyError("Database resource is unavailable")
        normalized_version = str(resource_version).strip()
        normalized_fingerprint = str(query_fingerprint).strip()
        if not normalized_version or not normalized_fingerprint:
            raise ValueError("Stored query results require resource and query identities")
        result_id = f"data_result_{uuid4().hex}"
        with self._connect() as connection, connection:
            connection.execute(
                """
                INSERT INTO query_results (
                    id, database_resource_id, resource_version,
                    query_fingerprint, columns_json, row_count,
                    source_truncated, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    result_id,
                    database_resource_id,
                    normalized_version,
                    normalized_fingerprint,
                    json_dumps([str(column) for column in columns]),
                    len(rows),
                    int(source_truncated),
                    _now(),
                ),
            )
            connection.executemany(
                """
                INSERT INTO query_result_rows (result_id, row_index, row_json)
                VALUES (?, ?, ?)
                """,
                (
                    (result_id, index, json_dumps(row))
                    for index, row in enumerate(rows)
                ),
            )
        return result_id

    def load_query_result_page(
        self,
        result_id: str,
        *,
        offset: int,
        limit: int,
    ) -> StoredResultPage:
        """Read durable Data-owned rows without reexecuting source SQL."""

        if offset < 0 or limit < 1:
            raise ValueError("Result page bounds are invalid")
        with self._connect() as connection:
            record = connection.execute(
                """
                SELECT id, database_resource_id, resource_version,
                       query_fingerprint, columns_json, row_count,
                       source_truncated
                  FROM query_results
                 WHERE id = ?
                """,
                (result_id,),
            ).fetchone()
            if record is None:
                raise KeyError("Stored query result is unavailable")
            row_records = connection.execute(
                """
                SELECT row_json
                  FROM query_result_rows
                 WHERE result_id = ? AND row_index >= ?
                 ORDER BY row_index
                 LIMIT ?
                """,
                (result_id, offset, limit),
            ).fetchall()
        columns_value = json.loads(str(record["columns_json"]))
        if not isinstance(columns_value, list) or not all(
            isinstance(column, str) for column in columns_value
        ):
            raise RuntimeError("Stored query result columns are invalid")
        rows: list[dict[str, Any]] = []
        for row_record in row_records:
            row_value = json.loads(str(row_record["row_json"]))
            if not isinstance(row_value, dict):
                raise RuntimeError("Stored query result row is invalid")
            rows.append({str(key): value for key, value in row_value.items()})
        return StoredResultPage(
            result_id=str(record["id"]),
            database_resource_id=str(record["database_resource_id"]),
            resource_version=str(record["resource_version"]),
            query_fingerprint=str(record["query_fingerprint"]),
            columns=list(columns_value),
            rows=rows,
            row_count=int(record["row_count"]),
            source_truncated=bool(record["source_truncated"]),
        )

    def create_backup_record(
        self,
        *,
        project_id: str,
        database_resource_id: str,
        resource_version: str,
        source_database_name: str,
        label: str | None,
        file_name: str,
    ) -> StoredBackup:
        backup_id = f"data_backup_{uuid4().hex}"
        started_at = _now()
        with self._connect() as connection, connection:
            cursor = connection.execute(
                """
                INSERT INTO backups (
                    id, project_id, database_resource_id, resource_version,
                    label, backup_type, status, file_name,
                    source_database_name, started_at
                )
                SELECT ?, ?, d.id, ?, ?, 'sqlite_online_backup', 'running', ?,
                       ?, ?
                 FROM database_resources d
                  JOIN connection_profiles p ON p.id = d.connection_profile_id
                 WHERE d.id = ? AND p.project_id = ?
                   AND (p.connection_generation || ':' || d.resource_generation) = ?
                """,
                (
                    backup_id,
                    project_id,
                    resource_version,
                    _clean_optional(label),
                    file_name,
                    source_database_name,
                    started_at,
                    database_resource_id,
                    project_id,
                    resource_version,
                ),
            )
            if cursor.rowcount != 1:
                raise KeyError("Database resource is unavailable in this Project")
            row = connection.execute(
                "SELECT * FROM backups WHERE id = ?", (backup_id,)
            ).fetchone()
        if row is None:
            raise RuntimeError("Backup record was not persisted")
        return self._backup(row)

    def complete_backup_record(
        self,
        backup_id: str,
        *,
        file_size_bytes: int,
        checksum_sha256: str,
    ) -> StoredBackup:
        completed_at = _now()
        with self._connect() as connection, connection:
            cursor = connection.execute(
                """
                UPDATE backups
                   SET status = 'success', file_size_bytes = ?,
                       checksum_sha256 = ?, completed_at = ?
                 WHERE id = ? AND status = 'running'
                """,
                (file_size_bytes, checksum_sha256, completed_at, backup_id),
            )
            if cursor.rowcount != 1:
                raise RuntimeError("Backup record is not running")
            row = connection.execute(
                "SELECT * FROM backups WHERE id = ?", (backup_id,)
            ).fetchone()
        if row is None:
            raise RuntimeError("Backup record is unavailable")
        return self._backup(row)

    def fail_backup_record(self, backup_id: str) -> None:
        with self._connect() as connection, connection:
            connection.execute(
                """
                UPDATE backups
                   SET status = 'failed', completed_at = ?
                 WHERE id = ? AND status = 'running'
                """,
                (_now(), backup_id),
            )

    def list_backups(
        self,
        project_id: str,
        database_id: str | None = None,
    ) -> tuple[BackupRecord, ...]:
        query = "SELECT * FROM backups WHERE project_id = ?"
        parameters: list[Any] = [project_id]
        if database_id is not None:
            query += " AND database_resource_id = ?"
            parameters.append(database_id)
        query += " ORDER BY started_at DESC, id DESC"
        with self._connect() as connection:
            rows = connection.execute(query, tuple(parameters)).fetchall()
        return tuple(self._backup(row).record for row in rows)

    def get_backup(self, project_id: str, backup_id: str) -> StoredBackup | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM backups WHERE id = ? AND project_id = ?",
                (backup_id, project_id),
            ).fetchone()
        return self._backup(row) if row is not None else None

    def commit_sqlite_restore(
        self,
        *,
        project_id: str,
        backup_id: str,
        database_resource_id: str,
        expected_resource_version: str,
        source_database_name: str,
        target_database_name: str,
        validated_table_count: int,
    ) -> dict[str, Any]:
        restore_id = f"data_restore_{uuid4().hex}"
        completed_at = _now()
        with self._connect() as connection, connection:
            row = connection.execute(
                """
                SELECT d.resource_generation, p.connection_generation
                  FROM database_resources d
                  JOIN connection_profiles p ON p.id = d.connection_profile_id
                 WHERE d.id = ? AND p.project_id = ? AND p.provider = 'sqlite'
                """,
                (database_resource_id, project_id),
            ).fetchone()
            if row is None:
                raise KeyError("SQLite database resource is unavailable")
            current_version = _scope_version(
                int(row["connection_generation"]),
                int(row["resource_generation"]),
            )
            if current_version != expected_resource_version:
                raise ValueError("Database resource version changed before restore cutover")
            new_generation = int(row["resource_generation"]) + 1
            committed_version = _scope_version(
                int(row["connection_generation"]),
                new_generation,
            )
            cursor = connection.execute(
                """
                UPDATE database_resources
                   SET database_name = ?, resource_generation = ?,
                       catalog_revision = 0, catalog_refreshed_at = NULL,
                       catalog_source_version = NULL,
                       updated_at = ?
                 WHERE id = ? AND resource_generation = ?
                   AND connection_profile_id IN (
                       SELECT id FROM connection_profiles
                        WHERE project_id = ? AND provider = 'sqlite'
                          AND connection_generation = ?
                   )
                """,
                (
                    target_database_name,
                    new_generation,
                    completed_at,
                    database_resource_id,
                    int(row["resource_generation"]),
                    project_id,
                    int(row["connection_generation"]),
                ),
            )
            if cursor.rowcount != 1:
                raise ValueError("Database resource version changed before restore cutover")
            connection.execute("DELETE FROM catalog_tables WHERE database_resource_id = ?", (database_resource_id,))
            connection.execute(
                """
                INSERT INTO restore_operations (
                    id, backup_id, database_resource_id, status,
                    source_database_name, target_database_name,
                    previous_resource_version, committed_resource_version,
                    validated_table_count, completed_at
                ) VALUES (?, ?, ?, 'success', ?, ?, ?, ?, ?, ?)
                """,
                (
                    restore_id,
                    backup_id,
                    database_resource_id,
                    source_database_name,
                    target_database_name,
                    current_version,
                    committed_version,
                    validated_table_count,
                    completed_at,
                ),
            )
        return {
            "id": restore_id,
            "committed_resource_version": committed_version,
            "completed_at": completed_at,
        }

    def list_profile_groups(self, project_id: str) -> tuple[ProfileWithDatabases, ...]:
        return tuple(
            ProfileWithDatabases(
                profile=profile,
                databases=self.list_databases(profile.id),
            )
            for profile in self.list_profiles(project_id)
        )

    def create_profile(
        self,
        *,
        project_id: str,
        name: str,
        provider: str,
        host: str | None,
        port: int | None,
        username: str | None,
        password_credential_ref: str | None,
        is_read_only: bool,
        environment: str,
        ssh_enabled: bool,
        ssh_host: str | None,
        ssh_port: int | None,
        ssh_username: str | None,
        ssh_password_credential_ref: str | None,
        ssh_pkey_path: str | None,
        ssh_key_passphrase_credential_ref: str | None,
        ssl_enabled: bool,
        ssl_ca_path: str | None,
        ssl_cert_path: str | None,
        ssl_key_path: str | None,
        ssl_verify_identity: bool,
        initial_database_name: str | None = None,
        initial_database_display_name: str | None = None,
    ) -> ProfileWithDatabases:
        connection_values = _validated_profile_values(
            provider=provider,
            host=host,
            port=port,
            username=username,
            password_credential_ref=password_credential_ref,
            ssh_enabled=ssh_enabled,
            ssh_host=ssh_host,
            ssh_port=ssh_port,
            ssh_username=ssh_username,
            ssh_password_credential_ref=ssh_password_credential_ref,
            ssh_pkey_path=ssh_pkey_path,
            ssh_key_passphrase_credential_ref=ssh_key_passphrase_credential_ref,
            ssl_enabled=ssl_enabled,
            ssl_ca_path=ssl_ca_path,
            ssl_cert_path=ssl_cert_path,
            ssl_key_path=ssl_key_path,
            ssl_verify_identity=ssl_verify_identity,
        )
        profile_id = str(uuid4())
        database_id = str(uuid4()) if initial_database_name else None
        now = _now()
        try:
            with self._connect() as sqlite_connection, sqlite_connection:
                sqlite_connection.execute(
                    """
                    INSERT INTO connection_profiles (
                        id, project_id, name, provider, host, port, username,
                        password_credential_ref, is_read_only, environment,
                        ssh_enabled, ssh_host, ssh_port, ssh_username,
                        ssh_password_credential_ref, ssh_pkey_path,
                        ssh_key_passphrase_credential_ref, ssl_enabled, ssl_ca_path,
                        ssl_cert_path, ssl_key_path, ssl_verify_identity,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        profile_id, project_id, name.strip(), provider,
                        connection_values["host"], connection_values["port"], connection_values["username"],
                        connection_values["password_credential_ref"], int(is_read_only), environment,
                        int(bool(connection_values["ssh_enabled"])), connection_values["ssh_host"],
                        connection_values["ssh_port"], connection_values["ssh_username"],
                        connection_values["ssh_password_credential_ref"], connection_values["ssh_pkey_path"],
                        connection_values["ssh_key_passphrase_credential_ref"],
                        int(bool(connection_values["ssl_enabled"])), connection_values["ssl_ca_path"],
                        connection_values["ssl_cert_path"], connection_values["ssl_key_path"],
                        int(bool(connection_values["ssl_verify_identity"])), now, now,
                    ),
                )
                if database_id is not None and initial_database_name is not None:
                    sqlite_connection.execute(
                        """
                        INSERT INTO database_resources (
                            id, connection_profile_id, database_name, display_name,
                            created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (
                            database_id,
                            profile_id,
                            initial_database_name,
                            initial_database_display_name or initial_database_name,
                            now,
                            now,
                        ),
                    )
        except sqlite3.IntegrityError as exc:
            raise ValueError("Connection profile or initial database already exists") from exc
        profile = self.get_profile(profile_id)
        if profile is None:
            raise RuntimeError("Created connection profile could not be reloaded")
        return ProfileWithDatabases(profile=profile, databases=self.list_databases(profile_id))

    def update_profile(
        self,
        *,
        project_id: str,
        profile_id: str,
        expected_generation: int,
        name: str,
        host: str | None,
        port: int | None,
        username: str | None,
        password_credential_ref: str | None,
        is_read_only: bool,
        environment: str,
        ssh_enabled: bool,
        ssh_host: str | None,
        ssh_port: int | None,
        ssh_username: str | None,
        ssh_password_credential_ref: str | None,
        ssh_pkey_path: str | None,
        ssh_key_passphrase_credential_ref: str | None,
        ssl_enabled: bool,
        ssl_ca_path: str | None,
        ssl_cert_path: str | None,
        ssl_key_path: str | None,
        ssl_verify_identity: bool,
    ) -> ProfileWithDatabases:
        current = self.get_profile(profile_id)
        if current is None or current.project_id != project_id:
            raise ValueError("Connection profile is unavailable in this project")
        connection_values = _validated_profile_values(
            provider=current.provider,
            host=host,
            port=port,
            username=username,
            password_credential_ref=password_credential_ref,
            ssh_enabled=ssh_enabled,
            ssh_host=ssh_host,
            ssh_port=ssh_port,
            ssh_username=ssh_username,
            ssh_password_credential_ref=ssh_password_credential_ref,
            ssh_pkey_path=ssh_pkey_path,
            ssh_key_passphrase_credential_ref=ssh_key_passphrase_credential_ref,
            ssl_enabled=ssl_enabled,
            ssl_ca_path=ssl_ca_path,
            ssl_cert_path=ssl_cert_path,
            ssl_key_path=ssl_key_path,
            ssl_verify_identity=ssl_verify_identity,
        )
        with self._connect() as sqlite_connection, sqlite_connection:
            cursor = sqlite_connection.execute(
                """
                UPDATE connection_profiles
                   SET name = ?, host = ?, port = ?, username = ?,
                       password_credential_ref = ?, is_read_only = ?, environment = ?,
                       ssh_enabled = ?, ssh_host = ?, ssh_port = ?, ssh_username = ?,
                       ssh_password_credential_ref = ?, ssh_pkey_path = ?,
                       ssh_key_passphrase_credential_ref = ?, ssl_enabled = ?,
                       ssl_ca_path = ?, ssl_cert_path = ?, ssl_key_path = ?,
                       ssl_verify_identity = ?,
                       connection_generation = connection_generation + 1,
                       updated_at = ?
                 WHERE id = ? AND project_id = ? AND connection_generation = ?
                """,
                (
                    name.strip(), connection_values["host"], connection_values["port"],
                    connection_values["username"], connection_values["password_credential_ref"],
                    int(is_read_only), environment, int(bool(connection_values["ssh_enabled"])),
                    connection_values["ssh_host"], connection_values["ssh_port"],
                    connection_values["ssh_username"], connection_values["ssh_password_credential_ref"],
                    connection_values["ssh_pkey_path"], connection_values["ssh_key_passphrase_credential_ref"],
                    int(bool(connection_values["ssl_enabled"])), connection_values["ssl_ca_path"],
                    connection_values["ssl_cert_path"], connection_values["ssl_key_path"],
                    int(bool(connection_values["ssl_verify_identity"])),
                    _now(), profile_id, project_id,
                    expected_generation,
                ),
            )
            if cursor.rowcount == 1:
                sqlite_connection.execute(
                    """UPDATE database_resources SET catalog_revision = 0,
                              catalog_refreshed_at = NULL, catalog_source_version = NULL
                         WHERE connection_profile_id = ?""", (profile_id,),
                )
                sqlite_connection.execute(
                    """DELETE FROM catalog_tables WHERE database_resource_id IN
                       (SELECT id FROM database_resources WHERE connection_profile_id = ?)""", (profile_id,),
                )
        if cursor.rowcount != 1:
            raise ValueError("Connection profile generation is stale or profile is unavailable")
        profile = self.get_profile(profile_id)
        if profile is None:
            raise RuntimeError("Updated connection profile could not be reloaded")
        return ProfileWithDatabases(profile=profile, databases=self.list_databases(profile_id))

    def add_database(
        self,
        *,
        project_id: str,
        profile_id: str,
        database_name: str,
        display_name: str | None,
    ) -> DatabaseResource:
        profile = self.get_profile(profile_id)
        if profile is None or profile.project_id != project_id:
            raise KeyError("Connection profile is unavailable in this project")
        database_id = str(uuid4())
        now = _now()
        try:
            with self._connect() as connection, connection:
                connection.execute(
                    """
                    INSERT INTO database_resources (
                        id, connection_profile_id, database_name, display_name,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (database_id, profile_id, database_name, display_name or database_name, now, now),
                )
        except sqlite3.IntegrityError as exc:
            raise ValueError("Database already exists on this connection profile") from exc
        database = self.get_database(database_id)
        if database is None:
            raise RuntimeError("Created database resource could not be reloaded")
        return database

    def update_database(
        self,
        *,
        project_id: str,
        database_id: str,
        expected_generation: int,
        database_name: str,
        display_name: str,
    ) -> DatabaseResource:
        with self._connect() as connection, connection:
            cursor = connection.execute(
                """
                UPDATE database_resources
                   SET database_name = ?, display_name = ?,
                       resource_generation = resource_generation + 1,
                       catalog_revision = 0, catalog_refreshed_at = NULL, catalog_source_version = NULL,
                       updated_at = ?
                 WHERE id = ? AND resource_generation = ?
                   AND connection_profile_id IN (
                       SELECT id FROM connection_profiles WHERE project_id = ?
                   )
                """,
                (
                    database_name.strip(), display_name.strip(), _now(), database_id,
                    expected_generation, project_id,
                ),
            )
            if cursor.rowcount == 1:
                connection.execute("DELETE FROM catalog_tables WHERE database_resource_id = ?", (database_id,))
        if cursor.rowcount != 1:
            raise ValueError("Database resource generation is stale or resource is unavailable")
        database = self.get_database(database_id)
        if database is None:
            raise RuntimeError("Updated database resource could not be reloaded")
        return database

    def delete_database(self, project_id: str, database_id: str) -> bool:
        with self._connect() as connection, connection:
            cursor = connection.execute(
                """
                DELETE FROM database_resources
                 WHERE id = ? AND connection_profile_id IN (
                    SELECT id FROM connection_profiles WHERE project_id = ?
                 )
                """,
                (database_id, project_id),
            )
        return cursor.rowcount == 1

    def delete_profile(self, project_id: str, profile_id: str) -> bool:
        with self._connect() as connection, connection:
            cursor = connection.execute(
                "DELETE FROM connection_profiles WHERE id = ? AND project_id = ?",
                (profile_id, project_id),
            )
        return cursor.rowcount == 1

    def owns_credential_references(self, credential_refs: frozenset[str]) -> bool:
        """Return whether durable Data state owns every supplied opaque ref."""

        if not credential_refs:
            return False
        placeholders = ", ".join("?" for _ in credential_refs)
        parameters = tuple(sorted(credential_refs))
        with self._connect() as connection:
            rows = connection.execute(
                f"""
                SELECT password_credential_ref,
                       ssh_password_credential_ref,
                       ssh_key_passphrase_credential_ref
                  FROM connection_profiles
                 WHERE password_credential_ref IN ({placeholders})
                    OR ssh_password_credential_ref IN ({placeholders})
                    OR ssh_key_passphrase_credential_ref IN ({placeholders})
                """,
                parameters * 3,
            ).fetchall()
        owned = {
            str(value)
            for row in rows
            for value in row
            if value is not None and str(value) in credential_refs
        }
        return owned == credential_refs

    def list_resources(self, project_id: str) -> tuple[ProjectResourceDescriptor, ...]:
        descriptors: list[ProjectResourceDescriptor] = []
        for group in self.list_profile_groups(project_id):
            for database in group.databases:
                if database.status != "active" or group.profile.status != "active":
                    continue
                descriptors.append(
                    ProjectResourceDescriptor(
                        kind=DATABASE_RESOURCE_KIND,
                        id=database.id,
                        version=_scope_version(
                            group.profile.connection_generation,
                            database.resource_generation,
                        ),
                        name=database.display_name,
                    )
                )
        return tuple(descriptors)

    def resolve(self, ref: ResourceScopeRef):
        if ref.kind != DATABASE_RESOURCE_KIND:
            raise KeyError(f"Unexpected resource kind: {ref.kind}")
        workbook = self.get_file_dataset(ref.id)
        if workbook is not None:
            if ref.version != workbook.scope_version:
                raise ValueError("Workbook resource version does not match its frozen scope")
            self._check_dataset_scope(workbook)
            return workbook
        database = self.get_database(str(ref.id))
        if database is None:
            raise ValueError(f"Database resource '{ref.id}' does not exist")
        profile = self.get_profile(database.connection_profile_id)
        if profile is None:
            raise ValueError(f"Connection profile for database '{ref.id}' does not exist")
        version = _scope_version(profile.connection_generation, database.resource_generation)
        if str(ref.version or "") != version:
            raise ValueError(f"Database resource '{ref.id}' version does not match authorized scope")
        return DatabaseHandle(profile=profile, database=database, scope_version=version)

    @property
    def file_dataset_root(self) -> Path:
        root = self.database_path.parent / "workbooks"
        if root.is_symlink() or root.is_junction():
            raise ValueError("Dataset storage is outside the Data owner directory")
        return root

    def get_file_dataset(self, dataset_id: str) -> FileDatasetHandle | None:
        with self._connect() as db:
            row = db.execute("SELECT handle_json FROM file_datasets WHERE id = ?", (dataset_id,)).fetchone()
        if row is None:
            return None
        handle = FileDatasetHandle.model_validate_json(row[0])
        if (handle.id != dataset_id or not _FILE_DATASET_ID.fullmatch(dataset_id)
                or handle.path != self.file_dataset_root / f"{dataset_id}.duckdb"):
            raise ValueError("Dataset storage reference is invalid")
        return handle

    @staticmethod
    def check_file_dataset(handle: FileDatasetHandle) -> None:
        files = [(handle.path, handle.file_sha256)]
        if not isinstance(handle.source, ManagedDatasetSource):
            if handle.source_path is None:
                raise ValueError("Dataset source is unavailable")
            files.append((handle.source_path, handle.source.content_sha256))
        for path, expected in files:
            try:
                regular_file = existing_regular_file(str(path), label="Dataset")
                if path == handle.path and handle.byte_count is not None and regular_file.stat().st_size != handle.byte_count:
                    raise ValueError("Dataset file size has changed")
                with regular_file.open("rb") as stream:
                    digest = file_digest(stream, "sha256").hexdigest()
            except OSError as exc:
                raise ValueError("Dataset source or derived data is unavailable") from exc
            if digest != expected:
                raise ValueError("Dataset source or derived data has changed")

    def _check_dataset_scope(self, handle: FileDatasetHandle, *, publishing: bool = False) -> None:
        # Check *every* parent even when a captured SQL result wraps a job.
        edges = 0
        checked: dict[str, int] = {}

        def visit(handle: FileDatasetHandle, depth: int) -> None:
            nonlocal edges
            edges += 1
            if depth >= 8 or edges > 32:
                raise ValueError("Dataset provenance exceeds the allowed budget")
            if checked.get(handle.id, -1) >= depth:
                return
            checked[handle.id] = depth
            if depth or not publishing:
                self.check_file_dataset(handle)
            source = handle.source
            if isinstance(source, (ComputeBundleSource, FlowPythonSource, PythonExchangeSource, ParquetExchangeSource)):
                version = source.output_version(handle.project_id, handle.session_id)
                if (handle.scope_version != version or handle.id != "dataset_" + version[:32]
                        or (not isinstance(source, ParquetExchangeSource) and (
                            not handle.compute_program
                            or sha256(handle.compute_program.encode()).hexdigest() != source.program_sha256))
                        or len({item.resource.id for item in source.inputs}) != len(source.inputs)
                        or len({item.alias for item in source.inputs}) != len(source.inputs)):
                    raise ValueError("Computed dataset provenance is invalid")
                for item in source.inputs:
                    parent = self.get_file_dataset(item.resource.id)
                    if (item.resource.kind != DATABASE_RESOURCE_KIND or parent is None
                            or parent.project_id != handle.project_id or parent.session_id != handle.session_id
                            or parent.scope_version != item.resource.version
                            or parent.file_sha256 != item.input_sha256 or parent.row_count != item.input_rows):
                        raise ValueError("Computation input is unavailable or changed")
                    visit(parent, depth + 1)
                return
            if not isinstance(source, ManagedDatasetSource):
                return
            if source.resource.kind != DATABASE_RESOURCE_KIND:
                raise ValueError("Dataset source kind is invalid")
            parent = self.get_file_dataset(source.resource.id)
            if isinstance(source, ComputeResultSource):
                if parent is None or parent.source != source.computation:
                    raise ValueError("Computation origin has changed")
            if isinstance(source, ReconciledDatasetSource):
                version = source.output_version(handle.project_id, handle.session_id)
                if (handle.scope_version != version or handle.id != "dataset_" + version[:32]
                        or parent is None or not isinstance(parent.source, ResultDatasetSource)
                        or parent.file_sha256 != source.input_sha256 or parent.row_count != source.input_rows
                        or parent.source.sql_artifact_id != source.sql_artifact_id
                        or parent.source.result_artifact_id != source.result_artifact_id
                        or parent.source.query_fingerprint != source.query_fingerprint):
                    raise ValueError("Reconciled dataset provenance is invalid")
            if parent is None:
                database = self.resolve_project_database(handle.project_id, source.resource.id)
                if (database.scope_version != source.resource.version
                        or database.profile.status != "active" or database.database.status != "active"):
                    raise ValueError("Dataset source generation has changed")
                return
            if (parent.session_id != handle.session_id or parent.project_id != handle.project_id
                    or parent.scope_version != source.resource.version):
                raise ValueError("Dataset source is outside its authorized scope")
            visit(parent, depth + 1)

        visit(handle, 0)

    def publish_file_dataset(self, handle: FileDatasetHandle, temporary: Path) -> FileDatasetHandle:
        """Publish the closed file under the owner's existing SQLite write boundary."""
        root = self.file_dataset_root
        if (not _FILE_DATASET_ID.fullmatch(handle.id) or handle.path != root / f"{handle.id}.duckdb"
                or temporary.parent != root or temporary.is_symlink()):
            raise ValueError("Dataset publication is outside owner storage")
        if isinstance(handle.source, ReconciledDatasetSource):
            self._check_dataset_scope(handle, publishing=True)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if isinstance(handle.source, (ComputeBundleSource, ComputeResultSource, FlowPythonSource, PythonExchangeSource, ParquetExchangeSource)):
                # Hold the writer fence across final generation and digest checks.
                self._check_dataset_scope(handle, publishing=True)
            if db.execute("SELECT 1 FROM retired_dataset_sessions WHERE id = ?", (handle.session_id,)).fetchone():
                raise ValueError("Dataset conversation has been retired")
            prior = db.execute("SELECT handle_json FROM file_datasets WHERE id = ?", (handle.id,)).fetchone()
            if prior is not None:
                current = FileDatasetHandle.model_validate_json(prior[0])
                if isinstance(handle.source, ManagedDatasetSource) and (
                    current.scope_version != handle.scope_version or current.project_id != handle.project_id
                    or current.session_id != handle.session_id or current.source != handle.source
                    or current.compute_program != handle.compute_program
                    or current.path != handle.path or current.id != handle.id
                ):
                    raise ValueError("Concurrent dataset publication has inconsistent provenance")
                try:
                    self.check_file_dataset(current)
                except ValueError:
                    if isinstance(current.source, ManagedDatasetSource):
                        raise
                else:
                    temporary.unlink(missing_ok=True)
                    return current
            if isinstance(handle.source, PythonExchangeSource):
                ticket = db.execute(
                    "SELECT status, expires_at, manifest FROM python_exchanges WHERE id = ? AND project_id = ? AND session_id = ?",
                    (handle.source.exchange_id, handle.project_id, handle.session_id),
                ).fetchone()
                if ticket is None or ticket["status"] != "waiting" or ticket["expires_at"] <= time():
                    raise ValueError("Exchange cancelled, expired or consumed")
                proof = json.loads(ticket["manifest"])
                if (proof["packet_sha256"] != handle.source.packet_sha256
                        or proof["program_sha256"] != handle.source.program_sha256
                        or proof["inputs"] != [item.model_dump(mode="json") for item in handle.source.inputs]):
                    raise ValueError("Exchange does not match its frozen inputs")
                db.execute("UPDATE python_exchanges SET status = 'imported' WHERE id = ?", (handle.source.exchange_id,))
            db.execute("INSERT OR REPLACE INTO file_datasets VALUES (?, ?, ?, ?)", (
                handle.id, handle.session_id, handle.project_id, handle.model_dump_json(),
            ))
            temporary.replace(handle.path)
            try:
                db.commit()
            except BaseException:
                # Keep the writer lock while removing this unindexed file so a retry cannot publish over it.
                if prior is None and db.in_transaction:
                    handle.path.unlink(missing_ok=True)
                raise
        return handle

    def session_file_datasets(self, context):
        visible = set(context.resource_refs)
        with self._connect() as db:
            rows = db.execute("SELECT handle_json FROM file_datasets WHERE session_id = ? AND project_id = ?", (context.session_id, context.project_id)).fetchall()
        handles = [FileDatasetHandle.model_validate_json(row[0]) for row in rows]
        authorized: set[ResourceScopeRef] = set(visible)
        remaining = handles
        for _ in range(8):
            pending = []
            for handle in remaining:
                source = handle.source
                if isinstance(source, (ComputeBundleSource, FlowPythonSource, PythonExchangeSource, ParquetExchangeSource)):
                    available = all(item.resource in authorized for item in source.inputs)
                elif isinstance(source, ManagedDatasetSource):
                    available = source.resource in authorized
                    if not available and isinstance(source, ResultDatasetSource):
                        try:
                            database = self.resolve_project_database(context.project_id, source.resource.id)
                        except KeyError:
                            pass
                        else:
                            available = (str(source.resource.version) == database.scope_version
                                         and database.profile.status == "active" and database.database.status == "active")
                else:
                    available = ResourceScopeRef(kind=ATTACHMENT_RESOURCE_KIND, id=source.attachment_id,
                                                 version=source.content_sha256) in visible
                if available:
                    authorized.add(ResourceScopeRef(kind=DATABASE_RESOURCE_KIND, id=handle.id, version=handle.scope_version))
                else:
                    pending.append(handle)
            if len(pending) == len(remaining):
                break
            remaining = pending
        return tuple(ProjectResourceDescriptor(kind=DATABASE_RESOURCE_KIND, id=handle.id, version=handle.scope_version,
                                               name=handle.display_name)
                     for handle in handles if ResourceScopeRef(kind=DATABASE_RESOURCE_KIND, id=handle.id,
                                                              version=handle.scope_version) in authorized)

    def collect_abandoned_snapshots(self) -> None:
        root = self.file_dataset_root
        if not root.is_dir():
            return
        cutoff = time() - 24 * 60 * 60
        with self._connect() as db, db:
            db.execute("BEGIN IMMEDIATE")
            tracked = {row[0] for row in db.execute("SELECT id FROM file_datasets")}
            for path in root.iterdir():
                if _SNAPSHOT_FILE.fullmatch(path.name) is None or path.stem in tracked:
                    continue
                try:
                    if path.lstat().st_mtime < cutoff and not path.is_dir():
                        path.unlink()
                except (FileNotFoundError, PermissionError):
                    continue

    def retire_session(self, session_id: str) -> None:
        with self._connect() as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM published_window_settings WHERE session_id = ?", (session_id,))
            db.execute("DELETE FROM python_exchanges WHERE session_id = ?", (session_id,))
            db.execute("DELETE FROM engineering_runs WHERE session_id = ?", (session_id,))
            db.execute("DELETE FROM analysis_plans WHERE session_id = ?", (session_id,))
            db.execute("INSERT OR IGNORE INTO retired_dataset_sessions VALUES (?)", (session_id,))
            rows = db.execute("SELECT id FROM file_datasets WHERE session_id = ?", (session_id,)).fetchall()
            db.execute("DELETE FROM file_datasets WHERE session_id = ?", (session_id,))
        for row in rows:
            dataset_id = row[0]
            if _FILE_DATASET_ID.fullmatch(dataset_id):
                (self.file_dataset_root / f"{dataset_id}.duckdb").unlink(missing_ok=True)
