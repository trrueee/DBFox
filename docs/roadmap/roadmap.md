# DBFox 实施路线与治理合同

> 文档类型：项目实施计划
>
> 状态：草案
>
> 最后核验：2026-12-08
>
> 适用范围：M00–M06 开发、审查和验收

[需求追踪矩阵](requirements.yaml)唯一维护需求、验收、任务映射、状态历史、任务依赖及阶段退出条件。任务条目的需求列表由需求的 `task` 字段反查，需求依赖由任务的 `depends_on` 取得。每个任务条目定义阅读范围、改动范围、非目标、约束、验证、既有测试入口及预期证据。新用例尚无文件时按 `verification` 实现和记录，已有测试路径本身不计通过。M00 的执行步骤另见[任务合同](tasks/m00.md)。

| 里程碑 | 垂直验收场景 |
| --- | --- |
| M00 治理与工程基线 | 用治理脚本恢复项目状态，审查完整矩阵，在隔离环境复跑保留能力并验证旧版升级 |
| M01 内化与架构收敛 | 干净安装时没有外部 Bundle，用户可通过 Agent 查询 Data、打开 Workspace、显示 Visualization |
| M02 统一数据与原子工具 | 数据库和 Excel 通过相同授权链生成可用于 SQL、Python、图表的 Dataset |
| M03 Rich Response 与智能 UI | 同一回复的文本、结构图、专业图、SQL 和证据经历断线、重启与越权拒绝 |
| M04 通用 Workspace | 从对话到文件、SQL、结果、图表选区和编辑草稿，再回到可追溯的后续分析 |
| M05 飞书集成 | 在实际授权环境从业务说明、表格和数据库生成报告并交付到飞书 |
| M06 系统验收与毕业设计 | 实际 11 步销售变化任务，连同性能、权限、兼容、打包、数据质量与论文实验验收 |

阶段依赖约束关闭顺序，任务依赖约束实施顺序。满足 M00 的前置后，UI-01 和 FS-01 的选型调查可与内化工作并行。FS-04 和 EVAL-02 处于明确延后状态，后续先按真实证据复评。任务优先使用当前开放阶段与已批准依赖，按照必需、阻塞关键路径、可独立验证的顺序选择。里程碑结束必须核对全部必需任务、其上游阶段和专门的整体验收证据。

## 生命周期

| 状态 | 进入依据 |
| --- | --- |
| `planned` | 已有稳定 ID、合同与验收 |
| `ready` | 合同明确，前置任务已完成，或该依赖指定的本地验收条款已有通过证据 |
| `in_progress` | 开始按合同实施 |
| `implemented` | 变更真实存在，逐项关联实现 |
| `verified` | 验收逐项映射实际命令、结果或操作 |
| `reviewed` | 独立会话重查源码、失败路径、要求、证据 |
| `done` | 必要门禁通过并合并，记录合入来源 |
| `blocked`、`deferred`、`rejected` | 附理由、恢复或复评条件 |

按次追加 `history`。验证或评审失败时回到实施，重新取证。已合并任务发布后发现退化时以新任务追踪，保留历史。变更批准范围时在 `scope_approvals` 加入受影响 ID 或 `baseline`，并链接项目负责人决定。PR 自动比较合并目标的 Git 版本，审查者核实批准、证据真实性与需求语义。已有 ID 通过处置保留。

按验收 ID 记录 `pending`、`passed`、`failed` 或 `blocked`，用 `evidence_refs` 指向检查或阻塞记录。一个需求的全部条款通过后才计入已验收。任务通过既有 `depends_on` 声明前置，获批准时可用 `local_gates` 指定该前置中足以开始开发的验收 ID。完成状态仍要求前置完成、独立审查和合入。

证据存放在 `evidence/`，或链接到现有质量文档。至少记录提交/工作树、时间、环境、命令、断言、结果以及未覆盖范围。人工交互注明操作顺序与产物，外部交付使用可访问的脱敏链接。

## 校验与复用决策

通用技术、新子系统和复杂基础设施先按现有工程准则完成复用选型。用任务的 `read`、`constraints` 和 `verification` 指向调查与验证边界，用 `evidence_refs` 关联决策。证据应记录现有能力、候选制品及版本、采用路径、排除理由、同样本验证、维护人和退出条件。分发与许可判断以实际制品及锁定的传递依赖为准。采用范围变化继续通过 `scope_approvals` 记录。 [技术调研与复用准则](../quality/technical-investigation-and-reuse.md) · [实现策略审计](implementation-reuse-audit.md)

从仓库根运行 `python scripts/check_roadmap.py`，在 PR 中传入 `--compare-ref <base-sha>`。脚本校验原文哈希、源范围、ID、引用、依赖、状态转换、阶段出口、范围审批记录和实际证据引用。结果报告原文覆盖与基于状态的实现/验收数量。既有源码资产记录在需求的 `baseline` 和 `observation` 字段。项目负责人审查内容及真实证据，CI 负责结构和可重复门禁。

复用现有锁文件、Pydantic 严格校验、PyYAML 安全装载、Python 标准库拓扑排序和现有 CI 路由。项目历史已有工程合同、PR 汇总与验证 manifest，领域实体的 manifest 不承担项目治理。留在 Git 的台账可与评审基线直接比较，采用现有文本编辑、锁与 CI，避免维护外部状态同步。主要风险是人工证据或措辞可能错误，使用独立审查核验。 [工程门禁](../quality/engineering-gates.md) · [PyYAML 安全装载](https://pyyaml.org/wiki/PyYAMLDocumentation) · [Pydantic 严格模式](https://docs.pydantic.dev/latest/concepts/strict_mode/) · [Python 3.12 graphlib](https://docs.python.org/3.12/library/graphlib.html)
