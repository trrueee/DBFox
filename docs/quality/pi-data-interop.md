# Pi 如何使用数据和计算引擎

> 文档类型：验证记录
>
> 状态：当前
>
> 最后核验：2026-12-18

2026-12-18。桌面实现与离线实验。下文的扩展条件是研发建议。

## 用一次分析决定在哪里计算

假设要解释某市场收入下滑，随后剔除取消单、重算分群并交付可复跑脚本。先查有权访问的目录、业务定义和列类型，定位发票、行项和外部客户表。区分下单日和退款日，验证键的唯一性、空值、时间覆盖和币种。目录关联只产生候选。先用源库 SQL 核实粒度，按市场和周期给基线。若还需任意分群，在源端聚合到发票或客户粒度，保留后面需要的键。仅导出市场汇总会让后续重分群丢失信息。

同库能完成的连接留在源库。跨库先分别缩减，再用 DuckDB 连接，同时对账未匹配行、连接前后金额及重复倍数。不同时间读取的源只能声称各自的读取范围。分群反复变化时，在允许的计算环境里复用同一批输入，Python 写特征、拟合和敏感性分析。报告只引用核验后的统计及范围。要更新业务表时另行申请写权限，不能从分析授权推导出写入权限。

## 选择调用方式

| 入口 | 什么时候值得用 | 成本与边界 |
| --- | --- | --- |
| Pi 直接调用 | 已知目标的一次查结构、一次校验、一次读取 | 容易检查参数和失败。每个新工具都要承担发现与维护成本。低频操作按需查找 |
| Pi Codemode | 根据结构选择列、遍历候选、比较多个小统计，保留异常再请模型判断 | [锁定版](../../engine/pi_host/package.json) 1.10.0 的 [QuickJS](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/codemode.md) 通过工具访问外部。减少模型往返，内部调用仍有授权、序列化和查询开销。桌面给脚本的是有界观察，不能拼预览恢复全表 |
| 原生 Python、SQL | 自由实现清洗、统计、建模、测试和可复用程序 | 用已有库和解释器。运行代码需要隔离文件、网络、环境与子进程。当前桌面没有因本实验开放通用 Python 执行 |
| SDK | 进程内已有稳定语言接口，需类型、批读取或事务 | 优先驱动和引擎 SDK。若多个真实程序反复手写授权续期、流取消和错误处理，再考虑共用客户端。避免把每个工具翻译成方法 |
| CLI | 工作区脚本、调度、CI、已有专业命令 | 复用参数、退出码、标准流。大表用文件或二进制流。短查询频繁启动和解析控制台文本代价高，凭据不得进入参数 |
| [MCP](https://modelcontextprotocol.io/specification/2025-06-18/server/tools) | 已有外部服务或多个 Agent 客户端需要动态发现 | 复用服务已有能力，核验调用方和数据去向。返回小摘要与受权引用，避免大表反复进入 JSON。仅在确有消费者时增设服务 |

[Anthropic 的 MCP 实验](https://www.anthropic.com/engineering/code-execution-with-mcp)展示将中间处理移入程序的收益。桌面已有 [Pi 原生发现和脚本](../../engine/pi_host/host.mjs)，再构造一套工具文件树没有实测依据。[本地 Pi 与 Python 对照](pi-python-pair.md)中通用组遇到提供方故障，不能把单次差异归因于专业工具。比较时应同时记录任务正确率、实际源查询数、模型轮次、输入输出 token、峰值内存和传输字节。并行请求未必减少源库负载。

## 数据如何跨边界

1. 同进程优先引擎原生关系。[DuckDB](https://duckdb.org/docs/stable/clients/python/relational_api) 可组合延迟关系。[Polars](https://docs.pola.rs/api/python/stable/reference/api/polars.scan_parquet.html) 从 scan 开始按需投影过滤。需要索引、时间序列和既有分析库时用 [Pandas Arrow 类型](https://pandas.pydata.org/docs/user_guide/pyarrow.html)，显式检查转 NumPy 后的空值、时区和定点数。
2. 跨语言同地址空间用 [Arrow C Stream](https://arrow.apache.org/docs/format/CStreamInterface.html) 或现成 RecordBatchReader，消费者负责释放。跨进程短流可用 Arrow IPC，需处理背压、取消和断流。指针无法直接跨进程，解压、类型转换和哈希聚合仍可能分配内存。需重读、交付、离线恢复时用 Parquet。CSV 适合人工交换，另存字段口径以免编号和金额被推断错。
3. 远端先看现有驱动是否支持游标或 [ADBC](https://arrow.apache.org/adbc/current/) 列式读取。已有 [Flight](https://arrow.apache.org/docs/format/Flight.html) 服务且网络传输成为瓶颈时才评估 Flight SQL。驱动、MCP、文件格式都不能代替授权。服务端持有凭据，程序只获取获准的列、行和时间范围。导出可复制文件后无法靠撤销引用追回副本，需单独确认出口。

保留结果定位、版本、读取范围、校验依据和可追溯性。一次性计算可仅保留执行摘要。源可按版本重读时记录版本和程序。源变化且必须精确复核时保存实际读取的那一批数据。当前捕获会重跑查询，无法证明它和预览在同一时刻一致。表格、图表和程序可读取同一版本，无须各存一份。外部程序声称的来源和真正受控执行必须区分。

## 已落地与代价

[跨源绑定](../../dlcs/dbfox_data/backend/dataset_compute.py) 原先将每行转成 Python 对象、补空列、逐行写回。现在专用写连接只读挂载经检查的本地输入，以固定 SQL 和 UNION ALL BY NAME 建表。输入检查仍扫描行数及变长字节，模型查询连接看不到挂载。v2 按每格 17 字节加字符串和二进制载荷计逻辑预算，与 v1 的 Python 对象大小不同，不能用作峰值内存保证。仍写一份稀疏宽表。若重复绑定或宽表预算成为瓶颈，优先验证按输入分表及按版本复用，复用前重验所有父资源。直接让模型连接挂载文件会扩大可访问范围。

[离线实验](../../verification/testkit/data_interop.py) 在仓库根运行 `python -m verification.testkit.data_interop`。需本地公开零售样本 `.dbfox/commerce/retail/{invoices,line_items}.parquet`、可写的临时和运行目录。Python 3.12.7、DuckDB 1.5.6、Pandas 3.1.2，实验目录另装 PyArrow 23.0.1、Polars 1.44.2，产品依赖不变。

- 541,909 条明细按发票汇总，与发票表共绑定 51,800 行。单次绑定 0.113 秒，文件 798,720 字节。用固定测试程序连接，38 个市场的条数和金额逐组等于原始明细直接连接的结果。
- 另将 25,900 行发票聚合通过产品导出函数写成约 318 KB Parquet。Pandas、Polars 和 PyArrow 每批至多 2,048 行送入 DuckDB 的路径分别复核，明细数 541,909，金额 9,747,747,934 个原始 price_mills 单位。只有 Arrow 路径显式分批，Pandas 读取整表。
- 这测量本机固定数据与函数互通，未测模型选择、远程网络、并发、端到端加速或任意程序的安全性。真实 Pi Responses 客户端到 SQL 校验、执行、捕获、固定 Python 对账和再次查询另见[脚本提供方回归](../../verification/tests/system/test_dataset_reconcile_flow.py)。
