from __future__ import annotations

import hashlib
import heapq
import os
import sqlite3
import stat
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path


MAX_WORKSPACE_FILE_BYTES = 1024 * 1024
MAX_WORKSPACE_DIR_ENTRIES = 600
MAX_WORKSPACE_DIR_SCAN_ENTRIES = 10_000
MAX_GREP_FILES = 2_000
MAX_GREP_BYTES = 8 * 1024 * 1024
_SKIPPED_DIR_NAMES = frozenset({
    ".git", "node_modules", ".venv", "venv", "__pycache__", "target",
    "dist", "build", ".next", ".pytest_cache", ".mypy_cache", ".ruff_cache",
})
class WorkspaceError(ValueError):
    """Workspace failure with a public message that excludes raw OS errors."""


class WorkspaceConflict(WorkspaceError):
    """A fixed, safe precondition failure; no mutation was committed."""


class WorkspaceBindingChanged(WorkspaceError):
    """The operation's frozen folder binding is no longer current."""


@dataclass(frozen=True, slots=True)
class WorkspaceEntry:
    name: str
    relative_path: str
    is_dir: bool


@dataclass(frozen=True, slots=True)
class WorkspaceDirectory:
    entries: tuple[WorkspaceEntry, ...]
    truncated: bool


@dataclass(frozen=True, slots=True)
class WorkspaceFile:
    relative_path: str
    content: str
    size_bytes: int
    sha256: str
    truncated: bool


@dataclass(frozen=True, slots=True)
class WorkspaceGrepMatch:
    relative_path: str
    line_number: int
    line: str


@dataclass(frozen=True, slots=True)
class WorkspaceGrepResult:
    matches: tuple[WorkspaceGrepMatch, ...]
    scanned_files: int
    truncated: bool


