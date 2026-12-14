# 历史经营目标对比验证

> 文档类型：验证记录
>
> 状态：当前
>
> 最后核验：2026-12-09
>
> 基线：main `1aa7e770a305755ee1a40afc063d3c626d54b613` 之后的工作区增量

当前产品装配已退役旧领域工具。签名夹具在隔离目录运行旧领域计算，以真实来源生成历史报告，
随后从产品 API 读取同一个报告，对照完整 Artifact 和保留的安装记录。桌面单测验证只读视图、
正常来源导航和阻断报告显示。 [历史经营口径](../architecture/ecommerce-workspace.md) · [本轮验收证据](../roadmap/evidence/int-02.md)

## 当前回归

独立扩展源码及其旧工具测试已退役。当前检查使用 `test_system_dlc_bootstrap.py` 与 `historicalSalesTargetView.test.tsx`，验证升级后旧包不激活，原工件可读取、报告只读、来源可导航。

## 历史确定性与组合证据（从指定基线复核）

旧版签名夹具的验证基线为 Windows x64 和 CPython 3.14.6：

```powershell
python -m pytest verification/tests/system/test_ecommerce_analysis.py -q --tb=short
```

结果：**16 passed**。签名 Data/Ecommerce 包安装、真实 XLSX、SQLite、生产 RunLoop、
Tool Runtime、Data 隔离 Worker 和持久 Artifact 均真实运行，只有模型决策使用 Scripted Provider。
来源准备和领域比较均经 Agent 工具调用，不通过前端业务编排或跨 owner Operation。

| 检查项 | 实际结果 |
| --- | --- |
| 金额与单位 | 10 + 20 + 8010 分 = 80.40 元；目标 200.00 元；差额 −119.60 元；达成率 40.20% |
| 维度顺序 | `0001` 缺口 99.70 元，`0002` 缺口 19.90 元，保持前导零身份 |
| 数据质量 | 重复维度、NULL/非有限/无效金额、期间/币种冲突和不完整来源不能冒充成功金额 |
| 大小范围 | 来源读取受界限；截断来源不能用于完整金额结论 |
| 来源授权 | 消费方必须重新授权相同版本；跨会话、未提交附件及缺少权限拒绝 |
| 持久成果 | 正式结算报告和两侧来源关系；历史来源可从 Dock 规范读取 |

当时的前端夹具验证旧签名夹具的注册面、阻断报告的金额显示，以及产品
成果工作面只读读取历史报告和导航来源。

## 尚未验证或未实现

- 本次没有将 Scripted Provider 结果计为 Qwen 电商任务成功率。
- 没有飞书调用、远端业务数据发送、Word/PDF/Excel 办公交付或经营复盘。
- 未验证完整本科课题、macOS/Linux 或安装包升级。
- 通用 HTML Dock 的客户端与安全验证单独记录于[工作台内容验收](./workbench-content-verification.md)。

运行日志保留在忽略目录 `.tmp/tool-feedback/workbench-correction-*.log`，不提交本机数据库、
模型配置、临时脚本或用户文件。完整课题完成度不能由这里的合同检查推导。
