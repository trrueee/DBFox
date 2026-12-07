# Data、SQL 与结果链

> 文档类型：架构说明
>
> 状态：当前
>
> 最后核验：2026-11-07
>
> 代码边界：`dlcs/dbfox_data/`、`engine/representation.py`、`engine/api/agent_results.py`

## 1. 所有权

Data 是随产品交付的内置模块。Core 拥有 Project identity、冻结的 `ResourceScopeRef`、工具与审批生命周期和 Artifact/View envelope。连接、数据库、Catalog、指标口径、SQL、结果、备份与 Data Workbench 由 `dbfox.data` 拥有。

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

在数据库浏览器的数据库节点打开 **指标**，可搜索已发布的口径、读取当前版本，并提交 JSON 定义。每份定义绑定到当前项目中的具体数据库，包含指标 ID、版本、名称、负责人、单位、来源表、数据粒度、时间字段、计算表达式、可用维度和业务规则。发布由用户发起，指标定义保存在 Data 的 `state.sqlite3`。

发布的版本不可覆盖。原样重试返回原定义，口径变更需发布更高的版本。Agent 用 `metric_lookup` 搜索名称或 ID，再读取准确的定义。默认读取最新发布版本，也可指定历史版本。精确读取生成 `dbfox.data.metric_definition`，保留当时的定义与数据库资源引用，后续发布新版本时，历史对话仍引用原口径。

Agent 根据定义核对来源、粒度、时间字段、维度和业务规则，并通过 `sql_validate` → `sql_execute_readonly` 完成计算。分析报告可同时引用指标定义和查询结果。表达式和业务规则由发布者确认，目录读取不会运行其中的 SQL。

本地经营分析回归覆盖同一指标的不同版本、跨项目权限校验，以及采用最新口径执行两周销售额比较并保存两份证据。[经营分析闭环用例](../../verification/tests/system/test_business_metrics.py)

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
| 指标口径 | `semantic.py`、`store.py`、`frontend/metrics.js` |
| validation/execution | `tools.py`、`sql_admission.py`、`backend/sql/` |
| Result/Snapshot 与 DataFrame | `result_tool.py`、`result_view.py`、`result_analysis.py`、`backend/sql/sql_backed_view.py` |
| backup | `backup.py` |
| Workbench | `workbench.py`、`frontend/` |
| generic Representation dispatch | `engine/representation.py`、`engine/api/agent_results.py` |

## 8. 验证

Data 单元与 package 合同位于 `verification/tests/system/`，真实数据库、网络和 provider 边界位于 `verification/tests/integration/`。跨 Core + Data 的产品闭环测试经过内置模块装配、资源发现、服务端授权和生产 RunLoop。签名包合同由独立用例覆盖。
