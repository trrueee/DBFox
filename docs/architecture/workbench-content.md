# 项目、对话与 Dock

> 文档类型：架构决策与交互合同
>
> 状态：当前
>
> 最后核验：2026-12-07

## 用户路径

打开文件夹作为项目，按需连接数据库，直接开始对话。Agent 使用既有文件、执行和领域工具
产生真实成果；正文引用、网页链接、项目文件都可进入右侧 Dock。无需先建立某种经营分析业务。

Dock 统一标签、关闭、溢出菜单、调整宽度和全屏；内容内部采用合适的导航与交互。

| 内容 | 展示与交互 | 所有者 |
| --- | --- | --- |
| 文件夹 | 懒加载目录树，文件夹开合图标，键盘导航，选中文件查看，文件树可收起 | Workspace DLC |
| 数据库 | 连接→数据库→表的展开树；表结构与有界数据样例，保留 SQL 正式校验链 | Data DLC |
| 代码、文本 | 语法高亮、行号、明确的只读来源 | FileContent + owning DLC |
| Markdown | 文档渲染、源码、分栏；正文证据仍走已有引用入口 | FileContent |
| HTTP(S)、localhost | 原生浏览器，地址栏、历史前进后退、刷新/停止，多标签 | Electron Main |
| 完整 HTML 文件 | 同一浏览器表面，加网页/源码/分栏及加入对话操作 | Workspace / Artifact + Main |
| 工作簿、图表、其他工件 | 已注册的 Artifact View / Representation | 对应 DLC |
| 未支持的文档格式 | 保留格式身份与明确的不可预览反馈；不当作 UTF-8 网页执行 | 对应 owner |

不承诺任意 Office 编辑器。原生浏览器可用于在线文档；当前未建立任意本地 PDF/Word/PPT
字节读取与完整编辑链。HTML 文本缓冲不自动提供相对路径的项目资源；多文件网页通过实际
localhost 服务运行，绝对 HTTP(S) 资源可以正常加载。

从对话或输入框打开成果引用时，工作台核对当前会话、成果所属会话和成果状态。可打开的非内部成果以原会话身份进入成果页签。会话已经切换、成果来自其他会话或已不可用时，引用显示具体原因。 [引用导航回归](../../desktop/src/features/resources/__tests__/openWorkbenchReference.test.ts)

`file_read` 可用 `line_range` 读取从 1 开始的闭区间。回答引用这次读取的成果时，工作台显示原文件的行范围和源码，保留原始换行。文件读取与下载使用同一范围，仍受工作区绑定版本和原文件 SHA-256 约束。文件变化后无法重新读取该版本。未指定行范围的文件成果仍使用字符分页。 [Workspace 文件表示](../../dlcs/dbfox.workspace/backend/representation.py)

## 项目文件工作面

文件树和会话引用通过既有 Dock `present` 命令打开项目文件。已建立会话时，Sidecar 按会话所属项目验证目录绑定、绑定版本和规范相对路径，并确认文件存在，再生成稳定的页签标识。Agent 打开的项目文件使用同一标识。同一文件在同一绑定版本下复用一个页签。用户可以切换焦点、固定、保留预览或关闭页签，草稿中的选择仍是本地布局。

SQLite 记录对象标识、目录授权引用和相对路径，对话快照与 `dock.updated` 事件携带同一工作面投影。Renderer 按事件游标接收更新，关闭最后一个文件后也能用空的快照恢复状态。恢复页面时 Workspace 使用目标绑定版本读取当前有界内容。绑定被替换后，旧页签会提示重新选择文件。同一个目标可以用于查看和显式加入对话，打开页签本身不提交输入或生成工件。

