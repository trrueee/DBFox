# DATA-03 数据集发布与导出

> 文档类型：实施与验收记录
>
> 状态：当前
>
> 最后核验：2026-12-09
>
> 适用范围：1397a180 基线上的 M02 工作树

## 已通过的发布故障恢复

复用 Data Store 既有的 SQLite 写事务、同目录暂存文件和原子替换。实测发现索引最后提交失败时，SQLite 回滚登记，但首次发布的 DuckDB 文件留在目录。本轮调整提交顺序，在持有原写锁时先写入未提交索引，再替换文件并提交事务。若提交失败且事务仍持锁，清理本次首次发布的未登记文件，随后由连接关闭释放事务。已有登记的修复与并发重试继续走原有校验路径。 [SQLite 写事务](https://www.sqlite.org/lang_transaction.html) · [Python 文件替换](https://docs.python.org/3/library/pathlib.html#pathlib.Path.replace)

`test_failed_dataset_index_commit_cleans_file_and_allows_retry` 用真实 SQLite 延迟外键约束触发提交失败。修复前可复现残留文件。修复后断言临时目录无残留、索引无记录，并在解除测试约束后重试成功，核对持久索引和原件及衍生文件摘要。并发回归确定两个准备请求返回同一索引和文件。摘要检视沿用现有常规文件校验，拒绝目录或符号链接，读取时使用流式摘要。表格文件及旧 Excel 数据集重建与清理共 15 项通过。 [故障回归](../../../verification/tests/system/test_tabular_file.py)

结合上述修改重新构建的 Windows x64 Frozen Sidecar SHA-256 为 `5eca4cc849db36fb9ff6e94e58221bfd58c48e432020118a0b1ec4e2d485801b`。产品烟测通过，覆盖 JSONL 上传与预览、SQL、文件绑定和重启恢复。发布事务的故障注入和并发证明来自上述 SQLite 测试。 [Frozen 验证入口](../../../desktop/scripts/smoke-sidecar.mjs)

## 本地物化和权限验收

项目负责人批准逐项实现方案，保留期选为随会话。这次覆盖本地来源和导出，`TOOL-02` 与 `FS-02` 可按 `DATA-005-A1`、`DATA-005-A2`、`DATA-006-A1` 继续。`FS-02` 同时受其余前置约束，正式结项仍按独立审查、CI 与合入门禁执行。

物化复用 Data 的授权 Result、只读连接、文件发布事务与 `dbfox.dataframe.v1`。来源 SQL 和绑定值沿已有 Artifact 引用读取，原生值进入私有 DuckDB。CSV 复用安全转义，Parquet 复用 DuckDB 导出。Data 私有 schema v6 单向迁移既有文件索引，Snapshot v1 继续读取。隔离 Worker 当前没有 Artifact 读取上下文，物化复用 Sidecar 内的数据授权与取消边界，Excel 和原始文件解析继续使用既有隔离 Worker。 [DuckDB DB-API](https://duckdb.org/docs/clients/python/dbapi) · [DuckDB Parquet](https://duckdb.org/docs/stable/data/parquet/overview)

| 验收 | 本地观察 |
| --- | --- |
| DATA-005-A1 | 真实 SQLite、Excel、CSV、JSON、JSONL、Parquet 被保存和回读。生产链将同一份 SQLite 快照用于校验后 SQL 和可视化，导出的 CSV 与 Parquet 在工作目录由 Python 读取。修改 SQLite 原行后，实时 Result 显示新值，快照仍显示捕获值。独立 MySQL 9.3.0 通过同一生产链，PostgreSQL 17.12 通过了绑定参数、命名游标、`DECIMAL(30,8)`、空值和 DuckDB 重开验证。 |
| DATA-005-A2 | 延迟外键使索引真实提交失败，未留下首次发布文件或索引。验证并发重试收敛到同一份，取消与行上限不发布，重启清理超过 24 小时的孤儿，修改同大小文件触发 SHA-256 拒绝，会话退役阻止在途发布并清理已登记文件。 |
| DATA-006-A1 | 同项目另一会话和缺失会话的访问均被拒绝，撤销附件授权后资源目录不再暴露快照。DuckDB 实际连接拒绝未授权文件和写入；查询准入拒绝其他表、远程读取和配置函数，原生连接禁用外部访问和扩展自动装载。Parquet 使用单次私有输入、输出白名单。 |
| TOOL-003-A1 | 正式 RunLoop 使用 Excel 范围检视与准备、SQL 校验与执行、Result 画像、Dataset 物化和下载；测试覆盖拒绝跨会话读取、来源变更、输入失败和执行取消。 |

本地后端相关回归 154 项通过，Workbook 范围、SQL 准入和物化追加组合 82 项通过。桌面表格、筛选与下载相关 43 项通过，前端类型检查与 lint 通过。 [数据库与图表](../../../verification/tests/system/test_cross_source_release_review.py) · [Excel 和结构化文件](../../../verification/tests/system/test_workbook_product_flow.py) · [故障、保留与权限](../../../verification/tests/system/test_dataset_materialization.py)

## 剩余验收

`DATA-005-A3` 待获得真实飞书测试空间并完成 `FS-02` 只读接入。需在该空间验证真实身份和授权、记录来源版本、核对 Parquet 或 CSV 中的行值、验证撤销读取及会话删除。

Windows x64 Frozen 专项验收通过，二进制 SHA-256 为 `fe8fae5cacc566e44efdfc8a41fb861a3c3ee1f3d371e11b38bbda48daec5b1b`。将测试展开文件完整归档后恢复构建空间。重新诊断确认旧包的 503 来自 DuckDB 在锁定外部访问后的 `ATTACH` 阶段。现有导出连接首先以只读方式打开经完整性校验的 Data 文件，随即锁定外部访问，只允许本次 Parquet 输出，然后执行导出查询。复跑真实 Frozen Sidecar，使用回环脚本 Responses 依次调用 `sql_validate`、`sql_execute_readonly`、`dataset_materialize`；修改原库并重启后，分页、CSV 和独立 DuckDB 回读的 Parquet 均保留原两行及空值。 [导出边界](../../../dlcs/dbfox_data/backend/workbook_query.py) · [项目 Frozen 烟测入口](../../../desktop/scripts/smoke-sidecar.mjs)
