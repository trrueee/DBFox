# DBFox · 电商训练素材与真实工具回执

本轮从[批量专业工作实测](field-wave.md)进入。默认只构造研究数据并离线核验，首次次数卡基线见[专业任务与轨迹生产](field-study.md)及[会话统计](field-card.json)，训练用途授权待核实。上一轮结果原样保留。

[第八阶段桌面 Pi 专业训练实验](pi-study.md)使用现行会话链路，含独立训练环境、执行验证、LoRA 重载与逐任务对照。历史采集器不参与本实验。

## V2 公开数据准备

[V2 研发交接](../v2/README.md)中的模型研究与产品分开运行。`training.commerce_data` 只处理公开数据，可独立于旧 Agent 启动。使用仓库锁定的 Python 3.12 环境。下载 UCI [Online Retail](https://archive.ics.uci.edu/dataset/352/online+retail) 和 [Online Shoppers Purchasing Intention](https://archive.ics.uci.edu/dataset/468/online+shoppers+purchasing+intention+dataset) 的原始 ZIP，分别命名为 `training/datasets/uci/retail.zip` 与 `training/datasets/uci/visits.zip`。两个来源均按 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) 署名，作者、DOI、改动说明和输入摘要见 [构建器](commerce_data.py)。

在仓库根执行。输出目录必须尚不存在，第二次构建请另选目录。

```powershell
python -m training.commerce_data --sources training/datasets/uci --out training/runs/uci
```

构建器在解包前匹配两个 SHA-256，将单据重新编号，省略顾客编号、原单号和描述。`retail/` 保存单据和商品明细，日期留在明细，`price_mills` 以千分之一英镑计，保留负数和零值。`visits/` 保存访问和浏览数据，`slice/` 保留同一数据中序号除以 3 余 1 的访问。两份数据没有可直接关联的顾客键。不要将子集当独立验证集。

先由 Python 遍历原记录得到参考数，再用 DuckDB 连接导出的 Parquet 核对。2026-12-15 在 Windows x64、Python 3.12.7、DuckDB 1.5.6 上复算通过。交易为 25,900 张单据、541,909 条明细，含两条负单价，带符号的数量乘单价合计 9,747,747,934 个千分之一英镑。全量访问 12,330 次，其中成交 1,908 次。子集访问 4,110 次，其中成交 608 次。这些是原始数据校验值，尚未评测模型。

`sources.json` 记录来源、构建器版本摘要、文件摘要和参考数。将命令打印的 `sources_sha256` 单独保管，后续以 `checked_data(Path("training/runs/uci"), 已记录的摘要)` 校验。该清单含参考答案，评测时只向实际模型开放题目所需的表和元数据。不要提交数据、权重或本地输出。

## 旧候选的轨迹与实验

**06.01/02 的开发材料，兼有 06.03 的独立 LoRA 实验入口和 09.02 的排重输入。** 不是默认运行时或独立盲测。固定候选的本机脚本替代模型，Pi 1.10.0、授权、Catalog、SQL 校验和执行、Evidence 为真实代码。以下轨迹生成不使用真实模型、预训练权重、付费调用或生产数据；后文的微型管线会生成仅供调试的 Adapter。所有接口仅用于独立研究进程，不改变当前产品开关。

## 复现

前提：项目开发环境 Python 3.12、仓库锁定的开发依赖；在 `engine/pi_host` 按原锁文件准备 Node 及 Pi SDK 1.10.0。从仓库根启动新进程，禁止 `python -O`。只使用原始候选加本轮训练补丁；叠加其他人的工具改动应单独重建、核对契约哈希。

```sh
python -m unittest training.test_corpus -v
python -m training --seed 20261214 --variants 2 --out training/runs/reference
# 下行填写上一步控制台记录或交付清单中独立保留的摘要；不要在验收时从待验文件重新取值
python -m training.audit training/runs/reference --manifest-sha256 <SHA256>
```

`--seed` 取 32 位非负整数；`--variants` 为 1–12 个账期。输出必须是新目录。单进程顺序处理，每题一份新合成只读 SQLite、项目和普通会话；内部使用 ASGI TestClient 和本机回环的脚本 Responses 端，不访问外网。仅能生成自有合成题，不支持导入任意 SQL、真实库、原始聊天或外部轨迹。失败不跳题，不发布部分数据；脚本报告的 token 是占位值，禁止用于成本或智能测评。

## 可用产物

- `train/`、`validation/` 是按场景固定的两份**已揭示**开发数据。只有前者可用于拟合。默认 6 个训练族 × 2 个变体、2 个验证族 × 2 个变体。变体不是新业务任务；多转训练目标也不能视为独立任务。
- `fixtures.jsonl`：供复算的全部合成行、Schema、问题、SQL、独立 Python 标签、拒绝及二次验证查询。模块内定义与种子是权威来源；审计不执行包内输入。未纳入原 10 道公开开发题、60 题历史基准、旧模型数据或独立留出。
- `bench.json`：原 Benchmark 的 DatasetManifest / EvalCase，角色 development。未注册新种子，不将此文件传给旧 runner。评测端沿用原 result_sets_equivalent，金额以整数分、键按文本、字段与行顺序严格比较；独立使用 Python 遍历原始行复算，另与参考 SQL、Pi 实际返回逐项一致才入库。语义、自然语言表述与业务假设仍须独立人工复核。
- `linking.jsonl`：目标表、字段、关系、检索提示。干扰表不作为正确答案。标注是**参考路径**，不强制模型按固定顺序选表、搜索或调用。
- `receipts.jsonl`：每题调用参数、实际观察的受限投影、来源摘要及证据数；`index.jsonl` 将每个监督目标反向关联到场景、调用、回执与授权。每题经正式 HTTP 输入、SDK、工具调度与授权校验；核对持久调用状态、证据归属、源文件未变。ID 确定性重映射，保留验证 → 执行 → 引用的可核对关系；不输出原始数据库路径、凭据、原始请求、私有推理、临时调用 ID 或整表。快照不是可用授权，训练样本不能拿来执行。
- `sft.jsonl`：面向 TRL 对话式 prompt/completion 的 **单步行动监督**，每行含真实工具定义的函数投影、此前可见消息与一个正确调用；参数用对象，不传猜测的非空字段。失败校验只进入后续样本的 prompt，不是目标。训练必须仅对 completion 计损失，避免把错误语句、人类输入和工具结果当监督信号。最后一项使用实际 submit_answer 及本次查询的引用别名。允许按任务加权，防止长轨迹支配训练。
- `manifest.json`：环境、源码和契约摘要、逐文件 SHA-256、分割、真实模型与训练状态。`exclusion-digests.json`：无答案的外部排重辅助数据。归一化去除数字、生成后缀、空格，检查 Schema、问题、查询及人工 family 标签跨集合交集；这不是语义去重或盲测保密证明。审核员仍须独立分组不同商业场景、同义改写、近等价查询、重名异义、缺字段、拒绝授权和异常样本，隔离评测仓、答案和日志。公开库或同一生成器的变体均不得作为真正盲测。

## 学习目标与缺口

| 场景 | 可观察训练目标 | 仍不能据此证明 |
|---|---|---|
| 商品与订单 | 文本键保留前导零，关联品类，对照不联表明细独立核总，双引用 | 多对多归因或任意复杂口径正确 |
| 库存 | schema_error 受阻后检查字段，重新按 SKU 聚合再判阈值 | 真实模型会主动纠错 |
| 流量 / 用户 | 访问与加购的人群交集，排除未访问加购，事件去重 | 完整漏斗或因果推断 |
| 结算 / 财务 | 按批次对账；缺失与零分开 | 财务制度正确 |
| 离线研发 | 只读分区重复键诊断，区分重复键数与多余行数 | 已开发 ETL、修复或补算 |
| 澄清 | 报告可查收入，明确无法从缺失成本推毛利率并请求补充 | 已有主动对话或跨轮恢复 |
| 营销 / 履约 | 公开验证：反连接、条件计数与最长用时 | 独立盲测或真实顾客效果 |

每条轨迹是由参考脚本选择动作、真实执行产生观测的教学材料。SQL、答案与参数由合成场景和种子生成，**不是模型自主完成**；没有预设产品处理流程。授权只限本地研究用途，未授权外部训练、分发或使用私有对话。后续扩样需保留真实数据/教师授权、合同与权属记录，单独接入脱敏可观察事件、真实模型标识及双人复核。真实会话和密钥不能因改了 origin 标签就进入这里。本轮没有采集或训练模型思维链。

## 模型与算力门槛

`configs/pilot.json` 是**实验登记草案**，不是训练器配置或授权。先核实候选 8B 中文工具模型的精确 revision、许可、工具模板、依赖锁，4B 作为独立备选；历史量化推理镜像不是可训练基座。按名义 8×10⁹ 参数估算，BF16 裸权重约 16 GB，4 位约 4 GB，均未含激活、优化器、量化元数据、缓存和工作区，不是实际显存要求。本地预算不足时先用短上下文小批量测峰值；不得丢掉工具声明、末尾证据或缩短试题制造收益。未取得授权不下载、不付费、不启用远端。

具备审查过的本地 tokenizer 与独立 Transformers 环境时，可选：

```sh
python -m training.render training/runs/reference --manifest-sha256 <SHA256> --local-tokenizer <本地目录> --out training/runs/tokenized
```

逐行调用已审核的聊天模板，再把纯文本 prompt/completion 交给成熟 TRL / PEFT；避免列式加载器给不同函数参数填补 null。模板丢失工具、前缀不一致、长度超限则中止，不截断。仍需手工检查参数、回答、引用、一组拒绝样本的 token 掩码和反解、模板重复添加起止 token、模板及工具契约漂移。已使用官方固定修订 tokenizer 复核 90 个工具目标，并用随机微型 Qwen2 在 CPU 上完成两步训练、保存并重载 Adapter 和配对生成；未获取正式权重，也未完成正式评测。

1. **数据交付**：先由独立审核员复核原始行、标注与拒答，扩充不同 Schema/业务，冻结未见任务权利、版本、预算、评分与隔离。当前仅是导出流程小样，不能直接用它说明泛化。
2. **基线交付**：同一模型、Pi、数据、工具、预算做至少三次真实独立任务对照，模型仅见目标与授权资源；保留时间、用量、权限、结果与所有失败，不向训练端暴露正式答案。窗口/预算改变需重新登记基线。
3. **训练交付**：先用批准过的本地环境和成熟框架做极小规模 SFT + LoRA，资源不足时单列 QLoRA。记录训练集哈希、种子、权重和模板版本、显存峰值、损失、机器与耗时，保存可加载 Adapter，未通过预检不训练。
4. **复评交付**：固定上述预算，在相同未见任务对比基础模型与 Adapter；分别计 Schema 表/字段/关系召回、参数是否合法、答案正确率、错误修复与不确定性、ETL 质检、耗时和安全退化。不用训练损失替代产品成绩；不能证明收益或有越权、退化时不部署。模型上线仍需独立 Pi 兼容与回退验收。

## 模型实验工具：本地 LoRA 与配对复评

新增独立研究入口 `training.model_lab`。它使用 Transformers Trainer 和 PEFT，
不接入产品运行时，也不重复构造工具或实现优化器。在独立 Python 3.12 环境按项目
锁文件安装研究所需的项目依赖；按 [PyTorch 官方安装指引](https://pytorch.org/get-started/locally/)
装与设备匹配的 Torch，再装 `training/model-lab-requirements.txt` 的研究依赖。
命令不会下载模型、执行模型返回的 SQL 或把数据送到外部服务。使用经审查的本地
safetensors 快照，不允许自定义模型代码。完整生产训练需另行固定 Torch/传递依赖、
模型 revision、算力预算和数据许可。

先以 [Qwen2.5-Coder-1.5B-Instruct，Apache-2.0，固定修订](https://huggingface.co/Qwen/Qwen2.5-Coder-1.5B-Instruct/tree/9ce57ed54f45f61e349bb44ec689e4a013b8be7c)
试通目前的单步 JSON 工具模板，不把它当作最终中文业务模型。已有 4B/8B 候选独立
基线仍保留。1.5B 的 BF16 裸权重约 3 GB，FP32 约 6 GB；激活、优化器、上下文
及批大小另占空间，先在短预算测峰值。不默认启用低比特量化，避免将 QLoRA 和训练
本身的影响混为一谈。

```sh
# DATA、SHA、BASE 均为本地路径或预先记录的摘要。此处只使用已验证合成语料。
python -m training.model_lab train --dataset "$DATA" --manifest-sha256 "$SHA" \
    --base "$BASE" --out training/runs/pilot-fit --device cuda --bf16 --steps 12
python -m training.model_lab evaluate --dataset "$DATA" --manifest-sha256 "$SHA" \
    --base "$BASE" --train-run training/runs/pilot-fit --out training/runs/pilot-paired \
    --device cuda --new-tokens 512
# 不用正式权重的两步 CPU 管线验证；TOKENIZER 指向该修订本地 tokenizer 文件。
python -m training.model_lab_smoke --dataset "$DATA" --manifest-sha256 "$SHA" \
    --local-tokenizer "$TOKENIZER" --out training/runs/tiny-smoke
```

- 每个目标先用原模板渲染，再逐 token 核对前缀。不截断，不补 null，不对工具观察、
  用户输入或 padding 计算损失。目标必须能从模板完整反解为原始工具调用。
  采用 [PEFT LoRA](https://huggingface.co/docs/peft/v0.15.0/en/package_reference/lora)、
  [Transformers Trainer](https://huggingface.co/docs/transformers/v4.52.4/en/main_classes/trainer)；
  参考 [TRL completion-only 训练机制](https://huggingface.co/docs/trl/v0.22.1/en/sft_trainer)，
  此入口直接传预检的 token 和掩码，不让通用数据整理器二次模板化工具协议。
- 拟合只用 train；两臂用完全相同的 validation 提示、tokenizer、工具声明、上下文、
  生成上限与贪心解码。数据、原权重、配置、adapter、逐步输出均可核对哈希。
  `train.json` 记录真实步数、可训练参数、损失、框架版本、耗时和 CUDA 显存峰值；
  `evaluation.json` 按动作类型比较格式、工具选择、精确参数、每题参考路径的全步匹配、
  token 和耗时，逐步原始输出另存。首次运行耗时受预热影响，两臂耗时不作为性能结论。
- 按工具类型检查 schema 检索、SQL 验证、执行授权引用和答案证据采集。参数精确匹配
  不是 SQL 语义等价；正确的替代查询或不同分析路径可能被判为不匹配。模型在复评时
  接收参考前序观察，不执行自主交互，不足以评估修复、泛化和业务正确性。训练收敛
  数据和公开验证均不得计为正式任务成功率。
- `model_lab_smoke` 复用实际工具模板、压小 tokenizer 并初始化随机微型 Qwen2
  架构，运行真实两步 PEFT、保存并重载 adapter。8 token 仅用来验证配对管线；
  这不是正式模型训练，也不是量化或 GPU 性能测试。

### 正式研究验收

1. 先收集可授权、独立复核的电商研发与业务轨迹，优先补充工具失败修复、跨源对账、
   窗口与归因、库存/财务数据缺失、DDL 提议但未经批准不得执行。每题分别登记原始
   Schema 族、业务任务族、来源许可、可用能力、验收数值/拒答以及工具回执。对外部
   数据集逐项验证源库清单与再分发权限，不自动下载。保留未见 Schema 和未见任务
   的独立审题，答案不给训练者与推理模型；现有排重摘要只能辅助筛查，非盲测证明。
2. 正式 Pi 验收继续使用 DBFox 已有的
   `verification.bench.capabilities.dbfox_data.agent.cli` 的真实模式和比较器；
   由评测方审查本地模型运行器、adapter 产物转换/加载、Responses 工具语义及凭据后
   运行。同一模型修订、同一独立数据、同一工具和时间/token/权限预算，基座和
   LoRA 至少各重复三次。保存所有试验及安全阻断，按任务计算数值正确、证据正当、
   恢复、调用成本与耗时。当前 CLI 不会自动把 PEFT adapter 发布为 Pi 模型。
3. 正式基线稳定后再加「索引增强」和「原子工具」两个因素，保持其余条件一致；
   先做模型对照，再扩展到预注册的 2×2×2 消融。未准备独立盲题、合法权重或
   算力不报研究收益，且不阻塞数据、交互或协作主线。

## 仓库闭环复评：工具、执行、恢复、证据

`training.warehouse_bench` 不同于前面的单步参考前缀预测。原生合成任务覆盖站点复合键拒付、
拣货版本与库存下限、物流首次到达、缺对照时拒答。任务的 Schema 族、业务场景族和表名
与旧开发语料隔离；这些题随源码公开，并非独立盲测。三个可计算任务各在两个数据世界
复算，另一个任务必须有依据地拒答。只使用合成 SQLite，不接受生产数据库。

参考 [Spider 官方测试套件](https://github.com/taoyds/test-suite-sql-eval/blob/master/exec_eval.py#L155)
在多个数据版本执行同一查询；本实现复用 DBFox 的结果评分器，并使用不依赖 SQL 的
Python 参考值。参考 [τ²-bench 结果评分](https://github.com/sierra-research/tau2-bench/blob/main/docs/evaluation.md)，
不强制排序或采用 gold 查询文本。恢复从真实 SQLite 验出的上一任务旧字段错误开始，
不得通过故意制造错误得分。最终提交需要执行实际校验工件，所有引用须绑定本回放生成的
结果 ID。错误、超预算、无依据引用、应答时拒答和正确拒答分开记录。

```sh
python -m training.warehouse_bench tasks --out /tmp/warehouse-tasks.json
python -m training.warehouse_bench gold --arm base --out /tmp/warehouse-base-gold.json
python -m training.warehouse_bench gold --arm adapter --out /tmp/warehouse-adapter-gold.json
python -m training.warehouse_bench replay --transcript /tmp/warehouse-base-gold.json --out /tmp/warehouse-grade.json
python -m training.warehouse_bench compare --baseline /tmp/warehouse-base-gold.json \
  --adapter /tmp/warehouse-adapter-gold.json --out /tmp/warehouse-paired.json
```

具有经审查的本地权重与同基座 adapter 后，可复用模型实验环境逐步采集动作：

```sh
python -m training.warehouse_bench.capture --base "$BASE" --device cpu --out /tmp/warehouse-base.json
python -m training.warehouse_bench.capture --base "$BASE" --adapter "$LORA" --device cpu --out /tmp/warehouse-adapter.json
python -m training.warehouse_bench compare --baseline /tmp/warehouse-base.json \
  --adapter /tmp/warehouse-adapter.json --out /tmp/warehouse-model-paired.json
```

采集器只把本地观察逐步交给模型，不执行模型返回的 Python。每组固定模型基座、任务、工具、
设备、解码和 token/工具预算；所有失败都进入结果。普通回放不信任预制报告，
重新执行原始工具动作；声明的模型来源不等同于认证。金标准轨迹只能校准评分器；
正式模型评分、独立未见任务与实际 Pi 运行时仍须另行验证。
