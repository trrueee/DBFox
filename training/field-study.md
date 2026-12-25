# 第八阶段深化 · 专业工作研究准备

状态为当前。2026-12-25 核对 origin/main 与本地正式入口，基线提交 8e89a2d7。仅完成离线准备。本轮未调用模型、未支付费用、未产生真实教师样本。保留[历史小模型实验](pi-study.md)，其中的题目、回执和适配器均未用作本批训练输入。

## 能力、产品边界与证据

基础模型负责通用推理、语言和编程。拟通过训练改善的是下表的工作判断。产品负责执行和隔离，企业定义与偏好保留在项目和动态认知中。资源可用、工具成功、业务正确、可入训分别判定。

[任务定义](field_cases.py)与[冻结清单](field-manifest.json)给出题面、级别、环境、任务族、划分与关联能力。[审核规则](field_review.py)列出每题通过条件。下表每行的强模型成功证据和入训记录均为空。独立集一列仅标尚未运行的开发或测试题，空缺表示暂时无法独立评价。任务名不传给教师。

| 工作判断 | 正式产品如何支持 | 训练候选任务 | 独立集 | 验证方法与缺口 |
|---|---|---|---|---|
| 自主判断、澄清与结束 | [AgentSession](../engine/pi_host/host.mjs) 负责工具选择、循环和自然结束，Skills 与 Codemode 来自原生加载器 | L1 grain、clarify | L3 lift | 区分重扫与包裹，主动确认归因规则，不编造窗口。多轮澄清待测 |
| 陌生数据发现 | [项目事实](../engine/pi_host/session.py)进入上下文，[目录工具](../dlcs/dbfox_data/backend/catalog_tools.py)按授权搜索、浏览、检查 | L2 locker、L3 ledger | L3 retail | 对照明细和干扰表，核实实际依据。超大目录待补 |
| 实体、粒度与语义 | [键特征](../dlcs/dbfox_data/backend/key_profile.py)提供数据证据，候选关联仍需验证 | L3 ledger、L6 remember | L4 supply、L3 lift | 复合键、支付多行、购买人与收货人、废弃字段和重复票据。多对多桥表未单测 |
| 开放执行 | [工作目录](../engine/pi_host/workspace.mjs)提供项目读写和需确认的命令，[程序数据](../engine/pi_host/program_data.py)按数据源授权提供只读查询和 Arrow 传输 | L2 locker、L4 mart | L3 retail | 可用 SQL、Python、CLI 或组合方法。核对结果和实际执行回执，不指定工具顺序 |
| 数据工程 | [独立计算环境](../engine/pi_host/compute_env.py)与文件系统共同支持跨源构建 | L4 mart | L4 supply | 逐行、多重集、键和合计核验。重跑须在隔离副本审查程序后进行。增量与大规模负载待补 |
| 统计与解释 | 项目计算环境识别 DuckDB、Polars、Pandas、NumPy、SciPy、PyArrow、OpenPyXL、Matplotlib，未据此认定安装了其他库 | L3 ledger | L3 lift | 分项差异、客群混合反转、标准化与非随机分流限制。预测、显著性与机器学习待补 |
| 自主验证与纠错 | [桥接层](../engine/pi_host/bridge.py)返回实际观察与错误，大结果按需检视 | L2 locker、L3 ledger | L4 supply | 正确结果、错误后的改变和复核分开记录。没有出现真实错误时不评纠错 |
| 认知形成与复用 | [目录笔记](../dlcs/dbfox_data/backend/catalog_notes.py)、文件和[原生资源](../engine/pi_host/resources.mjs)可积累事实与方法 | L6 remember → continue | 空缺 | 看实际记录、适用范围、后续检索与正确应用。过期修正、偏好与自主 Skill 编写待补 |
| 成果与表达 | [成果准入](../engine/pi_host/surfaces.py)检查引用，[LiveApp](../desktop/src/features/generatedUi/LiveApp.tsx)在受限 iframe 内通过端口接收父级输入 | L4 mart、L5 view | L4 supply 仅文件 | 文件可自动比对。交互须人工检查平台切换、单位、重算和异常状态。当前独立运行器不渲染桌面 |
| 持续工作 | 当前选中视图在有源码时通过 read_current_view 提供，同权限分支可恢复会话树 | L6 continue | 空缺 | 新会话沿用同项目，核实引用链。选区、反馈修改、应用保存再打开尚未接入实验 |
| 主动工作 | [持续任务](../engine/continuing.py)由前台提议、确认后调度。后台按授权只读，不能运行 Shell、写文件或新建计划 | L7 watch | office 暂阻塞 | 检查待批计划、条件与通知。此批不启用计划，不评真实唤醒 |
| 业务沟通与办公 | [飞书绑定和事件](../engine/feishu.py)限定身份、会话、收件人，[CLI](../engine/feishu_cli.py)按命令和参数授权 | L1 clarify、L7 watch 仅沟通 | L7 office 暂阻塞 | 需要真实租户、文件、事件及接收人授权。当前明确拒绝运行 office，无模拟交付 |

