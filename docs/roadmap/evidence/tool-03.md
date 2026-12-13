# TOOL-03 受控 Python 数据分析验收

> 文档类型：实施与验收记录
>
> 状态：当前
>
> 最后核验：2026-12-09
>
> 适用范围：1397a180 基线上的 M02 工作树、Windows x64、Python 3.12.7

项目负责人确认继续逐项实施。此任务的本地前置采用 `QA-004-A2` 的 Windows 工作区绑定与重启回读证据；正式结项依 `INT-03`、独立审查、必要 CI 和合入结果。 [Windows 前置证据](int-03.md) · [复用决策](../implementation-reuse-audit.md)

## 复用决策

复用已有 Local Execution Broker、批准后的命令工具、Windows Job Object、Workspace 绑定及命令结果 Artifact。SQLite 先聚合，现有 CSV 导出保留标识，Pandas 在独立的验证解释器中清洗和统计。主产品、开发和构建环境继续使用各自的依赖锁。当前任务使用可重建的选装验证锁，避免把统计包和原生 wheel 加进 Sidecar。Polars 的评估取决于实际的吞吐或内存缺口。 [本机执行合同](../../architecture/local-development-execution.md) · [Pandas 发布制品](https://pypi.org/project/pandas/3.1.2/)

本机 Anaconda 导入 Pandas 时复现了 NumPy ABI 不兼容。隔离环境用已固定的 Python 3.12.7 和官方 wheel，锁定 Pandas 3.1.2、NumPy 2.5.5、python-dateutil 4.0.0、tzdata 2026.6。`uv pip sync --require-hashes` 验证制品摘要，`uv pip check` 确认四个包兼容。验证锁 SHA-256 为 `9547d2ab2862f21a08cc73cefd05524512e55717df1542b994bbd3d181e41215`。 [版本输入](../../../verification/requirements-analysis.txt) · [验证锁](../../../verification/requirements-analysis.lock) · [uv 哈希校验](https://docs.astral.sh/uv/pip/compile/)

核对已安装 Windows wheel 的许可证元数据和附带文件。Pandas 和 python-dateutil 声明 BSD-3-Clause，NumPy 声明 BSD-3-Clause、0BSD、MIT、Zlib 和 CC0-1.0，tzdata 声明 Apache-2.0。2026-12-09 用 OSV PyPI 批量接口按上述四个精确版本查询，四项均无匹配公告。 [OSV 查询合同](https://google.github.io/osv.dev/post-v1-querybatch/)

## 生产工具链验收

`TOOL-004-A1` 从 SQLite 分组聚合经现有 CSV 导出进入真实 Windows RunLoop。`command_start` 和 `command_stdin` 各产生一次审批，请求记录同一工作区和已核验解释器。Pandas 根据输入选择 North，三行中两行有值、一行为空，合计 420 分，中位数 210 分，编号 `0007`、`0008`、`0009` 保留前导零。`command_inspect` 核对退出码 0、活动进程为零和输出完成。`command_result` 关联工作区报告的文件快照，报告、日志和证据中的结果一致。

`SEC-005-A1` 覆盖不合法的工作区相对路径、跨会话证据拒绝、重绑代次、逐次审批和旧调用无自动重放。现有 Job 回归运行真实 stdin、管道、超时、进程树停止、输出窗口和日志回收。进程仍具有当前 Windows 用户的操作系统权限，工作目录、授权和 Job Object 各自承担项目定位、调用许可和生命周期监督。 [验收测试](../../../verification/tests/system/test_local_execution.py) · [工作区边界测试](../../../verification/tests/system/test_workspace_mutation_safety.py)

## 复验

从仓库根使用独立验证环境。

```powershell
uv venv --python .venv/Scripts/python.exe .tmp/analysis-verification
uv pip sync --default-index https://pypi.org/simple --python .tmp/analysis-verification/Scripts/python.exe --require-hashes --only-binary ':all:' verification/requirements-analysis.lock
$env:DBFOX_ANALYSIS_PYTHON = (Resolve-Path .tmp/analysis-verification/Scripts/python.exe).Path
.\.venv\Scripts\python.exe -m pytest verification/tests/system/test_local_execution.py verification/tests/system/test_workspace_mutation_safety.py verification/tests/governance -q -rs --tb=short
```

专项 Pandas RunLoop 用例通过。上列组合回归 58 项通过，4 项跳过来自 Windows 符号链接创建权限，目录联接、越界和跨进程回归执行。隔离环境变量可单独为此命令设置，常规测试环境按产品的开发锁运行。
