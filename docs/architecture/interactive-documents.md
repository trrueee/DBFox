# 对话和工作区中的交互文档

状态为当前。面向模型的语法和完整例子见 [Pi Skill](../../dlcs/dbfox_data/backend/commerce/skills/interactive-documents/SKILL.md)。

## 表达和渲染

沿用 Pi 原生消息、会话和桌面回答投影。普通回答继续使用 Markdown。双美元定界的公式和 math 代码块按需加载 KaTeX，以 MathML 呈现。单美元保留给金额。旧版 dbfox-ui-v1、dbfox-ui-v2 和已保存的 Visualization 成果继续使用原合同。

[MarkdownContent](../../desktop/src/features/workspace/queryResult/MarkdownContent.tsx) 从 Markdown 代码块的原文位置识别独立的 dbfox-ui 和 dbfox-app 围栏。同一回答可以有多个视图。传输中的预览只接收完整行，未交付时控件不可操作，不能请求数据、运行网页或保存。缺少闭合标记的历史内容回到代码显示。消息末尾一行未结束时可以稍后呈现。复用 React 键保留既有元素，内容变化时只重新解析发生变化的块，未另建消息传输协议。设计参考 [AI SDK 的流式自定义数据](https://ai-sdk.dev/docs/ai-sdk-ui/streaming-data) 和 [ChatGPT Canvas 的代码预览体验](https://help.openai.com/en/articles/9930697-what-is-the-canvas-feature-in-chatgpt-and-how-do-i-use-it)。

[交互模板](../../desktop/src/features/generatedUi/template.tsx) 通过 parse5 解析片段，按白名单重建 React 元素。界面默认沿用对话排版，悬停或键盘聚焦可打开操作菜单。display 设为 panel 时显示标题栏。HTML 支持原生表单、布局和内嵌栅格图片。静态和动态样式经过同一组属性和值检查，允许尺寸、排版、网格、弹性布局和主题色。SVG 渐变与裁剪引用按视图隔离。原始 HTML、事件代码、外部地址和宿主定位属性不传递给 React。

Vega Expression 解析表达式，检查语法树后交给 Vega Interpreter。状态可以是标量、扁平记录或由两者组成的数组。computed 按声明顺序求值，可过滤、映射、排序和聚合。未映射的记录保留引用，编辑按引用写回原集合，data-key 提供[稳定的 React 身份](https://react.dev/learn/rendering-lists)。多字段更新使用同一个状态快照，整体校验通过后才应用。重复展开和文字输出有渲染保护。不要把控件用于密码或其他秘密。

[统计图](../../desktop/src/features/generatedUi/Chart.tsx) 从 figure 读取受限的 [Vega-Lite 编码](https://vega.github.io/vega-lite/docs/encoding.html)，按需加载编译器。模板只提供标记、字段通道和数据。宿主提供主题、禁用外部加载的 loader 和表达式解释器。数据变化通过 [Vega View](https://vega.github.io/vega/docs/api/view/) 原地更新，点击标记可回写指定字段。图表配置或主题改变时重建视图并释放旧实例。

## 数据与动作

- 本地状态变化直接更新 React。控件参数按会话、消息修订、原文偏移和授权上下文共享。对话与右侧共用同一个渲染器。标签只存定位信息，按当前会话重新定位已完成的回答。会话卸载或权限上下文变化会清理参数。行数据仅在读取它的视图中，展开后需要在新视图显式读取。
- [Pi 交付检查](../../engine/pi_host/surfaces.py) 将快照引用限定在同一运行里经 result_inspect 检查的完整查询快照。客户端再核对引用位置、版本、会话、运行、代次与列。DataFrame page 操作每次读取 20 行，支持在整个快照上筛选和排序。每个来源首次由用户读取。修改绑定的筛选参数会隐藏旧页、取消旧请求并防抖刷新第一页，清除后停止自动读取。页号、精确匹配数、列、指纹和捕获时间不一致时拒绝显示。重读快照不重跑源库 SQL。
- 项目计算可在 SQL、Python、DuckDB 或 Polars 中处理 Arrow、Parquet、Excel 等输入，写出精简的 UTF-8 JSON 对象数组。JSON 绑定声明项目相对路径与显示列。用户在宿主看到路径并点击读取后，[工作区连接](../../desktop/src/features/generatedUi/workspace.ts) 通过当前项目的 binding.get 和 files.read 逐段读取，检查绑定代次、文件摘要和偏移。沿用 1 MiB 工作区文本上限，读取完成后按页展示，版本变化或读取失败会舍弃未完成的数据。超出安全整数范围的值和精确小数应保存为字符串。重新读取项目文件可获取新的计算结果。
- 同一块可同时声明主来源 rows 和多个命名 sources。每个来源独立授权、分页和更新，跨源视图没有事务一致性。局部计算仅覆盖当前页。对话内点击「继续修改」把消息位置和当前参数写入草稿，发送前可编辑。
- [列式读取](../../dlcs/dbfox.workspace/backend/columnar.py) 使用项目作用域 files.page。仅接受绑定目录根下的普通单链接 Parquet 或 Arrow IPC 文件。按打开句柄读取，前后核对绑定、文件身份、大小及修改时间。版本指纹基于文件元数据，不能替代内容摘要。PyArrow 分批交给关闭外部访问的 DuckDB，筛选值参数化，宿主按已核对的列和操作构造投影、分组、排序和精确计数。页面传输上限 1 MiB，小数和超出安全整数范围的值使用字符串，日期时间为 ISO 格式。客户端取消会丢弃过期响应，已开始的后端扫描可能继续完成。
- data-ask 只向当前会话的草稿追加文字。发送、工具调用和数据授权仍由现有机制处理。界面没有任意后端调用入口。
- 另存操作使用 files.write 和新文件名，不覆盖已有成果。Markdown 文件保存参数与模板，外部数据仍保留引用。表格页不会被自动序列化。项目文件重新打开时可读取同一绑定下的文件，不能继承原会话的快照访问权。普通文件含有的信息按项目文件权限管理。

## 可编程网页

dbfox-app 的完整源码保留在消息里，用户点击运行后在右侧打开 [Electron WebContentsView](../../desktop/main/browserWorkbench.ts)。[页面响应](../../desktop/main/htmlPreview.ts) 使用独立的预览源、sandbox allow-scripts、无 Node 集成和上下文隔离。生成的 HTML 文件保留首行标记 `<!--dbfox-offline-app-->`。该模式允许内联 CSS 和脚本、SVG、Canvas 和 WebGL，CSP 禁止外部资源、连接、嵌套页面与表单提交，主进程阻止页面导航和弹窗。沿用现有受审阅的文字反馈入口。普通浏览器和无标记的既有 HTML 文件继续遵循原预览策略。外部浏览器打开下载文件时不继承桌面 CSP。

浏览器策略是纵深防护的一部分，参见 [Electron 安全说明](https://www.electronjs.org/docs/latest/tutorial/security)。不向脚本交付主窗口 API、数据库凭据或 Shell 环境。用户显式读取后，宿主将投影后的当前页和已声明参数以转义 JSON 写入 dbfox-input，输入变化会重启页面。页面通过现有文字反馈提交 JSON，用户审阅后可选择应用已声明的参数。独立应用另存为 HTML，带绑定的应用保存为单一 Markdown 围栏，重开后需手动运行。保存源码不会自动写入数据页。用户选择写入参数的值会随源码一起保存。关闭视图或切换源码会释放预览，网页内部 JavaScript 堆状态不会自动持久化。
