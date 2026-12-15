# 项目内的业务口径与方法

> 文档类型：候选功能与验证说明
> 状态：草案
> 最后核验：2026-12-15
> 适用范围：原桌面的项目操作 API、工作台表详情与已登记的数据库 Catalog。新主干见 [V2 研发交接](../../v2/README.md)。

## 先区分三件事

- **通用词典与五种方法**描述可能的粒度、关系和风险，不推定任一企业的实际表名或业务事实。内容随 Data 后端发布。可用模型现有的 `schema_inspect` 可选参数 `method` 按需读取。该文件结构遵循 [Agent Skills 规范](https://agentskills.io/specification)；当前不是 Pi 全局 Skills 加载，不开放文件、路径、Shell 和脚本执行，不改变运行时默认开关。
- **项目口径**由本机有权操作项目的用户登记。未经确认、被撤回、到期、被新候选暂代或目录已变更的解释不进入当前模型知识投影。确认等于授权在该数据库已可见的模型会话中使用这段说明，不自动验证企业资料真实性。字段必须可见；所填键、含义、时间范围、币种和条件是业务声明，不是 SQL 过滤器或权限。来源编号是用户提供的记录标签，不是已核实的外部凭证。
- **数值证据**仍需本次合法查询。口径不是 Evidence，不替代实时权限、明细、数据质量与聚合检查。不填凭据、个人信息或敏感原文。数据库与模型看到的是有界元数据；同名别名可能命中多张表，应检查粒度并在有歧义时澄清。

## 如何登记、确认及纠正

现有本地宿主在有效令牌下调用 `POST /api/v1/dlcs/dbfox.data/operations/{name}?project_id={project}`，请求为 JSON。用户在现有数据库工作台打开表详情 → 项目知识，可登记字段映射、查看修订、确认允许 Agent 使用、撤回及将历史确认口径带入当前目录为草稿，不另开工作台。模型可读取，不可通过这组数据工具自行确认或撤销。

1. 若尚未建立目录，调用一次 `catalog.refresh`。然后用 `catalog.overview` 取 `resource_version` 和 `catalog_revision`，用 `catalog.tables` 取 `table_id`，均传本项目的 `database_id`。再次刷新将旧口径退出当前检索，即使同名同列也不自动恢复。
2. 调 `catalog.methods`，空对象返回 11 个实体定义和方法索引；如传 `{"method":"commerce-modeling"}`，仅返回对应正文、版本及摘要。其余名称为 `commerce-analysis` ，以及 `commerce-review`、`commerce-diagnostics` 和 `commerce-quality`。
3. 调 `catalog.review`，以下示例用第二步之前取得的真实标识替换占位。金额字段是示例，并非产品预设。keys 是物理键名列表；fields 是业务角色到实际列名的映射。可加 `expires_on` 指定口径失效的 UTC 日期（不含当日），不等同于业务统计窗口。

~~~json
{
  "database_id":"<db-id>", "resource_version":"1:1", "catalog_revision":1,
  "table_id":"<table-id>", "term":"门店到账额", "action":"propose", "expected_revision":0,
  "definition":{
    "entity":"payment", "aliases":["门店实收"], "keys":["receipt"],
    "fields":{"id":"receipt","amount":"cents","status":"state"},
    "meaning":"扣费前的到账金额", "grain":"一张收据",
    "time_basis":"入账日，北京时间", "unit":"分",
    "applies_when":"CNY 且 state 为 posted", "source_id":"spec:2026.1"
  }
}
~~~

4. 调 `catalog.knowledge`，传上述四项标识和可选的 `term`。按时间倒序显示事件，`active` 表示当前可用。每页最多 20 个，用 `next_before_sequence` 续传 `before_sequence`。核对后再调 `catalog.review`，保留上述四项标识与 term，传 `{"action":"confirm","expected_revision":1,"share_with_agent":true}`，不要重复提交 definition。revision 不符返回 409；显式确认前不公开。当前宿主是本机项目权限，不是多用户签批或独立审计身份认证。
5. 修订同一 term：用上次的 revision 及新 definition 重新 propose，再确认返回的新版本。修订待确认期间旧解释立即停止对新查询生效。撤回：用最新 revision 调 withdraw，不传 definition 或 share_with_agent。修改均追加事件，不改原始数据。删库会级联删除口径。受影响报告标记和已生成历史回答替换尚未实现。
6. 同一项目和资源代次刷新后，如当前目录仍有这张表，可用当前四项标识加 `previous_catalog_revision` 读取前一目录版本的历史，返回记录都不在当前版本生效。历史中的最后一次确认可以按明确的 term、`previous_catalog_revision`、`previous_revision` 调用项目操作 `catalog.carry_forward`，带来一个新草稿。记录必须带有与当前列、类型、键和引用形状一致的绑定摘要，旧数据缺摘要或结构变更时由用户重新登记；若同一口径已有更新的登记或撤回，禁止回退到更旧目录。新草稿会记录来源序号，并须再次明确授权才重新进入 Agent 检索。相同形状不是业务语义相同的证明。

## Agent 如何使用

`schema_search` 按已确认的完整业务词、别名、字段角色或实体别名查找对应表；原有精确物理名优先。自然语言中也可命中已确认词条：中文按有界子串探测词典，拉丁字母按完整词或短语匹配。短语匹配仅用人工登记的业务名和别名；通用实体与字段角色仍只提供精确匹配。复用 [SQLite JSON 表函数](https://www.sqlite.org/json1.html#jeach) 批量匹配已有别名索引；不扫描说明正文，不做向量检索或自动跨库关联。精确与短语命中分别标注 `confirmed_alias_hint`、`confirmed_alias_phrase_hint`；均应结合表结构、业务条件和有效证据，不能凭命中下结论。若库在 DBFox 外变更而目录未刷新，搜索可能仍命中旧提示，需检查实际结构。

`schema_inspect` 检查整张表时重验目录绑定、实际列名/类型/可空性及主键，返回 `facts.catalog_knowledge`（每次至多 4 条，超过标截断）。可按需加 method 读取静态方法，如 `{"targets":["main.receipts"],"method":"commerce-analysis"}`。单列不带项目解释。结构相同的业务变动仍需要用户修订；时区与适用条件不自动下推 SQL。历史模型输入不因撤回而自动擦除。

## 复测

按仓库锁安装开发依赖。使用独立测试目录，脚本为合成数据、正式 HTTP 入口、真实 SDK 对接本机脚本响应，非模型自主评分。

~~~sh
python -m pytest -q verification/tests/system/test_catalog_knowledge.py verification/tests/system/test_catalog_search.py verification/tests/system/test_dbfox_data_domain_model.py verification/tests/system/test_data_dlc_state_migration.py verification/tests/bench/test_published_guide.py
npm ci --prefix engine/pi_host --ignore-scripts --no-audit --no-fund
python -m verification.testkit.pi_knowledge_smoke
(cd desktop && npm test -- --maxWorkers=1 src/features/dlc/__tests__/catalogKnowledgePanel.test.tsx src/features/dlc/__tests__/dbfoxDataFixture.test.ts)
~~~

脚本设计：一张收据一行，对照复合键、多次收款的交易表。两个库按各自映射获取金额，修改为扣费后口径再核对；草稿和撤回状态下模拟无证据提交，预期失败。脚本知道查询策略和过滤状态，不能证明模型自主识别口径、真实用户数据效果或未见结构泛化。

## 查找项目口径与约束汇总

表详情的项目知识界面有「这张表」和「项目已确认口径」两种查看范围，不是两个产品入口。项目列表可以跨当前项目内的不同授权数据源按电商实体筛选，看粒度、适用条件、来源和版本，再进入对应的表。接口为项目操作 `catalog.domain_portfolio`。输入可带 `entities`、`require_contract`、`limit`（1–20）与上一页的 `before_sequence`。它只展示当前目录及数据源代次内、明确确认共享且未失效的解释；不是 Agent 获得跨源权限的路径。外部库结构变更后先刷新，Agent 仍须在其实际授权范围内从 `schema_inspect` 验证实时结构。

登记或修订仍沿用 `catalog.review`，可在 `definition` 中加可选的 `analysis`。所有下文 role 都必须已在 `fields` 中映射实体列。旧口径无此对象仍可使用，并可筛掉以确定结构化操作适用范围。

~~~json
{
  "grain_kind": "snapshot",
  "time_role": "observed_at",
  "grouping_roles": ["warehouse", "sku"],
  "required_partitions": ["warehouse"],
  "measures": {"availability": {"method": "sum_at_as_of"}}
}
~~~

- `event` / `interval` 必须选择时间角色，允许 `sum_in_window` 或 `distinct_in_window`；例如按成功退款时点统计，保留币种。若期间以结束而非开始时间划界，需要在原时间口径/适用条件中明示。
- `snapshot` 要有时点，只允许 `sum_at_as_of` 这类可加性；例如库存按同一时点比较仓与 SKU，不能把每天库存相加。没有经过一致时点验证时不能凭规则声称可加。
- `entity` 没有自动时间口径。所有粒度都支持 `not_additive` 或需要独立分子、分母角色的 `recompute_ratio`；例如获客转化按渠道重算，不能直接平均各组转化率。
- 必保留分区必须是可分组角色。时点、分区、单位和适用条件是已经确认的语义提示，不是可执行 SQL、访问授权或数值证据。系统不自动去重、换汇、过滤、关联或证明口径符合业务事实。

~~~
python -m verification.testkit.domain_portfolio_smoke
~~~

这条验收走真实本机产品 HTTP、三个合成数据源、目录和项目授权。它核验提案不可见、审批绑定、分页、实体筛选、刷新和撤回，不是模型自主研究、生产发布或查询正确性成绩。
