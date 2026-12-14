# 从合成业务库到可重读的日集市

> 文档类型：质量工具
>
> 状态：当前
>
> 最后核验：2026-12-14
>
> 适用范围：开发检验，非桌面功能、通用 SQL 接口或生产写入授权

## 一条命令验证完整链路

在 DBFox 仓库根目录使用 Python 3.12 和按哈希安装的 `requirements-dev.lock`。输出路径须是新目录。

```sh
python -m verification.bench.capabilities.dbfox_data.commerce.job.rehearse output/commerce-demo
python -m pytest verification/tests/bench/test_commerce_job.py -q --tb=short
```

回放在私有临时目录生成[电商基准](benchmark-system.md)的订单/明细/退款与库存两份 SQLite 数据源，只用测试夹具自身的计划摘要模拟本地审批。没有模型、网路监听、外部凭据或生产连接。每步开新 Python 进程。结果保存在：

- `summary.json`：两个版本的可核对金额、拒绝与重开结果。`rows.json` 保留逐日、逐 SKU 原始类型和空值。
- `cli/`：每个命令的标准输出 JSON。`cli.jsonl`：参数、退出码、标准输出 SHA-256、进程总墙钟时间和 Sidecar 启动阶段。时间包括进程与模块启动，不是产品性能指标。21 个命令不是 21 道模型题目。
- `synthetic/`：只含合成 SQLite 原始副本及两版 DuckDB 仓库、SQLite 投影；不含主机私钥、运行时目录或凭据。

## 复查持久化状态

希望自己操作时，用下面的分步命令代替一次性回放。每个命令在新进程执行；`demo` 必须是专用的新目录。先查看计划与对应的 [SQL 文件](../../verification/bench/capabilities/dbfox_data/commerce/job/models)，再将实际的 64 位计划摘要替换示例占位符。

```sh
python -m verification.bench.capabilities.dbfox_data.commerce.job init demo
python -m verification.bench.capabilities.dbfox_data.commerce.job plan demo --variant base
python -m verification.bench.capabilities.dbfox_data.commerce.job run demo --variant base --approve PLAN_SHA256
python -m verification.bench.capabilities.dbfox_data.commerce.job status demo
python -m verification.bench.capabilities.dbfox_data.commerce.job readback demo
python -m verification.bench.capabilities.dbfox_data.commerce.job readback demo
```

`plan` 和 `run` 都能选择 `base`、`corrected`、`malformed`；换源必须换审批摘要。`status` 和 `readback` 默认取最后成功发布的版本，可用 `--job-id job_...` 读取历史版本。退出码 0 为成功，2 为拒绝/不可用，3 为已登记的非成功作业，4 为未预料的内部错误；错误不直接回显 SQL、请求凭据或文件路径。首次回读会为该版本建立独立的、仅限演示的 DBFox 元数据目录与项目。第二次从同一路径重开现有 ID，不能移动演示目录后继续使用旧的绝对注册路径。若旧环境缺少正式首次启动标记，拒绝自动重开，保留原记录；用另一个全新目录进行回放，不手写重置标记。

## 如何判断业务结果

时间窗口为北京时间 2026-10-01（含）至 10-08（不含），即 UTC 9 月 30 日 16:00 至 10 月 7 日 16:00。只纳入 CNY、paid 订单，含零元单；只扣已成功退款。金额为整数分。

| 版本 | 实付单数 | 实付 | 同批订单退款 | 同批净额 | 本期全部退款 | 净现金流 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 原始 | 5 | 9000 | 900 | 8100 | 1400 | 7600 |
| 更正 | 5 | 9100 | 910 | 8190 | 1410 | 7690 |

两种净额相差 500，来自上期订单本期退款。日集市 `mart_day` 把同批退款归到支付日，把实际退款记入到账日，保留无销售日。更正批次为 A04 补记 100 分实付与对应明细、为 A03 在 10 月 5 日补记 10 分退款；当天没有支付，现金净额为 −10 分。损坏批次只将一行明细加 77 分，应报告 `line_balance = 1`，不得更新已发布指针。

`mart_stock` 先按 SKU 汇总有效销量，再按文本编码与跨仓库存汇总做左连接。不同粒度的明细和退款不直接相乘。原始 `0007` 销 7、库存 5、缺口 2；更正后库存 9、缺口 0。`7` 为另一种商品，零库存；`0999` 未找到库存，保持 NULL，控制台显式显示 unknown。该表比较期间需求与指定库存快照，不能推断每一天真实缺货量。

## 约束与边界

