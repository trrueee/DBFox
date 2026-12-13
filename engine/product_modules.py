"""The backend source directories shipped as part of DBFox."""

import json
from pathlib import Path

PRODUCT_MODULE_DIRS: tuple[str, ...] = tuple(
    json.loads(Path(__file__).with_name("product_modules.json").read_text(encoding="utf-8"))
)
PRODUCT_MODULE_ROOT = Path(__file__).resolve().parents[1] / "dlcs"
