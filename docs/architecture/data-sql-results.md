# Data、SQL 与结果链

> 文档类型：架构说明
>
> 状态：当前
>
> 最后核验：2026-12-14
>
> 代码边界：`dlcs/dbfox_data/`、`engine/representation.py`、`engine/api/agent_results.py`

## 1. 所有权

Data 是随产品交付的内置模块。Core 拥有 Project identity、冻结的 `ResourceScopeRef`、工具与审批生命周期和 Artifact/View envelope。连接、数据库、Catalog、SQL、结果、备份与 Data Workbench 由 `dbfox.data` 拥有。

```text
Project
  └─ dbfox.data project binding
       └─ ConnectionProfile
            ├─ DatabaseResource
            └─ DatabaseResource
                 └─ schema/table/column objects
```

`ConnectionProfile` 表示如何到达服务器，`DatabaseResource` 才是 Agent authority。Schema、Table 和 Column 是 provider object，不扩张为 Project Resource。Data durable state 位于 DLC 自己的 `state.sqlite3`；Core 数据库不镜像连接、Catalog 或查询历史。

## 2. 资源授权

Data Connector 通过公开 resource provider 暴露 Project 内的数据库 identity。发送消息时，Conversation intent 与本条显式选择交给 Core admission；服务端发现 Project resources、校验 identity、附加 canonical version，并把冻结 refs 写入 `AgentSessionInput.resource_refs_json`。

Tool 只能从 `ExtensionToolRunContext` 读取已授权资源。多个数据库同时被授权时，Tool 必须接收明确的 `database_id`；不得读取左栏 focus、active datasource、Project membership 或任何 fallback。

Catalog 是可重建的派生缓存，必须绑定 connection/resource generation。反射提交在同一事务中核对来源版本；配置换源或恢复后使缓存失效，旧反射不能覆盖新来源。Data 私有 schema v5 仅清理无法证明来源的旧目录缓存，保留连接、资源、结果与备份。Workbench 目录请求和树状态也按来源版本隔离，同源刷新保留进行中的加载。

`catalog_overview` 和项目 Workbench 的 `catalog.overview` 同时返回资源代次及支持的操作。数据库与已准备的 DuckDB 数据集支持 SQL、Schema 检视、表格读取和结果导出。原始 Excel 通过 `workbook_inspect` 声明范围检视和准备数据集，以原附件 ID 和内容摘要识别。完成 `workbook_prepare` 才会获得可查询的 DuckDB 资源及独立代次。能力描述用于选择现有工具，具体操作仍按本次授权、来源版本和执行策略准入。产品分析路径只读，数据库连接配置中的读写标记不授予写入能力。 [数据源本地验证](../roadmap/evidence/data-01.md)

### 对话中的表格文件

在对话中添加 CSV、JSON、JSONL、Parquet 或 XLSX。点开附件可查看样本，Agent 可使用同一份已授权附件进行分析。工作簿继续使用工作表和范围工具。其余格式通过 `tabular_file_inspect` 查看字段和有界样本，通过 `tabular_file_prepare` 生成会话内的只读 DuckDB 数据集。已准备的数据只有一张 `main.data`，附带 `__source_row` 原始记录序号。原始附件身份和内容摘要进入 SQL、结果和来源链接，可按当前会话权限回到原件。

CSV 使用带表头的 UTF-8 逗号分隔格式。默认保留文本、前导零和金额原值。计算前在只读 SQL 中显式转换所需字段。JSON/JSONL 支持平铺对象记录和有界类型推断，原始字符串保留。Parquet 按原生字段类型读取，包括定点小数。预览显示字段和有限样本，敏感字段名对应的样本值隐藏。数据准备执行 10 MiB 原件、10 万行、128 列、100 万单元格和 64 MiB 结果文件的预算，格式错误、预算超限或取消时返回失败。 [数据源测试与预算](../roadmap/evidence/data-02.md)

读取附件使用独立 DuckDB 连接，先允许指定附件，再关闭外部访问和扩展加载，锁定配置。准备完成后沿用现有会话数据集存储和清理路径。分析连接以只读模式打开已准备文件，外部读取保持关闭。查询、转换、结果分析和 CSV 导出沿用经校验的 SQL 与 DataFrame 表示。

## 3. SQL 唯一执行链

```text
model SQL
  → dbfox.data.sql_validate
  → immutable validation Artifact
  → Core generic tool admission / approval
  → dbfox.data.sql_execute_readonly
  → durable Data result + Core Artifact envelope
```

`sql_validate` 使用 Data DLC 的 SQLGlot parser、bound-parameter fingerprint、只读 guardrail 和 provider-specific EXPLAIN/permission probe。执行端只接受验证 Artifact，不接受原始模型 SQL。跨数据库语法是否可用由具体 Data provider 决定，Core 只知道多个 `(kind, id)` 资源已被授权。

