# 工作台内容与执行闭环验收

> 文档类型：验证记录
>
> 状态：当前
>
> 最后核验：2026-11-23

范围见[项目、对话与 Dock](../architecture/workbench-content.md)。本轮删除未发布的固定
经营工作台，复用原有文件、Artifact、Dock 和对话草稿。未改用户模型配置，未下载权重，未调用云模型。

## 原生浏览器与内容适配验收

后续按用户要求，将无网络 iframe 替换为 Electron `WebContentsView`，统一网页与 HTML 浏览表面。
既有文件树、数据库树和 Representation 继续由各 DLC 提供。以下使用隔离 QA 用户目录和真实
Main/Preload、Renderer、EngineSupervisor、已签名系统 DLC；没有修改用户安装实例的数据。

| 实际任务 | 证据与结果 |
| --- | --- |
| 打开普通网站 | 本地 HTTP 服务返回 `X-Frame-Options: DENY`、`frame-ancestors 'none'`；原生页面仍可见，独立 CSS/JS 加载，点击后计数真实变化 |
| 浏览器导航 | 地址、前进、后退、刷新、`target=_blank` 新 Dock 标签、切换后历史保留均通过 |
| 显示边界 | Host 菜单打开时原生网页隐藏，切回后恢复；文件/数据视图切换时网页让出区域 |
| 网页权限 | 页面没有 `window.dbfoxDesktop` 和 Node `require`；Main 单测验证危险协议、应用 URL、子 frame 本机导航拒绝 |
| Markdown | 从项目树打开 README，渲染和源码切换通过 |
| HTML 文件 | 项目树打开 `counter.html`；实际点击增加和反馈按钮，用户确认后追加草稿；源码切换释放原生视图 |
| 数据库 | UI 创建合成 SQLite 连接，展开连接→数据库→表；读取字段结构和一行数据样例 `23.5`，使用现有 Data Action Run |
| 状态一致性 | 回归覆盖异步新标签创建时切换对话、拒绝打开不报成功、旧文档回执不关闭新挂载；URL 不进入布局持久化 |

开发中实机捕获了两个单测以外的问题：多入口 Preload 构建产生本地共享 chunk，sandboxed Preload
无法加载；旧预览的迟到回执会再次关闭同 ID 的新视图。前者改为分别输出独立 Preload，后者修复
原有清理的所有权和时序。新增的对话切换测试还发现未初始化 scope 相同的问题，打开前分配已有
Workbench scope 后再跨 IPC 等待，避免把迟到的标签插入新对话。未引入新的 Session/Artifact 状态机。

日志为 `.tmp/tool-feedback/dock-browser-real.log`、`dock-browser-files-real.log`、
`dock-browser-table-real.log`，截图为 `dock-browser-host.png`、`dock-browser-guest.png`、
`dock-html-native.png`。Host 的 CDP 截图不包含原生子视图，因此不能拿空白 Host 截图当作页面未渲染
或通过验收的证据；另记录 guest 截图，并用 Windows Computer Use 检查组合窗口。

不把这组 UI 验收等同于任意模型任务的成功率。当前没有任意本地 Office 文档预览/编辑，也没有
为原生 Dock 浏览器接入 Computer 的自主观察与控制；HTML 相对资源需要实际开发服务。
未重新构建或安装 Windows 安装包，未验证 macOS/Linux。下方为本轮早期问题与模型任务的历史记录，
其中旧 iframe 策略已被当前原生浏览器取代，失败记录继续保留。

### 本地模型与最终门禁

使用现有 `qwen3.5:4b-q4_K_M`，从 Electron 输入区发送普通 URL 打开请求，不指定工具名：

- `run_ee63bd22381d49edb69bd7b18a4f9e75`：选对 `workbench_open_url` 并等待审批，但没有成功打开；
  模型如实描述未打开。此失败保留，未通过扩大预算、取消审批或手工打开来计为成功。
- `invocation_685fde43dbd640ebbfbfadba198a22d0` 与 `invocation_3f23586a6f3e49d7bbffbf93bfb2f6c4`：
  实际观察到审批后 `waiting → in_progress → completed`，claim 200、receipt 204，原生页面
  URL 与请求匹配且 viewport 非零；第二次在审批出现 15 秒后才批准。