- [本地适配器](../../engineering/local_job.py)独立于 Agent Run。可信测试宿主限定项目、开发目录、资源版本和模型摘要。拒绝非本地名字、未授权发布、超限/未封口文件、审批与版本错配。输入从已校验的精确字节在只读内存副本中提取；发布前复核源文件。每源上限 4 MiB、每表 2 万行；DuckDB 单线程、128 MB 引擎内存预算、禁止外部访问、插件安装和临时磁盘溢写。它们不是整个 Python 进程的系统级限制。
- 五份模型 SQL 有显式依赖与唯一键，另有源质量 SQL。SQLGlot 核对声明的表引用和顺序，SQL 只读来源是已审查的仓库文件，不接受用户或模型任意 SQL。Python 独立计算每日和每 SKU 的完整答案；质量门还校验源类型、时间、唯一性、关联、余额、落盘重读和投影一致性。模型摘要涵盖输入规则、代码、SQL、依赖和引擎版本，记录资产级依赖，非完整字段级自动血缘。
- 相同项目、源 SHA-256、模型与目标生成同一个 Job ID；跨进程同计划只发布一次。旧成功命中缓存不把当前指针回拨。源或模型变化获准后按固定时间窗全量重建，非 CDC、非增量。SQLite 本地写入互斥锁独立于登记库；上次写进程异常中断时，下次提交识别并记录 `interrupted`。失败只允许 `--retry-failed` 明确重试。登记成功和更新头指针用同一事务，失败时不覆盖旧文件。中途进程终止或登记提交失败可能留下未被引用的目录，不自动清理；未验证系统掉电恢复。
- 仓库由 DuckDB SQL 实际合并两个来源。现有 DBFox 普通连接不接受任意 DuckDB 文件，托管 Dataset 还要求会话与合法来源。因此只把两个集市无损导出为 SQLite 并经 `profiles.create → catalog.refresh → console.execute → Artifact → dbfox.dataframe.v1/read` 验证。正式应用生命周期在私有 ASGI TestClient 中运行。记录连接、查询、三个工件 ID、版本和投影摘要；重开验证原工件与实时重执行结果。**不是托管 Snapshot、原生 DuckDB 注册或在线联邦查询**。
- 本机测试操作者和夹具目录受信。计划摘要用于确认内容，不是生产身份凭据、外部审批签名或操作系统沙箱。没有通用调度、用户 SQL 写入、模型自主建仓、生产权限集成、Windows/Electron 或高负载验收。不要将产物目录当生产主机运行时。

## 项目内净额口径（合成示例）

同一项目使用上面的 `readback` 登记日集市后，获准读取该数据库的聊天在
`schema_inspect` 检查完整日表时会收到 `facts.published_guide`。单看一列、检查库存表或在另一个项目登记同一文件均不带说明。
[核对 Skill](../../verification/bench/capabilities/dbfox_data/commerce/job/skills/reconcile-net-sales/SKILL.md)
是受信发布器读取的版本化文本，在工具的结构化元数据中按表返回。它不是 Pi 原生 Skills 加载，不改变系统提示，不给模型文件或命令权限。
同一份日期视图绑定提供原订单净额与净现金流的字段、含义、时区、发布区间和单位，避免在不同界面各自定义。
查看子区间不改变原订单净额计算时的退款截止日；区间内的差异不一定全部是上期退款。两种数都不是利润。

[发布器](../../verification/bench/capabilities/dbfox_data/commerce/job/window.py)
只在本地合成作业的币种、时区、已审查 SQL 的指纹和质量检查符合条件时登记方法，不创建第二个数据集。
校验已登记的项目、数据库及代次、绑定摘要、原发布会话、只读投影字节和实查表列后，
[Data](../../dlcs/dbfox_data/backend/published_window.py) 返回字典版本、方法、作业 ID、模型与绑定摘要。
可将作业 ID 与 `status --job-id` 的 SQL 摘要对照，也能用绑定摘要核对该作业的[日期视图](published-window.md)。
不导出原会话 ID、旧工件 ID、查询行或路径。说明不是金额的 Evidence，仍需当前 Run 的实际查询和引用。
登记是项目范围、只写一次的本地元数据。依赖可信私有目录，SHA-256 不是数字签名。变更定义需复核、升版并重新发布，不修改旧记录。
这不覆盖任意库的自动映射、人工确认与更正流程、撤销已生成的历史回答或跨机同步。

仓库根目录按锁安装开发环境后运行。最后一项显式使用只读目录候选，SDK 连接本机脚本服务，不调用真实模型。
脚本核对两种金额及本轮证据；另两例故意只读元数据、提交另一会话的引用，预期任务失败且证据为空，
其中一例另行核对同一文件在另一项目不带说明。输出的两个 `failed` 是拒绝用例，不是模型任务成功率。

~~~sh
python -m pytest -q --tb=short verification/tests/bench/test_published_guide.py verification/tests/system/test_catalog_search.py verification/tests/system/test_dbfox_data_domain_model.py
npm ci --prefix engine/pi_host --ignore-scripts --no-audit --no-fund
python -m verification.testkit.pi_net_sales_smoke
~~~
