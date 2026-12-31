# 桌面如何继承 Pi 的能力

> 文档类型：架构说明
>
> 状态：当前
>
> 最后核验：2026-12-28
>
> 2026-12-18。依据桌面锁定的 Pi 1.10.0、[正式入口](../../engine/pi_host/bridge.py)和 Windows 验证。下文区分已接入能力、未接入能力和后续判断。

## 设计起点

给 Pi 一个可以工作的项目。它能查目录、读说明、建文件、修改程序、运行解释器、检查输出、修正错误并继续。业务授权回答能在哪个项目做哪些事。模型自行决定是否需要脚本、SQL、软件包、外部工具或专业服务。接入一个新领域时，先让原生 Pi 在目标环境里做真实任务，再根据它缺少的事实、权限和执行条件决定增加什么。

本次取舍依据 [Pi 的设计和入口](https://github.com/earendil-works/pi/tree/main/packages/coding-agent)、[扩展机制](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/extensions.md)、[SSH 示例](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/examples/extensions/ssh.ts)及本地锁定包。可在安装后从 `engine/pi_host/node_modules/@earendil-works/pi-coding-agent/` 核对以下实现。上游 main 可能已变化。

## 项目文件和计算

普通前台会话选定唯一项目目录时，project_root_snapshot 提供名称样本，Pi 写入、编辑或调用项目命令后，在工具检查点重新按当前授权采样。根目录优先列出说明、目录、程序和 .flow.json 流程文件，partial 标记根目录是否省略。nested_examples 从最多六个直属子目录各取至多四个入口。沿用 Workspace 授权，跳过点开头的名称。对可见的 dbfox.track 版本记录，在本地比对其中已列入样本的普通 SQL 和 Python 文件，沿用文本读取大小与编码限制。文件名、声明的依赖和复核提示可能随请求发送到所选模型，目录样本不包含正文及摘要值。项目 Skill 通过 Pi 的 find、grep 和 read 按需查看，不作为受信任扩展加载。后台唤醒和飞书请求不附加目录样本。文件编辑器可把选区前 3000 字符或当前行号加入对话草稿，标注未保存状态，用户决定是否发送。

Windows 下 Pi 命令使用 UTF-8 管道和 Python 标准流，Set-Content 和 Out-File 默认采用 UTF-8，可以显式选择其他编码。参考 [Windows PowerShell 字符编码](https://learn.microsoft.com/en-us/powershell/module/microsoft.powershell.core/about/about_character_encoding?view=powershell-5.1)。只读 SQL 预览与程序共用校验。SQLite 对缺表、缺列给出可在请求中匹配的简单名称，不返回原始异常。

## 本地持续任务

在项目对话中说明目标、时间和何时通知。Pi 通过 `continuing_work` 提议计划。原请求成功后，从标题栏「持续任务」核对模型、项目资源、文本路径、时间及条件，再启用。调整会把任务标识带回原对话，替换计划需要再次确认。暂停会请求取消当前运行，停止会撤销调度。查看对话可处理追问、审批、证据和内联应用。

[Sidecar 调度器](../../engine/continuing.py) 把任务与原会话绑定。支持指定时间、延迟、分钟间隔和本机日、周、月历。月末短月取最后一天，之后恢复原始日号。参考 [APScheduler 的漏触发合并](https://apscheduler.readthedocs.io/en/3.x/userguide.html#missed-job-executions-and-coalescing)，错过多期只补一次。同会话忙时等待。条件检查在写事务外进行，随后用 [SQLite 写事务](https://www.sqlite.org/lang_transaction.html) 核对版本，将 `SessionRepository.admit` 和运行标识一起提交。重启后按原运行结算，中断时提示人工重试。只读探测可能重做。截止时间限制新触发，已经启动的运行可单独暂停。

计划用 files 指定文本，用 projections 指定列式结果，例如 `{"model/latest.parquet":["period","amount"]}`。后台 read 只能按已批准的相对路径和列读取，复用 files.page，每页 20 行，续页必须带第一页的 version。数据页在 Pi 工具结果持久化时只留读取范围和版本。watch_files 对列式文件只检查文件身份、大小和修改时间，不能保证检测到保留这些属性的原地修改。目录、文件变动和 SQL 轮询需要重复计划。

持续任务可用 handoff 动作设置 note，在本次运行成功后交给下次唤醒，空字符串清除。适合保留基准、脚本位置和待查差异，不保存凭据或原始行。交接可在任务面板查看，随会话模型工作上下文使用，不会自动作为通知发出。重要发现另用 report 和 summary；计划的每次通知设置仍然生效。

目录监听比较直接子文件名称，文本监听比较指定文件哈希。首次成功检查只建基线，轮询之间的瞬时变化可能遗漏。SQL 通过数据 DLC 的 `query.application` 校验并只读执行，返回单行单列 `ready`，值为 1 时启动 Pi，0 时继续等待。持续为真会每期触发。敏感检查单独展示校验后的语句，确认仅覆盖该计划、资源版本及固定查询，暂停清除该授权。

选择重要发现时，一次性任务与重复任务正常结束均静默。显式报告、附带通知摘要的完成、暂停求助和执行中断仍会提醒。选择每次通知会同时提醒正常完成。

后台沿用原模型与会话历史，可能产生费用。每次启动和工具调用核对项目、会话资源选择和可发现资源版本。只开放指定的数据读取工具、澄清、随产品提供的 Skills 和计划列出的项目文本及列式投影。Pi 可报告发现、推迟后续检查、暂停或完成。Shell、通用 Python、项目写入、修改 Catalog Notes 和外发需回到人工监督对话。当前没有部署 [Windows AppContainer](https://learn.microsoft.com/en-us/windows/win32/secauthz/appcontainer-isolation) 等操作系统隔离。

切换对话或项目不影响调度。最后一个 Electron 窗口关闭会退出应用并停止 Sidecar。休眠、关机或退出期间无执行和通知。客户端轮询任务状态，每项保留最近通知与原会话入口，完整结果在对话中。没有独立系统服务或实时数据库订阅。用户可在[飞书协作](feishu.md)单独授权 Sidecar 为指定任务向本人发通知。后台 Pi 不持有发送工具。

## 正式运行路径

1. [Sidecar](../../engine/pi_host/transport.py) 启动私有 Node 进程。临时 HOME、PATH 和 cwd 供 Pi 宿主使用。此前把这些临时目录当作唯一环境，排除了七个内置工具，又将 read 限于 Skill。直接去掉排除项既不能获得正确的项目目录、解释器和 PATH，也会绕开项目权限。
2. [宿主](../../engine/pi_host/host.mjs) 在 Pi 默认选择上添加 Codemode 与 tool_search。根据当前工具所有者、资源和授权选择 [SDK 工具及其 operations](../../engine/pi_host/workspace.mjs)。Pi 1.10 在 `dist/core/agent-session.js` 的注册表中使用同名自定义定义覆盖本机实现。没有受控实现的宿主后端显式排除。仅从可见菜单移除工具不足以隔离 Codemode。每次实际访问还要通过资源解析、代次核对和适用的审批。
3. Pi 保留 schema、参数准备、行选择、多处编辑和工具调度。工作区负责路径解析、版本和实际写入。Windows 命令由现有 Broker 在已授权目录执行。Shell 可以运行 Python、R、Git、编译器或用户安装的任意合适程序，取决于该环境的实际软件和批准的命令。没有新增 Python 服务、解释器白名单或分析流程。
4. 审批暂停会释放 Pi 进程。恢复时仅向当前请求返还刚刚结算的临时输出，持久化工具结果仍用授权摘要。嵌套调用按锁定 SDK 的 `dist/core/nested-tool-calls.js` 关联父调用。中断的 QuickJS 栈无法恢复，返回已结算操作并标记脚本中断，由模型选择后续动作。进程崩溃后只有持久摘要时可检查 Job，不能重放命令来重建输出。

## 能力逐项复核

| 范围 | 原生机制与当前处理 | 判断 |
| --- | --- | --- |
| 目录和检索 | Pi ls、find 和 grep 直接使用授权路径。 | 运行前后核对项目绑定。fd 和 rg 由 Pi 查找。 |
| 文件 | Pi read、write 和 edit 使用本地后端。 | 修改由 Pi confirm 获取单次决定。需要对特定行生成证据时使用 file_cite。 |
| Shell 和代码 | Pi 按平台使用 PowerShell 或 Bash，用户在桌面确认具体命令。 | 当前系统用户权限，无系统沙箱。旧执行记录只读，新命令不创建旧 Job。 |
| Codemode | `docs/codemode.md` 的 QuickJS 能组合工具、过滤和 store/load。持久分支上可复用小状态。 | 保留原生运行时。禁止其使用会话凭据另调其他模型，需独立授权。工具输出使用模型可见投影。不要在 store 中写密钥或行数据。 |
| 发现与调度 | 原生 tool_search、namespace、direct、deferred、hidden 和 model-only。项目变更时重新核对可用项。 | 取消依赖全量工具首屏的假设。数据常用项仍由桌面选择。业务 IPC 结算串行，Pi 自行选择调用顺序和批次。 |
| 会话、压缩、分支 | Pi SessionManager 维护会话树与压缩，SQLite 保存原生条目。桌面从已加载的已完成请求选择分支。 | 同一授权范围内可恢复。暂缺完整树导航、分支摘要及导入导出。 |
| 提示与上下文 | 通过 before_agent_start 更新原生 cwd 区段，context 注入项目事实。保留 Pi 自带提示、技能展开、压缩与增量更新。 | 临时宿主路径没有项目语义。当前项目事实仍按请求重建，后续按实际上下文占用判断哪些可改成按需检索。 |
| 模型配置 | 设置中可选择 Pi 目录模型，用原生 API Key 或 OAuth 登录，使用提供方自有协议。保留受管本地模型和固定端点兼容配置。 | 目录包含声明可交互登录的内置提供方。扩展动态注册的模型尚未合并到设置列表。 |
| Skills、项目规则、模板 | Pi 自动发现独立用户目录中的技能、模板和上下文文件，支持安装的领域技能。 | 不自动信任项目 .pi、父目录和登录账户主目录。项目说明文件通过授权 read 读取。 |
| Extensions、Packages、MCP | 用户在独立配置目录显式信任扩展或本地 stdio MCP，详见[运行时设计](pi-runtime.md)。 | 未提供第三方代码沙箱、远程 MCP 或桌面包管理器。 |
| 交互和结束 | 桌面支持流式投影、Steer、Follow-up、分支、思考强度、审批与取消。普通输入允许自然回答。 | 显式交付合同和引用仍校验。终端快捷键、主题和完整扩展 UI 尚未映射。 |
| 长期记忆 | [项目知识](data-sql-results.md#项目观察的使用与修正)按授权来源和表组织，Pi 在分析中决定记录、复查、修订或停用。 | 仅向模型提供检索线索。项目观察与人工确认的定义分开维护，私密飞书及只读任务不写入。 |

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
