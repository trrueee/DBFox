"""Run synthetic experiments in a fresh Deno permission sandbox per call."""
from base64 import b64encode
import json
import os
import subprocess
from pathlib import Path


def evaluate(assets, database, code):
    assets = Path(assets).resolve(strict=True)
    if assets.name != "pyodide" or assets.parent.name != "node_modules":
        raise ValueError("Use an isolated node_modules/pyodide installation")
    script = """
import {loadPyodide} from "./pyodide.mjs";
import {createRequire} from "node:module";
globalThis.require=createRequire(import.meta.url);
globalThis.__dirname=Deno.cwd();
const p=await loadPyodide({indexURL:Deno.cwd()+"/"});
await p.loadPackage("sqlite3",{messageCallback:()=>{}});
p.FS.writeFile("/source.sqlite", Uint8Array.from(atob(DATABASE), c=>c.charCodeAt(0)));
p.runPython('import sqlite3; db = sqlite3.connect("file:/source.sqlite?mode=ro",uri=True)');
try { p.runPython(__CODE__); } catch (e) { console.log(String(e)); }
"""
    result = subprocess.run(
        [os.environ["DENO_EXE"], "run", "--no-prompt", "--no-config", "--allow-read=.", "--no-remote", "-"],
        input=script.replace("DATABASE", json.dumps(b64encode(database).decode())).replace("__CODE__", json.dumps(code)),
        cwd=assets, capture_output=True, timeout=30, encoding="utf8",
        env={k: os.environ[k] for k in ("SystemRoot", "TMP", "TEMP") if k in os.environ},
    )
    if result.returncode:
        raise RuntimeError("Deno worker failed")
    return result.stdout
