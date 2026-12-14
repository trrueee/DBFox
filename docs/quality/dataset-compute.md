# DBFox Data · 版本化多源 SQL 计算（本地操作接口）

**入口。** 这是已有 dbfox.data 的 session operation，不是独立脚本、聊天模式、Pi 工具、前端面板或分布式计算引擎。所有请求均用本地认证头 X-Local-Token，POST JSON 到
`/api/v1/dlcs/dbfox.data/operations/{name}?project_id={project}&session_id={owner}`。
项目资源和所属会话必须合法，不能引用其他会话的快照。

1. **datasets.capture**：用受控只读 SQL 捕获一个窗口。提交
   `{"database_id":"…","resource_version":"1:1","sql":"SELECT sku, amount, units FROM items ORDER BY sku"}`。
   版本须取自实际 catalog.overview，不要照抄。只接收项目中已启用的只读 dev/test SQLite。本次捕获以物化时的数据为准；不保证不同来源在同一时刻读取。返回新的 database_id、resource_version、columns、row_count、sha256、run_id、SQL/Result/Snapshot 三个 Artifact ID、时间和窗口提示。分别捕获第二个来源，或复用已有同会话版本化数据集。
2. **datasets.compute**：提交 2–4 个不同本地数据集（每个使用上一步返回的 ID、版本）。示意请求：
   ```json
   {"language":"sql","inputs":[
     {"alias":"sales","database_id":"dataset_…","resource_version":"…"},
     {"alias":"stock","database_id":"dataset_…","resource_version":"…"}],
    "program":"SELECT s.region, COUNT(DISTINCT t.sku) AS skus FROM stock s JOIN sales t ON s.sku=t.sku GROUP BY s.region ORDER BY s.region"}
   ```
   每个别名限定为 1–32 位小写 ASCII 字母、数字、下划线，首位字母，不能叫 data。每个输入必须出现在可达的查询作用域中。支持受现有 Data 只读策略约束的 SELECT、非递归 CTE、UNION 等；不接受路径、额外表、外部读取或写入。结果除了上一步字段，还带 job_id、source（上游 SQL 和 Result、所有直接输入的版本/摘要/行数、原程序及实际执行 SQL 的摘要、策略和运行库版本）。重复提交是新的执行，不承诺 exactly-once。
3. **datasets.program**：用输出的 `{"database_id":"…","resource_version":"…"}` 在原会话恢复原始程序、job_id 和来源。可修改后按原输入版本再次提交。程序与 SQL Artifact 均按本地项目数据保管，请勿包含凭证。
4. 通过会话的快照 Artifact 读 `dbfox.dataframe.v1`，或向已有项目级 console.execute 提交输出 database_id、原 session_id 和 `SELECT region, skus FROM main.data ORDER BY region`。后者是独立受控查询，不复用之前的证据。撤销任一上游绑定会阻止重新取程序与重算；不等于清除用户已保存的导出或抹掉历史记录。

**边界。** Data 工作台动作先核验各输入的项目、会话、版本与完整性，再把各私有窗口做类型保真的稀疏拼表。新增 CTE 只负责绑定输入别名与原列名，不决定联接、指标、过滤或任何业务算法。用户 SQL 仍只经 sql_validate → sql_execute_readonly → dataset_materialize。全程不写源；输出与中间窗口在会话内保存，后续步骤失败时可能保留已成功发布的中间数据，不宣称整个作业跨文件原子提交。沿用原窗口和资源预算（SQL 结果上限 1,000 行；中间展开上限 128 列、10 万行、100 万单元、64 MiB；另有超时和类型限制）。不能用有限窗口冒充全库联邦查询。保留输入清单与结果合同为隔离适配边界：language=python 目前固定拒绝，不能调用主机解释器。未来隔离端必须独立验证只读输入、限额、无外网/凭据、输出类型校验与原权限复查，再允许发布。

**复验。** 在候选依赖已安装的仓库根执行：
```sh
python -m pytest -q -s --tb=short verification/tests/bench/test_dataset_compute.py
```
两个全新 Python 进程使用真实本地应用的 FastAPI TestClient，不对外监听，不使用真实模型。合成销量和库存两个 SQLite 库，分别计算带高精度金额和缺货量的左联接、按地区聚合的不同 SKU 及成交行数。检查重开程序和分页、再查、源文件哈希不变、越会话/项目、未认证、旧版本、非法 SQL 和第二来源撤销。测试不等于准许任意 Python、线上数据库接入、真实模型自治或桌面 UI 验收。
