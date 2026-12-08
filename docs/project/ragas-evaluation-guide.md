# 本地数据准备与 RAGAS 评测

本项目脚本支持用户自行下载数据后执行准备、应用问答采集、Ragas 历史评分和策略对照。它们不自动下载数据、不自动创建知识库、不自动发布索引。所有命令在本仓库根目录运行；数据、会话凭据、模型输入和结果保存在被 Git 忽略的 `.local-tmp/` 或仓库外私有目录。

脚本已经过离线验证；2026-11-14 已发布全部 34 份 TeleQuAD 文档，并对固定单题执行真实问答和 Judge，实际结果见[验证记录](validation.md)。合成 HTTP 测试仅验证 Ragas API/预算/恢复，不证明模型评测准确。

## 1. 自行下载哪些文件

选择下表中的一个数据集开始。

| 数据 | 你要保存的内容 | 本地适配器 | 重要边界 |
| --- | --- | --- | --- |
| [TeleQuAD v4](https://github.com/EricssonResearch/TeleQuAD/tree/main/extractive/v4) | `TeleQuAD-v4-full.json`，同时记录仓库 commit、README/使用条款 | `telequad` | 当前建立的是提供的 context 段落库，不是完整标准库；原文答案跨度不匹配会报错 |
| [TechQA-RAG-Eval](https://huggingface.co/datasets/nvidia/TechQA-RAG-Eval/tree/main) | 含 `id/question/answer/is_impossible/contexts` 的 JSON 数组、JSONL 或单个 Parquet 文件；若分片需先按原顺序合并 | `techqa` | 根据 ID 的 TRAIN_/DEV_ 保留划分；同名文档正文冲突会报错，避免版本被悄悄覆盖 |
| [GSMA/3GPP-REL18](https://huggingface.co/datasets/GSMA/3GPP-REL18/tree/main) / [GSMA/3GPP](https://huggingface.co/datasets/GSMA/3GPP/tree/main) | 选定范围的 Markdown 原文树；原始 DOCX/图片自行保留作核对；记录 Release/commit | `standards` | 只递归读指定树的 `.md`，跳过 README/MANIFEST/LICENSE；不生成问答、不转换图片/DOCX |
| [MultiHop-RAG](https://huggingface.co/datasets/yixuantt/MultiHopRAG/tree/main) | 同一 revision 的 `corpus.json` 与 `MultiHopRAG.json` 放在一个目录 | `multihop` | 输入必须来自同一版本；其他新闻/维基题集暂不接入 |

只读取普通数据，不执行 Hugging Face 数据加载脚本。`--revision` 必须填写你下载的 commit/版本；确实不清楚时填 `unknown`，不要编造。脚本记录实际输入 SHA256，但用户提供的 revision 不等于已经与远端核验。

## 2. 使用项目评测环境

应用和 RAGAS 共用已登记的 Conda 环境；安装、启动及验证命令以[开发环境配置](development-setup.md)为准。激活 `graphrag-ragas` 后，以下命令中的 `python` 与 `WORKBENCH_RAGAS_PYTHON` 指向同一解释器。固定评测依赖由 `workbench/evaluation/ragas-requirements.lock` 维护，不直接放宽版本来消除兼容问题。

`setup_ragas.sh` 仅保留给没有统一环境的 standalone 场景，不是当前开发流程的必做步骤。任务提交、取消和结果查看见[任务指南](task-center-guide.md)。

## 3. 标准化本地文件

以下路径均为示例，替换为你下载的位置。输出目录必须是新的，脚本拒绝覆盖。

```bash
python -m scripts.prepare_rag_dataset \
  --dataset telequad --source /absolute/downloads/TeleQuAD-v4-full.json \
  --revision YOUR_COMMIT --output .local-tmp/eval-data/telequad-v4

python -m scripts.prepare_rag_dataset \
  --dataset techqa --source /absolute/downloads/techqa.json \
  --revision YOUR_COMMIT --output .local-tmp/eval-data/techqa

python -m scripts.prepare_rag_dataset \
  --dataset standards --source /absolute/downloads/3gpp/marked/Rel-18 \
  --revision YOUR_COMMIT --output .local-tmp/eval-data/3gpp-rel18

python -m scripts.prepare_rag_dataset \
  --dataset multihop --source /absolute/downloads/multihop \
  --revision YOUR_COMMIT \
  --output .local-tmp/eval-data/multihop
```

每次输出：

- `documents/`：仅原文，可上传；文件名由稳定 doc_id 生成，用于把应用证据映射回评测语料。不要重命名。
- `corpus.jsonl`：原文、文档 ID、元数据、正文哈希、上传文件名。
- `cases.jsonl`：问题、参考答案/全部备选答案、上游划分、金标准文档/位置、人工复核状态。
- `manifest.json`：来源、revision、输入和产物哈希、数据集身份及规模。

**只上传 `documents/`，不要上传 cases/manifest。** 未指定人工题的 standards 会生成空 cases，采集脚本将明确拒绝运行。标准全文和 TeleQuAD 不能按题号或相似标题直接拼接。

自建标准题可在第二次准备时用 `--questions /private/reviewed-cases.jsonl`，输出到另一个新目录。每行至少包含：`case_id`、`question`、`reference_answer`、`reference_answers`、`gold_doc_ids`、`gold_evidence`、`expected_status`、`split`、`human_reviewed`。`gold_evidence` 项包含 `doc_id`、`body_char_span`（已核对的半开区间或 null）、`fact`；doc_id 取首次输出的 corpus。手工填写真实答案及证据，不能用占位文本冒充标注。

TeleQuAD/TechQA 原来的无答案标签可能只针对随题 context；合并文档池后需要复核。当前不自动造 train/test、不宣称语义去重。TeleQuAD/MultiHop 保留 `unspecified`；TechQA 按原 ID 映射 train/dev。正式比较前需固定题目与划分，不用留出集调参。默认 `--limit 20` 只是按 case_id 排序取前 20 条的小批运行，不是代表性抽样协议；`--limit 0` 可选择该 split 的全部题目。

## 4. 先完成原文入库，再采集答案

使用现有网页将 `documents/` 上传到专用知识库，完成解析和索引发布；所有待评题使用同一份固定语料。不要只上传某一道题的正确文档。应用仍受内存、磁盘、单请求与实际配置预算约束，完整大语料可能无法发布；数据准备成功不代表入库或可问答通过。实际大库阻塞需单独解决，不能删掉失败题后将剩余结果当作完整基准。

配置本项目授权的生成/embedding 模型见 [WORKBENCH](../../WORKBENCH.md)。HR/HRG 还需要真实 reranker。确保 API、worker、dispatcher 正常工作。

先查看无网络执行计划：

```bash
python -m scripts.run_rag_benchmark \
  --dataset .local-tmp/eval-data/techqa --split dev --limit 20 \
  --strategy H --kb-id YOUR_KB_ID --output .local-tmp/eval-runs/techqa-H
```

复制 [ragas.env.example](../../examples/rag-evaluation/ragas.env.example) 到 `.local-tmp/ragas.env`，权限设为 0600；在本机编辑。`RAG_BENCH_SESSION` 填当前账号登录后的 `graphrag_session` cookie 值，来自浏览器开发者工具的 Cookies；不填其他人的会话、不发送到聊天。加载配置：

```bash
set -a
source .local-tmp/ragas.env
set +a
```

确认模型可用及预算后，新建问答运行：

```bash
python -m scripts.run_rag_benchmark \
  --dataset .local-tmp/eval-data/techqa --split dev --limit 20 \
  --strategy H --kb-id YOUR_KB_ID --output .local-tmp/eval-runs/techqa-H \
  --execute --batch-model-budget 120
```

`--execute` 在这里会真正触发应用检索与生成。此处 H 策略每题最多六次应用模型调用、六次知识工具、两轮、120 秒，20 题的示例批次上限为 120 请求；实际预算保存在 batch。其他策略须按每题上限重新核对 `--batch-model-budget`；`--limit` 限制题数。超时保留 run ID，用**同样命令加 `--resume`** 继续读取原运行；请求键固定，响应丢失后重试不会主动创建另一个题目运行。会话过期需要更新同账号 cookie。

采集器固定已发布 revision，保存实际配置及 providers 指纹，发现版本/配置变化停止。保留原始召回、回填证据、实际 sent_text、最终引用和用量。Ragas 上下文严格按 ContextBundle 顺序重建并验 SHA256；不会把所有召回候选或标准答案作为模型实际看到的内容。

支持 `D/H/HR/HG/HRG/HRG-Q`；默认关闭改写、拆分、邻接、核验和缓存。每组使用新输出目录和新运行，仅切换指定策略。原运行复评则使用 `--run-map /private/map.json`，内容为 `{"case_id": "original_run_id"}`；此模式只 GET 保存运行，不需要 `--execute`，策略必须匹配实际配置，映射需覆盖选中题目。

产物：`batch.json`、`run-ids/`、`rows/` 和完成后生成的 `samples.jsonl`。待处理/失败运行不会被模拟成正常答案；模型失败保留原 status。

## 5. Ragas 评分

Judge 配置独立于被评测的生成模型，使用 `.local-tmp/ragas.env` 中的：

- `RAGAS_JUDGE_BASE_URL`：本项目获授权的兼容 Chat Completions 地址，包含 `/v1` 等实际前缀。
- `RAGAS_JUDGE_MODEL`：真实模型名，不能为空。
- `RAGAS_JUDGE_API_KEY`：密钥；本地免鉴权服务可留空。

没有默认付费端点，也不会自动读取其他项目配置。Judge 必须能遵守 Ragas 的结构化 JSON 指令；服务兼容性仍需小批真实验证。

先做不调用模型的预检：

```bash
python -m scripts.evaluate_ragas \
  --samples .local-tmp/eval-runs/techqa-H/samples.jsonl \
  --output .local-tmp/eval-scores/techqa-H
```

配置和调用预算准备好后：

```bash
python -m scripts.evaluate_ragas \
  --samples .local-tmp/eval-runs/techqa-H/samples.jsonl \
  --output .local-tmp/eval-scores/techqa-H \
  --execute --max-calls 200 --max-output-tokens 2048 --timeout 90
```

200 是**示例上限，不是估计费用或保证足够的次数**。一题四指标可能产生多次 Judge 请求，长上下文的 Precision 尤其如此。脚本把所有实际 HTTP 尝试（含格式修复及中断）计入同一预算；HTTP 不做自动重试，每次输出最多指定 token，输入有字节上限。未知用量保留 null，未实现货币费用预算。

支持同命令 `--resume`：已有逐指标/逐题结果和同参数 Judge 响应直接复用；中断请求仍计入预算，没有响应回执的同参数请求被拦截，不自动重复计费。失败指标不会在同目录自动重试；修改 Judge、预算、参考答案或想重试失败项，使用新输出目录并明确是会重新计费的新评审。复评读取原样本，不重新生成答案。`--enable-thinking omit|true|false` 写入 Judge 协议指纹，改变思考配置不能继续旧目录。

| 指标 | 使用内容 | 解释 |
| --- | --- | --- |
| Faithfulness | 原答案 + 实际上下文 | 回答是否有上下文支持，不等于现实事实正确 |
| Factual Correctness（F1） | 原答案 + 参考答案 | 当前采用上游第一个参考答案；备选答案保留供人工复核，不假装已做多参考语义匹配 |
| Context Precision | 实际上下文顺序 + 问题/参考答案 | 衡量送入模型的上下文，不是原始召回排名指标 |
| Context Recall | 实际上下文 + 参考答案 | LLM 代理指标，不替代必要事实证据组覆盖 |

另存文档级 context recall、答案/无答案运行状态、映射缺失。文档级 recall 不等于证据组 recall，也不证明引用逐条正确。无答案题暂不混入上述四项均值，单独统计拒答状态；参考标签与拒答语义仍需人工检查。未引入需要额外 embedding 的 Answer Relevancy。

产物：`manifest.json`（数据/模型/协议及 prompt 指纹）、`scores.jsonl`（逐题分数与失败原因）、`summary.json`（每指标有效分母/失败/跳过）、`metric-checkpoints/`、`rows/`、`calls/`（私有 Judge 请求/响应/用量）。失败和 NaN 不变成 0；均值只对有效项计算，不能忽略同时报告的失败量。Ragas 遥测和环境中的 LangSmith tracing 在评分入口关闭。

## 6. 对照结果

```bash
python -m scripts.compare_ragas \
  --left .local-tmp/eval-scores/techqa-H \
  --right .local-tmp/eval-scores/techqa-HRG \
  --output .local-tmp/eval-scores/H-vs-HRG.json
```

检查相同 dataset、题集、scope、Judge 协议、生成/embedding 指纹及预算。只对两侧都有效的同题计算分数差，同时报告两侧有效数和配对数；不输出未经检验的显著性或性能提升结论。公开报告需同时抽查失败案例和人工评分分歧。

## 7. 验证边界

统一离线检查和独立服务集成命令见[开发环境配置](development-setup.md)。RAGAS 的合成 HTTP 测试仅验证接口、预算与恢复，不证明裁判准确性；当前结果见[验证记录](validation.md)。固定版本旧指标导入 API 的弃用提示不能作为自动升级依赖的理由。

实现参照：[Ragas evaluate 文档](https://docs.ragas.io/en/stable/references/evaluate/)、[Ragas LLM 接口](https://docs.ragas.io/en/stable/references/llms/)。本项目调用固定版本指标的 `single_turn_ascore`，逐指标保存失败和调用预算。

## 8. 数据集预检与恢复采集

新增零网络预检，读取既有准备包并验证哈希、每份原文/上传文本的真实切分、正文跨度、单次 embedding 与实体关系抽取提示的字节预算、问题长度：

```bash
bash scripts/workbench.sh dataset-check \
  --dataset .local-tmp/rag-evaluation-ready-20261109/telequad \
  --dataset .local-tmp/rag-evaluation-ready-20261109/multihop \
  --dataset .local-tmp/rag-evaluation-ready-20261109/techqa \
  --output .local-tmp/dataset-preflight-new/report.json
```

预检不等于建图/发布，也不验证真实模型输出或依赖实际抽取结果的社区报告输入长度。

批量采集已补齐后端所需 `X-Requested-With: GraphRAG` 请求头。每题的 run ID 和结果继续落盘；发生等待超时后，使用完全相同参数加 `--resume`，读取已有运行而不是重新生成已完成答案。终态 `tool_error` 会作为失败样本保留，不冒充有效分数；权限、索引版本或模型指纹变化仍明确停止，避免把不同实验条件混成一批。

模型重试、超时和调用预算按实际配置执行；先检查预算与少量真实样本，再执行整套评测。真实结果需固定模型、语料、版本和评分协议。
