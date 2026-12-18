# 桌面如何继承 Pi 的能力

> 状态：当前
>
> 2026-12-18。依据桌面锁定的 Pi 1.10.0、[正式入口](../../engine/pi_host/bridge.py)和 Windows 验证。下文区分已接入能力、未接入能力和后续判断。

## 设计起点

给 Pi 一个可以工作的项目。它能查目录、读说明、建文件、修改程序、运行解释器、检查输出、修正错误并继续。业务授权回答能在哪个项目做哪些事。模型自行决定是否需要脚本、SQL、软件包、外部工具或专业服务。接入一个新领域时，先让原生 Pi 在目标环境里做真实任务，再根据它缺少的事实、权限和执行条件决定增加什么。

本次取舍依据 [Pi 的设计和入口](https://github.com/earendil-works/pi/tree/main/packages/coding-agent)、[扩展机制](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/extensions.md)、[SSH 示例](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/examples/extensions/ssh.ts)及本地锁定包。可在安装后从 `engine/pi_host/node_modules/@earendil-works/pi-coding-agent/` 核对以下实现。上游 main 可能已变化。

## 正式运行路径

1. [Sidecar](../../engine/pi_host/transport.py) 启动私有 Node 进程。临时 HOME、PATH 和 cwd 供 Pi 宿主使用。此前把这些临时目录当作唯一环境，排除了七个内置工具，又将 read 限于 Skill。直接去掉排除项既不能获得正确的项目目录、解释器和 PATH，也会绕开项目权限。
2. [宿主](../../engine/pi_host/host.mjs) 在 Pi 默认选择上添加 Codemode 与 tool_search。根据当前工具所有者、资源和授权选择 [SDK 工具及其 operations](../../engine/pi_host/workspace.mjs)。Pi 1.10 在 `dist/core/agent-session.js` 的注册表中使用同名自定义定义覆盖本机实现。没有受控实现的宿主后端显式排除。仅从可见菜单移除工具不足以隔离 Codemode。每次实际访问还要通过资源解析、代次核对和适用的审批。
3. Pi 保留 schema、参数准备、行选择、多处编辑和工具调度。工作区负责路径解析、版本和实际写入。Windows 命令由现有 Broker 在已授权目录执行。Shell 可以运行 Python、R、Git、编译器或用户安装的任意合适程序，取决于该环境的实际软件和批准的命令。没有新增 Python 服务、解释器白名单或分析流程。
4. 审批暂停会释放 Pi 进程。恢复时仅向当前请求返还刚刚结算的临时输出，持久化工具结果仍用授权摘要。嵌套调用按锁定 SDK 的 `dist/core/nested-tool-calls.js` 关联父调用。中断的 QuickJS 栈无法恢复，返回已结算操作并标记脚本中断，由模型选择后续动作。进程崩溃后只有持久摘要时可检查 Job，不能重放命令来重建输出。

## 能力逐项复核

| 范围 | 原生机制与当前处理 | 判断 |
| --- | --- | --- |
| 目录和检索 | Pi 默认 read、bash、edit、write，另有 powershell、ls、find、grep。项目已启用 ls。递归搜索沿用 file_search、file_grep。 | `dist/core/tools/grep.js` 仍在本机启动 rg。find 支持自定义 glob，但项目搜索返回有界子串命中，不能冒充完整 glob。复杂搜索可用获批 Shell。将来有隔离项目文件系统时优先直接用原生搜索。 |
| 文件 | read 支持 Skill 和授权项目 UTF-8 文件，按行查看。write 新建或凭已读版本覆盖。edit 原生多处替换，按读取时摘要提交。 | 承认项目文件服务的大小、格式、可见目录和分页约束。项目图片仍用产品媒体路径。重启后仅存于进程的已读版本需重读。旧文件工具保留给证据、显式版本、插件调用和旧会话，重复项按需发现。 |
| Shell 和代码 | Windows 选 PowerShell，其他平台选择 Bash。命令经 command_run 执行，后台、交互式输入、检查、终止和日志沿用现有 Job。 | Pi 没有独立 CPython 内核。由 Shell 调用环境中的程序即可。临时进程不能保存 Python 内存状态，需要交互内核时优先连接已有 [Jupyter](https://docs.jupyter.org/en/latest/projects/kernels.html)。本轮只验证 Windows。 |
| Codemode | `docs/codemode.md` 的 QuickJS 能组合工具、过滤和 store/load。持久分支上可复用小状态。 | 保留原生运行时。禁止其使用会话凭据另调其他模型，需独立授权。工具输出使用模型可见投影。不要在 store 中写密钥或行数据。 |
| 发现与调度 | 原生 tool_search、namespace、direct、deferred、hidden 和 model-only。项目变更时重新核对可用项。 | 取消依赖全量工具首屏的假设。数据常用项仍由桌面选择。业务 IPC 结算串行，Pi 自行选择调用顺序和批次。 |
| 会话、压缩、分支 | SessionManager 维护条目、压缩、模型消息和分支上下文。SQLite 保存投影。恢复只读授权相同的连续历史。 | 未在桌面暴露完整的分支导航、分支摘要、导入和导出。先复用原生树，再把用户可见分支绑定到对应项目权限。不能以旧文件或模型授权继续新分支。 |
| 提示与上下文 | 通过 before_agent_start 更新原生 cwd 区段，context 注入项目事实。保留 Pi 自带提示、技能展开、压缩与增量更新。 | 临时宿主路径没有项目语义。当前项目事实仍按请求重建，后续按实际上下文占用判断哪些可改成按需检索。 |
| 模型配置 | [ModelRuntime](../../engine/pi_host/models.mjs) 读取 Pi 目录、端点能力和显式配置。产品连接支持 Responses、Chat 兼容 API 和本地服务。 | 更多提供方、OAuth、模型切换、虚拟模型和订阅登录未全部开放。应先解决路由、费用与凭据归属。保留禁止隐式外发、非幂等重试和额外预热。 |
| Skills、项目规则、模板 | [Skills](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/skills.md) 由 Pi 发现已安装清单并按需展开。可直接 read 项目内的 AGENTS.md、README 和说明文件。 | 暂未自动扫描用户主目录、父目录、项目 .pi、模板或 Skill 附属目录。读取项目的权限不等于信任其启动设置、安装包或脚本。优先为选定目录建立显式信任，再交给原生加载器。 |
| Extensions、Packages、MCP | 产品以原生扩展注册工具、上下文和交互事件。[Pi MCP](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/mcp.md) 已支持 stdio 和 HTTP。 | 未自动载入宿主扩展、包和 MCP 配置。扩展可在 Node 宿主执行代码，stdio 可启动进程，HTTP 涉及凭据和外发。若接入，复用 Pi 的发现与协议，独立授权服务、目的地及可用资源。 |
| 交互和结束 | Pi 提供流式消息、steering、follow-up、扩展 UI 和边界事件。桌面把追问、审批、排队、取消、引用与视图绑定到持久会话。 | 保留当前桌面交互。终端快捷键、主题、RPC UI 和斜杠命令尚未完全映射。前端普通排队仍发送 when_observed，产生可引用证据后要求结构化交付。应单独评估这条默认产品策略，服务端继续兑现已经接收的交付合同。 |
| 长期记忆 | 会话条目、压缩摘要、Codemode 小状态、项目文件、已确认业务事实有不同作用域。外部记忆扩展如 [Hindsight 示例](https://github.com/walodayeet/hindsight-pi) 可在事件中留存内容。 | 跨会话知识需要来源、用户更正、撤销、删除和项目隔离。避免自动把整段消息或工具结果复制到第三方。先用可审核文件和已有项目事实验证需求。 |

## 权限与执行隔离

依据 [Pi 安全说明](https://docs.pi.dev/latest/security)，工作目录和提示词均无法限制进程权限。当前桌面只将**文件操作**限定到项目。**批准本机命令会授予该命令当前系统用户的实际权限**，可能读取目录外文件、访问网络或调用本机已登录软件。Broker 负责审批、可执行文件与环境核验、进程树、取消和日志。Job Object、过滤环境变量与工作目录无法提供文件或网络沙箱。项目内脚本在审批期间也可能变化。模型端点固定和密钥隔离保护产品提供方连接，无法自动约束另一个进程使用系统凭据。

需要无人值守运行不受信任代码时，优先让所有文件与命令工具看到同一隔离环境。只挂载批准的输入、可写工作目录和明确的输出位置。保留凭据在环境外，按任务代理访问，默认禁止无关网络、宿主套接字和用户配置。单独授权写回、发布和外发。部署前验证撤权、断网、逃逸路径拒绝、进程清理及重连不重放。

| 候选 | 适用判断 |
| --- | --- |
| [Windows AppContainer](https://learn.microsoft.com/en-us/windows/win32/secauthz/appcontainer-isolation) | 可按 Windows 能力与资源 ACL 隔离。需验证 Python、编译器、用户安装包、子进程及项目文件兼容性。 |
| [Rootless Docker](https://docs.docker.com/engine/security/rootless/) 或虚拟机 | 适合固定开发镜像。挂载、网络、镜像来源和宿主 API 仍需控制。Windows 桌面需实际可用的运行环境。 |
| [OpenShell](https://docs.nvidia.com/openshell/about/overview) 或已有远端开发环境 | 可集中管理隔离、网络和凭据。要评估部署负担、延迟、离线可用性和数据驻留。 |

本机 Docker daemon 未运行，WSL Ubuntu 虚拟磁盘不可用。没有将未经验证的隔离实现作为默认依赖，也未增加静默放行本机执行的模式。

## 后续领域决策

- 数据分析优先验证环境中的驱动、SQL、Python 和已有计算服务。由项目提供可信的目录、单位、粒度、授权身份和证据。受管数据库继续执行原有校验合同，不向解释器发放连接秘密。参考 [Databricks Genie Code](https://docs.databricks.com/aws/en/notebooks/code-assistant)、[Colab Data Science Agent](https://docs.cloud.google.com/colab/docs/use-data-science-agent) 和 [dbt MCP](https://docs.getdbt.com/docs/dbt-ai/about-mcp) 对现有运行环境和语义资产的利用。
- 办公交付先用项目文件与成熟库生成、检查和迭代文档。在线协作、收件人、分享权限和不可逆发送才需要用户身份和外部服务边界。
- 持续认知先检验换会话、换项目、修订事实、撤销访问后能否正确回忆和遗忘。不要把会话压缩作为事实审核机制。
- 下一轮对照应在同模型、同资源和同权限下比较原生 Pi 与桌面 Pi。用未预设方法的任务，例如定位陌生工程中错误、执行测试、生成可复跑程序、经历拒绝后调整方法。评价最终交付、方法选择、纠错、权限和重开会话后的连续性。脚本化提供方只能证明运行路径。
