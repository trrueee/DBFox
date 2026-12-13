# DATA-01 数据源能力与结果合同

> 文档类型：实施与验收记录
>
> 状态：当前
>
> 最后核验：2026-12-09
>
> 适用范围：1397a180 基线上的数据源合同增量

## 技术决策

现有 `DatabaseHandle` 和 `WorkbookDatabaseHandle` 已经共用授权引用、版本和查询边界。继续使用共享 Catalog 概览面向 Agent 和 Workbench 提供资源版本与支持的能力。原始 Excel 沿用按附件授权的 `workbook_inspect`，只声明读取范围和准备数据。准备后以新数据集身份进入已有 DuckDB 查询与 DataFrame 表示。

检查了既有 Catalog、DataConnectionBoundary、Workbook、已经锁定的依赖及工作簿落地历史 `7670e346`。SQLAlchemy 反射负责数据库 Schema，openpyxl 已用于 Excel 只读解析，DuckDB 复用现有只读连接与外部访问约束。它们各自描述存储操作，DBFox 对来源支持的能力由 Data 输出合同声明。此次以两种现有查询来源共享的合同为准，未引入通用适配层、新依赖、双写或迁移。能力列表是描述信息，工具准入仍检查项目、会话、版本、SQL 校验和执行策略。 [SQLAlchemy 反射](https://docs.sqlalchemy.org/en/20/core/reflection.html) · [openpyxl 只读模式](https://openpyxl.readthedocs.io/en/stable/optimized.html#read-only-mode) · [DuckDB Python DB API](https://duckdb.org/docs/stable/clients/python/dbapi) · [Data 当前合同](../../architecture/data-sql-results.md)

## 本地验收

- Windows x64，Python 3.12.7。运行 `test_workbook_analysis.py`、`test_workbook_product_flow.py`、`test_dbfox_data_domain_model.py` 和 `test_data_generation_fencing.py`，47 项通过。实际读取原始 XLSX 范围，验证跨附件拒绝、准备后 DuckDB 能力及 SQL 路径、数据库能力和授权代次一致、SQLite 查询与历史结果。
- 隔离 MySQL 9.3.0 只监听临时环回端口，运行 `verification/tests/integration/test_mysql_contract.py`，1 项通过。真实 MySQL Catalog 和 Agent 运行验证资源版本、只读能力与 Data 工具链。验证数据库及凭据仅供测试，服务随后停止。
- 用锁定 Python 3.14.6 重新构建包含数据源合同增量的 Windows Frozen Sidecar，SHA-256 为 `573a14f8df6161862d3297bb9c2526e568f13ac176bc93172cdfb7df2edf20e2`。`node desktop/scripts/smoke-sidecar.mjs` 通过，包含 `catalog_capabilities`，同时复测三内置模块、文件绑定、只读 SQL、结果、重启和旧安装入口拒绝。 [本地构建合同](int-03.md)

真实 PostgreSQL 实测发现 Catalog 反射返回 409。新增回归调用 Psycopg2 的 DSN 校验，复现公共反射路径把 MySQL 的 `autocommit` 连接参数传给 PostgreSQL。只在 MySQL 分支传入该参数，PostgreSQL 继续在现有连接上通过 `set_session` 设置只读事务。 [Psycopg 连接参数](https://www.psycopg.org/docs/module.html#psycopg2.connect) · [Psycopg 会话配置](https://www.psycopg.org/docs/connection.html#connection.set_session)

反射恢复后，实测发现 Catalog SQL 校验及 DataFrame 派生分页和计数仍直接传产品方言名 `postgresql` 给 SQLGlot。统一复用原 SQL 解析边界的 `normalize_dialect`，保留数据库身份和原权限。方言、SQL 安全链、分页、计数及代次回归共 112 项通过，另有连接取消、权限探针和 Worker 回归 20 项通过。 [方言解析](../../../dlcs/dbfox_data/backend/sql/parser.py) · [Schema 和结果合同](../../architecture/data-sql-results.md)

在经 EDB 公布 SHA-256 校验的 PostgreSQL 17.12 Windows 便携构建上，使用隔离数据库和仅有 SELECT 权限的测试账号。经产品凭据租约、Data Catalog、SQL Console 和成果 API 实测，反射和能力声明通过，SQL 校验与执行生成 DataFrame，回读保留两个精确十进制金额，写 SQL 被拒。日志位于本地忽略目录 `.tmp/data-01-postgres-end-to-end.log`。 [PostgreSQL Windows 构建](https://www.postgresql.org/download/windows/) · [EDB SHA-256](https://get.enterprisedb.com/postgresql/postgresql-17.12-3-windows-x64-binaries.zip.sha256)

修复后的最终 Windows Frozen Sidecar 重新构建并通过产品烟测，SHA-256 为 `9b5ea6fe9e94fab3653b27ceafa5d3dd0943a2b8033eb8e2401383ec0abb6457`。同一二进制再次通过本地 1.0.4 副本升级和备份回滚。Data 后端 50 个源文件通过 CI 同款 mypy。 [最终升级复验](int-03.md)

DATA-001-A1 和 DATA-002-A1 已通过，DATA-02 可沿用已授权附件、来源能力和同一只读查询合同，开始结构化文件验收工作。独立审查及阶段关闭仍遵守原有任务合同。 [本地前置批准](int-02.md) · [执行矩阵](../requirements.yaml)