class WorkspaceService:
    def __init__(
        self,
        root: str | Path,
        *,
        mutation_database: Path,
        check_binding: Callable[[sqlite3.Connection], None] | None = None,
    ) -> None:
        self._mutation_database = mutation_database
        self._check_binding = check_binding
        try:
            self.root = Path(root).expanduser().resolve(strict=True)
        except OSError as exc:
            raise WorkspaceError("Workspace root is unavailable") from exc
        if not self.root.is_dir():
            raise WorkspaceError("Workspace root is not a directory")

    @property
    def root_digest(self) -> str:
        return hashlib.sha256(str(self.root).encode("utf-8")).hexdigest()[:16]

    @staticmethod
    def normalize(relative_path: str) -> str:
        value = str(relative_path or "").strip().replace("\\", "/")
        if not value:
            return "."
        if value.startswith("/") or (len(value) > 1 and value[1] == ":"):
            raise WorkspaceError(
                "Use a path relative to the bound project, such as src/main.py. "
                "Use . or an empty directory path for the project root."
            )
        if "\0" in value:
            raise WorkspaceError("Workspace paths cannot contain a NUL character.")
        parts: list[str] = []
        for part in value.split("/"):
            if part in {"", "."}:
                continue
            if part == "..":
                raise WorkspaceError("Workspace paths must not contain '..'. Search from . to locate the target.")
            parts.append(part)
        return "/".join(parts) if parts else "."

    def resolve(self, relative_path: str) -> Path:
        return self._resolve_inside(self.root / self.normalize(relative_path))

    def _resolve_inside(self, path: Path) -> Path:
        try:
            candidate = path.resolve(strict=False)
        except (OSError, RuntimeError, ValueError) as exc:
            raise WorkspaceError("The project path could not be resolved. Search from . to locate the target.") from exc
        if not candidate.is_relative_to(self.root):
            raise WorkspaceError("The path resolves outside the bound project. Use a path found inside the project.")
        return candidate

    def _entry_path(self, relative_path: str) -> Path:
        """Authorize the parent without replacing the final directory entry."""
        normalized = self.normalize(relative_path)
        if normalized == ".":
            return self.root
        entry = self.root / normalized
        return self._resolve_inside(entry.parent) / entry.name

    @contextmanager
    def _mutation(self) -> Iterator[None]:
        # Tool workers and Dock operations share this owner's existing SQLite
        # file. Its write lock covers hash validation through file replacement,
        # including separate processes; no lock state is stored in the project.
        connection = sqlite3.connect(self._mutation_database, timeout=5.0)
        try:
            try:
                connection.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as exc:
                raise WorkspaceError("Workspace is busy; retry the operation") from exc
            if self._check_binding is not None:
                self._check_binding(connection)
            yield
        finally:
            connection.rollback()
            connection.close()

    def _resolve_directory(self, relative_path: str) -> Path:
        directory = self.resolve(relative_path)
        if not directory.is_dir():
            raise WorkspaceError(
                "The path must name an existing directory inside the bound project. "
                "Use . or leave the directory path empty for the project root."
            )
        return directory

    def list_directory(self, relative_path: str = "", *, paged: bool = False) -> WorkspaceDirectory:
        directory = self._resolve_directory(relative_path)
        parent = self.normalize(relative_path)
        scanned = 0
        incomplete = False
        candidates: list[WorkspaceEntry] = []
        try:
            with os.scandir(directory) as iterator:
                for item in iterator:
                    scanned += 1
                    if scanned > MAX_WORKSPACE_DIR_SCAN_ENTRIES:
                        break
                    try:
                        is_dir = item.is_dir(follow_symlinks=False) or (
                            item.is_symlink() and Path(item.path).resolve(strict=True).is_dir()
                        )
                    except (OSError, RuntimeError):
                        incomplete = True
                        continue
                    if is_dir and item.name in _SKIPPED_DIR_NAMES:
                        continue
                    child = item.name if parent == "." else f"{parent}/{item.name}"
                    candidates.append(WorkspaceEntry(item.name, child, is_dir))
        except OSError as exc:
            raise WorkspaceError("The project directory could not be read. Check its availability and permissions.") from exc
        entries = heapq.nsmallest(
            MAX_WORKSPACE_DIR_SCAN_ENTRIES if paged else MAX_WORKSPACE_DIR_ENTRIES,
            candidates,
            key=lambda entry: (not entry.is_dir, entry.name.casefold()),
        )
        return WorkspaceDirectory(
            entries=tuple(entries),
            truncated=(
                incomplete
                or scanned > MAX_WORKSPACE_DIR_SCAN_ENTRIES
                or len(candidates) > len(entries)
            ),
        )

    def read_text_file(self, relative_path: str) -> WorkspaceFile:
        path = self.resolve(relative_path)
        if not path.is_file():
            raise WorkspaceError("The path must name an existing project file. Search from . and reuse a returned file path.")
        try:
            size = path.stat().st_size
            if size > MAX_WORKSPACE_FILE_BYTES:
                raise WorkspaceError("Workspace file exceeds the 1 MiB read limit")
            with path.open("rb") as stream:
                data = stream.read(MAX_WORKSPACE_FILE_BYTES + 1)
            if len(data) > MAX_WORKSPACE_FILE_BYTES:
                raise WorkspaceError("Workspace file exceeds the 1 MiB read limit")
        except WorkspaceError:
            raise
        except OSError as exc:
            raise WorkspaceError("Workspace file cannot be read") from exc
        if any(byte == 0 for byte in data[:8192]):
            raise WorkspaceError("Workspace binary file cannot be read as text")
        try:
            content = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise WorkspaceError("Workspace file is not UTF-8 text") from exc
        return WorkspaceFile(
            relative_path=self.normalize(relative_path),
            content=content,
            size_bytes=len(data),
            sha256=hashlib.sha256(data).hexdigest(),
            truncated=False,
        )

    def search_files(self, query: str, *, path_prefix: str = "", limit: int = 20,
                     recursive: bool = False) -> WorkspaceDirectory:
        if limit < 1:
            raise WorkspaceError("Invalid workspace search limit")
        limit = min(limit, MAX_WORKSPACE_DIR_SCAN_ENTRIES)
        directory = (
            self._scan_tree(self._resolve_directory(path_prefix))
            if query or recursive else self.list_directory(path_prefix, paged=True)
        )
        needle = query.casefold()
        matches = heapq.nsmallest(
            limit + 1,
            (entry for entry in directory.entries if not needle or needle in entry.relative_path.casefold()),
            key=lambda entry: (not entry.is_dir, entry.relative_path.casefold(), entry.relative_path),
        )
        return WorkspaceDirectory(tuple(matches[:limit]), directory.truncated or len(matches) > limit)

    @contextmanager
    def analytical_file(self, name: str, *, preview: bool = False):
        """Bind a read to one open file, without locking SQLite during a scan."""
        extensions = (".parquet", ".arrow", ".ipc")
        if preview:
            extensions += (".xlsx", ".csv", ".tsv")
        if (not name.lower().endswith(extensions)
                or self.normalize(name) != name or any(c in name for c in ("\\", ":", "\0"))
                or any(Path(part).is_reserved() or part.endswith((" ", ".")) for part in name.split("/"))
                or self._check_binding is None):
            raise WorkspaceError("Invalid analytical file.")
        path = self.root / name
        with self._mutation():
            if path.parent.resolve(strict=True) != path.parent:
                raise WorkspaceError("Select an ordinary project directory.")
            before = path.lstat()
            if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or path.resolve(strict=True) != path:
                raise WorkspaceError("Select a regular project file.")
            source = path.open("rb")
        with source:
            actual = os.fstat(source.fileno())
            if not os.path.samestat(before, actual) or actual.st_nlink != 1:
                raise WorkspaceError("The project file changed.")
            identity = (actual.st_dev, actual.st_ino, actual.st_size, actual.st_mtime_ns)
            yield source, hashlib.sha256(str(identity).encode()).hexdigest()
            with self._mutation():
                after = path.lstat()
                if (after.st_nlink != 1 or path.resolve(strict=True) != path or
                        identity != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)):
                    raise WorkspaceError("The project file changed during the scan.")

    @contextmanager
    def exchange_file(self, name: str, *, export: bool):
        """Open one Parquet file directly under the live binding. Never replace user files."""
        if (not name.endswith(".parquet") or any(ch in name for ch in ("/", "\\", ":", "\0"))
                or Path(name).is_reserved() or self._check_binding is None):
            raise WorkspaceError("Invalid exchange filename or binding.")
        with self._mutation():
            if self.root.resolve(strict=True) != self.root:
                raise WorkspaceError("The workspace root changed.")
            path = self.root / name
            if export:
                # Publish only a complete file. link() fails if the destination
                # appeared during the copy, including a dangling symlink.
                output = tempfile.NamedTemporaryFile(dir=self.root, delete=False)
                temporary = Path(output.name)
                try:
                    with output:
                        yield output
                        output.flush()
                        written = os.fstat(output.fileno())
                    current = temporary.lstat()
                    if (not os.path.samestat(written, current) or current.st_nlink != 1
                            or current.st_size != written.st_size):
                        raise WorkspaceError("The project file changed during export.")
                    os.link(temporary, path)
                finally:
                    temporary.unlink(missing_ok=True)
                return
            before = path.lstat()
            if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or path.resolve(strict=True) != path:
                raise WorkspaceError("Select a regular project file.")
            with path.open("rb") as source:
                actual = os.fstat(source.fileno())
                if not os.path.samestat(before, actual) or actual.st_nlink != 1:
                    raise WorkspaceError("The project file changed.")
                yield source
                after = path.lstat()
                if (not os.path.samestat(actual, after) or after.st_nlink != 1
                        or (actual.st_size, actual.st_mtime_ns) != (after.st_size, after.st_mtime_ns)):
                    raise WorkspaceError("The project file changed during import.")

    def write_text_file(
        self,
        relative_path: str,
        content: str,
        *,
        expected_sha256: str | None = None,
    ) -> WorkspaceFile:
        data = content.encode("utf-8")
        if len(data) > MAX_WORKSPACE_FILE_BYTES:
            raise WorkspaceError("Write exceeds the 1 MiB file limit")
        with self._mutation():
            path = self.resolve(relative_path)
            if path == self.root or (path.exists() and path.is_dir()):
                raise WorkspaceError("Target path is a directory")
            if expected_sha256 is None and path.exists():
                raise WorkspaceConflict("覆盖已有文件前必须先读取并提供当前 sha256。")
            if expected_sha256 is not None and not path.exists():
                raise WorkspaceConflict("原文件已不存在，本次修改未执行。请重新确认目标。")
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary_path: Path | None = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode="wb", dir=path.parent, prefix=f".{path.name}.",
                    suffix=".tmp", delete=False,
                ) as stream:
                    temporary_path = Path(stream.name)
                    stream.write(data)
                    stream.flush()
                    os.fsync(stream.fileno())
                if expected_sha256 is not None:
                    # An external editor does not hold our SQLite writer lock.
                    # Validate after staging, immediately before publication.
                    current = self.read_text_file(relative_path)
                    if current.sha256 != expected_sha256:
                        raise WorkspaceConflict("文件已变更，本次修改未执行。请保留当前内容，等待新的修改指令。")
                    os.replace(temporary_path, path)
                elif os.name == "nt":
                    # Windows rename refuses an existing destination, including
                    # one created by an external editor after our preflight.
                    os.rename(temporary_path, path)
                else:
                    # Publish the staged file without replacement on POSIX.
                    os.link(temporary_path, path)
            except FileExistsError as exc:
                raise WorkspaceConflict("目标文件已存在，本次创建未执行。请保留现有内容。") from exc
            except OSError as exc:
                raise WorkspaceError("Workspace file cannot be written") from exc
            finally:
                if temporary_path is not None:
                    temporary_path.unlink(missing_ok=True)
            return WorkspaceFile(
                relative_path=self.normalize(relative_path),
                content=content,
                size_bytes=len(data),
                sha256=hashlib.sha256(data).hexdigest(),
                truncated=False,
            )

    def delete_path(self, relative_path: str) -> None:
        with self._mutation():
            path = self._entry_path(relative_path)
            if path == self.root:
                raise WorkspaceError("Refusing to delete the workspace root")
            if not os.path.lexists(path):
                raise WorkspaceError("Workspace path does not exist")
            try:
                if path.is_junction() or (path.is_dir() and not path.is_symlink()):
                    path.rmdir()
                else:
                    path.unlink()
            except OSError as exc:
                raise WorkspaceError("Only files and empty directories can be deleted") from exc

    def move_path(self, source_path: str, destination_path: str) -> None:
        with self._mutation():
            source = self._entry_path(source_path)
            destination = self._entry_path(destination_path)
            if source == self.root or destination == self.root:
                raise WorkspaceError("Refusing to move the workspace root")
            if not os.path.lexists(source):
                raise WorkspaceError("Source path does not exist")
            if os.path.lexists(destination):
                raise WorkspaceConflict("目标路径已存在，本次移动未执行。")
            if destination.is_relative_to(source):
                raise WorkspaceError("A path cannot be moved inside itself.")
            try:
                destination.parent.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise WorkspaceError("The destination parent is not an available directory.") from exc
            try:
                source.rename(destination)
            except FileExistsError as exc:
                raise WorkspaceConflict("目标路径已存在，本次移动未执行。") from exc
            except OSError as exc:
                raise WorkspaceError("Workspace path cannot be moved") from exc

    def grep_text_files(
        self,
        query: str,
        *,
        path_prefix: str = "",
        limit: int = 50,
    ) -> WorkspaceGrepResult:
        if not query:
            raise WorkspaceError("Search query must not be empty")
        start = self.resolve(path_prefix)
        if start.is_file():
            directory = None
        elif start.is_dir():
            directory = self._scan_tree(start)
        else:
            raise WorkspaceError("The search scope must be an existing project file or directory. Use . to search the project.")
        candidates: Iterator[Path] = iter((start,)) if directory is None else (
            self.root / entry.relative_path for entry in directory.entries if not entry.is_dir
        )
        matches: list[WorkspaceGrepMatch] = []
        scanned_files = 0
        scanned_bytes = 0
        truncated = directory.truncated if directory is not None else False
        needle = query.casefold()
        for path in candidates:
            if scanned_files >= MAX_GREP_FILES or scanned_bytes >= MAX_GREP_BYTES:
                truncated = True
                break
            scanned_files += 1
            try:
                size = path.stat().st_size
            except OSError:
                continue
            if size > MAX_WORKSPACE_FILE_BYTES or scanned_bytes + size > MAX_GREP_BYTES:
                truncated = True
                continue
            try:
                with path.open("rb") as stream:
                    data = stream.read(min(MAX_WORKSPACE_FILE_BYTES + 1, MAX_GREP_BYTES - scanned_bytes))
                scanned_bytes += len(data)
                if (
                    len(data) > MAX_WORKSPACE_FILE_BYTES
                    or len(data) < size
                ):
                    truncated = True
                    continue
                if b"\0" in data[:8192]:
                    continue
                text = data.decode("utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            relative_path = path.relative_to(self.root).as_posix()
            for line_number, line in enumerate(text.splitlines(), start=1):
                if needle in line.casefold():
                    matches.append(WorkspaceGrepMatch(
                        relative_path=relative_path,
                        line_number=line_number,
                        line=line[:500],
                    ))
                    if len(matches) >= limit:
                        return WorkspaceGrepResult(tuple(matches), scanned_files, True)
        return WorkspaceGrepResult(tuple(matches), scanned_files, truncated)

    def _scan_tree(self, start: Path) -> WorkspaceDirectory:
        """Bound all entries, including empty directories, before reading content."""
        pending = [start]
        entries: list[WorkspaceEntry] = []
        scanned = 0
        truncated = False
        while pending:
            directory = pending.pop()
            try:
                if not directory.resolve(strict=True).is_relative_to(self.root):
                    truncated = True
                    continue
                with os.scandir(directory) as iterator:
                    children = []
                    for item in iterator:
                        scanned += 1
                        if scanned > MAX_WORKSPACE_DIR_SCAN_ENTRIES:
                            return WorkspaceDirectory(tuple(entries), True)
                        try:
                            path = Path(item.path)
                            canonical = path.resolve(strict=True)
                            if not canonical.is_relative_to(self.root):
                                continue
                            is_dir = canonical.is_dir()
                            if is_dir and item.name in _SKIPPED_DIR_NAMES:
                                continue
                            if not is_dir and not canonical.is_file():
                                continue
                            entries.append(WorkspaceEntry(item.name, path.relative_to(self.root).as_posix(), is_dir))
                            if is_dir and not item.is_symlink() and not path.is_junction():
                                children.append(path)
                        except (OSError, RuntimeError):
                            truncated = True
                    pending.extend(sorted(children, reverse=True))
            except (OSError, RuntimeError) as exc:
                if directory == start:
                    raise WorkspaceError("Search directory cannot be read") from exc
                truncated = True
        return WorkspaceDirectory(tuple(sorted(entries, key=lambda entry: entry.relative_path.casefold())), truncated)
