# 组合报告：本地产品切片

状态：候选。普通用户路径是 **SQL Console 执行只读查询或在会话里打开已有结果 → 在工作区查看 → 组合报告 → 只读重查并打开 / 核对快照并打开**。旧表格仍默认，旧版可视化和历史回答不改。仅支持 Data Result v2、Data Snapshot v2 且声明 JSON DataFrame.page 的对象。对当前被引用结果的一次完整观察提供 1–500 行、1–12 列、JSON payload ≤1 MiB 的上限。拒绝不完整、截断、空结果、无权限和过大结果；大数据请先用获准 SQL 聚合，结果中保留稳定排序。

- 在单列或双列中增删、重排最多十个组件，至少一个指标或图表。可选非空数、按整数合计、表格、柱形、折线和纯文本备注。筛选值本地联动所有组件，无新的模型调用。表格展示最多 100 行，计算覆盖筛选后的全部行。图表只提供唯一非空分类轴与可安全显示的数值列，不叠加重复类别。
- SQLite 可能把数字返回为字符串。仅所有非空值均为规范整数的列提供显式整数投影；前导零编号保持原样，求和使用 BigInt，不以浮点近似金额。原始 DataFrame 保持独立；图表不接受超 JS 安全整数范围的度量。定点小数及其统计不是本版求和范围。按原列名判断，保守拒绝不适于展示的特殊列名。
- 宿主通过会话归属、声明的 session_dataframe 权限及允许的来源类型检查，调用现有 Representation 入口。有权限的一次请求只收到对应观察；页面不能上送 SQL、数据行、任意图形语法或自填运行身份。Visualization 复用现有图表/表格/指标渲染和 Vega 校验，仅保存选项、标题、备注、观察指纹与回执，不把报告当新 Evidence。备注属于用户输入，请勿输入秘密。
- 每个源结果版本一个报告，最多 100 个修订；版本号和请求 ID 校验防止静默覆盖和重复提交。旧版可选「恢复为新版」，不是改写旧版。私有数据库由可视化模块管理，随会话退役清理。历史查看仍需会话和来源校验；快照沿用宿主现有留存权限，不承诺源库停用后销毁已授权快照。实时结果的打开、换版和保存都会明确重查，包含行顺序的摘要不同则不冒充旧结果，以新 SQL 结果另存。当前观察及保存时使用的读号分列，保存的不是历史行副本。编辑中切后台将清空页面，先保存。
- 对应两个现有 DLC 操作路由：POST /api/v1/dlcs/dbfox.visualization/operations/report.open 和 report.save，session_id 必传，project_id 若传必须匹配。首版从原结果再次进入，不新增全局报告管理入口。客户端失败后不自动重试写入。授权在每次打开、保存、换版复核；未实现已打开页面的即时撤权推送。

## 复现

仓库根，锁定 Python 环境、desktop 按锁文件安装，单 worker。首个测试用合成 SQLite 和 App 两次启动，第二步加载正式 Vite 注册的模块，回放上一步 HTTP 结果、比较操作参数，不全程连接桌面进程；第三步单独用随包 Vega 校验四个 SVG。未设置 DBFOX_SYNTHETIC_REPORT_TRACE 时，前端测试可独立使用仓库内的合成样例。
```sh
OUT=$(mktemp -d)
export DBFOX_SYNTHETIC_REPORT_TRACE="$OUT/report.json"
python -m pytest -q --tb=short verification/tests/system/test_composed_view.py verification/tests/system/test_dbfox_visualization_dlc_package.py verification/tests/system/test_dlc_backend_host.py
(cd desktop && npm run lint:dlcs && npm test -- --maxWorkers=1 src/features/dlc/__tests__/composedView.test.ts src/features/dlc/__tests__/dbfoxVisualizationFixture.test.ts src/features/dlc/__tests__/extensionLoader.test.ts)
node verification/testkit/compose-render.mjs
```

验收看两种组件结构，22 行求和 231、按部门选 11 行求和 121、首屏外行、空值、超安全整数、首版及新版可追溯、旧版恢复为第三版、源变化拒绝、跨会话和跨项目拒绝。JSDOM 不实现 Canvas；SVG 成功不能代表真实窗口图形和操作性能。此功能是结果上的用户自助组合与版本保存，**不是** Pi 自主生成、对话流式 UI、选区语义续问、完整独立 Artifact 目录或真实模型评测。未涉及默认模型切换或生产写操作。
