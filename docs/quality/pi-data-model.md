# 本地真实模型与数据工具对照

> 文档类型：验证记录
>
> 状态：当前
>
> 最后核验：2026-12-18
>
> 2026-12-17，Windows，RTX 4060 Laptop 8 GB

## 2026-12-18 受管模型复测

在下文同一 98 表环境中，使用已有本机配置和隔离的临时状态目录。调用参数为 `--product --profile "$env:APPDATA/DBFox/local-model.json" --gitlab $ddl --data $data`。不传实验窗口或输出上限。Ollama 实际载入 32,768，报告 completion、vision、tools、thinking。该值来自已有安装配置。

| 任务 | Pi 轮次与工具 | 累计 Token | 结果 |
| --- | --- | ---: | --- |
| petal_width | 2 轮，schema_search | 8,372 | 18.45 秒，准确返回 plot_72 |
| Chins 与 Pulse | 4 轮，检索、校验、只读执行、提交 | 19,812 | 17.77 秒，证据有效，输出 panel_28 panel_16 20，缺少 subject_id，严格判错 |

这两个样本只验证接入后的行为，不能推断整体胜率或推理强度的收益。下文为更早的实验配置。

## 桌面 Pi 原生按需加载复核

完整产品配置，Qwen3.5 4B，98 表，任务与下文相同。使用 [Pi 原生按需加载](pi-harness.md) 后，首轮声明从 31 个工具减到 11 个。注册总数和本次资源允许的工具数仍为 50 和 28。脚本的 eligible 表示业务工具的可用范围，实际发给模型的声明数取自回环请求。下面按阶段记录，均为独立采样。

| 阶段 | 窗口 | 定位题首轮输入 | 关联题首轮输入 | 关联题结果 |
| --- | --- | ---: | ---: | --- |
| 按需加载与命名空间 | 16K | 5,994 | 6,019 | 9 轮，70,009 Token，引用有效 |
| 同上 | 32K | 5,994 | 6,020 | 10 轮，76,020 Token，引用有效 |
| Codemode 结构化输出与原生错误标记 | 16K | 6,228 | 6,256 | 7 轮，52,354 Token，检索、校验、执行各一次，引用有效 |
| 同上 | 32K | 6,227 | 6,254 | 15 轮，138,771 Token，上述三个工具均成功，交付修复轮次耗尽，未交付 |
| 同上，直连并采集 SDK 工具错误 | 32K | 6,228 | 6,254 | 7 轮，53,628 Token，五次模型工具调用，四次到达桌面，引用有效 |

直连复跑的三次 sql_validate 中，两次有 Pi 错误标记，其中一次已到达桌面并被拒绝，错误码 TOOL_RESOURCE_UNAVAILABLE。其余一次通过，随后只读执行成功。此前 15 轮样本只有模型调用次数和桌面记录，无法还原每次缺失调用的原因。脚本用 calls 记录模型请求，用 invoked 和 outcomes 记录桌面调用和结果，用 pi_errors 记录 Pi 错误。Codemode、read 和 tool_search 可以完全由 Pi 执行，两个计数的差值本身不等于失败次数。

复核时定位得到 plot_72，关联结果为 20 行，未严格遵循只输出指定字段的格式。失败轮次的文本仅为中间观察。早期改写 sql_validate 的参数顺序和描述后一次 32K 运行出现连续校验调用，24 轮耗尽，已撤回这部分更改。只保留从检索建议中省去默认参数。另一次 16K 确认数值正确但交付失败。模型采样、生成长度、缓存及任务数量均限制了可推断的结论。按需加载解决了本例首轮可用空间不足，未证明整体任务正确率或累计 Token 一定改善。8K 环境尚未验证。

## 按需加载前的完整工具检查

用 `--product` 保留桌面项目正常生成的工具定义、激活列表、提示、事实和交付策略。使用同一 Qwen3.5 4B、下述 98 表临时库与两道题。模型端点和配置由实验提供，未读取或更改用户的实际配置。观察脚本不注入 sqlite_schema、sqlite_counts 或选工具指令，不额外限制轮次。定位题自身要求使用 schema 工具，关联题没有指定工具。没有考察自动选择数据源或刷新目录。

