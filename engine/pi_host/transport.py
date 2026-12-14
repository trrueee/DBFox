"""Private, bounded pipe to a single Pi session, never a general command runner."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
import os
from pathlib import Path
from queue import Empty, Full, Queue
import shutil
import subprocess
import tempfile
from threading import Event, Thread
from time import monotonic
from typing import Any

from engine.agent.control import LeaseAwareRunControl
from engine.json_codec import dumps, load_object

_MAX_FRAME = 1_048_576


class Host:
    """Check cancellation even during silent or backpressured provider calls."""

    def __init__(self, process: subprocess.Popen[bytes], control: LeaseAwareRunControl) -> None:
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
        data = dumps(message).encode("utf-8") + b"\n"
        self.control.checkpoint()
        if len(data) > _MAX_FRAME or self.closed.is_set():
            raise RuntimeError("Pi transport unavailable")
        self.writes.put_nowait(data)

    def receive(self, deadline: float) -> dict[str, Any]:
        while monotonic() < deadline:
            self.control.checkpoint()
            try:
                data = self.events.get(timeout=0.1)
                return load_object(data.decode("utf-8"))
            except Empty:
                if self.closed.is_set():
                    raise RuntimeError("Pi disconnected") from None
        raise TimeoutError("Pi request timed out")


@contextmanager
def open_host(node: str, control: LeaseAwareRunControl) -> Iterator[Host]:
    with tempfile.TemporaryDirectory(prefix="dbfox-pi-") as path:
        env = {name: os.environ[name] for name in ("SYSTEMROOT", "WINDIR") if name in os.environ}
        env.update(HOME=path, USERPROFILE=path, APPDATA=path, LOCALAPPDATA=path,
                   TEMP=path, TMP=path, TMPDIR=path, PI_CODING_AGENT_DIR=path,
                   PATH=str(Path(node).parent), NO_COLOR="1")
        with subprocess.Popen(
            [node, str(Path(__file__).with_name("host.mjs"))], cwd=path, env=env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        ) as process:
            host = Host(process, control)
            try:
                yield host
            finally:
                host.closed.set()
                if process.poll() is None:
                    process.kill()
                process.wait(timeout=5)
                host.writer.join(timeout=1)
                host.reader.join(timeout=1)


def node_path() -> str:
    binary = shutil.which("node")
    if not binary:
        raise RuntimeError("Missing Node.js for the Pi chat candidate")
    return str(Path(binary).resolve())