结果列名必须唯一；重复别名在读取行之前返回可修复输入错误，要求显式命名，不静默覆盖列值。SQLite 按列位置读取，保留 `x` 与 `X` 等不同列名对应的独立值。

成功校验的 Observation 包含规范查询指纹，供通用进展判定区分不同查询；同一查询仅更换 Artifact ID 不构成新进展。Workbook 白名单采用 DuckDB 原生正则提取与替换，guard 给出可纠正的静态原因，禁止外部文件访问的边界不变。

SQL 校验利用现有 SQLGlot 作用域识别同一个 `SELECT` 在连接后的行上聚合多个来源的情况。
当看到源表各自的度量可能被连接重复时，Data 反馈需要核对连接键的唯一性或先分别聚合。
此提示属于统计口径检查。执行准入仍由 Schema、只读规则、EXPLAIN 和审批判定。

## 4. Result、Snapshot 与 Representation

普通 `dbfox.data.result_view` 是 reference-only Artifact。它保存已经校验的 SQL Artifact、绑定参数、数据库
ResourceRef、generation、查询指纹、原始观察时间和有界摘要，不把完整结果行复制进 Core 或 Data 元数据
库。打开表格、筛选、排序、profile 或导出时，Data DLC 在同一只读安全链上实时重执行来源查询。

用户或 Agent 明确要求冻结值时，Data DLC 创建独立的 `dbfox.data.snapshot` Artifact。Snapshot 才拥有
耐久值，读取时返回 `durable_snapshot`；普通 Result 返回 `live_reexecution`。来源 generation 或指纹变化
时读取必须 fail closed，不能静默改读旧 rows，也不能把快照当作 Result 的 fallback。

`dataset_materialize` 接收已授权的普通 Result Artifact ID。它沿原 SQL Artifact 查回经校验的 SQL、绑定参数和来源版本，执行一次取数并保留实际值与类型。快照使用原 SQL 已批准的行数窗口。字段类型混杂或无法无损保存时，工具要求先在 SQL 中显式转换。捕获上限为 10 万行、128 列、100 万单元格、64 MiB 和 30 秒。

Snapshot v2 在 Data 的会话文件索引中记录数据集 ID、列类型、原 Result 和 SQL 引用、来源版本、观察时间、文件摘要、行数、字节数及存储引用。表数据在 Data 私有目录的 DuckDB 文件中，保存至会话删除。同一调用重试复用原快照。发布在文件关闭后由索引写事务登记并替换，启动时回收超过 24 小时的未登记快照文件和暂存导出。Data 私有 schema v6 一次迁移已准备的工作簿和表格文件索引，历史 Snapshot v1 可读。

在会话中可用 `database_id` 经 `sql_validate` 和 `sql_execute_readonly` 查询快照的 `main.data`。快照表格和可视化通过 `dbfox.dataframe.v1` 分页读取同一文件。表格可下载 CSV 或 Parquet，随后在用户授权的工作目录中用 Python 分析。Parquet 保留类型和空值，CSV 按电子表格安全合同转义。

快照 HTTP 读取和导出要求显式会话。授权检查覆盖原来源与当前版本，文件完整性检查覆盖字节数和 SHA-256。DuckDB 查询连接只读，锁定扩展和外部访问配置，只允许 `main.data`、本地 CTE 及列级分析函数。Parquet 导出在初始化时以只读方式打开通过完整性检查的 Data 文件，执行导出查询前锁定外部访问，并只允许该次输出路径。捕获取数复用已有数据库连接、取消和超时边界，物化仅写 Data 私有存储。

Python 离线算例：Data 的 `dataset_reconcile` 只接受 `dataset_materialize` 返回的 `database_id` 和
`resource_version`，以及 `record_column`（全局唯一记录键）、`group_column`（分组键）、`value_column`（数值）。
输入快照必须只有这三列，键均为 1–256 字符的非空白文本，数值为整数或定点小数；最多 1 万行。它只计算本次已捕获的
SQL 窗口，不会补读来源表，也不把预览的行数当作全部记录数。用 SQL 先明确粒度、单位和范围。

固定 Python 配方 `deduplicate_sum.v1` 使用原生类型按最小单位整数累加。相同记录键、分组、数值只计一次；
同键冲突、非法类型或合计超过 38 位均拒绝发布。返回的新会话数据集经原 SQL 校验与只读执行链查询 `main.data`。
按 `group_key` 查看原行数 `input_rows`、去重行数 `unique_rows`、重复行数 `duplicate_rows`、
去重后空值数 `missing_values`。已知小计 `known_sum` 不含空值，无已知金额时为 NULL；
完整合计 `total` 只在缺失数为零时给出。空快照不产生汇总行。