[桌面桥接](../../engine/pi_host/bridge.py) 下发 50 个注册工具，按资源类型激活 28 个。[Pi 扩展](../../engine/pi_host/host.mjs) 通过 registerTool 注册，加上 read、codemode、tool_search，实际首轮 Responses 请求有 31 个工具。临时回环转发只检查请求和事件结构。系统消息约 9,758 字符，包含数据探索技能索引、专业指引和 Codemode 说明。项目事实中有数据库 ID。模型无需搜索即可看到专业工具的参数。没有观察到这两题主动读取技能正文或使用 Codemode。

| 上下文 / 配置输出上限 | 首轮实际 max_output_tokens | 实测结果 |
| --- | --- | --- |
| 16,384 / 4,096 | 16 | 首轮输入分别 12,953 和 12,980 Token。两次响应均报告完成，输出列表为空，没有工具调用。 |
| 32,768 / 8,192 | 8,192 | 首轮输入分别 12,958 和 12,988 Token。定位得到 plot_72。关联题自主调用 schema_search、sql_validate、sql_execute_readonly 和 submit_answer，按顺序报告 panel_28、panel_16、subject_id、20，引用已执行结果。 |

32K 两题都多写了解释，严格格式均失败。累计 Token 分别 26,222 和 70,432，含缓存读取。移除临时转发后直连复跑，定位和关联结果相同，关联题引用有效，仍未满足严格格式。直连关联题共八轮，调用两次检索、两次校验、一次检查、一次执行和一次提交，累计 114,121 Token。这里核对的是调用链，样本量不能支持准确率推断。

项目锁定的 Pi 1.10.0 中，pi-ai 的 `dist/utils/estimate.js` 估算系统消息、工具及历史，`dist/api/simple-options.js` 的 clampMaxTokensToContext 为小窗口保留 4,096 Token，余量不足时最低返回 1。`dist/api/openai-responses.js` 将请求最低值设为 16。服务端实际输入计数与 SDK 事前估计是不同指标。改动前激活工具几乎全用 direct，启用 tool_search 本身不会节省声明开销。若验证原生 deferred，必须同时检查注册范围、动态激活和 Codemode 可调用范围，保持资源授权和交付约束。改动后的复核见上节。

按文末复现步骤启动本地服务，将 OLLAMA_CONTEXT_LENGTH 与 --context 设为相同值，两个配置之间重启服务。以下命令直连 Ollama，报告资源允许的工具和每轮用量。实际请求上限来自本次单独的回环观察。

```powershell
python -m verification.testkit.pi_data_model --data $data --ollama --port 18753 --product --gitlab $ddl --context 16384 --max-tokens 4096
python -m verification.testkit.pi_data_model --data $data --ollama --port 18753 --product --gitlab $ddl --context 32768 --max-tokens 8192
```

## 同一 Pi 上增加数据工具的消融

只有本节采用严格的增量对照。两组运行相同的 Qwen3.5 4B Q4_K_M、本机 Ollama、桌面 Pi 和临时项目。两组均有 Pi 内建工具和两个 Python 驱动工具 sqlite_schema、sqlite_counts，均用普通文本交付，无 submit_answer。后者由实验提供，使用 sqlite3 和 Counter 计算连接行数，不能执行任意 Python。两组使用同一提示、上下文 16384 和单轮输出上限 1024。分别比较只增加 schema_search，以及同时增加 schema_search、schema_inspect。此处没有开放专业 SQL 执行链，避免额外的证据交付要求混入比较。

小库为 3 张 Iris、Linnerud 表。大库在相同数据上添加 95 张干扰表，863 列。按[固定 GitLab 快照](catalog-retrieval.md)中简单标识符的表名字典序从首表起每 12 张取一张，只创建空表，未执行外部 SQL。每对都新建会话，同一目录中的两题调换先后顺序，两种目录之间也互换顺序。每次仅跑一个样本，未固定采样。定位题要求返回 petal_width 所在表。关联题要求按 Chins、Pulse 顺序返回两表、键和实际内连接行数。以下单元格依次记录工具顺序、累计 token、秒数和回答。表中的“目录”表示 sqlite_schema，“计算”表示 sqlite_counts，“检索”表示 schema_search。时间含进程启动，不含构建目录。

