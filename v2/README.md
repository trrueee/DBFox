# DBFox V2 研发交接

> 2026-12-17 起基于既有桌面产品的 [Pi Harness](../docs/quality/pi-harness.md) 推进[专业数据交互](../docs/architecture/data-sql-results.md)。本目录保留先前探索，其他研发暂停。正式执行入口为 `engine/main.py`。

> 文档类型：产品决策与研发交接
>
> 状态：当前
>
> 最后核验：2026-12-15
>
> 适用范围：从 `main` 的 `87afe017` 继续开发的 `v2/` 主干，以及独立的 `training/` 研究

**接手先看这里。** 课题是《电商领域数据的智能分析系统》。目标是让数据专业人员和业务人员在同一工作空间、同一个 Pi Agent 上协作。专业人员能自由使用 SQL、Python、文件和工程工具，业务人员能自然提问、操作数据应用、追问和交付。两者都能查清数字来自哪里、怎样计算、能否重跑。

## 已经作出的决定

2026-12-15，项目负责人明确要求以 Pi 和成熟生态重新组织产品，允许建立独立主干，并要求整理交接、提交和推送。本次对旧台账 `baseline` 的更新仅记录两份原规划的交接页眉。章节正文、需求来源行号、验收标准和批准状态均保留。旧材料的核验日期指本次核对适用范围，不表示重跑了其中所有实验。

1. **从 Pi 开始组织整个产品。** 在本仓库 `v2/` 开发，沿用 `main`，无需另建仓库或复制旧系统。通用执行、会话树、上下文整理、模型、工具选择、Skills、Extensions 优先交给 Pi。CLI、工作台、办公入口应操作同一个工作空间。保持上游可升级；扩展点确实不足时可改上游源码，并记下限制、差异和维护办法。
2. **按实际效用迁移。** 旧 DBFox 提供设计、功能和故障经验。Project、Resource、Conversation、DLC、Tool Runtime、Artifact、Evidence、Representation 的名称、表结构、生命周期都可重新判断。不要把旧 RunLoop 嵌进 Pi，或为保持旧协议另写一个通用 Agent。旧桌面仍可单独运行，尚未实施旧数据迁移或退役。
3. **给 Agent 开放能力，给用户可复核的结果。** 按任务发现资产、查结构、选算法、编写程序、验证假设、生成交互界面。不要把示例题变成产品工作流。数据权限、密钥、源库写保护、外发确认放在实际操作边界。旧候选的单库、固定工具名单、每轮调用数、强制提交动作均无须照搬。
4. **让电商知识进入日常分析。** Skill 提供通用方法，项目知识记录经确认的业务语义，实际计算支持数值结论。不要恢复独立电商模块或固定指标系统。模型微调是独立研发方向，数据与工具改进可以同步推进。

## 保留的实验代码

| 范围 | 已有事实 | 尚缺什么 |
| --- | --- | --- |
| [原生 Pi 包](package.json) | 注册[五个 Skill](skills/) 和[数据扩展](src/extension.ts)，本地工作区入口为 [server.ts](src/server.ts) | 实验配置独立于正式桌面，不承诺迁移会话或数据 |
| [交互应用草案](src/surfaces/index.ts) | Zod 校验组合关系，配有[工作区渲染器](web/Surface.tsx)和[数据处理进程](data/README.md) | 类型检查、单元测试与前端构建不覆盖真实模型或线上飞书连接 |
| [真实电商数据准备](../training/commerce_data.py) | 从两份固定摘要的 UCI 压缩包生成 Parquet，用 Python 原始记录汇总与 DuckDB 连接复算核对。[复现方法](../training/README.md) | 数据准备完成。尚未用这些数据完成 SFT、LoRA、真实 Pi 推理或泛化对照 |
| 桌面产品 | 正式入口见 [Pi Harness](../docs/quality/pi-harness.md) | 实验结果单独记录，不能计入桌面验收 |

### 从干净检出复核

在仓库根使用 Node.js 22.19 以上。本轮实测为 Windows x64、Node 24.13.0、Pi 1.10.0。

```powershell
npm ci --prefix v2 --ignore-scripts --no-audit --no-fund
npm --prefix v2 run typecheck
npm --prefix v2 test
npm --prefix v2 run pi -- --version
```