来源元数据绑定输入快照的版本、SHA-256、行数、原 SQL 与 Result 引用、查询指纹、配方版本、三列选择及 Python/DuckDB
版本；同一项目会话和来源重复调用复用相同逻辑版本，文件另存 SHA-256。新查得的 Result 携带来源，仍按祖先授权和完整性
重验。没有代码、路径或命令输入，不是通用 Pandas 接口、跨库联合查询或独立发布的 Artifact。旧版读取端不认识新来源类型，
仅在候选版隔离的会话存储验证，不直接替换旧工作区。示例见
[生产工具链回归](../../verification/tests/system/test_dataset_reconcile_flow.py) 和
[配方与失败边界](../../verification/tests/system/test_dataset_reconcile.py)。

Core 只提供通用 Representation（同一 Artifact 的按需结构化表示）路由：

```text
GET  /api/v1/artifacts/{artifactId}/representations
POST /api/v1/artifacts/{artifactId}/representations/{representationType}/read
POST /api/v1/artifacts/{artifactId}/representations/{representationType}/stream
```

Data 为 Result 和 Snapshot 提供公共 `dbfox.dataframe.v1`。分页、排序、筛选、计数和 CSV 导出由同一
Provider 处理；返回值包含 `source_version`、`source_fingerprint`、`original_observed_at`、`read_at`、
`read_id`、`warnings` 和 `notices`。Core 不理解 SQL、列或 DataFrame，也不提供 `/page`、`/chart-data`
等领域特例。

DataFrame 字段优先保留本次 DB-API 查询的原生类型元数据，再使用来源声明或有界值推断；Decimal 值仍无损运输。全局文本搜索通过 SQLGlot 为各列生成文本 CAST，避免混合数值列上的 LIKE 绑定错误；排序和结构化过滤仍使用原生列。

模型只接收有界 Tool Observation 和 Artifact 引用。需要查看更多值时，通过 Data Tool 或
Representation 读取；Conversation、RunItem、Evidence 和前端 Store 都不保存完整 Result rows。
执行反馈中的 `returned_rows` 表示模型收到的预览行数，`row_count` 表示本次有界查询读到的结果行数。
`truncated` 表示这些预览行未覆盖完整查询结果。反馈携带 SQL 校验工件引用，并在长度允许时提供实际执行的 SQL，
供模型核对筛选条件和统计范围。SQL 文本和预览行只随本次工具反馈送入模型。

## 5. 业务指标口径

Agent 可以读取已授权的项目说明和数据来源，核对时间与统计粒度，再经 `sql_validate` →
`sql_execute_readonly` 计算。需要按业务口径解读旧结果时，报告视图保留原查询和依据。
[历史经营目标对比报告](./ecommerce-workspace.md)

## 6. 备份、凭据与生命周期

凭据值由 Core Credential Broker 和 OS 凭据库保护，Data state 只保存 opaque reference。DLC 只能通过窄化 Host service enrollment/resolve 自己的 credential。SQLite backup 使用官方 online backup API；其他 provider 未固定官方、可验证格式前，不增加私有 dump 协议。

SQLite 备份和恢复的复制、完整性校验、checksum 共用 60 秒操作截止时间，在 SQLite progress 与文件处理检查点终止超时任务，失败沿原有 staging 路径清理。恢复先验证隔离目标，再用精确的 connection/resource generation 条件 UPDATE 切换来源；条件不匹配即冲突，不记录成功恢复或复用已提交版本。该预算是协作式检查，不承诺中断阻塞的操作系统调用。

历史 Core Data 表由 Alembic 单向导入 DLC state，验证后删除。迁移代码是唯一允许认识旧表的边界；生产 Core 不提供双写、兼容 API、旧路径 re-export 或 Data fallback。

## 7. 主要实现入口

| 能力 | 入口 |
| --- | --- |
| package contributions | `dlcs/dbfox_data/backend/contributions.py` |
| durable domain state | `dlcs/dbfox_data/backend/store.py` |
| connection/resource | `connection.py`、`database_selection.py`、`resource_kind.py` |
| Catalog | `catalog_reflection.py`、`catalog_tools.py`、`inventory.py` |
| validation/execution | `tools.py`、`sql_admission.py`、`backend/sql/` |
| Result/Snapshot 与 DataFrame | `result_tool.py`、`result_view.py`、`dataset_materialization.py`、`result_analysis.py`、`backend/sql/sql_backed_view.py` |
| backup | `backup.py` |
| Workbench | `workbench.py`、`frontend/` |
| generic Representation dispatch | `engine/representation.py`、`engine/api/agent_results.py` |

## 8. 验证

Data 单元与 package 合同位于 `verification/tests/system/`，真实数据库、网络和 provider 边界位于 `verification/tests/integration/`。跨 Core + Data 的产品闭环测试经过内置模块装配、资源发现、服务端授权和生产 RunLoop。签名包合同由独立用例覆盖。