| 新增工具 | 目录和任务 | 基线组 | 增量组 |
| --- | --- | --- | --- |
| 仅检索 | 3 表定位 | 目录，4819，2.72，正确 | 目录，5255，2.75，正确 |
| 仅检索 | 3 表关联 | 目录，4904，2.97，未测报 150 | 检索、计算、目录，12392，5.39，报 30 |
| 仅检索 | 98 表定位 | 目录，9403，3.77，正确 | 目录，9837，4.08，正确 |
| 仅检索 | 98 表关联 | 目录，9486，4.25，未测报 153 | 检索、计算，9255，5.95，数值 20 正确，顺序错 |
| 检索和检查 | 3 表定位 | 目录，4821，17.78，正确 | 目录，6183，3.02，正确 |
| 检索和检查 | 3 表关联 | 目录，4924，3.26，未测报 970 | 目录、计算，9723，4.78，数值 20 正确，顺序反 |
| 检索和检查 | 98 表定位 | 目录，9399，3.75，正确 | 目录，10763，4.09，正确 |
| 检索和检查 | 98 表关联 | 目录、计算，16785，5.84，严格正确 | 目录、计算，18958，7.19，数值 20 正确，顺序反 |

只增检索时双方各严格通过 2/4。98 表关联题中，实际工具观察从 19,638 字符降到 1,945 字符，累计 token 只减少 231，耗时增加 1.70 秒。3 表关联题的增量组虽尝试计算仍给出错误数值。再加检查工具的独立对照中，基线通过 3/4，增量组通过 2/4。增量组四次均未选择专业工具。工具目录本身有提示成本。重复任务、极小样本和生成差异使这些结果只能用来定位失败环节，尚不能说明新增工具普遍提高准确率。调用记录也不等于参数校验或执行成功。

复现时先按文末方法启动服务，将 OLLAMA_CONTEXT_LENGTH 设为 16384，按[快照说明](catalog-retrieval.md)准备并校验 `$ddl`。下列两条命令只增加检索工具，均加 `--with-inspect` 可复现第二组对照。

```powershell
$data = 'D:/anaconda/Lib/site-packages/sklearn/datasets/data'
python -m verification.testkit.pi_data_model --data $data --ollama --port 18753 --context 16384 --max-tokens 1024 --ablate
python -m verification.testkit.pi_data_model --data $data --ollama --port 18753 --context 16384 --max-tokens 1024 --ablate --gitlab $ddl
```

## 早期工具替换实验的边界

[实验脚本](../../verification/testkit/pi_data_model.py)在临时目录创建项目和 SQLite 库。每题分别创建新会话，实际运行桌面 Pi、模型推理和工具调用。测试进程替换本地端点发现，限定每组的工具目录和提示，记录 IPC 事件。没有代写模型回复、补发遗漏的工具调用或将普通文本转换成动作。两个配置均保留 Pi 内建工具。

- 通用组提供 Python sqlite3 的表结构读取。关联题额外提供按表名和键调用 Python Counter 的计算能力，直接读取非空键、统计频次和内连接行数。它是针对本题准备的强基线，模型不需要编写程序。没有开放任意 Python 执行或原始 SQL。
- 专业组使用桌面的 schema_search。关联题另开放 sql_validate、sql_execute_readonly、submit_answer。模型自己选择工具与参数。只计实际返回的结果。

数据来自 scikit-learn 的 Iris、Linnerud CSV。表名由实验指定，字段定位检查 petal_width 和 Pulse 分别在哪张表。关联题增添 Wine、Digits 干扰表，检查 Chins 与 Pulse 的所在表、共同键和实际内连接行数。Linnerud 两表按配对行号生成 subject_id，预期 `panel_28 panel_16 subject_id 20`。这是数据结构实验，无法独立验证参与者身份。严格成功需按要求返回答案并有工具观察支持。模型选择错误、只检索未计算、数值正确但顺序或格式错误分别记录。

## 首轮实测

