"""Select non-secret environment variables for local programs."""

from __future__ import annotations

import os
import sys
from pathlib import Path


_ENVIRONMENT_KEYS = frozenset({
    "APPDATA", "COMSPEC", "DOTNET_ROOT", "GOPATH", "GOROOT", "HOMEDRIVE", "HOMEPATH",
    "JAVA_HOME", "LANG", "LOCALAPPDATA", "NUMBER_OF_PROCESSORS", "NVM_HOME",
    "NVM_SYMLINK", "PATH", "PATHEXT", "PROCESSOR_ARCHITECTURE", "PROGRAMDATA",
    "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432", "SYSTEMDRIVE", "SYSTEMROOT",
    "TEMP", "TMP", "USERPROFILE", "VIRTUAL_ENV", "WINDIR",
})


class ExecutionError(ValueError):
    """Expected local-execution failure with a user-safe message."""


class LogCursorError(ExecutionError):
    """A caller supplied a cursor that cannot belong to this Job's log."""


def local_environment(overrides: dict[str, str] | None = None) -> dict[str, str]:
    env = {key.upper(): value for key, value in os.environ.items() if key.upper() in _ENVIRONMENT_KEYS}
    env.update({key.upper(): value for key, value in (overrides or {}).items()})
    # Resolve bare executable names from absolute PATH entries only. An empty
    # entry or implicit CWD lookup changes what the user is authorizing.
    frozen_root = getattr(sys, "_MEIPASS", None)
    paths = []
    for raw in env.get("PATH", "").split(os.pathsep):
        entry = Path(raw.strip('"'))
        if entry.is_absolute() and (not frozen_root or not entry.is_relative_to(frozen_root)):
            paths.append(str(entry))
    env["PATH"] = os.pathsep.join(paths)
    return env
