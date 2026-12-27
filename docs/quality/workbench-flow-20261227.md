# 数据工作区本地验收 · 2026-12-27

> 文档类型：验证记录
>
> 状态：当前
>
> 最后核验：2026-12-27

范围：正式桌面产品的工作区、数据库引用、分析追问与飞书授权界面。记录 WS-001-A1 的部分链路和 FS-006-A1 的增量检查，不改变 WS-01 的前置条件或 FS-006-A2 的阻塞状态。

## 设计与取舍

参考 [Apple 搜索框](https://developer.apple.com/design/human-interface-guidelines/search-fields)、[DataGrip 数据库浏览器](https://www.jetbrains.com/help/datagrip/database-explorer.html) 和 [ChatGPT 搜索来源](https://help.openai.com/en/articles/9237897-chatgpt-search)。DBFox 按项目和库分开搜索；表格、目录与结果留在工作区，回答内保留来源入口。引用只追加到草稿，用户可以核对和移除。沿用现有 Zag 资源树、Radix 控件、TanStack Query 和宿主图标，不引入第二套导航或授权机制。

## 本机复现

隔离的开发 Sidecar、Chrome 和两个临时 SQLite 文件。未给模型发送问题或数据库内容。

1. 在数据库工作区新建 SQLite 连接，再用连接行的加号添加已有库。显示一个连接、两个库。刷新销售库，搜索 `sale`，打开 `main.sales`，核对两列结构，引用到输入框。
2. 1630 × 880 浅色：输入草稿，分别选中两个库并加入对话，检查两个引用同时存在；移除其中一个，另一项及草稿不变。清空搜索后恢复列表。点击库引用回看原库和表。
3. 960 × 740 深色：键盘聚焦查表入口并按 Enter，加入对话后工作区收起，焦点回到输入框。1440 × 820 触屏模拟：新建连接切换 SQLite 后取消、查表、引用与回看；回看区域无横向溢出。
4. 同名库、过期版本、列表写后读失败、迟到请求、快照筛选、授权重置、送达状态和断开确认用自动化测试覆盖。原生文件选择使用宿主替身，浏览器手动路径独立可用。

## 回归结果

在 `desktop/` 执行以下命令。30 文件 273 项通过，类型、设计令牌、离线图标、Electron Main/Preload 及前端生产构建、开发令牌与包体预算检查通过。ESLint 0 错误、22 条警告；构建有样式工具类歧义及大分块提示。

```powershell
npm.cmd test -- --maxWorkers=1 dbfoxDataFixture ArtifactSources AgentTimeline WorkspaceDock TableArtifactView ArtifactDock ArtifactEvidenceDock ConversationWorkspaceLayout Tree.test.tsx InlineSnapshotView Feishu generatedUi CommandPalette TitleBar ProjectResourceSidebar Composer.test SmartQueryHome dlcVisualConformance dockEnvelopeContract dockViewComposition useAppCommands extensionHost openWorkbenchReference
npm.cmd run typecheck:test
npm.cmd run lint
npm.cmd run build
```

在仓库根执行。数据库定向测试 11 项通过，飞书受控测试 12 项通过，后者含一次 Starlette TestClient 弃用警告。

```powershell
node --check dlcs/dbfox_data/frontend/index.js
python -m pytest verification/tests/system/test_dbfox_data_domain_model.py verification/tests/system/test_data_generation_fencing.py -q --tb=short -k 'catalog or profile or multi_database or project_boundary or data_package_declares'
python -m pytest verification/tests/system/test_feishu.py verification/tests/system/test_feishu_office_sidecar.py -q --tb=short -m 'not real_llm and not integration and not e2e'
```

未覆盖真实模型多库分析、网络数据库实连、企业飞书登录和实际外发、安装包内的原生文件选择。多库引用不等同于单条 SQL 跨库执行。