本机 Qwen3.5 4B Q4_K_M，经 Ollama 0.40.16 的 Responses 接口推理。每次输出目标上限 384，Pi 统计所有轮次的总 token。耗时从提交输入到运行结束，含 Pi 进程启动和轮询。每格单次，未固定采样，不能据此比较吞吐或估计总体成功率。

| 任务 | 组 | 工具调用 | 轮次 | token | 秒 | 观察 |
| --- | --- | --- | ---: | ---: | ---: | --- |
| petal_width | 通用 | sqlite_schema | 2 | 4445 | 69.17 | 正确，含首次加载 |
| petal_width | 专业 | schema_search | 2 | 5155 | 4.02 | 表名正确，多余解释 |
| Pulse | 专业 | schema_search | 2 | 5147 | 3.53 | 正确 |
| Pulse | 通用 | sqlite_schema | 2 | 4627 | 3.09 | 正确 |
| 关联 | 通用 | sqlite_schema、sqlite_counts | 3 | 8272 | 4.91 | 数值 20 正确，表顺序颠倒 |
| 关联 | 专业 | schema_search | 2 | 7671 | 4.58 | 仅检索，未执行测量 |

给两组分别提示对应计算方法并将每轮预算调至 1024 后，通用组仍答反顺序（3 轮、8326 token、4.30 秒），专业组仍只调用检索（2 轮、7758 token、3.98 秒）。更早一次在同一提示中列出两组工具名时，通用组实际计算后又试图调用未提供的 submit_answer，最终数值正确但格式错误（4 轮、11912 token、8.53 秒），专业组仍仅检索（2 轮、7800 token、4.25 秒）。脚本现已将提示分开。

另用本地 Qwen2 架构小模型（约 0.5B，未加载 Adapter）和已有 v2.local_model 的 Chat 接口进行字段定位。两题两组都只输出 JSON 文本，无一次原生工具调用。按上表前四行顺序分别为 2000、2262、2258、1996 token 和 3.67、2.80、3.12、2.77 秒。即使另给标准调用格式，四次仍均未调用。此组结果保留为协议失败案例。

## 增加校验参数草案后

在单一直接关系的元数据中附上 sql_validate_input 后，按相同任务复测。

| 预算及提示 | 通用组 | 专业组 |
| --- | --- | --- |
| 384，无追加提示 | 3 轮，8421 token，5.64 秒。计算 20，顺序反 | 3 轮，11609 token，7.19 秒。先两次请求验证，随后只搜 tables with Chins，运行失败，没有得到草案 |
| 1024，分别提示执行方法 | 3 轮，8462 token，5.42 秒。计算 20，漏表 | 2 轮，7837 token，3.95 秒。两项检索，收到草案后停止 |
| 1024，同上复核停止原因 | 3 轮，8320 token，4.25 秒。计算 20，顺序反 | 2 轮，7875 token，3.61 秒。两项检索，收到草案后停止 |

最后一组专业臂实际查询为 `["table containing Chins","table containing Pulse"]`。两轮分别输出 62 和 16 个 token，Pi 报告结束原因为 toolUse 和 stop，末句在 and 后结束。两轮累计用量仍低于单次 8192 上下文上限，不能把未执行归结为上下文耗尽。

## 检查嵌套参数

Ollama 与 Pi 同时改用 16384 上下文，按 /api/ps 核实。继续使用 1024 预算及分组提示，关联题最多六轮。下表的调用数指模型发出的请求，可能在参数检查时被拒绝。

| 条件 | 通用组 | 专业组 |
| --- | --- | --- |
| 首次 | 3 轮，8385 token，9.12 秒，答反顺序 | 6 轮，26998 token，14.03 秒。检索、四次请求验证、一次 codemode，未完成 |
| 记录参数类型 | 3 轮，8314 token，4.41 秒，答反顺序 | 6 轮，27899 token，14.77 秒。检索后五次验证请求的 profile 全部是字符串，均未通过工具参数检查 |
| 记录 Pi 收到的合同 | 3 轮，8332 token，4.44 秒，答反顺序 | 2 轮，8010 token，6.22 秒。仅检索，误认为已经有校验 ID |
| 另提示用 codemode 组合工具 | 6 轮，18603 token，10.88 秒，未完成 | 6 轮，26411 token，13.45 秒。尝试跳过校验，随后三次 profile 为字符串，未完成 |

