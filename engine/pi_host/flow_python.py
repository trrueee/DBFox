"""Foreground operator-approved computation. Uses the Pi compute venv, never Sidecar Python."""
import json
import os
from pathlib import Path
import re
import signal
import subprocess
from time import sleep

from engine.dlc.api import DlcOperationError
from engine.local_execution.command import local_environment
from engine.pi_host.compute_env import configure, compute_root

# Source and parameter values travel through a private job file, not argv or logs.
_WORKER = """
import json, traceback, sys
from pathlib import Path
import pyarrow as pa
import pyarrow.parquet as pq

job = json.loads(Path('job.json').read_text(encoding='utf-8'))
try:
    tables = {k: pq.ParquetFile(path).read() for k, path in job['inputs'].items()}
    ns = dict(__name__='__main__', inputs=tables, params=job['params'])
    exec(compile(job['code'], '<node>', 'exec'), ns)
    out = ns.get('result')
    if hasattr(out, 'to_arrow'):
        out = out.to_arrow()
    if not isinstance(out, pa.Table):
        import pandas as pd
        if not isinstance(out, pd.DataFrame):
            raise TypeError()
        out = pa.Table.from_pandas(out, preserve_index=False)
    if not out.num_columns or len(set(n.casefold() for n in out.column_names)) != out.num_columns:
        raise ValueError()
    pq.write_table(out, 'result.parquet')
except Exception as exc:
    line = getattr(exc, 'lineno', 0)
    for frame in traceback.extract_tb(exc.__traceback__):
        if frame.filename == '<node>':
            line = frame.lineno
    Path('error').write_text(f'{type(exc).__name__} {line}', encoding='utf-8')
    sys.exit(1)
"""


def _execute(python, folder, env, cancelled):
    argv = [str(python), "-I", "-X", "utf8", "-c", _WORKER]
    if os.name == "nt":
        from engine.local_execution.windows import WindowsProcess

        job = WindowsProcess.launch(python, subprocess.list2cmdline(argv), folder, env, interactive=False)
        try:
            while (status := job.root_exit_code()) is None and not cancelled():
                if not (job.read("stdout", 65536) or job.read("stderr", 65536)):
                    sleep(.05)
            return status
        finally:
            job.close()
    with subprocess.Popen(argv, cwd=folder, env=env, start_new_session=True, stdin=subprocess.DEVNULL,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as proc:
        try:
            while proc.poll() is None and not cancelled():
                sleep(.05)
            return proc.returncode
        finally:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def run_local(*, node, code, params, inputs, folder, cancelled):
    env = local_environment()
    if not configure(env)["compute_python"]:
        raise DlcOperationError(code="FLOW_ENVIRONMENT", message="请先在开放计算环境执行 dbfox setup。")
    (folder / "job.json").write_text(json.dumps(dict(code=code, params=params, inputs=inputs),
                                                allow_nan=False), encoding="utf-8")
    if cancelled():
        raise DlcOperationError(code="FLOW_CANCELLED", message="本次运行已取消。")
    status = _execute(Path(env["DBFOX_PYTHON"]), folder, env, cancelled)
    if status is None or cancelled():
        raise DlcOperationError(code="FLOW_CANCELLED", message="本次运行已取消。")
    output = folder / "result.parquet"
    if status or not output.is_file() or output.is_symlink() or output.stat().st_nlink != 1:
        detail = "请检查 result 是否为具有唯一列名的 DataFrame 或 Arrow Table。"
        error = folder / "error"
        if error.is_file() and not error.is_symlink() and error.stat().st_size < 64:
            match = re.fullmatch(r"(TypeError|ValueError|KeyError|NameError|SyntaxError|IndexError|"
                                 r"ModuleNotFoundError|AttributeError|ZeroDivisionError|ImportError|"
                                 r"RuntimeError|ArrowInvalid|AssertionError|IndentationError) (\d{1,5})",
                                 error.read_text(encoding="utf-8"))
            if match and match[2] != "0":
                detail = f"第 {match[2]} 行 · {match[1]}"
        raise DlcOperationError(code="FLOW_PYTHON_ERROR", message=detail)
    return compute_root().name
