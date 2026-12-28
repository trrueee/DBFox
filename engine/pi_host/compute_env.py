"""Expose the separate user computation environment to Pi, never the Sidecar interpreter."""
from hashlib import sha256
from importlib.metadata import distributions
import os
from pathlib import Path
import shutil
import sys

CLIENT = Path(__file__).resolve().parent / "compute"
PACKAGES = {"duckdb", "pyarrow", "numpy", "polars", "pandas", "scipy", "openpyxl", "matplotlib", "scikit-learn", "statsmodels"}


def compute_root():
    version = sha256((CLIENT / "uv.lock").read_bytes()).hexdigest()[:16]
    return Path.home() / ".dbfox-compute" / version


def configure(env):
    root = compute_root()
    windows = os.name == "nt"
    if windows:
        # Pi decodes the child process pipes as UTF-8, independent of the Windows ANSI page.
        env["PYTHONIOENCODING"] = "utf-8"
    scripts = root / ("Scripts" if windows else "bin")
    python = scripts / ("python.exe" if windows else "python")
    paths = [str(CLIENT), str(scripts)]
    for entry in env.get("PATH", "").split(os.pathsep):
        if not entry or entry in paths:
            continue
        if not getattr(sys, "frozen", False) and Path(entry) == Path(sys.executable).parent:
            continue
        paths.append(entry)
    env.pop("VIRTUAL_ENV", None)
    env.update(PATH=os.pathsep.join(paths), DBFOX_COMPUTE=str(root), DBFOX_CLIENT=str(CLIENT),
               PYTHONPATH=str(CLIENT), PYTHONNOUSERSITE="1")
    binaries = {name: shutil.which(name, path=env["PATH"]) for name in
                ("python", "python3", "uv", "node", "Rscript", "duckdb")}
    installed = {}
    if python.is_file():
        env["VIRTUAL_ENV"] = str(root)
        libs = [root / "Lib/site-packages"] if windows else list(root.glob("lib/python*/site-packages"))
        for package in distributions(path=[str(p) for p in libs]):
            name = (package.metadata.get("Name") or "").lower()
            if name in PACKAGES:
                installed[name] = package.version
    interpreter = str(python) if python.is_file() else binaries["python"] or binaries["python3"]
    if interpreter and "windowsapps" in interpreter.lower():
        interpreter = None
    if interpreter:
        env["DBFOX_PYTHON"] = interpreter
    else:
        env.pop("DBFOX_PYTHON", None)
    return {
        "commands_on_path": [name for name, path in binaries.items() if path],
        "compute_python": python.is_file(), "installed_in_compute": installed,
        "dbfox_cli": bool(interpreter or binaries["uv"]),
        "setup": "dbfox setup" if binaries["uv"] and not python.is_file() else None,
    }