桌面主链见 [Pi Harness](../docs/quality/pi-harness.md)。V2 工作区使用用户 Pi 配置。离线对照服务的固定参数仅属于实验。需要复现实验时，启动 v2.local_model，设置 DBFOX_LAB_PORT，通过 `npm --prefix v2 run pi -- -e ./src/lab.ts` 加载实验提供方。仅设置端口不会在普通数据扩展中注册模型。

`npm --prefix v2 run pi` 会以 `v2/` 为工作目录启动上游 Pi。已有 Pi 的用户也可以在自己的可信分析目录执行 `pi -e <本仓库的绝对路径>/v2`。按 Pi 自身方式选择模型后，可使用 `/skill:commerce-diagnostics` 附上真实问题。交互式使用会调用所选模型，可能产生费用。上面四条核验命令无需模型推理。原生 Pi 的文件和终端能力使用当前用户权限，工作目录本身不构成隔离。

包通过 [Pi Packages](https://docs.pi.dev/latest/packages) 声明资源。开发时锁定 Pi，作为扩展加载时由宿主提供 SDK。`minimatch` 的覆盖仅针对 Pi 1.10.0 固定的旧依赖，见 [上游公告](https://github.com/advisories/GHSA-3924-r96c-gp9w)。升级 Pi 时检查依赖树，去掉已无必要的覆盖并重跑包加载。

## 接手时从哪些代码开始

| 方向 | 可直接调查的资产 | 接下来的产品工作 |
| --- | --- | --- |
| Pi 主干 | [SDK](https://docs.pi.dev/latest/sdk)、[Extensions](https://docs.pi.dev/latest/extensions)、[MCP](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/mcp.md)。安装后看 `node_modules/@earendil-works/pi-coding-agent/examples/sdk/` 的 04、06、11、13、14 | 在独立分析目录用原生会话管理与资源发现。让 CLI 和工作台共享同一个扩展包。原生事件供 UI 订阅，重开、分支、追加、打断、压缩交给 Pi。优先复用工具搜索、Codemode、MCP 及经评估的多 Agent 扩展 |
| 数据发现与语义 | [目录工具](../dlcs/dbfox_data/backend/catalog_tools.py)、[项目知识](../dlcs/dbfox_data/backend/catalog_knowledge.py)、[索引与持久化](../dlcs/dbfox_data/backend/store.py) | 面向真实多源 Schema 建索引。结合名称、字段、业务词、关系、粒度和同义歧义，返回候选及依据。支持用户确认、撤回、来源变化后的失效。保留未知任务的结构检视与探索能力 |
| 专业数据处理 | [SQL 准入](../dlcs/dbfox_data/backend/sql_admission.py)、[表格文件](../dlcs/dbfox_data/backend/tabular_file.py)、[工作簿](../dlcs/dbfox_data/backend/workbook.py)、[跨源计算](../dlcs/dbfox_data/backend/dataset_compute.py)、[Python 交换](../dlcs/dbfox_data/backend/python_exchange.py) | 让数据库、文件和计算结果能直接组合。优先 DuckDB、SQLGlot、Parquet、Pandas 及现成建模、训练、作业工具。保留金额精度、空值、时区、范围、血缘和重算能力。外部回传结果应标明执行来源 |
| 数据对象与工作空间 | [结果与快照](../dlcs/dbfox_data/backend/dataset_materialization.py)、[成果与引用设计](../docs/architecture/artifact-representation-visualization.md)、[旧工作面](../docs/architecture/workbench-content.md) | 区分实时重查和固定值。模型拿有界摘要，UI 分页，Python 读同一份有类型的结果。用户能从结论回到查询、文件、原始依据，选中范围后继续问，修改程序后生成可比较的新版本 |
| Generative UI | [本次校验代码](src/surfaces/index.ts)、[旧动态界面](../dlcs/dbfox.visualization/backend/generated_surface.py)、[旧报告](../dlcs/dbfox.visualization/backend/reports.py)、[渲染经验](../docs/quality/generated-analysis-surfaces.md) | 由 Agent 生成并持续编辑应用。对话和工作台共用渲染。支持流式草稿、数据绑定、联动、反馈、保存、重开和导出。先比较成熟生成式 UI 技术与已有 React/Vega 能力，当前组件集合可以替换 |
| 办公协作与主动智能 | [飞书桥](../engineering/office/)、[已验证边界](../docs/quality/feishu-office-bridge.md)、[官方 CLI](https://github.com/larksuite/cli) | 先让授权的文档和表格成为分析输入，支持双向消息、交付草稿、确认发送、接收反馈并继续原会话。复用成熟定时和事件机制，区分发起任务与批准外发。旧桥仅做过模拟渠道验证 |
| 微调与评测 | [模型实验](../training/model_lab.py)、[跨数据复算](../training/warehouse_bench/)、[评测系统](../verification/bench/) | 用真实数据、经审核的可观察轨迹和独立留出集开展训练。以同模型、同任务、同数据、同预算分别衡量索引、上下文、领域知识、工具、微调和组合效果。既看执行结果，也看误选表、错误修复、耗时、成本与人工介入 |

## 已讨论的衔接点

以下是中断前的接口草案。接手人可依 Pi 和数据引擎的实际实现修改。除上面列出的文件外，这些名字都不代表已发布的 API。

- **数据与代码。** 一个工作空间绑定多个来源，建议以 `source_id.table` 消除同名冲突。`schema_search({query, source_id?, limit?})` 给出字段候选、命中依据、关联路径及歧义；`schema_inspect({source_id, table})` 返回键、字段和已确认知识。业务解释与物理结构分开，模型可建议、用户确认。
- **查询与复算。** 模型提交 `sql_validate({sql})`，执行时 `sql_execute_readonly({validation_artifact_id})` 只接受不可变的已验证请求。绑定输入版本和授权，执行前复核。同一成果 ID 供分页、程序、引用和交互应用复用。大整数和定点数跨 JSON 传输时保留无损字符串。
- **应用与反馈。** 草案 `publish_app({spec, app_id?, base_version?})`。现有 `surfaceSchema`、`sourceIds`、`validateBindings` 可直接试用。当前校验器中 `result_` 后接 32 位小写十六进制字符表示不可变版本。分页偏移从 0 起，筛选代表行号从 1 起。发布与重开时复核真实来源，流式草稿不自动读取数据。点击追问要保留来源、版本和筛选语义。

## 最值得接着做的事

第一轮产品集成应交给真实使用者反复工作。专业人员接入自己的库和文件，检查口径、写或改 SQL/Python、观察结果与来源。业务人员在同一成果上追问、改变筛选和假设，要求 Agent 继续调查、修正报告并交付。中途关掉工作台、换一批数据或换一位提问者，仍能判断哪些值可以复用、哪些必须重算。这个过程用于检验能力组合，工具步骤由 Pi 自主选择。

可并行推进原生 Pi 与工作空间、数据引擎与语义发现、交互应用与反馈、办公协作、独立模型研究。主线负责人首先协调成果引用、权限和实际集成。每轮记录用户新增能做的事、真实运行结果与失败边界。不要以整理任务表、复刻旧协议或增加预设案例替代产品研发。

### 现有证据与限制

- 本轮真实数据复算得到 541,909 条交易明细、25,900 张单据、12,330 条访问记录及 1,908 次成交。确定性访问子集包含 4,110 条记录。它与全量表重叠，只适合复算，不能充当独立盲测。
- 旧 `schema_search` 在 Olist 与 UCI 原始表头上做过一次探索。26 个自拟中英文问题中目标字段进入前三的有 6 个，分别为 5/18 和 1/8。仅用于定位中文业务词与物理列名的差距，未冻结题集，也没有 V2 提升结论。
- 旧 Pi 工作空间脚本曾执行到业务断言通过，但 Windows 清理临时 SQLite 文件时报占用，命令退出码为 1。不要把它登记为通过。其余已知限制见[旧候选说明](../docs/quality/v2-parallel-candidate.md)。
- 研发中断时，目录实现、渲染器和实际模型训练尚未完成。真实飞书租户、外发授权、付费模型、桌面发布与跨平台安装均无本轮验收。不要将个人模型权重、私有数据、凭据或本地运行目录提交进仓库。
- [技术发展纲领](../docs/roadmap/data-workspace-technical-roadmap-v2.md)、[任务台账](../docs/roadmap/requirements.yaml)和[旧实现索引](../docs/architecture/implementation-map.md)可用于定位需求与历史证据。旧文档中保留自研 Harness 的决定已由本次 Pi 方向取代。指定的 `DBFox-development-plan.md`、`DBFox-data-domain-analysis.md` 未在本次检出或可查历史中找到，未据此推定设计细节。