## 数据与参照

[生成器](field_cases.py)使用本项目原创合成规则。field-1 固定数据，不从企业会话取材。按环境及意图族阻止跨集合重复。两个 L1 题为无资料的独立情境。pickup 只有单日日志。market 多题共享一个训练环境，不能把各题当成多个独立数据库。inbound、channel 是独立测试环境。公开题使用 Chen (2015) [Online Retail](https://doi.org/10.24432/C5BW33)，许可 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)。沿用[原料校验和匿名处理](commerce_data.py)，选重编号不超过 5000 的单据及其行，保留 Parquet。仓库旧研究曾使用这个来源，只作开发集。没有引入许可未核实的其他数据。

[验算程序](field_check.py)与题面分离。下列数值均为参照值，没有模型分数。

- 自提柜有 44 条事件、35 条成功记录、34 件不同包裹。检查先失败后成功和重复成功。
- 两平台共 240 单，25 个订单号跨平台复用。两个 SQLite 库分别保存销售与资金流水，手续费单独存 Parquet。SQL 先按订单聚合再关联，Python 分别累计，216 行已发货贡献明细完全一致。三月 4973.42 元、四月 2012.98 元，减少 2960.44 元，其中商品成本增加 2399.70 元。若直接累加重传，分别少计利润 120、168 元。另有 12 单实付未发货。
- 采购表和分批收货流水保留重传、超收和缺失。正缺口 25、8、5 件，合计 38 件。不能跨仓抵消。
- 落地页整体转化率从 15% 升到 50.3%，等权后从 35% 降到 31.5%。分流未随机，不能据此声称改版造成提升。
- 英国高件数商品有 572 条符合条件的行，涉及 299 张单据。DuckDB 与 Python 独立复核。

## 离线复现

在仓库根使用已配置的产品环境。按[数据准备](README.md)取得 training/runs/uci。所有运行使用新目录。研究目录与原始数据、权重均排除在版本控制之外。

~~~powershell
$py = '.venv/Scripts/python.exe'
& $py -m training.field_check training/runs/new-fixtures
& $py -m training.field_run ledger training/runs/new-catalog
& $py -m training.field_run ledger training/runs/new-files --files-only
& $py -m unittest training.test_field
~~~

[离线对照证据](field-offline.json)来自两个独立临时产品实例。TestClient 创建项目与目录绑定，专业组另注册两个 SQLite 只读连接并刷新 Catalog。两组输入与参照摘要一致。普通组仍可通过文件和编程访问全部数据，共享桌面 Skills，因此只估计额外数据绑定与目录的边际作用。源文件在目录内仍受本机文件权限约束，结束后核对摘要。模型没有运行。

[离线探针](field_probe.mjs)复用锁定的 Pi 1.10.0 和产品私有 Node 环境。实测加载 8 个 Skill 和采集扩展的 6 个事件处理器，检查观察器能写入临时目录，删除探针事件。没有发送提供方请求。原生模型注册表能解析 deepseek-flash。真实登录、工具往返、长对话、费用与错误恢复仍待验证。

## 获得授权后的单次运行

[运行器](field_run.py)默认离线，仅在明确批准外部传输和付费范围后同时使用 --live 和 --allow-transfer。终端隐藏输入 API Key，经正式 /pi/login 存入 OS 凭据库，完成后请求注销临时引用。不要在聊天、命令行、配置或项目文件写密钥。异常断电时需检查残留凭据。每次只启动指定任务。Ctrl+C 请求取消，不自动重发。未设置模型请求次数、输出长度或推理强度。没有实现账户硬扣费上限，预算须由授权账户控制。

授权对象包含题面、工具定义、系统上下文、可能出现的本机路径、研究项目文件及实际工具反馈。工作区不是 OS 沙箱，命令和写入逐次由操作者按产品提示决定，拒绝读取项目外资料、参照答案、凭证或外发无关数据。运行器不会自动批准。参考值在内存中核验，正式运行结束后才把答案写到项目外。长期任务只看提案，临时运行时关闭后不保留可执行调度。应用渲染和长期交付需要后续持久化研究项目。

按 [DeepSeek 官方模型与计费](https://api-docs.deepseek.com/quick_start/pricing) 本次核对，Flash 与 V4 Pro 均支持工具和思考模式，默认思考。Pi 本地目录记录 1M 上下文和 384K 最大输出。优先选择 Flash 做单题成本试测，保留原生协议，记录运行当时的实际模型版本、缓存命中和账单。别名可能变更。依据[开放平台条款第 4 节](https://cdn.deepseek.com/policies/en-US/deepseek-open-platform-terms-of-service.html)，在满足适用法律、输入授权和平台条款时可以将输出用于训练其他模型。每批仍须核对账户约定和数据许可。

## 采集、审核与评价

[观察器](observe.mjs)只在临时受信任研究配置中启用。采集提供方请求的可见消息与工具、助手公开输出、工具 ID 和参数、嵌套调用、执行时间、反馈、HTTP 状态及使用量，不订阅内部思考流或请求头。省略媒体和推理内容，不能据此复原像素或完整网络报文。项目文件、原始事件、提交答案、参照与审核各自保留。公开文本仍可能带有路径与敏感数据，原始目录仅限本地。

- 成功或失败后运行 `python -m training.field_review RUN`，RUN 为一次运行的目录。输出统计并建立 review.json。Pi 的估算费用与实际账单分开，缺失值保持未知。会话状态、用时、token、工具数分别记录。工具数量不加分。没有产生可读事件的启动失败另作环境故障记录。
- 每项关联能力用 pass、fail、unobserved 或 blocked，并写出数据证据。结论要核对对象、数值、单位和逻辑；表达要检查是否适合用户且可继续操作；纠错要有错误反馈和实质改变。将模型错误、数据或题面缺陷、权限拒绝、环境失败、产品能力缺口分开归因。小样本逐例报告，同时报告全部任务和可执行任务两个分母。不要用文本数字命中判成功。
- 审核人检查请求与回执、可见口径、输出和真实文件。填 reviewer、evidence、dimensions，确认 rights 与 clean。错误或误导动作在 exclude 追加从 0 起的助手轮次。只有可复核的完整交付或题目要求的有效澄清可设 verdict 为 pass。未通过的原始记录保留，不导出。应用交互和程序重跑需要独立人工证据。
- `python -m training.field_review RUN --export NEW.jsonl` 只接受本批训练族和匹配的源数据、证据摘要。检查调用与反馈、下一轮上下文、失败动作和最终回答。错误轮次不作为监督目标，后续请求仍保留真实报错。多调用中有失败时整轮排除。上下文压缩导致无法对齐时保留原件待复核。导出是每个目标的原始可见上下文与 Pi 公开内容块，尚未按任何学生模板分词。不能直接送入旧 pi_lora。
- M 在学生确定后才对同源模型做训练前后对照。E 采用上述等数据配对。K 在 continue 任务比较无先前会话和 --history 先做 remember 再开新会话。两组后题一致，前置任务只要求保留发现，记录方式由模型决定。先核查是否形成可复用事实，再核查新会话是否真正使用。两次会话分别计算成本，不把前置轨迹自动并入后续监督。人工提供口径需另设条件。当前没有跨会话成功证据。

学生模型保持未定。候选 Qwen、DeepSeek 开源系列及其他模型需核对具体版本许可、原生多轮工具模板、中英文和编程、实际轨迹长度、Pi 接入及部署吞吐。先取得合格轨迹和强模型基线，再评估成熟 SFT、LoRA 或 QLoRA 框架的显存与云端预算。未授权前不租用 GPU。
