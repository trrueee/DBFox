# 对话和工作区中的交互文档

> 文档类型：架构说明
>
> 状态：当前
>
> 最后核验：2026-12-28

面向模型的语法和完整例子见 [Pi Skill](../../dlcs/dbfox_data/backend/commerce/skills/interactive-documents/SKILL.md)。

声明式布局使用每份文档独立的样式表。只接受 [appearance.ts](../../desktop/src/features/generatedUi/appearance.ts) 允许的声明，卸载时移除规则。预览宽度和内联框架高度由宿主按尺寸属性控制。

## 用户如何选择和操作

用户可以在回答中操作控件、在工作区继续探索，也可以把应用保存到项目。模型根据任务选择表达形式。用户的当前选择、数据库返回的数据和应用自己的临时状态有不同的保存范围。

| 用户要做的事 | 建议表达 | 首次打开与继续操作 |
|---|---|---|
| 阅读解释、看公式或静态结论 | Markdown 与数学公式 | 无需启动应用 |
| 试算、筛选、操作图形、对比方案 | `dbfox-ui` | 默认在正文中呈现。需要常驻标题栏时选 `panel` |
| 边读边操作一个小型演示 | `dbfox-app` 加 `display: inline` | 完成交付后在对话中启动。菜单可以停止、查看源码或展开 |
| 调查、多页联动、自定义图形 | `dbfox-app`，省略 display 或选 `panel` | 在消息中选择「在对话中运行」或「在工作区运行」。保存、修改、源码和下载归入「更多」 |
| 复用项目中的应用文件 | 打开已保存的 Markdown | 手动运行。按当前项目权限重新读取数据 |

### 从回答到下一次提问

1. **交付**　[MarkdownContent](../../desktop/src/features/workspace/queryResult/MarkdownContent.tsx) 识别块边界，[fence](../../desktop/src/features/generatedUi/fence.ts) 检查围栏。[InteractiveDocument](../../desktop/src/features/generatedUi/InteractiveDocument.tsx) 解析头部并选择渲染方式。普通 HTML 代码块仅展示代码。
2. **运行**　声明式界面由宿主解释。应用脚本进入独立沙箱。对话中的应用随内容调整高度，自动测量最多显示 850 像素，长内容在应用内部滚动。用户可以临时查看源码再返回，当前实例和选项不变。停止运行会销毁实例。
3. **取数**　[DataSource](../../desktop/src/features/generatedUi/DataSource.tsx) 管理授权、版本和读取范围。运行应用不等于同意读取项目数据。汇总以实际覆盖范围为准，切换条件后不能沿用已失效的结果。
4. **复用**　[workspace](../../desktop/src/features/generatedUi/workspace.ts) 负责项目保存和绑定访问。同一回答的两个位置共享已声明参数。任意 JavaScript 内部变量、DOM 选择和未声明的滑块值无法随视图迁移。有跨视图需求时用 `state`、`dbfox.setState` 和 `dbfox.onInput`。
5. **协作**　[workContext](../../desktop/src/features/generatedUi/workContext.ts) 定位最近操作的视图。需要协作时，用户审阅草稿后发送。修复提示由宿主根据有限的错误类别生成，覆盖动态执行受阻、语法错误、未定义引用和空值访问等情况。提示给出排查方向，不能证明根因。异常原文、堆栈、返回行和脚本指定的任意错误消息不会作为诊断内容进入草稿。

### 应用选择与隔离试运行

「预览当前选项」汇总可见滑块、数字输入、下拉框和选中项。应用可用 `dbfox.describeSelection(() => ...)` 补充闭包中的业务选择，最多 1200 个字符。用户审阅后可以加入对话草稿。预览不遍历 JavaScript 堆，不恢复临时状态。应用提供的文字和选项都可能包含敏感内容。

本地前台项目中的 Pi 可用 `preview_app` 读取含单个应用的 Markdown 文件。每次由用户确认文件、宽度和操作后，[PreviewRun](../../desktop/src/features/generatedUi/PreviewRun.tsx) 在新沙箱中启动本次副本。批准即允许将各步观察和应用选择说明反馈给模型。副本不接入当前页面或真实查询。可按原声明加载 Vega，带绑定的应用必须用 fixtures 提供各别名的模拟结果，字段与投影一致。该结果固定，刷新和翻页会中止测试。报告包含控件位置、SVG 标记数与可能重叠的标签、Canvas 位图尺寸，不包含截图。试运行不会授权编辑，拒绝后应停止。

