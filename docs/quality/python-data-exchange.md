# Data · Python 手动交换（无应用内执行）

> 文档类型：原桌面候选验证
> 状态：草案
> 最后核验：2026-12-15
> 适用范围：手动交换包和外部执行结果回导。新主干见 [V2 研发交接](../../v2/README.md)。

在当前会话的「数据库 → 数据计算」选择 1–4 个授权快照，填写任意自编或经评审的 Python 源码，点击准备并下载。只能在你控制并允许使用这些数据的外部 Python 环境处理。仓库工具 tools/python_exchange_client.py 提供 open_packet(document) 验证包并返回 alias → Pandas DataFrame；pack_output(packet, dataframe, columns) 封装结果。它不执行 packet["program"]；由操作者运行自己的可信代码，并按 [{"name":"sku","type":"VARCHAR"}] 形式显式声明输出列。可做任意外部变换、分析、统计或建模，但只接收约定的标量表。

导入时选择结果 JSON，显式接受「执行未经 DBFox 验证」再导入。可以重开工作台后在同一会话导入。输出使用现有 Data 数据对象与 SQL 查询。取消使 DBFox 拒绝后续导入，不能取消已下载文件或由你在外部启动的任务。

接口为 datasets.python.prepare/status/cancel/import。一次性票据有效 30 分钟，每会话至多 16 个活跃票据。包和表均有 4 MiB 上限，还限制每表至多 128 列、20,000 行和 200,000 单元。整型和 Decimal 使用字符串防精度丢失；支持空值、文本、布尔、有限浮点、最大 38 位十进制、日期时间、UUID 和十六进制二进制。拒绝隐式舍入、列重复、未知复杂类型、不可信序列化。票据不存输入行、凭证或 DSN。

项目与会话严格校验，冻结每个输入版本和 SHA-256；回导再次验证输入、包、源码与结果表摘要，发布事务内验证票据状态并重复验证版本与输入完整性。外部提交证明标记 operator_submitted_unverified：摘要不证明代码实际运行，不是独立执行证明。明确拒绝把这个结果当作 DBFox 自动运行或验收过的 Python。

当前云机 bwrap --unshare-all 无法建立隔离网络；Docker/Podman/runsc/wasmtime 未安装。不以 Node Worker/Pyodide、过滤 Python 或普通子进程冒充真实隔离。不启用自动执行，不改 Core、Pi 或业务源库只读策略。

复验：python -m pytest -q -s verification/tests/bench/test_python_exchange.py；Pandas 可选，存在时测试真实合成 merge，缺失时只验证格式。桌面 Vitest 运行 computeWorkbench.test.ts 与 dbfoxDataFixture.test.ts。
