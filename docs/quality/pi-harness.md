# DBFox 桌面 Pi Harness 验证

> 文档类型：运行验证
>
> 状态：当前
>
> 最后核验：2026-12-25
>
> 适用范围：桌面产品 Pi 执行链路

[正式入口](../../engine/main.py) 固定创建 [PiHarness](../../engine/pi_host/bridge.py)。[Pi SDK 1.10.0](../../engine/pi_host/host.mjs) 在独立 Node 进程内执行。桌面保留项目授权、SQL 校验与只读执行、审批、证据和 SQLite 投影。Pi 原生工具在授权项目中使用 [Workspace operations](../../engine/pi_host/workspace.mjs)。原生能力、剩余限制与隔离选项见[桌面 Pi 接入](../architecture/pi-integration.md)。旧 Python 循环只供历史回归测试使用。

## 飞书协作验证

2026-12-25 在 Windows 隔离目录通过 npm 安装官方 `@larksuite/cli@1.0.101`。对照 `engine/feishu_cli.py` 的 COMMANDS，逐一调用原生程序的命令帮助，25 个快捷命令的声明参数均存在。运行 `event schema im.message.receive_v1 --json` 和 `event schema drive.notice.comment_add_v1 --json` 核对事件类型。没有登录测试租户，未发送真实消息、读取企业数据或写回文档。

- 根目录运行 `python -m pytest verification/tests/system/test_feishu.py verification/tests/system/test_continuing_work.py verification/tests/system/test_local_execution.py::test_pi_scheduled_wake_restores_session_without_project_commands verification/tests/system/test_local_execution.py::test_pi_feishu_private_question_and_resumption -q`，14 项通过。覆盖真实 SQLite 迁移、Pi SDK、隔离后台工具、澄清恢复、重复投递、指定任务交付、撤权、上传内容固定、写入去重和未知发送结果。模型服务、飞书传输和事件进程使用测试替身。
- desktop 运行 `npm test -- --maxWorkers=1 src/features/feishu src/features/continuing`，2 项通过。验证授权预览、默认不外发、会话过滤及审批版本。TypeScript、定向 ESLint、设计令牌、Pyflakes 和 Node 语法检查通过。
- [接入说明](../architecture/feishu.md)列出实际操作范围。仍需在获授权企业空间验证用户和机器人权限、事件就绪与断线恢复、报告写回、消息送达及原生 Electron 交互。

## 持续任务验证

2026-12-25 在 Windows 使用可写的隔离临时目录完成以下检查。

