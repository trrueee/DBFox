# DBFox 当前执行状态

> 文档类型：项目恢复入口
>
> 状态：当前
>
> 最后核验：2026-12-18
>
> 适用范围：V2 研发入口与原有 M00–M02 验收记录

## 当前范围

2026-12-18 更新。[跨语言检索与增量刷新](../quality/catalog-hybrid.md)记录了向量对照、按表查找和刷新成本。数据工具已能量化[双向连接放大](../quality/key-coverage.md)，后续问题可找到[本会话检验过的键](../quality/query-context.md)。[自由 Python 对照](../quality/pi-python-pair.md)单独记录实验条件和局限。

基于桌面产品的 [Pi Harness](../quality/pi-harness.md) 推进[专业数据交互](../architecture/data-sql-results.md)，复验见[数据发现与连接粒度实验](../quality/data-discovery.md)。保持 UI 和 Pi 上游稳定，清理桌面接入中覆盖 Pi 原生机制的配置。已复验模型注册、受管 Ollama、授权与交付，见[模型复测](../quality/pi-data-model.md)及[跨领域检索](../quality/catalog-exploration.md)。模型训练、办公协作、UI 改造继续暂停。下文为原验收记录。

从[产品目标](goals.md)和[执行规则](roadmap.md)进入[需求追踪矩阵](requirements.yaml)。机器状态只在矩阵维护。从根目录执行 `python scripts/check_roadmap.py` 获取当前覆盖和验收数量。按[审计证据](evidence/m00.md)恢复源码基线、原文对应位置、测试范围和 CI 门禁。

## 当前阻塞和决策

- M00 的独立审查和远端必要检查待完成。旧版兼容取得本地二进制证据，已发布包的正式升级和回滚仍待取证。 [本地升级证据](evidence/int-03.md)
- 本机打包 Electron 在生成启动证明前以 `0x80000003` 退出，正式安装与跨平台验收仍开放。 [Windows 新装证据](evidence/int-03.md)
- 退役资料的文档链接合同已恢复。本地文档页眉合同仍有 1 项失败。官方 npm 锁文件审计的严重项从 3 降为 0，`tar` 的 1 个高危项仍阻断。 [工程门禁复验](evidence/qa-01.md)
- 飞书 P0 实验需要真实授权空间，P1/P2 需要明确业务触发。

## 当前执行

INT-01 已统一内置模块装配清单。INT-02 已退役 Ecommerce 产品入口，并通过原成果合同保留旧报告的只读视图和来源。 [内置模块](evidence/int-01.md) · [退役和历史报告](evidence/int-02.md)

INT-03 已实测干净 Windows Frozen、旧版数据升级和从备份回滚。项目负责人批准基于已验证的本地前置推进，因此 DATA-01 可以继续验证数据源契约。M01 按原样等待 M00 和完整发布证据。 [执行规则](roadmap.md) · [新装、升级与回滚](evidence/int-03.md)

DATA-01 已通过数据库、Excel 和 DuckDB 的本地验收。DATA-02 已通过真实文件的上传、检视、查询、结果分析和导出验收，覆盖 CSV、JSON、JSONL、Parquet 与 Excel。DATA-03 已通过本地物化、权限、重试与清理验收，真实飞书来源等待授权测试空间。TOOL-02 已通过数据库和工作簿的原子工具链验收，待独立审查。 [数据源验证](evidence/data-01.md) · [表格文件验收](evidence/data-02.md) · [数据集与原子工具](evidence/data-03.md)

QA-01 已取得全量 Python 类型检查、扩展 lint、Electron 和 Frozen 本地证据。QA-02 已用旧版打包 Sidecar 完成隔离副本的首次迁移实测。 [M00 任务合同](tasks/m00.md) · [QA-01 修复记录](evidence/qa-01.md)

TOOL-01 已验证授权资源发现、冻结代次和真实 Worker 文件操作。移动到自身子目录、目标父路径不可用或目标已占用时均返回明确失败，后续等待独立审查。 [资源与文件工具验收](evidence/tool-01.md)

TOOL-03 已通过独立、锁定的 Pandas 环境复算与 Windows 进程监督验收。真实 RunLoop 核对启动、输入审批、报告、证据和会话权限，后续等待独立审查。技术复用准则及相关任务合同已按负责人确认更新。 [Python 分析验收](evidence/tool-03.md) · [复用决策](implementation-reuse-audit.md)

EVD-01 已实现对话成果归属核对和原文件行范围回读。其余位置导航继续实施。 [引用导航证据](evidence/evd-01.md)
