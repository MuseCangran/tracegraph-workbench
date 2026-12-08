# 面向企业专业资料的 GraphRAG：2025–2026 无训练论文清单

当前实施取舍见[架构](architecture.md)：双重表示、图检索、依赖规划、图文交替、核验与分层建库进入完整交付；本文保留方法候选与阅读背景。

更新：2026-11-10，Asia/Shanghai。范围：已有 GraphRAG 的方法适配与实验计划；本轮没有实现算法、运行作者代码或取得项目效果分数。

最新范围澄清：本清单主要是可适配专业资料的通用方法库。直接针对专业/长尾数据的研究另有 OG-RAG 等方法，并严格区分训练依赖和实际任务。

## 1. 结论与筛选口径

建议先做 **KG²RAG 的种子块驱动扩展与上下文组织**，再独立测试 **PathRAG 的路径剪枝**；若错误集中于条件、例外、版本关系，再做 **PropRAG 的命题表示与路径检索**。HippoRAG 2、QAFD-RAG 是替代图检索分支，适合做算法对照，暂不全部串联。推荐顺序来自对当前项目的适配判断，不是论文之间统一实验所得的排名。

本表收录 **18 篇**：11 篇主会方法候选、3 篇 Findings/Industry 补充、3 篇接口条件受限的方法、1 篇评测论文。主会候选中 7 篇为 2025、4 篇为 2026；其他组单独标明，不混称主会方法。年份按正式会议发表年份，PathRAG 的 2025 预印本对应 AAAI 2026。

“无训练”指项目适配时不更新 LLM、embedding、reranker、GNN 参数；允许使用已有预训练模型、提示、向量计算及图算法。离线抽取仍消耗模型调用，无训练不代表零建库成本。需要梯度、隐藏层或定制解码的方法也不一定适配普通模型 API。

这是面向工程选型的范围性调研，非穷尽性系统综述。会议来源使用官方论文集，机制优先核对论文方法正文。核验分级：**M**＝已查看方法正文关键段；**A**＝目前核到官方摘要，完整实现及成本仍待核对。没有安装作者代码；M 不表示完整复现或审计了全部实验。

## 2. 主会方法候选：11 篇