- 仓库根运行 `python -m pytest verification/tests/system/test_continuing_work.py verification/tests/system/test_local_execution.py::test_pi_scheduled_wake_restores_session_without_project_commands -q`，6 项通过。覆盖迁移、错过周期合并、恢复去重、月末、条件查询与审批、撤销、文件变化、手动重试和工作区重新绑定。真实 Pi SDK 配合脚本化 Responses 服务完成提议、目录变化、原分支恢复和通知，检查后台未提供项目命令及写工具。
- desktop 下运行 `npm test -- --maxWorkers=1 src/features/continuing`，1 项通过。验证审批展示和版本提交。定向 ESLint、设计令牌检查和 TypeScript 构建检查通过。
- 未验证真实模型自主制定计划的质量。Electron 原生启动仍有已知阻塞，未做桌面端到端验收。使用说明见[本地持续任务](../architecture/pi-integration.md#本地持续任务)。

## 上游与桌面职责

| 机制 | 实现与复核要点 |
| --- | --- |
| 模型注册 | [models.mjs](../../engine/pi_host/models.mjs) 先按 API、完整 ID 和端点匹配 Pi ModelRuntime 目录。同端点改用另一协议时保留一致的模型能力。代理仅继承同 API、同 ID 的一致能力，不复制路由或认证。未知部署交给 [Pi models.json](https://docs.pi.dev/latest/models) 补默认值。目录不会自动知道私有部署的真实规格。配置文件仅在单次私有目录内存在，密钥经 setRuntimeApiKey 注入。旧前缀表已移到 verification/testkit。 |
| 本机推理 | 仅在启动受管服务时核对模型名称与摘要，读取 [Ollama 能力](https://docs.ollama.com/api/show)，预加载后读取[实际窗口](https://docs.ollama.com/api/ps)。旧配置中已保存的窗口继续传给服务。取消固定输出配额和 think 覆盖，默认由 Pi 决定 thinkingLevel，用户可在新请求中选择。 |
| 历史与压缩 | SessionManager 维护分支和原生压缩。SQLite 保存原生条目，恢复受授权范围约束。提供方故障或交付失败且存在完整工具检查点时，可在思考强度与分支菜单中明确从该处继续。普通续问不带回失败轮次，取消后不可恢复。context 事件只提供项目事实。无自编截断、摘要或压缩参数。锁定版本默认 reserveTokens 为 16384，窗口小于等于该值可能过早触发压缩，升级时复验。 |
| 调度与终止 | Pi 决定工具调度、轮次和自然结束。单条业务管道顺序结算，不强制全局串行。无默认总时限，保留显式预算、工具超时、撤销、租约和进程故障恢复保护。收尾转交用户追加输入并核验证据、计划与快照。前台普通会话已取得可引用证据却缺少结构化提交或正文证据引用时，Pi 的 `agent_before_settle` 可将交付合同原有的反馈作为扩展消息交给模型。同一缺失项与来源集合组合只反馈一次。不能代填引用或放行未通过的答案。工具被拒后允许如实说明，不能把工具拒绝当作操作成功。伪造引用阻止交付。 |
| 网络与执行 | 固定地址兼容模式使用 SSE，禁用重定向和额外预热。保留 Pi 原生请求重试，DBFox 不重放中断的工作。Pi 目录模式使用用户选定提供方的认证、传输和重试机制。仅加载可信扩展和技能。Codemode 可组合已授权工具，关闭会使用会话凭据调用其他模型的 models 接口。管道单帧与媒体大小保护进程内存，超出时报错，不静默裁剪会话。 |

2026-12-18 已通过 Pi 目录与代理 1M 窗口、未知 ID、显式配置和本地能力验证。四组脚本流验证覆盖历史恢复、取消、拒绝、伪造引用和多工具结算。真实模型结果见[受管模型复测](pi-data-model.md)。未重建安装包。

## 数据工具按需加载

桌面通过注册表传递 ToolKey 的所有者、本地名称与原有函数合同，避免从线上函数名反推插件。资源类型决定可用范围。当前允许 schema_search 时，直接声明 schema_search、schema_list、schema_inspect、sql_validate 和 sql_execute_readonly。其余数据工具和可视化工具按所属插件归入 Pi 命名空间，随会话查询、工作台、结果读取及计划等工具按需加载。submit_answer 保持 model-only。没有数据库的场景保留原有直接声明。

选择 Pi 1.10 的 defaultTools、扩展 exposure 和内置 tool_search，依据是锁定包中的 docs/extensions.md、docs/codemode.md 及 core/sdk.js 的恢复语义。显式 tools 名单会替代默认选择，阻止原生恢复。新会话由 Pi 计算初始声明，已有分支沿用其工具记录。产品加载器仅在独立用户目录明确授权时启用代码扩展。授权工作区优先声明原生工具，工作区工具注册信息仅用于判定权限，模型和 Codemode 通过 Pi 工具访问。旧 file_edit 和 files.edit 已删除。Pi 对 deferred 工具允许 Codemode 直接发现并调用。缺少所需资源的工具必须隐藏或排除，仅从激活列表删除无法阻止调用。项目资源、Artifact、版本、审批仍由原有执行链逐次核验。

## 工作区复验

2026-12-18 在 Windows 上用 [test_pi_native_project_operations_and_approved_shell_resume](../../verification/tests/system/test_local_execution.py) 通过正式 Harness、Pi SDK、脚本化 Responses 服务、真实审批与进程验证。ls、write、按行 read、多处 edit、PowerShell 调用 Python 读取文件、Codemode 内嵌命令恢复和拒绝写入均通过。嵌套调用的追加内容只出现一次。未授权路径没有返回文件内容。无项目目录的 HTTP 冒烟验证写入与执行工具不在首屏。脚本化模型不能证明自主解题效果。既有项目修复与 Pandas 用例通过原生 tool_search 找回旧合同。

不另建路由器、工具索引、预算或会话存储。按需加载会增加一轮搜索，长分支累积的工具声明仍有成本。更新 Pi 后需复核扩展默认激活、恢复、隐藏工具是否可调用及内置工具清单。回退时可恢复原宿主配置，无数据库迁移。小窗口差异见[真实模型记录](pi-data-model.md)。

数据工具通过 Pi 原生 outputSchema 和 structuredContent 向 Codemode 交付结构化对象。脚本直接读取 status、facts、artifact_ids、retryable，错误观察保留 error_code 与 error_message。调用前错误可能抛出异常。旧脚本应去掉对数据工具返回值的 JSON.parse。模型仍收到同一份有界观察文本，既不暴露原始工具输出，也不向会话记录再写一份 structuredContent。实时调用的 isError 和中断恢复都来自已持久化的观察状态。SQL 校验工具成功返回 can_execute=false 仍表示查询被拒，不能当作执行许可。

## 复验

在仓库根目录安装锁定的 Python 依赖，使用 Node.js 22.19 或更高版本运行以下命令。

```powershell
npm ci --prefix engine/pi_host --ignore-scripts
node --test verification/tests/system/pi_models.test.mjs verification/tests/system/pi_resources.test.mjs
python -m pytest verification/tests/system/test_local_execution.py -k pi_native -q
python -m verification.testkit.pi_chat_smoke
python -m verification.testkit.pi_chat_smoke --catalog
python -m verification.testkit.pi_chat_smoke --delivery
python -m verification.testkit.pi_chat_smoke --workspace
python -m verification.testkit.pi_chat_smoke --genui
python -m verification.testkit.pi_data_codemode --survey
python -m verification.testkit.pi_restart_gate --interrupt
```

- 本机 Qwen 通过 OpenAI Chat 兼容端点与 FastAPI 对话接口完成两次请求。先计算 23 加 19，再根据上轮结果加 5，最终复测依次返回 `{result: 42}` 和 `{result: 47}`。中间一次复测只输出了模拟工具调用的文本，未执行该文本。补充普通对话指引后数值正确，但模型仍未严格遵循只输出数字的格式。测试使用隔离元数据库和无认证的本机推理服务，凭据库使用测试占位值。
- 上述两条 Python 命令使用本地脚本提供 Responses 流。Pi SDK、SQLite 查询、校验 Artifact、证据与会话恢复实际运行。覆盖技能展开、SSE 增量、重复提交、断线和取消。
- 重启测试累计 21 次模型请求和 4 次 SQL 执行。查询后强制中断测试 Sidecar，等待租约过期后恢复，额外模型请求和 SQL 执行均为 0。已完成的原始证据可重新打开。
- 表格转换、跨源查询、工作区命令审批与文件编辑经 Pi 执行。

本轮脚本验证覆盖 tool_search 发现、同分支恢复、Codemode 调用未展开的快照与计算工具、跨会话资源拒绝、正确与错误快照证据。另在独立宿主探针里依次无资源、授予、加载、撤销，观察模型声明及 Codemode 的 ALL_TOOLS 均撤下对应工具。按当前运行时语义，校验每个调用的资源，拒绝越权请求不会撤销同轮已成功的只读操作。要求仅凭元数据不能交付时显式指定 required。已保存数据视图允许复用同会话授权快照，临时视图要求当次运行已检查的快照。验证沿用已有数据证据与视图合同，不修改前端。

## Windows x64 候选基线

2026-12-17 在 Windows 上以 Python 3.14.6、Node 24.13.0 和 Electron 43.8.7 完成前端生产构建、Sidecar 冻结及发布合同检查，生成本地未签名 NSIS 安装包。首次解包约 20 秒。桌面进程握手上限调整为 60 秒，后续首次建库与健康检查上限为 90 秒。

- 冻结后的 dbfox-engine.exe 在新建目录中运行，通过正式 HTTP API 创建项目、对话并发送输入。临时凭据使用系统凭据库，测试结束后撤销。Pi 向本机 Responses 测试服务实际发出一次请求，接收流式回答，桌面接口返回 completed。该测试验证打包路径，无外部模型推理。
- DBFox-1.0.5-win-x64.exe 的 SHA-256 为 `F2A949FB27031FCF365FE78C0DC8E73E1EF16BEB8D90C869A360375EAC84F532`。构建后和 win-unpacked 内的 Sidecar 哈希一致，均为 `D0E771BF94FA699482B8BB3A42C609C020C7438C1927E83DF8BDE3384415CA4E`。产物在本地 .dbfox/accept/release-electron 下，不提交二进制。
- 使用 7-Zip 读取 NSIS 内嵌归档时提示归档后还有数据。解出全部 27 个文件后逐个核对 SHA-256，均与 win-unpacked 一致。此步骤只验证安装载荷。
- 在 desktop 目录运行 npm run test:electron，16 个测试文件的 49 项主进程测试通过。npm run test:sidecar 在全新临时目录通过冻结 Worker 握手、身份验证、Catalog、只读查询、结果 Artifact、表格附件预览、工作区文件重载及重启恢复。机器报告保存在本地 reports/product-sidecar-smoke-x86_64-pc-windows-msvc.json。
- 在当前命令环境，打包应用未产生 DBFOX_ELECTRON_HOST_READY，原版 Electron 运行 --version 也以 0x80000003 退出。尚未确认根因。安装后首启及渲染器验收待完成。从仓库根目录进入 .dbfox/accept 后运行 node ../../desktop/scripts/smoke-packaged-electron.mjs 可复验本次解包应用。
- 本机独立 Edge 测试在 Playwright 连接临时浏览器时超时，未进入 Agent 执行阶段。浏览器实机流程仍待验证。

## 原生会话与桌面复验（2026-12-18）

范围和操作见[运行时实施设计](../architecture/pi-runtime.md)。对照锁定 SDK 和 [Pi SDK 文档](https://docs.pi.dev/latest/sdk)。测试均在 Windows 上进行。

- `python -m verification.testkit.pi_chat_smoke` 使用脚本化 Responses 和正式产品 HTTP 入口。接续历史后从第一次完成的请求建立分支，下一次重开仍排除另一支。运行期间送入 steer 和 follow_up，同一请求的三次模型调用按顺序分别收到追加消息。自然回复、显式证据合同、取消、断线及幂等检查通过。
- `python -m verification.testkit.pi_restart_gate --interrupt` 使用独立进程。强制中断后实际等待约 121 秒，未知结果的请求失败，新增模型请求和 SQL 执行均为零。重开原证据成功。
- 会话仓库 14 项通过。工作区和进程组合回归最初发现扫描预算小于默认返回条数时拒绝查询。修正后工作区文件回归 29 项通过，4 项跳过。进程套件 20 项通过，1 项跳过。覆盖原生编辑、获批 PowerShell、命令恢复、拒绝、工作目录撤销及应用目录保护。
- 模型与资源 Node 测试 8 项、桌面输入相关测试 58 项、构建脚本测试 40 项通过。桌面类型检查、变动文件 ESLint 与生产构建通过。未全量运行仓库测试。

- 正式 HTTP 入口读取 Pi 内置目录，当前锁定版本返回 43 个提供方、1693 个模型，10 个提供方声明 OAuth。通过占位 Key 验证 Pi 原生登录、anthropic-messages 模型选择、跨提供方拒绝和注销。用合成凭据验证 Windows 系统凭据库大令牌拆分、轮换及撤销。没有外发占位 Key。
- 本机受管 Qwen 在 32768 上下文预加载时 Ollama 返回 500，CUDA 无法分配 1 GiB KV 缓存。临时缩小窗口及量化缓存也未能成功加载。没有修改用户配置或产品默认值。

### 仍待完成

- Pi 原生登录及提供方协议已接入。未用真实第三方账号走完 OAuth 回调和刷新。用户扩展动态提供方尚未出现在桌面目录。扩展命令可处理文本，完整终端交互、包安装及更新 UI、会话全树导航仍缺。
- 本机 Pi 直接执行 read、write、edit、ls、find、grep、Shell 和实时确认尚未复验。以前的 Broker 审批测试不能证明此路径可用。需确认 fd、rg 可用性及目录撤销行为。Windows Job 能管理进程寿命，不能隔离账号权限或网络。可信扩展与 MCP 无沙箱，不能当作无人值守安全边界。