操作可指定控件编号、标签或 ID。设置数值或下拉选项时模拟 input 和 change。可用 `expect_text` 检查操作后的文字，首次采样后最多再等约两秒。未匹配时保留失败步骤并停止后续操作。报告还包含受限的页面文字、控件、脚本错误类别、横向溢出与裁切线索。模型应修改后按原步骤复测。DOM 观测无法证明像素正确、控件没有遮挡或所有异步任务均已结束。

声明式图表支持随参数更新的直接子元素 figcaption。多来源视图可以一起刷新已载入的项目文件与 SQL 查询，各自沿用原有授权和读取流程。Python 可先更新项目结果文件。多个读取独立完成，应用需核对所有来源状态、版本和覆盖范围后再计算差异。

可用已安装 Playwright 的 Python 运行 `python verification/testkit/interactive_preview.py`，可追加本机 Chrome 可执行文件路径。该检查使用正式协议响应、沙箱脚本和合成数据，覆盖故障与修复后的相同操作，不涉及真实模型、数据库或 Electron 主进程。

### 七月利润应用的实测边界

[海湾生活项目](../quality/harbor.md)的应用采用自包含关账快照。浏览器复测将 DeepSeek 的原始应用块放进带前后文的 Markdown 消息，通过正式 React 组件、沙箱脚本和策略运行。测试桥替代 Electron 自定义协议。点击运行前没有 iframe。点击后验证费用证据、直播与直营切换、试算、亏损、重置、查看源码后返回和停止。另用两个历史失败版本分别复现动态执行和空值错误。未覆盖完整桌面交付、真实消息发送或重启恢复。业务数据仍需独立复算，应用可操作不代表口径正确。

## 表达和渲染

沿用 Pi 原生消息、会话和桌面回答投影。普通回答继续使用 Markdown。双美元定界的公式和 math 代码块按需加载 KaTeX，以 MathML 呈现。单美元保留给金额。旧版 dbfox-ui-v1、dbfox-ui-v2 和已保存的 Visualization 成果继续使用原合同。