实现沿用项目资源目录、Workspace 路径解析与会话 Dock 事件。Alembic 增加可为空的目标字段，旧工作面继续按旧记录恢复。资源目标独立于可变的页签展示状态。此增量采用现有 SQLAlchemy/Alembic 与 Workspace 实现，无新增依赖。[Alembic 字段变更](https://alembic.sqlalchemy.org/en/latest/ops.html#alembic.operations.Operations.add_column) · [恢复与重绑回归](../../verification/tests/system/test_agent_dock.py)

### 编辑项目文件

完整读取的项目 UTF-8 文件可在原页签编辑。进入编辑时保留页签，草稿按工作台、项目和目录绑定版本留在 Renderer 内存。切换页签或会话后回到原文件可继续编辑。重启应用从磁盘恢复最后一次保存的内容。

用户点“保存”或按 `Ctrl/Cmd+S` 时，`files.write` 接收读取时的文件哈希与绑定版本。Workspace 复用现有路径校验、同一把写锁和原子替换。外部修改或 Agent 保存导致的冲突会保留草稿和磁盘内容。用户可刷新查看磁盘版本，手工合并后显式采用它作为保存基准，再次点击保存。绑定变化后原草稿仍可复制。

编辑输入使用浏览器的原生多行文本控件，沿用文件原有的一致换行格式。混合换行文件保留只读预览，工件通过各自的 Representation 查看。编辑与保存使用既有 Workspace 操作和工具合同，无新增依赖。[HTML 文本输入规范](https://html.spec.whatwg.org/multipage/form-elements.html#the-textarea-element) · [工作面保存与冲突回归](../../verification/tests/system/test_agent_dock.py)

## 浏览器边界与复用决策

采用 Electron 官方 `WebContentsView`。它是完整网页表面，可打开拒绝 iframe 嵌入的页面。
不使用不推荐的 `<webview>`，不为网页削弱主 Renderer CSP，也不把外部 Edge 窗口的截图
伪装成可点击的嵌入浏览器。此前的无网络 iframe 预览被此实现替代。

`BrowserWorkbench` 在 Main 管理最多 16 个活页面、历史和原生视图。React 只维护地址输入、
工具栏、可见区域及 Main 状态投影。切换标签隐藏视图并保留历史，关闭标签释放 WebContents。
菜单、对话框、设置、收起 Dock 时原生视图让出显示区域；调整尺寸与主 Renderer 缩放后重新定位。
Ctrl/Cmd+L/T/W、刷新和 Alt+方向键在原生页面与 Host 之间按同一标签语义处理。

浏览使用独立的内存 Session，不继承应用或个人浏览器的 cookie。URL、网页标题和浏览历史不写入
Zustand 布局持久化。重启/主 Renderer 刷新后不自动重放浏览导航。下载、设备权限和外部协议
不在本期支持范围内；页面不能访问 Host 的 Engine token、文件 IPC、凭据或 Node。

Main 与 guest Preload 开启 sandbox、contextIsolation，关闭 Node integration；guest 只获得
有界的反馈桥。两个 Preload 分别构建成独立 CommonJS 文件，因为 sandboxed Preload 不能
`require` 本地共享 chunk。浏览器分区的 app protocol 仅响应已签发 HTML 缓冲，不提供应用或 DLC 代码。
这些是桌面显示边界，不等同于本机命令执行的 OS 沙箱。

## HTML、反馈和来源

文件仍由 Workspace 绑定和既有文件操作授权。项目文件里的 `.html/.htm` 默认呈现源码，用户选择网页或分栏并完成文件读取后才加载原生预览。
`HtmlPreviewDocuments` 最多保留 8 份、每份不超过 1 MiB 的临时 UTF-8 缓冲，随机 URL 为
`dbfox-app://preview/<id>/index.html`。没有第二份 Artifact 数据库。

HTML 拥有独立 CSP，可运行脚本、加载 HTTP(S) 样式/媒体和网络服务；主应用策略保持独立。
页面可调用 `window.dbfoxPreview.submit(text)`，Main 验证确切 sender、主 frame 与仍有效的
文档 URL，只接收最多 4000 字符的文本。远程网页不能通过它给 Agent 发命令。

反馈先展示，用户点击“将此选择加入对话”才追加到草稿并带上原文件引用，不自动发送。
页面 console error 也可查看并经用户操作加入草稿。Project/Conversation scope 变化后的
迟到结果不进入新对话。重复挂载时，旧打开回执不能再关闭新视图。

SDK 可选 `FileContent.complete`、`onAsk(message?)`、`ArtifactViewContext.onAsk` 和
`DockRenderContext.onAsk(reference, message?)` 保持向后兼容，不引入跨 DLC 私有调用。

## Agent 打开内容的合同

项目文件沿用持久化的 Dock，工件和网页继续使用 `WorkbenchPresentationBroker` 的单次 claim/receipt。

- `workbench_open_project_file` 只接收相对于项目目录的文件路径。Tool Runtime 从当前 Run 已授权的资源里绑定 Workspace 根目录及绑定版本，Workspace 复用现有路径解析验证文件。Sidecar 持久化与用户打开时相同的文件页签并发布 `dock.updated`。当前页签已固定时，Agent 将文件打开在后台。工具结果报告已保存的页签和焦点，是否成功显示内容由 Renderer 决定。

- `workbench_open_artifact` 只接受当前 Run 可访问的真实 Artifact ID。
- `workbench_open_url` 接受不含内嵌凭据的 HTTP(S) URL，包含 localhost；走既有 Tool Runtime
  和审批，因为打开会产生网络请求。它不负责启动开发服务器。
- `WorkbenchPresentation` 加入可选 `url`；`artifact_id` 与 `url` 必须且只能存在一个。
  原有 Artifact 请求形状仍有效，API client 通过正式生成流程更新。
- `opened` 只确认 Dock 已选择目标标签；页面加载状态由 Main 提供，内容正确性仍需实际验证。
  失去回执为 `unconfirmed`，不自动重放。网页展示不生成虚构的 Evidence 或验证 Artifact。

此扩展位于 Host 展示边界。RunLoop、审批和结算权威不变，Core 不增加领域业务规则。
原生 Dock 浏览器当前没有直接成为 `engine/computer` 的受控浏览目标；既有 Computer 授权与
外部 Edge 生命周期保持独立。用户可提供页面诊断，但不能据此宣称 Agent 已自主验证网页。

## 调研、依赖与退出成本

复用现有树、FileContent、Representation、Artifact 导航、草稿及 Tool Runtime；新代码只负责
真实 Main/Renderer 浏览器边界和既有展示合同的 URL 扩展。新增的 Globe 图标来自项目已固定版本的
官方 Phosphor 素材，沿用现有生成与许可证合同。浏览器展示使用现有运行依赖和数据结构。

依据：[Codex 浏览器](https://learn.chatgpt.com/docs/browser?surface=app)、
[Electron WebContentsView](https://www.electronjs.org/docs/latest/api/web-contents-view)、
[Web embeds](https://www.electronjs.org/docs/latest/tutorial/web-embeds)、
[Electron 安全建议](https://www.electronjs.org/docs/latest/tutorial/security/)、
[沙箱进程](https://www.electronjs.org/docs/latest/tutorial/sandbox)。

实际验收与限制见[工作台内容验收](../quality/workbench-content-verification.md)。
