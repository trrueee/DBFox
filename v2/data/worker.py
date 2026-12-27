"""Local DBFox data operations. One UTF-8 JSON request and response per line."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys

from catalog import catalog, init, knowledge_set, schema_inspect, schema_search, source_add, source_remove
from compute import column_profile, python_run, result_page, result_refresh, results, sql_execute_readonly, sql_validate
from export import result_export

OPERATIONS = {fn.__name__: fn for fn in (
    catalog, source_add, source_remove, schema_search, schema_inspect, knowledge_set, column_profile,
    sql_validate, sql_execute_readonly, result_page, results, python_run, result_refresh, result_export
)}


def main():
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    folder = Path(".dbfox/data")
    folder.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(folder / "catalog.sqlite")) as db:
        init(db)
        for line in sys.stdin:
            try:
                request = json.loads(line)
                op = OPERATIONS.get(request["op"])
                if op is None:
                    raise ValueError("Unknown data operation")
                value = op(db, **request.get("args", {}))
                response = json.dumps({"ok": True, "value": value}, allow_nan=False, ensure_ascii=False)
            except Exception as e:
                db.rollback()
                response = json.dumps({"ok": False, "error": str(e)[:2048] or type(e).__name__})
            print(response, flush=True)


if __name__ == "__main__":
    main()