| ID / 论文与官方来源 | 会议 | 无训练机制、针对问题 | 对现有项目的适配与代价 | 核验 |
| --- | --- | --- | --- | --- |
| N01 [KG²RAG: Knowledge Graph-Guided Retrieval Augmented Generation](https://aclanthology.org/2025.naacl-long.449/) | NAACL 2025 主会 | 语义检索种子块→KG 引导块扩展→图结构组织上下文，补齐分散证据 | **优先**。把 LanceDB 命中块映射为 Neo4j 子图种子，扩展后回查原文；新增组织算法与轨迹，不只是现有 BFS 改名 | M |
| N02 [PropRAG: Guiding Retrieval with Beam Search over Proposition Paths](https://aclanthology.org/2025.emnlp-main.317/) | EMNLP 2025 主会 | 离线抽取语境完整的命题，在线沿命题路径束搜索；检索搜索阶段不依赖在线 LLM | **优先备选**。适合“组件＋版本＋条件＋例外”关系；要增加命题索引与来源映射，离线抽取成本较高 | M |
| N03 [From RAG to Memory: Non-Parametric Continual Learning for Large Language Models（HippoRAG 2）](https://proceedings.mlr.press/v267/gutierrez25a.html) | ICML 2025 | query-to-triple、LLM 三元组筛选、短语/段落图、PPR 传播 | **算法对照**。需规范三元组索引、段落节点和 PPR 投影；筛选增加在线调用。标题中 continual learning 指非参数记忆，并非要求微调 | M |
| N04 [Think-on-Graph 2.0: Deep and Faithful Large Language Model Reasoning with Knowledge-guided Retrieval Augmented Generation](https://proceedings.iclr.cc/paper_files/paper/2025/hash/830b1abc6d2da85f23d41169fa44d185-Abstract-Conference.html) | ICLR 2025 | 无训练地交替利用 KG 与文档，引导逐步证据发现 | **第二阶段**。接入 LangGraph，下一轮查询依据已取回事实；原论文 KG 与企业抽取图质量不同，多轮有调用开销 | M |
| N05 [HydraRAG: Structured Cross-Source Enhanced Large Language Model Reasoning](https://aclanthology.org/2025.emnlp-main.730/) | EMNLP 2025 主会 | 明确 training-free；联合图文探索、来源可信度、跨来源印证、实体路径一致性 | 多文档多实体问题可参考；本项目来源权威性应依据版本/发布元数据，不能只让 LLM 打“可信分”。完整 agent 成本待核 | A |
| N06 [FaithfulRAG: Fact-Level Conflict Modeling for Context-Faithful Retrieval-Augmented Generation](https://aclanthology.org/2025.acl-long.1062/) | ACL 2025 主会 | 提示流程提取模型自身事实，与外部上下文对齐，再检查冲突与回答；所核方法不含参数优化 | 企业规则与模型常识冲突时使用；纯陌生知识不必先生成一份可能错误的闭卷答案，宜条件触发 | M |
| N07 [KET-RAG: A Cost-Efficient Multi-Granular Indexing Framework for Graph-RAG](https://doi.org/10.1145/3711896.3737012) | KDD 2025 Research Track | 关键块建 KG 骨架，全部块建 text-keyword 二部图，减少昂贵抽取 | **规模阶段**。降低建图成本，不是首选质量优化；稀有关键事实可能在骨架之外，必须保留全文召回 | M |
| N08 [PathRAG: Pruning Graph-based Retrieval Augmented Generation with Relational Paths](https://ojs.aaai.org/index.php/AAAI/article/view/40268) | AAAI 2026 | 流量式剪枝挑选关系路径，再以路径组织生成上下文，无需任务训练 | **优先**。替换无差别邻域返回及边 ID 截断，输出每条路径的原文来源；不是仅缩小 top-k | M* |
| N09 [Query-Aware Flow Diffusion for Graph-Based RAG with Retrieval Guarantees（QAFD-RAG）](https://proceedings.iclr.cc/paper_files/paper/2026/hash/584f32ccf76d73b85fa2053e795df697-Abstract-Conference.html) | ICLR 2026 | 明确 training-free；按问题语义动态加权图遍历，流扩散取得相关子图 | **2026 算法备选**。与 BFS、PathRAG、PPR 分别对照；理论保证有信噪条件，不等于企业库效果保证 | A |
| N10 [LinearRAG: Linear Graph Retrieval Augmented Generation on Large-scale Corpora](https://proceedings.iclr.cc/paper_files/paper/2026/hash/ee1955739b91db042e659b6f782a5e79-Abstract-Conference.html) | ICLR 2026 | 预训练 NER 构建实体/句子/段落图；语义激活与 PPR 检索，省去关系抽取 | 大库成本对照。与保留当前关系图主线差异较大；中文专业 NER 需实测。“建图不耗 LLM token”不代表不需计算或生成调用 | M |
| N11 [You Don’t Need Pre-Built Graphs for RAG: Retrieval Augmented Generation with Adaptive Reasoning Structures（LogicRAG）](https://ojs.aaai.org/index.php/AAAI/article/view/40278) | AAAI 2026 | 查询分解为依赖结构，按依赖执行检索并剪裁上下文，所核方法为推理阶段流程 | 只借鉴查询依赖规划接入现有 GraphRAG；原系统不依赖预建图，不宜整套替换项目。新增规划与推理调用 | M* |

M*：AAAI 页面有反爬限制，会议归属由官方论文记录/检索记录核实，方法使用作者预印本。正式版本与预印本的逐项差异尚未核对。

可直接阅读的方法正文：[KG²RAG PDF](https://aclanthology.org/2025.naacl-long.449.pdf)、[PropRAG PDF](https://aclanthology.org/2025.emnlp-main.317.pdf)、[HippoRAG 2 PDF](https://arxiv.org/pdf/2502.14802)、[ToG-2 PDF](https://proceedings.iclr.cc/paper_files/paper/2025/file/830b1abc6d2da85f23d41169fa44d185-Paper-Conference.pdf)、[FaithfulRAG §4](https://arxiv.org/html/2506.08938v1)、[KET-RAG PDF](https://arxiv.org/pdf/2502.09304)、[PathRAG PDF](https://arxiv.org/pdf/2502.14902)、[LinearRAG PDF](https://arxiv.org/pdf/2510.10114)、[LogicRAG PDF](https://arxiv.org/pdf/2508.06105)。

## 3. Findings 与 Industry：3 篇补充

| ID / 来源 | 准确发表类别 | 可借鉴内容 | 接入判断 / 核验 |
| --- | --- | --- | --- |
| N12 [LightRAG: Simple and Fast Retrieval-Augmented Generation](https://aclanthology.org/2025.findings-emnlp.568/) | Findings of EMNLP 2025 | 实体与全局层次检索、图文结合和增量更新 | 可作检索对照或复用局部思想；不为使用论文而换掉已有平台。无额外任务训练，仍需抽取与索引 / A |
| N13 [GeAR: Graph-enhanced Agent for Retrieval-augmented Generation](https://aclanthology.org/2025.findings-acl.624/) | Findings of ACL 2025 | SyncGE 用语义模型扩展三元组束；与多步记忆检索结合 | 能增强普通 BM25/Dense 检索，贴近当前组合；初始三元组定位仍会调用 LLM，不能说整个在线过程零调用 / M |
| N14 [NEST: Nested Evidence Survival for Retrieval](https://aclanthology.org/2026.acl-industry.35/) | ACL 2026 Industry Track | 明确 training-free；扩大候选后在嵌套检索范围中挑选持续有用的证据 | 稀疏证据被噪声淹没、被裁剪时可参考。论文包含 InternalQA，但不能据此保证在本项目有效，完整算法/成本待核 / A |

## 4. 无训练，但不作为当前 API 项目首选：3 篇

| ID / 来源 | 会议 | 不优先实施的具体原因 |
| --- | --- | --- |
| N15 [GRO-RAG: Gradient-aware Re-rank Optimization for Multi-source Retrieval-Augmented Generation](https://proceedings.iclr.cc/paper_files/paper/2026/hash/842b82470c93a6c72284a3e83bdaced5-Abstract-Conference.html) | ICLR 2026 | 无训练但读取模型梯度、执行反向计算；普通 chat/embedding API 不提供此能力。官方摘要已核，未复现 |
| N16 [Query-Level Uncertainty in Large Language Models](https://proceedings.iclr.cc/paper_files/paper/2026/hash/3a07c3a67cfe50d3236b71fb674c7f30-Abstract-Conference.html) | ICLR 2026 | Internal Confidence 无训练，但依赖层间/token 内部信息；不能以一次“你有多自信”的提示替代并声称复现。官方摘要已核 |
| N17 [Training-Free Generative Retrieval（FreeGR）](https://aclanthology.org/2026.emnlp-main.2202/) | EMNLP 2026 主会 | 自标注文档 ID、输入上下文设计与专门解码策略；需要核实推理端解码控制能力，也会改变现有 LanceDB 检索方式。官方摘要已核 |

## 5. 评测依据：1 篇

N18 [When to use Graphs in RAG: A Comprehensive Analysis for Graph Retrieval-Augmented Generation](https://proceedings.iclr.cc/paper_files/paper/2026/hash/6c9e01d6cefbbf4cdd265032550e767f-Abstract-Conference.html)，ICLR 2026。提出 GraphRAG-Bench，按事实检索、复杂推理、上下文综合等任务分析图何时有益，并覆盖建图、检索与生成链路。当前核验官方摘要；它是实验设计参考，不计作又一个优化算法。

## 6. 为什么推荐前三项

### 6.1 KG²RAG：让已召回原文成为图扩展的入口

当前 `graph/store.py` 用问题与实体名匹配来找种子；专业简称、间接描述可能找不到图入口。`retrieval/lance.py` 已能 Dense/BM25 召回相关块，因此可以反查这些块的实体和关系，再扩展到补充块。需要补充 chunk→关系/实体的高效反查、基于查询的上下文组织，以及每一步来源。

原论文有图扩展和图组织两个环节；仅把 Dense 命中送入原 BFS 是一个中间工程基线。将原论文语义种子换为 Hybrid 种子也是项目适配，需分别实验。论文在 HotpotQA 及其实体处理变体上测试；这种设置有助于减少常见实体记忆影响，但不直接等同于真实企业私有资料。

### 6.2 PathRAG：使证据路径在预算内保持完整

当前图检索存在按边 ID 截断，`context.py` 又需要控制上下文预算。应记录路径上的每条事实边及其 source chunk，先评价和剪枝路径，再映射回完整原文证据组；路径内重复块去重。关系摘要可以指引阅读，最终引用仍回到原文。

原论文强调减少冗余及路径式提示，包含 LLM 对生成质量的比较评估。因此项目还应使用人工金证据、事实正确率和引用支持率，不直接照搬论文 win-rate 当作业务准确率。图中缺少关键边时剪枝不会自动补回它，必须保留 Hybrid 回退。

### 6.3 PropRAG：保留技术规则中的适用条件

例如“仅 v3.2 且启用双写时应关闭重试，其他配置不受影响”，简单实体关系或摘要可能漏掉限定条件。PropRAG 提供命题表示与路径检索思路。本项目可增加命题文本、涉及实体、source span，并通过命题路径召回关联原文；版本/条件字段是企业场景适配，不应称为论文原生模块。

先对固定小库比较现有关系抽取与命题表示；若表示改善但最终答案未改善，继续定位排序或生成环节。不要一次重建全部数据，也不要将抽取命题直接视为已验证事实。

## 7. 具体实验与实施顺序

1. 固定现有模型和不可变语料版本，完成真实链路基线。修正 `estimated_tokens` 实为 UTF-8 字节的计量问题；小库先做约 40 条人工诊断题。
2. 以现有 H、HR、HRG、HRG-Q 为强基线，保留当前默认配置结果，再增加候选数、上下文 token、调用数匹配的对照。
3. 第一组：原 HRG → KG²RAG 种子块扩展 → 加原论文图组织。第二组：原 HRG → PathRAG；两者分别有效后才测试组合。组合属于新适配，原论文不保证叠加收益。
4. 条件信息问题突出时比较 PropRAG；遍历噪声突出时比较 QAFD-RAG/PPR；缺少后续子问题证据时比较 ToG-2。依据失败样本选一个分支，不并行堆满架构。
5. 每个分支评测罕见型号/中文专名、两跳证据、条件与例外、版本冲突、无答案、普通单跳回归组。采用完整证据组覆盖率、答案正确率、引用支持率、回答覆盖率、P95、调用数、索引成本；报告组内分数及样本数。
6. 闭卷/金证据/正常检索三组诊断区分“模型不熟悉”“检索没找到”“找到但没读对”。用一致替换的虚构实体作受控补充实验，保留原始真实问题组；闭卷失败不能证明该资料绝未参与预训练。

代码接入重点：`workbench/graph/store.py`（种子/遍历）；`workbench/ingestion/graph_adapter.py`（来源与表示）；`workbench/retrieval/lance.py`、`fusion.py`（种子及候选预算）；`context.py`（路径/证据组及 token）；`agent/workflow.py`（预算内图文交替）；`evaluation/benchmark.py`、`replay.py`（分支对照和完整证据覆盖）。详细现状见[架构与审计地图](architecture.md)，执行方案见[运行手册](runbook.md)。

## 8. 排除项与复核记录

当前用户约束为不训练，RPDR、RAFT 移出执行计划。以下相近题名也不能当作无训练推荐：

- [Graph of Records，ACL 2025](https://aclanthology.org/2025.acl-long.1159/)：官方摘要包含 GNN 自监督训练。
- [Stepwise Contrastive Reasoning for Retrieval-Augmented Generation over Knowledge Graphs，AAAI 2026](https://ojs.aaai.org/index.php/AAAI/article/view/38549)：方法训练关系图模型及对比推理模块。
- [Graph-guided Proactive Information Seeking，ICLR 2026](https://proceedings.iclr.cc/paper_files/paper/2026/hash/1f49b7fbd7c7afc52c1db0d4ed1a338d-Abstract-Conference.html)：使用强化学习训练。
- [Relink，AAAI 2026](https://ojs.aaai.org/index.php/AAAI/article/view/40382)：训练依赖尚未完成一手方法核实，暂不纳入；不能因摘要没提训练就认定无需训练。

检索范围：官方 ACL Anthology、ICLR proceedings、PMLR、AAAI OJS、KDD Research Track 名单；以题名/方法名和年份逐项查询，并通过作者 arXiv 正文补充方法核实。实际检索包括 2025/2026 GraphRAG training-free、PathRAG AAAI 2026、QAFD-RAG ICLR 2026、PropRAG EMNLP 2025、KG²RAG NAACL 2025、LinearRAG ICLR 2026、KET-RAG KDD 2025，以及候选各自的 training/fine-tuning 检查。未记录搜索引擎总命中数，不提供虚构筛选流程数字。

已确认的访问限制：FaithfulRAG 官方 PDF 过大，方法改读作者 HTML；AAAI 官方页面部分请求受反爬限制；未逐篇验证作者代码当前可运行性、许可及模型调用预算。实施前选定 1–2 篇，再固定作者版本和核心算法细节。

## 9. 简历表达目标

完成实现与评测后，可写：

> 面向企业专业私有资料，在现有 GraphRAG 上适配 KG²RAG 的证据扩展与 PathRAG 的路径剪枝，结合版本化来源回查与完整证据组选择，改善跨文档问答；在〔N〕条分层测试题上，相对现有 Hybrid/GraphRAG 基线，完整证据覆盖率提升〔X〕个百分点，答案正确率提升〔Y〕个百分点，P95 延迟〔Z〕。

只写实际采用且验证有效的模块；若最后只实现其中一项，就只写该项。当前仍是研究计划，不填写效果数字，不声称原创算法或已经完成复现。
