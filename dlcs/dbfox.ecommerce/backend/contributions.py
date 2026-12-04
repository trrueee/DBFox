"""Optional domain calculation; the Agent owns orchestration through normal tools."""
from dbfox_dlc_api import BackendExtensionHost
from .contracts import REPORT_TYPE, ComparisonReport
from .tools import CompareTargetsTool


def register(host: BackendExtensionHost) -> None:
    host.tools.register(CompareTargetsTool())
    host.artifacts.register(REPORT_TYPE, 1, ComparisonReport)