- `run_081eb1e17a7e4cc399411aefb6fad235` 也取得真实打开回执。但原计划更长等待的脚本在
  点击前审批已完成，因此不把它计为 96 秒延迟审批验收。首轮失败的原因没有独立复现，
  不能据后续成功宣称这条展示链永不失败。正确边界仍是缺少回执时不自动重放。

真实模型请求日志为 `dock-browser-agent-evidence.log`、`dock-browser-agent-trace.log`、
`dock-browser-agent-delayed.log` 和 `dock-browser-agent-latest.log`，均在隔离 QA 输出目录。
这些只证明“Agent 请求打开已有网页”的链路，不证明它已创建网页或自主验证页面功能。

本次完整前端 **808 passed / 129 files**，Electron **49 passed / 16 files**，Core **487 passed /
2 deselected**，相关 System 与工程合同 **96 passed**。最终局部前端复查 **26 passed**，与完整
集合有重叠，不相加。TypeScript、Python 类型检查、生产构建、图标及设计合同通过，lint 保留
21 条 warning。首次新增的文件/会话切换回归曾失败，修正 scope 初始化后通过，没有放宽断言。
工具物化冻结哈希的变化仅来自先前 AnswerSubmission 的 JSON 说明文案；在独立进程恢复旧文案
复算得到旧哈希后更新期望，工具名、owner 与执行权限不变。

## 已复现的问题

隔离 Electron 的真实 Qwen 4B 任务创建了 `counter.html` 并成功调用 `workbench_open_artifact`。
随后两次 `submit_answer` 均把 `parts` 数组编码成字符串，被正式校验拒绝，最终以
`AGENT_NO_PROGRESS` 失败。模型的成功宣称不能当成验收，原失败记录保留。

后续“做一个美丽的夜景网页”直接形成无来源解释；“可以”“开始”也没有可靠地产生所需文件。
这证明了行动意图、最终提交和运行状态之间存在缺口，不能仅修改红色提示或提高停滞预算。

调查排除了本例的上下文溢出和工具未提供：冻结请求为 17 个工具，估算输入 11,155 token，
上限 29,696。Ollama 0.40.16 的 `_debug_render_only` 返回的真实模板包含数组类型和嵌套
`AnswerPart` 定义。错误发生在生成/解析输出之后，不以猜测的 Schema 丢失为修复依据。

