# EVD-01 对话引用与工作台导航

> 文档类型：实施与验收记录
>
> 状态：当前
>
> 最后核验：2026-12-09
>
> 适用范围：1397a180 基线上的 `EVD-004-A1` 对话成果引用

项目负责人要求先开发产品能力，再做工程治理。`EVD-01` 的本地实施采用 `QA-004-A2` 已验证的 Windows 工作台和旧数据回读作为前置。 [本地前置证据](int-03.md)

## 成果引用归属

原来成果分支在工作台会话检查前访问全局成果缓存，切换会话后的点击仍能请求打开旧成果。采用现有工作台会话身份、成果的 `session_id`、状态和可见性，并通过现有 `openArtifactDock` 打开已完成的可用成果。打开引用只进入成果页签，显式加入输入仍用原按钮。 [导航实现](../../../desktop/src/features/resources/openWorkbenchReference.ts) · [工作台合同](../../architecture/workbench-content.md)

Windows 下，新增的四条断言在修复前全部失败，修复后六组桌面测试共 72 项通过。覆盖原会话打开、切换会话后的延迟点击、其他会话缓存命中、陈旧成果和内部成果，以及既有文件、正文证据与输入框交互。`npm run typecheck:test` 通过。 [导航回归](../../../desktop/src/features/resources/__tests__/openWorkbenchReference.test.ts) · [正文证据回归](../../../desktop/src/features/dock/__tests__/ArtifactEvidenceDock.test.tsx)

## 文件行定位

`file_read` 接收可选的 `line_range`。Workspace 用与 `file_grep` 一致的 Python 行边界保留原始 UTF-8 内容和换行，单次仍受 12,000 字符上限约束。行范围随版本 2 文件成果保存，原有版本 1 继续做字符分页。`submit_answer` 保存指向同一成果的证据，工作台走既有 `dbfox.workspace.file.v1` 表示读取。行范围成果的预览和下载固定为该段源码，后端验证原绑定版本和原文件哈希。版本 1 的文件成果和代码修改视图继续通过原有表示打开。 [读取工具](../../../dlcs/dbfox.workspace/backend/contributions.py) · [表示实现](../../../dlcs/dbfox.workspace/backend/representation.py) · [Workspace 回归](../../../verification/tests/system/test_dbfox_workspace_dlc_package.py)

Windows 本地用 SQLite 和脚本化模型驱动生产 RunLoop。工具只读取三行 Markdown 中的第 2 行，数据库中的 Evidence 指向记录 `2–2` 范围的成果。读取 API 和下载均返回该行的原始 UTF-8 与 CRLF，下载文件名包含 `L2-2`。另一会话读取返回 404，尝试改变范围返回 400，源文件改动后返回 409。后端回归 8 项通过，排除 1 项 MySQL 集成。桌面回归 52 项通过，验证正文引用导航和工作台显示的原始行范围。Workspace lint 与桌面测试类型检查通过。 [RunLoop 及 HTTP 合同](../../../verification/tests/system/test_cross_source_release_review.py) · [桌面视图回归](../../../desktop/src/features/dlc/__tests__/dbfoxWorkspaceFixture.test.ts)

`EVD-004-A1` 继续等待 Sheet range、表列、查询单元、文档块和图选区的真实跳转验收。
