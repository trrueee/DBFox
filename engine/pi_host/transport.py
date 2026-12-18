"""Private, bounded pipe to a single Pi session, never a general command runner."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
import os
from pathlib import Path
from queue import Empty, Full, Queue
import shutil
import sys
import subprocess
import tempfile
from threading import Event, Thread
from time import monotonic
from typing import Any

from engine.agent.control import LeaseAwareRunControl
from engine.json_codec import dumps, load_object
from engine.runtime_paths import private_runtime_dir

_MAX_FRAME = 16 * 1024 * 1024


class Host:
    """Check cancellation even during silent or backpressured provider calls."""

    def __init__(self, process: subprocess.Popen[bytes], control: LeaseAwareRunControl) -> None:
        self.on_credential: Callable[[dict[str, Any]], None] | None = None
        self.process = process
        self.control = control
        self.events: Queue[bytes] = Queue(maxsize=16)
        self.writes: Queue[bytes] = Queue(maxsize=1)
        self.closed = Event()
        self.reader = Thread(target=self._read, daemon=True)
        self.writer = Thread(target=self._write, daemon=True)
        self.reader.start()
        self.writer.start()

    def _read(self) -> None:
        assert self.process.stdout is not None
        try:
            while not self.closed.is_set():
                data = self.process.stdout.readline(_MAX_FRAME + 1)
                if len(data) > _MAX_FRAME or not data.endswith(b"\n"):
                    break
                while not self.closed.is_set():
                    try:
                        self.events.put(data, timeout=0.1)
                        break
                    except Full:
                        pass
        except OSError:
            pass
        finally:
            self.closed.set()

    def _write(self) -> None:
        assert self.process.stdin is not None
        try:
            while not self.closed.is_set():
                try:
                    data = self.writes.get(timeout=0.1)
                except Empty:
                    continue
                self.process.stdin.write(data)
                self.process.stdin.flush()
        except OSError:
            self.closed.set()

    def send(self, message: dict[str, Any]) -> None:
        self.send_json(dumps(message))

    def send_json(self, frame: str) -> None:
        data = frame.encode("utf-8") + b"\n"
        self.control.checkpoint()
        if len(data) > _MAX_FRAME or self.closed.is_set():
            raise RuntimeError("Pi transport unavailable")
        while not self.closed.is_set():
            try:
                self.writes.put(data, timeout=0.1)
                return
            except Full:
                self.control.checkpoint()
        raise RuntimeError("Pi disconnected")

    def receive(self, deadline: float) -> dict[str, Any]:
        while monotonic() < deadline:
            self.control.checkpoint()
            try:
                data = self.events.get(timeout=0.1)
                event = load_object(data.decode("utf-8"))
                if event.get("type") == "credential":
                    if not self.on_credential:
                        raise ValueError("Unexpected Pi login")
                    self.on_credential(event)
                    continue
                return event
            except Empty:
                if self.closed.is_set():
                    raise RuntimeError("Pi disconnected") from None
        raise TimeoutError("Pi request timed out")


def private_env(node: str, path: str) -> dict[str, str]:
    env = {name: os.environ[name] for name in ("SYSTEMROOT", "WINDIR") if name in os.environ}
    env.update(HOME=path, USERPROFILE=path, APPDATA=path, LOCALAPPDATA=path,
               TEMP=path, TMP=path, TMPDIR=path, PI_CODING_AGENT_DIR=path,
               PATH=str(Path(node).parent), NO_COLOR="1")
    return env


@contextmanager
def open_host(node: str, control: LeaseAwareRunControl) -> Iterator[Host]:
    with tempfile.TemporaryDirectory(prefix="dbfox-pi-") as path:
        env = private_env(node, path)
        # Pi searches its private bin first. Never put the project on the host PATH.
        profile_bin = private_runtime_dir("pi") / "bin"
        for name in ("rg", "fd"):
            binary = name + (".exe" if os.name == "nt" else "")
            for source in (Path(node).parent / binary, profile_bin / binary):
                if source.is_file() and not source.is_symlink():
                    destination = Path(path) / "bin" / binary
                    destination.parent.mkdir(exist_ok=True)
                    shutil.copy(source, destination)
                    break
        with subprocess.Popen(
            [node, str(Path(__file__).with_name("host.mjs"))], cwd=path, env=env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ) as process:
            host = Host(process, control)
            try:
                yield host
            finally:
                host.closed.set()
                host.writer.join(timeout=0.2)
                if not host.writer.is_alive() and process.stdin is not None:
                    try:
                        process.stdin.close()
                    except OSError:
                        pass
                try:
                    process.wait(timeout=0.5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
                host.writer.join(timeout=1)
                host.reader.join(timeout=1)


def node_path() -> str:
    root = Path(__file__).resolve().parent
    binary = (str(root / ("node.exe" if os.name == "nt" else "node"))
              if getattr(sys, "frozen", False) else shutil.which("node"))
    if not binary or not Path(binary).is_file():
        raise RuntimeError("DBFox requires Node.js 22.19+ for Pi")
    if not (root / "node_modules/@earendil-works/pi-coding-agent/package.json").is_file():
        raise RuntimeError("Install the Pi SDK with npm ci --prefix engine/pi_host")
    return str(Path(binary).resolve())
