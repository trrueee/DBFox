# TOOL-01 授权资源与文件操作验收

> 文档类型：实施与验收记录
>
> 状态：当前
>
> 最后核验：2026-12-09
>
> 适用范围：1397a180 基线上的 M02 工作树、Windows x64

项目负责人要求继续完成下一个矩阵任务。本地实施使用 `QA-004-A2` 的 Windows 工作区绑定与重启回读证据，正式结项保留 `INT-03`、独立审查、CI 和合入前置。 [Windows 前置证据](int-03.md)

## TOOL-001-A1 资源发现与授权

`project_resource_search` 已提供带类型筛选和分页的资源目录，检视沿用领域工具的冻结 `ResourceScopeRef`。真实 RunLoop 按资源类型发现已绑定工作区，随后在同一授权范围检视文件。已有合同测试验证陌生项目资源无法获准、目录元数据无法授予执行权限、同类资源按完整身份选择。撤销并重绑同一路径会切换代次，旧引用无法再次解析或修改文件。 [生产工具链](../../../verification/tests/system/test_local_execution.py) · [资源授权](../../../verification/tests/system/test_resource_seam_closure.py) · [调用边界](../../../verification/tests/agent_core/test_tool_resource_prerequisite.py)

## TOOL-002-A1 文件操作

Agent 的 `file_move` 和工作台的 `files.move` 共用 `WorkspaceService.move_path`。新增两条失败路径处理：将目录移动到自身子目录时在创建目标目录前拒绝，目标父路径被文件占用时返回可修正的 Workspace 错误。继续使用 Windows 的 `Path.rename` 实现不覆盖移动，并在现有 SQLite 写锁内校验工作区代次。 [Workspace 服务](../../../dlcs/dbfox.workspace/backend/service.py) · [Python pathlib 文件移动](https://docs.python.org/3.12/library/pathlib.html#pathlib.Path.rename)

Windows 的生产 RunLoop 通过真实隔离 Worker 完成写入、读取、按 SHA-256 编辑、内容检索和批准后移动。测试验证了同名目标的失败结果、原文件与占用文件内容，以及成功移动前后的 SHA-256。Invocation 持久记录保留准确的 Workspace 资源和版本。独立服务测试覆盖自身子目录拒绝、父路径非法、路径越界、目标抢占和跨进程哈希冲突。 [生产工具链](../../../verification/tests/system/test_local_execution.py) · [并发和失败回归](../../../verification/tests/system/test_workspace_mutation_safety.py)

项目包、授权与 Workspace 基线组合 47 项通过、4 项跳过。包含新增失败路径的 Workspace、物化及跨来源组合 39 项通过、4 项跳过，另有 1 项外部 MySQL 集成测试被过滤。新增 Windows 真实 Worker 生产流程用例通过。四项跳过来自当前 Windows 环境的符号链接创建权限，目录联接回归仍执行。
