# 项目内的业务口径与方法

> 文档类型：候选功能与验证说明
> 状态：开发候选
> 适用范围：本机项目操作 API、已登记的数据库 Catalog；不是新电商入口或单独的 Agent。

## 先区分三件事

- **通用词典与三种方法**描述可能的粒度、关系和风险，不推定任一企业的实际表名或业务事实。内容随 Data 后端发布。可用模型现有的 `schema_inspect` 可选参数 `method` 按需读取。它不是 Pi 全局 Skills 加载，不开放文件、路径、Shell 和脚本执行，不改变运行时默认开关。
- **项目口径**由本机有权操作项目的用户登记。未经确认、被撤回、到期、被新候选暂代或目录已变更的解释不进入当前模型知识投影。确认等于授权在该数据库已可见的模型会话中使用这段说明，不自动验证企业资料真实性。字段必须可见；所填键、含义、时间范围、币种和条件是业务声明，不是 SQL 过滤器或权限。来源编号是用户提供的记录标签，不是已核实的外部凭证。
- **数值证据**仍需本次合法查询。口径不是 Evidence，不替代实时权限、明细、数据质量与聚合检查。不填凭据、个人信息或敏感原文。数据库与模型看到的是有界元数据；同名别名可能命中多张表，应检查粒度并在有歧义时澄清。

## 如何登记、确认及纠正

现有本地宿主在有效令牌下调用 `POST /api/v1/dlcs/dbfox.data/operations/{name}?project_id={project}`，请求为 JSON。没有新增设置页或 UI；本版通过项目 API 操作。模型可读取，不可通过这组数据工具自行确认或撤销。

1. 若尚未建立目录，调用一次 `catalog.refresh`。然后用 `catalog.overview` 取 `resource_version` 和 `catalog_revision`，用 `catalog.tables` 取 `table_id`，均传本项目的 `database_id`。**再次刷新会使既有映射退出当前目录，即使同名同列也要重新核对。**
2. 调 `catalog.methods`，空对象返回 11 个实体定义和方法索引；如传 `{"method":"commerce-modeling"}`，仅返回对应正文、版本及摘要。其余名称为 `commerce-analysis` 和 `commerce-review`。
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
5. 修订同一 term：用上次的 revision 及新 definition 重新 propose，再确认返回的新版本。修订待确认期间旧解释立即停止对新查询生效。撤回：用最新 revision 调 withdraw，不传 definition 或 share_with_agent。修改均追加事件，不改原始数据。历史仅在同一项目、数据库代次与目录版本内开放；删库会级联删除口径，发起刷新前应记录仍需要的来源。尚未实现跨版迁移、受影响报告标记或对已生成历史回答的追溯替换。

## Agent 如何使用

`schema_search` 按已确认的完整业务词、别名、字段角色或实体别名查找对应表；原有精确物理名优先。不做中文分词、向量检索或跨库自动拼接。目录提示只标注为 `confirmed_alias_hint`，不能凭此下结论。若库在 DBFox 外变更而目录未刷新，搜索可能仍命中旧提示，需检查实际结构。

`schema_inspect` 检查整张表时重验目录绑定、实际列名/类型/可空性及主键，返回 `facts.catalog_knowledge`（每次至多 4 条，超过标截断）。可按需加 method 读取静态方法，如 `{"targets":["main.receipts"],"method":"commerce-analysis"}`。单列不带项目解释。结构相同的业务变动仍需要用户修订；时区与适用条件不自动下推 SQL。历史模型输入不因撤回而自动擦除。

## 复测

按仓库锁安装开发依赖。使用独立测试目录，脚本为合成数据、正式 HTTP 入口、真实 SDK 对接本机脚本响应，非模型自主评分。

~~~sh
python -m pytest -q verification/tests/system/test_catalog_knowledge.py verification/tests/system/test_catalog_search.py verification/tests/system/test_dbfox_data_domain_model.py verification/tests/system/test_data_dlc_state_migration.py verification/tests/bench/test_published_guide.py
npm ci --prefix engine/pi_host --ignore-scripts --no-audit --no-fund
python -m verification.testkit.pi_knowledge_smoke
~~~

脚本设计：一张收据一行，对照复合键、多次收款的交易表。两个库按各自映射获取金额，修改为扣费后口径再核对；草稿和撤回状态下模拟无证据提交，预期失败。脚本知道查询策略和过滤状态，不能证明模型自主识别口径、真实用户数据效果或未见结构泛化。
