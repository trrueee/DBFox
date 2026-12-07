"""The backend source directories shipped as part of DBFox."""

from pathlib import Path

PRODUCT_MODULE_DIRS = ("dbfox_data", "dbfox.workspace", "dbfox.visualization", "dbfox.ecommerce")
PRODUCT_MODULE_ROOT = Path(__file__).resolve().parents[1] / "dlcs"