扩大输出预算后的真实复验还暴露了短阶段 watchdog 与本地缓冲不兼容：同一任务依次出现
90 秒 `MODEL_PROVIDER_REQUEST_TIMEOUT` 和 60 秒 `MODEL_PROVIDER_STREAM_IDLE_TIMEOUT`，
而允许的整轮本来是 240 秒。重复生成没有形成文件写入；该轮被显式取消，保留原记录。
Ollama 的 [Qwen 工具解析实现](https://github.com/ollama/ollama/blob/v0.40.16/model/parsers/qwen3coder.go)
会在完整工具块结束后才发布调用；这与实测相符，不归因为 UI 卡死。

## 冻结请求对照

从真实失败后续任务重建的 Prompt hash 与持久 Turn 完全相同，只调整运行时上下文的位置，
保持同一模型、17 个工具和 2,048 输出限制，未执行模型生成的调用。

| 对照 | 三次首个决策 |
| --- | --- |
| 原消息顺序 | 直接提交回答；搜索资源；打开旧成果 |
| 上下文置于真实请求之前 | 更新计划；更新计划；搜索资源 |

这是决策回放，不能算三次端到端成功，也不能从小样本推导普遍因果。另一次原顺序回放
耗尽 2,048 输出 token，返回空 `completed`；必须识别为不完整输出，不能进入普通无进展循环。
记录位于忽略目录 `.tmp/direction-correction/message-role-probe*`。

## 已实施的通用修正（Agent 4.9 / Prompt 5.4）

- 模型来源的计划保留低信任身份并置于真实会话之前；Runtime 冻结要求和完成反馈以 System
  指令置于原生历史之后，真实 steer 最后生效。中间版 5.3 将所有元数据前移，仍可能使末尾
  Assistant 成为 Qwen prefill；它不作为最终设计。依据固定版本的
  [Qwen3.5 renderer](https://github.com/ollama/ollama/blob/v0.40.16/model/renderers/qwen35.go)，
  本轮没有使用其忽略的 developer role，也没有自建工具文本解析器。
- 尚未激活的 `when_observed` 交付提示不投影给模型；直接复用同一合同判断，服务端完成校验
  不变。来源索引始终从 ArtifactRepository 授权事实投影，不再依赖是否启用了交付要求。
- 明确执行请求需要真实行动，缺少已有 Artifact 不阻止创建新成果；不增加业务关键词规则。
- 32K 本地上下文最多预留 8,192 输出 token，输入收敛到 23,552；较小已有配置按上下文的
  四分之一预留，8K 配置仍为 2,048。不增加整体上下文或停滞/重试预算。
- 空 `completed` 响应按现有 `MODEL_PROVIDER_INCOMPLETE` 终止；已报告 token 仍结算进
  原 Run/Turn，不自动重放或伪装成功。
- 本地 request/first-event/idle 使用同一既有 240 秒整轮截止；整体 900 秒、取消、停滞和
  Provider 重试次数不变。网络流式 Provider 的默认短 watchdog 不变。
- 容器参数错误说明应使用原生 JSON 数组/对象，继续拒绝错误类型，不自动解析二次编码。
- 普通文件也能在原预算内进行最终整理：公开且可访问的来源允许修复交付，不依赖某个 DLC
  是否声明支持部分成功。不改变部分成功资格、最终引用授权或停滞上限。回归同时覆盖有/无
  领域 CompletionSupport、修复成功/仍失败，以及只执行一次原操作。
- 未恢复的能力失败不能由解释、计划或回答控制回执消除。控制种类从冻结工具合同读取。
  后续成功能力可以解除该保护；这不等于通用语义证明，不能据此宣称任意用户目标已满足。
- 失败任务的未交付正文收进折叠草稿，真实失败和已有成果仍直接可见，不修改耐久终态。

## 真实复测与保留失败

所有记录使用相同的 `qwen3.5:4b-q4_K_M`、摘要
`d8b0f5e9760cd1682034f292d7ef72ec46f432149be0df7574bf2d6e92e38c04`、Ollama 0.40.16、
32K 上下文、单并行；未更改用户的 profile 或权重。任务从真实 Electron 输入区发送，经过
生产 RunLoop、工具权限、审批和结算；原始数据库只保留在隔离 QA 目录。

| Run | 真实观察 | 结论 |
| --- | --- | --- |
| `run_c151484f48ce416383213d5466201af2` | 首次生成 94.6 秒、3,341 输出 token，文件写入成功；随后空响应 | 修正额度与时限有实际依据；完整任务失败 |
| `run_f0331bf2afea4c2f8d30c472c98fde1f` | 新对话先编造 ID，后自行搜索并读到文件，但未打开真实 ID、未给结构化引用 | 仍失败，不能归咎于历史污染 |
| `run_b241e34238734231b4485932e6c4c22e` | 生成 3,015 token，批准后创建 `moonlight.html` 并打开 Dock，最终缺少引用 | 4.8 仍以无进展失败；暴露文件缺少最终整理机会 |
| `run_3b026f8c93614847ad4ff6e37c00c890` | 4.9 续作打开真实文件，首次提交引用为空，最终整理后自行补充有效引用 | 4 Turn / 3 调用，completed；未重写文件，26 秒 |
| `run_e0a237c44e084f0597008ff77798a565` | 新任务生成 3,485 token，创建并打开 `dusk.html`；多次将引用 ID 写成对象 | 已进入最终整理，但仍未合法交付，失败；没有抹去格式错误 |
| `run_9cc6fda8d34a4db4983edeec18efc55f` | 用户反馈按钮无效后，模型读取、编辑 CSS、打开成果并自行修正一次提交格式 | Runtime completed；实际页面仍无建筑/窗户，功能验收失败 |
| `run_aeca4446f1e644a8892e6d993af64a5f` | 再次反馈后只搜索对话、打开已有来源，未产生有效修复，最终调用不可用工具 | 明确失败；没有通过扩大权限、自动重放或手工补文件来通过 |
| `run_e3554052dc1d4cfe83d566a40ed30751` | 在原始卡住会话中选中已保留的 `night-city.html` 后发起续作；前两次提交被拒绝，最终整理中模型自行给出有效引用 | 5 Turn / 4 调用，completed；28 秒，未改文件，原始会话恢复交付 |

两项已通过记录都是已有成果的续作交付，不是从创建开始的一轮完整成功，也不是模型成功率统计。
原始会话恢复使用了用户正常选中保留成果、再发送续作请求的交互；不能描述为模型完全自主发现文件。
原始 `night-city.html` 的按钮事件能切换七个建筑的 `active` 状态，实际截图却没有显示建筑；
独立读取浏览器布局确认其高度均为 0。窄 Dock 下部分按钮也超出页面可点击范围，切换全屏后才能
完成按钮检查。因此这里只通过了运行恢复与引用交付，页面视觉/功能仍不通过；不能用 DOM 状态
变化或 Runtime completed 替代画面验收。截图保留在本地 QA 输出，不手工修补页面掩盖问题。
`moonlight.html` 实际使用城市选择菜单，不能仅凭模型的说明认定“开灯/关灯按钮”已实现。
正文仍出现一处未渲染的 Artifact embed 标记，但结构化证据链接存在；此格式问题不从验收中删除。

`dusk.html` 的 JavaScript 语法检查通过，实际 DOM 的建筑和窗户数量却均为 0；源码没有创建
`.cityscape` 容器，也没有把窗户节点加入建筑。后续 CSS 修改未消除这些问题。这说明“修改过文件”
与“按钮功能已验证”仍有重要距离；通用引用只证明来源身份，不证明模型描述的语义。
本轮未引入网页专用自动修复、任务关键词规则或假成功判定，完整创建/验证任务未通过。
新增字符串类型反馈明确要求 JSON string 而非 object/array，仍拒绝错误参数且不反射秘密；
这项错误提示改善有回归证据，不能声称已证明能解决所有 4B 参数错误。

剩余的通用能力缺口是让 Agent 获得实际运行/渲染反馈，并将验证结果关联到被修改的具体版本。
当前打开 Dock 的回执、文件写入和有效引用均不能证明页面工作正常。本轮不将该缺口宣称为已解决，
后续也不应通过为每种网页或业务题增加专用修复规则来弥补。

最终整理仍不合格时，新增兼容的错误值 `AGENT_DELIVERY_INCOMPLETE`，固定公开消息为
“已有成果已保留，但最终答复未通过交付校验。”原有无成果空转仍使用 `AGENT_NO_PROGRESS`。
沿用现有字符串错误合同和安全错误目录，不反射模型原文，不改写历史失败记录。

## 检查和范围

最终 Core 集合 **487 passed / 2 deselected**；相关 System 集合 **92 passed**；工程合同与
领域回归集合 **61 passed**；公开错误与生产装配集合 **21 passed**，其中有重复覆盖，不相加。前端
**802 passed**，Electron **44 passed**。中间版扩大回归 611 项和本地流边界 86 项通过记录保留，
不与最终集合相加充当覆盖数量。
覆盖真实请求顺序、预算保留、参数类型诊断、空输出识别、失败消耗结算与全局时限不变。
TypeScript、Python 类型检查、生产构建及图标/设计合同通过；lint 保留 20 条既有 warning。
原始日志位于 `.tmp/tool-feedback/workbench-correction-*.log`。

真实 Electron 中，Qwen 创建的页面内联脚本可运行；“增加”更新计数；页面反馈经用户确认
追加到原草稿，并带原文件引用。确认前草稿不变，没有自动发送。该交互检查通过不改变原 Agent
任务的失败记录，也不证明完整业务能力。

客户端额外检查：预览为 opaque origin，访问父页面得到 `SecurityError`，native bridge 与
`require` 均不存在，实际 fetch 被阻止、popup 返回 null。切换源码后 iframe 释放，分栏能
重新显示页面；实际外部 frame 导航也被阻止。历史来源只有部分文本时保持源码并提供继续读取，
不执行残缺 HTML。

Windows 原生文件选择器、安装包、macOS/Linux 和完整电商/办公流程未在本轮通过。
验收使用独立应用目录与合成项目，不提交数据库、模型配置、原始日志、临时脚本或安装包。
