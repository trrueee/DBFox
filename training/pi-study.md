# 第八阶段 · 桌面 Pi 专业训练实验

状态为当前。2026-12-25 在主干 4513a3e0 的桌面产品运行。研究目录独立于桌面安装包、V2 和其他模型实验。只使用专为研究建立的空白项目，禁止指向个人会话、工作区和凭据库。

## 实验选择

本机 Windows、RTX 4060 Laptop 8 GiB、内存 16 GiB，启动时显存约 5.8 GiB 可用，C、D、E 盘分别约余 2.6、12.8、11.4 GB。已有 [Qwen2.5-Coder-0.5B-Instruct](https://huggingface.co/Qwen/Qwen2.5-Coder-0.5B-Instruct/tree/ea3f2471cf1b1f0db85067f1ef93848e38e88c25) 的原始权重，Apache 2.0，官方模型文件 SHA256 为 f9523886352217ded3aeeef552b381af79d568c6d49a4b9e423288cea56b0a44，已逐字节计算比对。采用其原生工具模板和 32768 上下文。首轮研究针对小模型在长工具上下文下的行为。候选 [Qwen3-4B-Instruct-2507](https://huggingface.co/Qwen/Qwen3-4B-Instruct-2507) 仅 BF16 权重就约 8 GB，当前没有本地训练权重，抽样下载约 1.45 MB/s。没有实测它的 [QLoRA](https://arxiv.org/abs/2305.14314) 容量，不能据此断言 4B 不可训练。推理 GGUF 不作为训练输入。

[AgentTuning](https://arxiv.org/abs/2310.12823) 启发多轮动作监督。[Spider](https://arxiv.org/abs/1809.08887)、[BIRD](https://arxiv.org/abs/2305.03111)、[Spider 2.0](https://arxiv.org/abs/2411.07763) 用于设计未知库和业务语义考察。[DS-1000](https://arxiv.org/abs/2211.11501) 和 [DA-Code](https://arxiv.org/abs/2410.07331) 启发实际执行验算。未复制这些基准的题目、解答或轨迹。采用 [Transformers 模板](https://huggingface.co/docs/transformers/chat_templating) 与 [PEFT](https://huggingface.co/docs/peft/en/package_reference/lora)，按 [SFT](https://huggingface.co/docs/trl/en/sft_trainer) 的响应监督原则，仅对已核验助手 token 计算交叉熵。直接向 Qwen2 传预测位置索引，避免计算整段长上下文的词表 logits。此处不需要引入 TRL、[Unsloth](https://docs.unsloth.ai/) 或 [LLaMA-Factory](https://github.com/hiyouga/LLaMA-Factory) 的额外训练栈。没有高质量偏好对和已验证教师候选池，本轮没有做蒸馏、拒绝采样、DPO 或强化学习。

## 语料与边界

- 正式 FastAPI TestClient 创建临时项目，注册只读 SQLite、刷新 Catalog、走会话入队、原生 Pi、Chat SSE 和生产工具。采集脚本只给出预写的参考动作和回答。每轮记录提供方实际看到的消息和工具定义，反馈由产品生成。没有真实用户数据、私有推理或虚构工具返回。脚本轨迹不代表模型自主完成任务。
- 六个训练族各两个变体，涵盖商品维度汇总与交叉验算、跨仓阈值、事件集合交集、结算对账、质量检查、毛利问题。独立 Python 参照与 SQLite 对照，再核对实际 Pi 回执、调用关联、未截断结果和只读库摘要。两次错误列请求排除出监督，保留错误后的修正。目录发现和表结构的返回状态有检查，语义质量仍需人工复核。
- 扩展样本在单独临时目录创建 CSV，仅脚本参考动作能提出一条固定的 Python 统计命令。确认同时匹配工作目录和命令全文，真实 Pi 执行后核验 5、9、70 及 SQL 均值 20.6。记录 Catalog Note 后再次查表，核对返回主题。工具发现改变输入模板时切开监督片段，保留之前全部上下文。此样本没有验证跨会话的自主认知能力。
- 开发集为营销转化、配送时效。测试用冲销净额 3979 分和历史有效价格 1953 分。额外公开评估来自 [Sakar 与 Kastro 2018](https://doi.org/10.24432/C5F88Q)，[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)，把访问标识、周末与购买标记转存 SQLite，2868 次周末访问、499 次购买。库来源曾在本仓库其他研究使用，仅作非盲外部检查。划分检查覆盖库族、任务族和场景名称。无法排除预训练污染和一般分析方法重叠。
- 两个小库按模型、E、K 全交叉，各臂独立会话。E0、E1 均给相同行数据，E1 额外绑定可查询库。K1 追加人工核对的口径，K0 不追加。E 测的是只读库与目录的边际作用，K 测的是给定知识的作用。UCI 只跑 E1。生成贪心，研究预算每次 192 新 token，每任务 6 次模型请求，超额作失败。禁用自由读文件和 Codemode，无工作区、无 Shell。不同运行的数据库 ID 和时钟由产品生成。无重复种子，测试在迭代间重复使用，属于探索性对照。不能作总体显著性推断。
- 逐例结果中 parsed 为正确封装的调用数，calls 为持久化工具调用数，discovery 和 executed 分别为成功的结构发现与 SQL 次数，after_error 仅代表错误之后出现成功 SQL。numeric_hit 只筛选最终文本含所有预期数值的已完成运行，必须再人工排除碰巧出现、单位和语义错误。wall_s 包括启动，peak_mib 是推理进程截至当时的累计 CUDA 分配峰值。第二版部分推理与第三版训练共享 GPU，不比较延迟优势。

## 实验结果

三版适配器均从独立进程重载。使用 BF16、SDPA、梯度检查点、AdamW、单段批量 1、每段更新一次、梯度范数上限 1、LoRA 秩 8、alpha 16、无 dropout。第一版训练注意力 Q/K/V/O 投影，第二版另从基础模型开始，增加输出头并将两个工具标签的损失权重调为 12。前两版学习率 0.0003。第三版继承第二版权重，重建优化器，学习率 0.00015。三版各训练三轮。

[语料核验清单](pi-corpus.json)记录 13 条合成轨迹的任务、数据库和原始文件摘要、工具状态、参照值与监督轮次。标准集有 54 个助手目标，扩展后有 64 个。按官方模板拼成 14 段，每轮监督 4,872 个 token。重新核对首轮用户请求、列名和表名、SQL 行值、调用关联和 Python 输出后，扩展集摘要与第三版的训练输入一致。原始轨迹和权重留在本机 training/runs/stage8。重采集会产生新的时间与资源 ID。

| 版本 | 更新次数 | LoRA B 范数变化 | 训练秒数 | CUDA 分配峰值 MiB |
| --- | ---: | --- | ---: | ---: |
| 第一版 | 36 | 0 → 2.235 | 100.2 | 2477 |
| 第二版 | 36 | 0 → 7.990 | 99.8 | 2493 |
| 第三版 | 42 | 7.990 → 11.425 | 216.8 | 2821 |

[参数更新记录](pi-updates.json)包含权重与数据摘要、逐步损失及父权重。第三版同时改变了语料和训练量，无法单独归因给 Python 示范、工具标签或某一种训练技巧。

### 原测试集

[逐例结果](pi-results.csv)中 test 的每个版本各运行 10 次，来自 3 道题，包含 6 次可查库、4 次仅提供行数据的条件。表内调用数允许同一会话多次计入。最后两列按会话计。

| 版本 | 解析调用 | 持久化调用 | 成功 SQL | 生成 token | 预算或权限中断 | 最终数值命中 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 基础 | 0 | 0 | 0 | 1228 | 0 | 0 |
| 第一版 | 0 | 0 | 0 | 709 | 0 | 0 |
| 第二版 | 4 | 2 | 0 | 987 | 0 | 0 |
| 第三版 | 49 | 25 | 6 | 4254 | 7 | 0 |

第三版在 6 次可查库条件中，5 次收到非空结构反馈，3 次执行过成功 SQL。模型下一次请求能看到其中 4 个 SQL 结果，均未与参照值匹配。另两次在触及预算前执行，缺少后续请求，无法按模型可见反馈评分。两次错误后重新执行成功，仍未得到正确结论。

- 冲销题 K1 仅加总收款得到 4360，漏减 381。K0 错连旧账表，返回空值。
- 周末访问题 K1 在子查询算出周末标记，外层没有据此过滤，计入全部 1908 次购买。
- 两个只提供行数据的小库共 4 次 E0 运行，第三版生成 24 个可解析调用，未产生持久化调用，全部触及预算。只训练工具密集轨迹有诱导无效调用的风险。基础模型的 completed 也包括把 JSON 当普通文本输出的情况。

nonempty 和 empty 按后续请求中可见的结构回执计，按调用 ID 去重。sql_seen 和 sql_value_match 仅统计模型看见的 SQL 行与未截断的值匹配。比较时保留每行的值和重复次数，忽略列名及顺序，语义仍需复核。第二版和部分第三版运行与其他任务共享显卡，耗时只作成本记录。

### 新库跨会话对照

在第三版冻结后新增冷链超温与装箱取整两族，训练排重包含这两族。每题比较基础模型与第三版，各运行有笔记和无笔记两个条件，共 8 次。全部可查库。K1 先由脚本通过 Pi 写入已确认的规则，K0 不写入。两组均用另一个会话检查实际返回的笔记，再新建模型会话。评分核对题面一致、首轮无先前助手或工具消息、未直接给出笔记原文。规则还能从合同或包装表查到。脚本控制会话不计入模型调用。

四次 K1 中只有第三版装箱题收到了笔记全文。随后它将回执标识误用作草稿表查询条件，没有按货号分别向上取整得到 18 + 7 + 4 = 29 箱。冷链题的两个 numeric_hit 均来自未闭合工具调用内的 SQL 数字 2，未给出探头数，人工判错。八次均未正确交付。可以确认跨会话读取路径存在，未观察到正确复用，尚未检验模型自主写入的质量。每族只有一个实例，复测需另留新库。

K2 再用相同两个库，先向模型说明已确认的口径并请它保留供后续使用。允许其自主选工具。随后用独立的脚本会话检查主表笔记，再向新会话提出与 K0、K1 一致的原题。prior_status、prior_turns、prior_tokens、prior_note_calls 对应前一会话，分别记录状态、请求次数、生成 token 数和持久化 catalog_note 调用次数。notes_available 记录主表结构中回读的笔记条数。note_seen 检查后续请求中成功工具回执是否包含完整规则，无法识别改写。首轮检查可排除直接拼接原文，不能排除其他知识通路。K2 衡量收到保留要求后的行为，不能外推到无人提醒的主动积累。K2 与原测试集的 K1 也不能混合估计。

K2 共 4 次保留请求，没有一次持久化 catalog_note 调用，主表回读也均为 0 条。第三版在冷链保留会话中触及预算，在装箱的后续会话中执行了错误的聚合并回答 0 箱。四次后续任务均未答对。这组结果只说明本轮没有建立可供复用的主表笔记。无法据此估计模型自主积累成功以后能带来多大收益。

### 回答权重对照

扩展集每轮 4,872 个监督 token 中仅 498 个属于最终回答。为检查模型重复调用的原因，从第三版分别继续一轮。两臂均用相同语料、种子、学习率和 14 步更新，保留工具标签权重。answer1 维持原权重，answer8 将最终助手回答及结束符的损失权重乘 8。仅在两道开发题上观察。不能直接比较不同加权方式的训练损失。

answer1 的营销题输出截断的调用文本。answer8 成功查询了干扰表 coupon_budget，把预算表计数误称为未核销点击数，答 0，参照值为 2。两组配送题均超出实验预算。两条开发题不足以判断回答权重的总体作用。没有用它们挑选模型重新跑盲测。

### 结论和限制

逐例表含 12 次开发运行、40 次原测试运行、12 次新库运行。另有 4 次 K2 前置模型会话，未计入这 64 次。answer_candidate 在原始数字命中后排除工具标签和包含函数名及参数的调用文本，保留原始 numeric_hit 供复核。人工检查了全部 5 个数字候选，均为调用文本中的数字，未发现正确交付。筛选仍可能遗漏其他单位或文字表述。部分追加实验与其他推理或训练共享显卡，不按耗时排名。

在这台机器和当前模型上，LoRA 提升了工具调用的可执行性，调用成本也上升了。原始行数据对照、额外数据库访问、直接给定口径与跨会话笔记均没有出现可核验的正确交付，存在明显的地板效应。数据不能支持三个因素没有作用的结论，也不足以估计交互效应。台账 verified 仅表示完成这轮实验和证据核对。模型不适合无人监督地分析真实业务。

后续最值得检验的是能否从真实目录选对表，并在无可用工具时停止猜测。可在新训练库中对同一需求配对采集空检索后的重新发现、干扰表排除、按行手算及必要澄清轨迹。在独立开发集先验证这些行为，再冻结模型换新库。现有五道测试题及其回执不回流训练。若换用更大的模型，应先单独测完整工具上下文前向和反向的峰值，避免把 0.5B 的实测结果外推到 4B。

## 复现

在仓库根执行。按 [公开数据准备](README.md) 得到 training/runs/uci，脚本锁定本次 sources.json 摘要并校验 Parquet。产品环境为 .venv，单独的训练环境安装 PyTorch 2.5.1+cu121 和 [训练依赖](model-lab-requirements.txt)。以下示例使用本机模型目录布局。运行目录必须新建，临时文件放在个人实验目录。原始轨迹含本地临时路径，不要发布。

~~~powershell
$root = 'E:/DBFoxModelLab/20261215-uci-4hskvj8b'
$py = '.venv/Scripts/python.exe'
$gpu = "$root/env/Scripts/python.exe"
$out = 'training/runs/repeat'
$env:TMP = $env:TEMP = (New-Item -ItemType Directory "$out/tmp").FullName
$env:PYTHONUTF8 = $env:PYTHONNOUSERSITE = $env:HF_HUB_OFFLINE = '1'
$worker = @($gpu,'-m','training.pi_lora','predict','--base',"$root/qwen")
& $py -m training.pi_study teach "$out/teach1"
& $py -m training.pi_verify "$out/teach1" "$out/train.jsonl"
& $py -m training.pi_study test "$out/base" --worker @worker
& $py -m training.pi_study dev "$out/devbase" --worker @worker
& $py -m training.pi_study enrich "$out/extra2"
& $py -m training.pi_verify "$out/teach1" "$out/extended.jsonl" "$out/extra2"
foreach ($i in 1,2,3) {
    $opts = @('--data',"$out/train.jsonl")
    if ($i -eq 2) { $opts += '--boundary' }
    if ($i -eq 3) { $opts = @('--data',"$out/extended.jsonl",'--boundary','--resume',"$out/lora2") }
    & $gpu -m training.pi_lora fit --base "$root/qwen" --adapter "$out/lora$i" @opts
    $arm = if ($i -eq 1) { 'fit' } else { "fit$i" }
    & $py -m training.pi_study dev "$out/dev$arm" --worker @worker --adapter "$out/lora$i"
    & $py -m training.pi_study test "$out/$arm" --worker @worker --adapter "$out/lora$i"
}
& $py -m training.pi_study transfer "$out/transferbase" --worker @worker
& $py -m training.pi_study transfer "$out/transferfit3" --worker @worker --adapter "$out/lora3"
& $py -m training.pi_study retain "$out/retainbase" --worker @worker
& $py -m training.pi_study retain "$out/retainfit3" --worker @worker --adapter "$out/lora3"
foreach ($w in 1,8) {
    $arm = "answer$w"
    & $gpu -m training.pi_lora fit --base "$root/qwen" --adapter "$out/$arm" --data "$out/extended.jsonl" --boundary --resume "$out/lora3" --epochs 1 --answer-weight $w
    & $py -m training.pi_study dev "$out/dev$arm" --worker @worker --adapter "$out/$arm"
}
& $py -m training.pi_score $out "$out/results.csv" "$out/updates.json"
~~~

本地交互可在终端运行下列命令，输入临时随机密钥。在桌面进程显式开启 DBFOX_ALLOW_LOOPBACK_LLM_HTTP=1，用 openai-chat、http://127.0.0.1:18629/v1、dbfox-study、同一密钥和 32768 上下文。密钥使用产品凭据库。仅限本机隔离研究项目，开放命令和外发需人工监督。服务只支持文本和流式 Chat 接口，单请求完成生成后返回 SSE，不记录训练轨迹，不采用研究回合或 192 token 限制。第二和第三版在输出头训练 LoRA，因输入输出权重共享，保留未合并 PEFT 形态。勿直接合并或当作已验证的量化模型部署。

~~~powershell
& $py -m training.pi_study serve --worker @worker --adapter "$out/lora3"
~~~