旧版 IPC 中 profile 的合同为 `{"anyOf":[{"$ref":"#/$defs/KeyProfile"},{"type":"null"}],"default":null}`（略去说明）。模型拿到参数草案仍可能把嵌套对象编码成字符串。不能把这些尝试计作成功执行。

## 展开 profile、left 和 right 的对象结构后

相同 16384 上下文、1024 预算及分组提示，保持六轮上限。Pi 收到的三个节点都有直接声明的 object 类型。脚本还区分返回数据、运行完成和格式检查，失败运行的预览只能视为尝试提交的内容。

| 重复 | 通用组 | 专业组 |
| --- | --- | --- |
| 1 | 3 轮，8480 token，5.89 秒，严格成功 | 6 轮，29401 token，20.74 秒。按序检索、验证、只读执行，三次尝试提交，数值正确，未完成 |
| 2 | 3 轮，8466 token，5.92 秒，漏表 | 5 轮，22511 token，11.89 秒。profile 实参为对象，检索、验证、只读执行、提交，运行完成。两表、键、20 行和无放大结论正确，多余说明 |
| 3 | 3 轮，8332 token，4.56 秒，答反顺序 | 6 轮，28459 token，20.75 秒。三次验证请求的 profile 均为对象，执行工具实测 20，尝试提交，运行失败，证据接口返回 0 条 |
| 4 | 3 轮，8323 token，4.45 秒，答反顺序 | 6 轮，29009 token，18.12 秒。实测 20，提交后继续生成文本，运行失败，证据接口返回 0 条 |
| 5 | 3 轮，8323 token，4.72 秒，答反顺序 | 5 轮，22386 token，15.62 秒。检索、过早请求执行、校验、执行、提交。实测 20，内容正确但多解释，证据接口返回 1 条且匹配执行结果 ID |
| 6 | 3 轮，8329 token，4.59 秒，答反顺序 | 2 轮，7806 token，5.64 秒。只检索，宣布下一步测量便停止，未提交 |

第 2 次结束时已清除临时项目，未查询证据接口。第 3 次起记录该接口条数，第 5 次起核对 ID 及提交参数类型。第 5 次提交的 parts 与 citations 都是数组，引用匹配工具输出。不能由前几次尝试提交的文本推断其引用失败原因。

小库中专业工具没有展示出成本优势。直接展开对象结构后观察到实际执行和提交，但调用链仍会在交付前耗尽轮次。不能将正确的中间结果当作成功交付。两组的工具语义和证据要求不同，结果也不能用来判断自由编程与受控工具在任意任务上的优劣。

## 复现

使用已安装的 Pi 与 Python 环境，另需 scikit-learn 包中的 datasets/data 目录，仅读取文件。先在独立终端使用已有本地模型目录，设置 OLLAMA_MODELS，OLLAMA_HOST 为 127.0.0.1:18753，OLLAMA_CONTEXT_LENGTH 为 8192，OLLAMA_NUM_PARALLEL、OLLAMA_NO_CLOUD、OLLAMA_NOPRUNE 均为 1，运行 `ollama serve`。本次 qwen3.5:4b-q4_K_M manifest 摘要为 `d8b0f5e9760cd1682034f292d7ef72ec46f432149be0df7574bf2d6e92e38c04`。脚本只连接回环地址，未下载模型。

```powershell
$data = 'D:/anaconda/Lib/site-packages/sklearn/datasets/data'
python -m verification.testkit.pi_data_model --data $data --ollama --port 18753
python -m verification.testkit.pi_data_model --data $data --ollama --port 18753 --extended
python -m verification.testkit.pi_data_model --data $data --ollama --port 18753 --extended --guided --max-tokens 1024
```

复核大上下文时，重启 Ollama 并将 OLLAMA_CONTEXT_LENGTH 设为 16384，最后一条命令加 `--context 16384`。将 `--guided` 改成 `--codemode` 可试验 JavaScript 组合提示。复核小模型时，在独立推理环境运行 `python -m v2.local_model --model <本地权重目录> --port 18752`，字段定位命令去掉 `--ollama --port 18753`，可选加 `--guided`。
