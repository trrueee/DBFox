# Pi 数据发现与连接粒度实验

> 文档类型：验证记录
>
> 状态：当前
>
> 最后核验：2026-12-17

## 比较方法

在临时 SQLite 中混放两个独立数据集的四张表，无主外键声明。每轮重新随机命名所有表，两个程序读取同一个库。定向实验给出两个字段名，要求找到所属表、提出连接候选并检查行数放大。盲探查只问哪些表可能相关、哪里会重复计数。首轮请求不含答案表名，盲探查也不给字段或键名。

- Python 标准库基线使用 sqlite3 枚举表和字段，寻找唯一的同名同类型列，读取两边的键并用 Counter 计算频数。对这批非空整数键，计算结果可直接与工具逐项核对。也可以将计算下推 SQL，[独立 DuckDB 程序](../../verification/testkit/data_discovery_baseline.py)直接从 Parquet 按键预聚合，再连接频数，避免展开笛卡尔积。
- [Pi 实验](../../verification/testkit/pi_data_codemode.py)通过桌面服务创建项目、刷新 Catalog 并绑定库。脚本化 Responses 服务给原生 codemode 发送 JavaScript，在一次调用中依次使用 schema_search、sql_validate 和 sql_execute_readonly。仅接受唯一的未验证同名同类型候选。执行时只交校验 Artifact ID，结果通过 submit_answer 引用，并从运行证据接口核对。无参运行另测宽表字段定位和按需检查。

## 如何解读

DuckDB 1.5.5 扫描两套数据得到以下结果。倍数为内连接行数除以参与匹配的左表行数。

| 已知字段 | 左行数 | 右行数 | 内连接行数 | 单键最多右行数 | 倍数 |
| --- | ---: | ---: | ---: | ---: | ---: |
| market、units | 25,900 | 541,909 | 541,909 | 1,114 | 20.923 |
| purchased、product_pages | 12,330 | 12,330 | 12,330 | 1 | 1 |

本次两组定向 Pi 输出与同库 Python 对照的表名、键、行数、去重数、连接行数、最大右侧重复数和倍数全部一致。发票组工具观察共 2,473 字符，codemode 返回 325 字符。会话组分别为 2,516 和 303 字符。在另一个 522 列的合成表上，脚本从检索命中拼出限定列名，实时检查末列，520 个干扰列均未进入工具观察。该轮工具观察 1,460 字符，返回 97 字符。字符数会随运行标识及工具输出变化。

盲探查程序用 schema_list 读取一页表名，按限定名交给 schema_search，对返回的直接候选逐一测量。一次 codemode 组合六次调用，识别两组候选，双方行数、最大重复数与内连接行数均符合独立计算，两个结果都有可打开的证据引用。一次实测记录 5,673 字符观察，向模型返回 632 字符。程序限定一页四张表，遇到更多表会停止。该实验验证在未知表名和键名条件下的组合能力，不代表大型库全图扫描。

发票中有 20,059 个键匹配多行，直接按连接后的行数统计发票会重复计数。发票与 SKU 的组合只有 531,225 种，依然无法唯一确定明细。另有一个刻意保留的陷阱。会话键与发票键分开编号，全部 12,330 个会话键都能匹配发票编号，但两者没有共同来源语义。完整覆盖率和唯一性都无法证明业务关系。

专业工具把目录检索、关系证据和频数计算交给已有数据边界，程序无需拉取全部键，也无需自行编写方言 SQL。驱动同样可以返回简短摘要，优势要结合权限校验、可复查证据和编程工作量理解。脚本输出的字符数分别来自持久化工具观察和返回模型的 codemode 输出，不含请求、脚本和工具定义，不代表总 token 节省。两次请求和工具选择由脚本指定，实验未测模型自主发现率、耗时优势或开放任务成功率。

## 复现

盲探查完成后额外引入空的外部登记表，针对同一会话发起一次带 `/skill:data-exploration` 的后续请求。检查 Pi 实际输入中出现 Skill 正文和 historical_query_patterns，再调用 schema_discover 比较两个明确来源。目录给出了 invoice_id 和 invoiceId 的未验证映射。空登记表用于说明仅凭结构即可发现候选，不能据此报告实际覆盖率。复验由同一条 --survey 命令完成。另见[真实模型自主调用](pi-data-model.md)、[公开目录比较](catalog-retrieval.md)和[关联候选对照](schema-linking.md)。

目录升级与上下文通过 [Data 包回归](../../verification/tests/system/test_catalog_navigation.py) 核验。测试在隔离目录模拟第 6 版无倒排索引的状态，保留原外键列对并回填表和列，重复初始化后检查行数与外键完整性。刷新前提示分组不可用，刷新后恢复声明关系。另用同一租户下的两组复合外键检查角色区分，用 520 列表检查连续分页与中途结构漂移。已准备的 Excel 通过 [DuckDB 工具链](../../verification/tests/system/test_workbook_analysis.py) 检索来源列并统计联合分布。此次未在 MySQL 和 PostgreSQL 实例上复测新增查询，也未对已安装的用户状态库执行升级。

使用 [Pi 环境](pi-harness.md)和已安装的 Python 锁定依赖。脚本不下载数据。若缺少本地 Parquet，将 Chen 的 [Online Retail](https://doi.org/10.24432/C5BW33) 和 Sakar、Kastro 的 [Online Shoppers Purchasing Intention](https://doi.org/10.24432/C5F88Q) 原始压缩包分别保存为 retail.zip、visits.zip，放入同一个目录。在仓库根执行 `python training/commerce_data.py --sources <目录> --out .dbfox/commerce`，输出目录需尚未创建。该步骤仅校验归档、选列、重编号和拆表生成数据，许可为 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)。基线会打印每张表的 SHA-256。

```powershell
python -m verification.testkit.data_discovery_baseline
python -m verification.testkit.pi_data_codemode
python -m verification.testkit.pi_data_codemode --uci
python -m verification.testkit.pi_data_codemode --visits
python -m verification.testkit.pi_data_codemode --survey
```