[MarkdownContent](../../desktop/src/features/workspace/queryResult/MarkdownContent.tsx) 从 Markdown 代码块的原文位置识别独立的 dbfox-ui 和 dbfox-app 围栏。同一回答可以有多个视图。传输中的预览只接收完整行，未交付时控件不可操作，不能请求数据、运行网页或保存。缺少闭合标记的历史内容回到代码显示。消息末尾一行未结束时可以稍后呈现。复用 React 键保留既有元素，内容变化时只重新解析发生变化的块，未另建消息传输协议。设计参考 [AI SDK 的流式自定义数据](https://ai-sdk.dev/docs/ai-sdk-ui/streaming-data) 和 [ChatGPT Canvas 的代码预览体验](https://help.openai.com/en/articles/9930697-what-is-the-canvas-feature-in-chatgpt-and-how-do-i-use-it)。

[交互模板](../../desktop/src/features/generatedUi/template.tsx) 通过 parse5 解析片段，按白名单重建 React 元素。界面默认沿用对话排版，悬停或键盘聚焦可打开操作菜单。display 设为 panel 时显示标题栏。HTML 支持原生表单、布局和内嵌栅格图片。静态和动态样式经过同一组属性和值检查，允许尺寸、排版、网格、弹性布局和主题色。SVG 渐变与裁剪引用按视图隔离。原始 HTML、事件代码、外部地址和宿主定位属性不传递给 React。

Vega Expression 解析表达式，检查语法树后交给 Vega Interpreter。状态可以是标量、扁平记录或由两者组成的数组。computed 按声明顺序求值，可过滤、映射、排序和聚合。未映射的记录保留引用，编辑按引用写回原集合，data-key 提供[稳定的 React 身份](https://react.dev/learn/rendering-lists)。多字段更新使用同一个状态快照，整体校验通过后才应用。重复展开和文字输出有渲染保护。不要把控件用于密码或其他秘密。

在只使用本地参数与 computed 的声明式文档中，选择「设为对比基准」可以并排查看原方案和当前试算。基准只读，恢复基准值和重置到作者默认值是两个操作。对比只在本视图存续，另存时保存当前方案。对话可带上两组参数摘要。「请 AI 复核方案」会将问题和参数摘要加入当前对话草稿，仍由用户决定是否发送。数值与业务口径需要独立核对。数据绑定视图和 JavaScript 应用不复制数据和运行状态。

[统计图](../../desktop/src/features/generatedUi/Chart.tsx) 从 figure 读取受限的 [Vega-Lite 编码](https://vega.github.io/vega-lite/docs/encoding.html)，按需加载编译器。模板只提供标记、字段通道和数据。宿主提供主题、禁用外部加载的 loader 和表达式解释器。数据变化通过 [Vega View](https://vega.github.io/vega/docs/api/view/) 原地更新，点击标记可回写指定字段。图表配置或主题改变时重建视图并释放旧实例。

## 数据与动作

- 本地状态变化直接更新 React。控件参数按会话、消息修订、原文偏移和授权上下文共享。对话与右侧共用同一个渲染器。标签只存定位信息，按当前会话重新定位已完成的回答。会话卸载或权限上下文变化会清理参数。行数据仅在读取它的视图中，展开后需要在新视图显式读取。
- [Pi 交付检查](../../engine/pi_host/surfaces.py) 将快照引用限定在同一运行里经 result_inspect 检查的完整查询快照。客户端再核对引用位置、版本、会话、运行、代次与列。DataFrame 默认每页显示 20 行，支持在整个快照上筛选和排序。每个来源首次由用户读取。修改绑定的筛选参数会隐藏旧页、取消旧请求并防抖刷新第一页，清除后停止自动读取。页号、精确匹配数、列、指纹和捕获时间不一致时拒绝显示。重读快照不重跑源库 SQL。
- 项目计算可在 SQL、Python、DuckDB 或 Polars 中处理 Arrow、Parquet、Excel 等输入，写出精简的 UTF-8 JSON 对象数组。JSON 绑定声明项目相对路径与显示列。用户在宿主看到路径并点击读取后，[工作区连接](../../desktop/src/features/generatedUi/workspace.ts) 通过当前项目的 binding.get 和 files.read 逐段读取，检查绑定代次、文件摘要和偏移。沿用 1 MiB 工作区文本上限，读取完成后按页展示，版本变化或读取失败会舍弃未完成的数据。超出安全整数范围的值和精确小数应保存为字符串。重新读取项目文件可获取新的计算结果。
- 同一块可同时声明主来源 rows 和多个命名 sources。每个来源独立授权、分页和更新，跨源视图没有事务一致性。局部计算只覆盖已交付的记录。点击「继续修改」会写入可编辑草稿，发送时附带当前视图的摘要。
- [列式读取](../../dlcs/dbfox.workspace/backend/columnar.py) 使用项目作用域 files.page。接受绑定项目及普通子目录中的单链接 Parquet 或 Arrow IPC 文件，路径相对项目根目录。按打开句柄读取，前后核对绑定、文件身份、大小及修改时间。版本指纹基于文件元数据，不能替代内容摘要。PyArrow 分批交给关闭外部访问的 DuckDB，筛选值参数化，宿主按已核对的列和操作构造投影、分组、排序和精确计数。列式结果按记录序列化大小检查 4 MiB 预算，小数和超出安全整数范围的值使用字符串，日期时间为 ISO 格式。客户端取消会丢弃过期响应，已开始的后端扫描可能继续完成。
- data-ask 只向当前会话的草稿追加文字。发送、工具调用和数据授权仍由现有机制处理。界面没有任意后端调用入口。
- 另存操作使用 files.write 和新文件名，不覆盖已有成果。Markdown 文件保存参数与模板，外部数据仍保留引用。表格页不会被自动序列化。项目文件重新打开时可读取同一绑定下的文件，不能继承原会话的快照访问权。普通文件含有的信息按项目文件权限管理。

## 按用途供数

每个绑定独立选择 delivery。page 用于浏览，显示当前页、匹配总数和计算范围。complete 返回完整筛选或分组结果，快照按 500 行分批核对同一来源版本和精确总数，列式结果在后端分批消费。超出 4 MiB 交付预算、读取失败、版本或数量不一致均不会发布部分结果。JSON 仍沿用工作区文本上限。列式文件可以声明空 fields 和非空 measures，按整个筛选范围汇总。

sample 限列式文件，在筛选和分组后通过 DuckDB 定种子的 reservoir 抽样，再应用排序。sampleSize 指定样本行数。视图同时显示样本量与抽样前的总体行数。抽样顺序受数据与执行版本影响。需要稳定时间桶、分箱、复杂统计或精确指标时，可用既有计算环境生成合适的结果文件。

## 程序化表达

dbfox-app 的 display 设为 inline 时，完整交付的消息可在对话里直接运行。未指定时和 panel 一样，用户可选择在对话或工作区运行。对话和工作区使用同一个 [LiveApp](../../desktop/src/features/generatedUi/LiveApp.tsx) 和[页面脚本](../../desktop/src/features/generatedUi/guest.js)。内嵌页可随内容调整高度或声明固定高度。宿主传递主题色。查看源码时隐藏应用，停止时关闭端口和页面。两个位置各自拥有 JavaScript 堆和数据读取范围，共享已声明的参数。展开时可恢复选择、时间范围和控件，未写入参数的私有状态只在原页面内保留。

Electron 为 dbfox-view://frame 提供[固定启动页](../../desktop/main/appProtocol.ts)。主窗口限制子框架地址，页面和响应均使用 sandbox allow-scripts，保留不透明源，禁止表单、嵌套框架和外部资源。主窗口的脚本策略不变。仅选择 libraries 中的 vega 时，隔离页允许 Vega 编译所需的动态求值，按需接收随客户端安装的 Vega 和 Vega-Lite。这样可以使用[图层、分面和多视图组合](https://vega.github.io/vega-lite/docs/composition.html)。主窗口中的声明式图表仍走受限编码和解释器。

启动时通过 [MessageChannel](https://developer.mozilla.org/en-US/docs/Web/API/Channel_Messaging_API/Using_channel_messaging) 向目标子窗口移交独立端口。不透明源必须使用通配目标，启动脚本只接受直接父窗口的一次握手。源码、初始参数和数据随后仅通过端口传递。参数变化仅传递参数和来源信息，未变化的数据集保留在页面内。每个来源报告状态、交付方式、总行数、实际行数和版本。只有已读取的别名可以请求刷新和翻页，程序不能修改文件路径、SQL、引用或绑定代次。清除、取消读取或重新验证失败会销毁应用实例。若用户主动将数据写入参数或文件，这些副本仍需按相应权限管理。

dbfox.setState 只接受声明过的参数并通过同一状态校验。dbfox.ask 需要用户审阅后才能进入草稿。没有主窗口、Node、Shell 或数据库凭据接口。浏览器沙箱不能保证 CPU 和内存的硬隔离。参考 [Electron 安全说明](https://www.electronjs.org/docs/latest/tutorial/security)。

依赖运行时或数据绑定的程序保存为 Markdown 围栏，重新打开需要手动运行，不能恢复原对话的快照授权。独立 HTML 文件仍可通过 [WebContentsView](../../desktop/main/browserWorkbench.ts) 预览。下载的 HTML 在外部浏览器中不继承 DBFox 的策略。

## 参数化查询与继续工作

[交互文档](../../desktop/src/features/generatedUi/InteractiveDocument.tsx) 的根绑定和命名数据源均支持 query。数据库 ID、固定 SQL、命名参数和有序输出列随 Markdown 保存。应用只可修改声明的状态和发起已激活别名的刷新。数据库绑定仅交付完整结果，最多 12 列，按行估算 4 MiB，仍受宿主序列化上限约束。超限、列不一致或值无法无损表示时拒绝整次交付。大整数和十进制数以字符串输出。示例见上方 Pi Skill。

用户首次选择运行查询。[query.application](../../dlcs/dbfox_data/backend/application_query.py) 在当前项目内解析资源并核对版本，复用 query_data 的临时校验凭据和只读执行器。值通过数据库驱动绑定。需要审批时宿主展示校验后的 SQL，确认只对当前项目、资源版本、语句和输入输出声明生效。会话内的同一挂载视图可以更改参数。确认指纹用于绑定定义，不能代替宿主身份认证，不交给页面。每次执行都重新检查权限，返回包含参数的查询指纹及读取时间。资源版本标识授权资源，无法冻结数据库行。

参数变更清空旧投影，等待 240 毫秒再读取。宿主取消旧请求并忽略迟到结果。支持取消的 DLC 操作在 HTTP 断开时通知执行器。驱动连接、EXPLAIN 及部分 MySQL 请求可能要等待调用返回。停止、清除或读取失败后需要重新启动相应读取。清除和校验失败会释放页面内存中的旧数据，成功刷新沿用当前应用实例。Python 程序由 Pi 在项目中运行，页面可刷新已生成文件，不能直接触发 Shell。

[工作上下文](../../desktop/src/features/generatedUi/workContext.ts) 在发送消息时读取最近交互的内嵌视图或活动标签。提供有限参数摘要、数据覆盖范围、文件路径或消息位置。只在同会话、同授权范围可恢复的已完成回答中，按 UTF-16 位置解析一个完整围栏。Pi 按需调用 read_current_view 获取原文。文件沿用原生读取和编辑。另存生成新文件，保留声明参数与依赖，不保存读取授权和返回行。数据、参数和代码均是非可信内容。

原生协议检查可在 desktop 下执行 `node_modules/.bin/electron scripts/check-live-view.cjs`。检查使用正式协议响应和 guest.js，在隐藏窗口内核对两次输入、脚本实例连续性及宿主隔离。2026-12-25 本机 Electron 43.8.7 在脚本加载前报 EXCEPTION_BREAKPOINT（0x80000003），独立 --version 和校验过的缓存发行包均复现，尚无正式桌面端到端通过记录。
