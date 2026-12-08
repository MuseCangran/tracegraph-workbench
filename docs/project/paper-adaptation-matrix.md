# 论文机制—实现—差异—验证矩阵

2026-11-11。下表均为**独立工程适配**。正文、作者仓库提交、许可证/文件 hash 见 [paper-source-lock.json](paper-source-lock.json)。已读取方法正文并查看表中作者关键代码；没有执行作者程序、安装其环境或训练任何组件。仅查看关键函数，不声称逐行完整审计仓库。

| 论文/原步骤 | 作者实现核对点 | 本项目实际接入 | 适配差异和验证边界 |
| --- | --- | --- | --- |
| [OG-RAG](https://aclanthology.org/2025.emnlp-main.1674/)：本体事实超边、属性/值、未覆盖项贪心 | `query_engine/ontograph_query_engine.py` 的 hyperedge/chunk 选择 | `domain/knowledge.py`、`ingestion/specialized.py`、`retrieval/knowledge_index.py`、`group_selector.py`；`og_reference` 与 `og_budgeted` | 覆盖项带对象/版本/条件作用域；原文 AND/OR 与 token 上限为项目增加；保留策略步骤，不宣称理论保证原样适用。离线完整组/替代来源测试通过，真实事实映射待审 |
| [PropRAG](https://aclanthology.org/2025.emnlp-main.317/)：候选命题→探索 PPR→子图→beam→路径实体反馈→第二 PPR | `src/proprag/PropRAG.py`、`graph_beam_search.py`；.75/.45，路径 concat/average/predictor 选项 | `graph/algorithms.py::proposition_search` 与真实策略适配器；两次迭代/残差、路径 embedding 批次写 trace | .75/.45，beam4/depth3、40段子图；平均向量预选再有界拼接 embedding，预算不足显式回退；不使用训练 predictor/未经审核同义身份合并。新实体权重、上限与作者不同；未跑论文基准 |
| [KG²RAG](https://aclanthology.org/2025.naacl-long.449/)：文本种子反查、邻域扩展、最大生成树、原文组织 | `code/util/kg_post_processor.py` 的 retrieval/filter、maximum_spanning_tree | `retrieval/specialized.py` 原文种子/共享实体邻域；`organization.py` 的 maximum forest + 最高边起点 DFS；`graph_organization=kg2_mst` 独立开关 | 一跳有界扩展；边权用支持命题 cosine，按版本/条件分区；完整原文组不被 MST 裁断；单独原文入口保留。离线冗余边/完整来源/作用域测试，未测组织增益 |
| [PathRAG](https://arxiv.org/abs/2502.14902)：flow 分配/剪枝、路径可靠性、倒序组织 | `PathRAG/operate.py::bfs_weighted_paths` 的三跳展开；正文公式与实现差异分开记录 | `flow_paths` 独立 `relational_path`；仅显式、原文绑定的有向关系；资源衰减、分支阈值、节点一次更新、有限多路径；上下文导航按可靠性递增 | 项目无环流图/最多4跳/40输出路径/10000枚举上限；保留同层多前驱流量，不复制作者全路径实现；可靠性取路径节点平均资源；共同出现边不视为因果。离线流剪枝/多个路径/跨版本测试通过 |
| [LogicRAG](https://arxiv.org/abs/2508.06105)：依赖分析、拓扑顺序、缺口检索 | `src/models/logic_rag.py::_sort_dependencies/_topological_sort` | `agent/task_graph.py`、`workflow.py`：结构化 DAG，最多8任务/深4，已支持原文字面值绑定、任务账本与循环 | 保留预建图；一次结构化规划替代其多步提示，严格拒环和缺失引用；语义充分性仍靠模型，原文包含校验不是逻辑证明。四轮与非法依赖离线通过 |
| [ToG-2](https://proceedings.iclr.cc/paper_files/paper/2025/hash/830b1abc6d2da85f23d41169fa44d185-Abstract-Conference.html)：图关系→候选实体文档→段落排序→下一跳 | `ToG-2/main_tog2.py` 的候选文档获取/para_rank_topk/停止分支 | `workflow.py` 图命中 hydrate 原文→评估新词/条件→下一轮文本/图；以原文 span 增量停止，状态与请求结果可恢复 | 内部已授权文档代替 Wikipedia；仅原文出现词项可用于补查询，不生成未知实体跳转；继承范围/取消检查。离线四轮验证；真实 Neo/Postgres 反馈恢复未测 |
| [HydraRAG](https://aclanthology.org/2025.emnlp-main.730/)：多来源文本/图路径汇合与核查 | `Hydra_run/hydra_main.py` 的多来源检索、path expansion、check_n_explor | `source_verifier.py` + `workflow.py`：审核来源族/类型、重复合并、对象/版本/条件检查、源路径和语义核验诊断 | 明确仅机制组合；内部审核资料取代 Web/Wiki/Freebase，不实现其完整来源权重与提示系统；未知来源不作独立印证。离线重复来源/版本差异/冲突通过 |
| [FaithfulRAG](https://aclanthology.org/2025.acl-long.1062/)：自知识事实挖掘、上下文语义对齐、self-think | `faithfulrag/modules.py` 的 FactMining/ContextualAlignment/SelfThink | 普通分支答案主张→原文核验→有界修复→再核验；deep `self_alignment` 两次受预算约束调用生成假设/对齐 | 默认答案核验不是 FaithfulRAG 全算法；深度实验没有照搬其完整事实挖掘+向量对齐流水线。模型自述永不写知识库/不当引文。真实实验未运行 |
| [KET-RAG](https://doi.org/10.1145/3711896.3737012)：共现/语义 KNN、PageRank 重块、轻重检索 | `indexing_sket/filter_chunks.py` 的 KNN、PageRank .85、核心块抽取 | `index_policy.py` 全量/tiered；4共现+4语义邻居、PageRank、低频保护；所有原文向量/FTS保留；两类重抽取减量；版本缓存 | 父向量复用叶均值；语义邻居排除已选共现邻居；中文词项规则与保护为适配；轻层采用原有 Hybrid，未完整复现作者关键词检索器。离线规则/缓存通过，整体质量成本、规模曲线未测 |

主要算法默认分开运行，只有 `ensemble` 对照同时引入。冻结模型只是部署约束，不代表请求免费或效果已知。所有上述离线测试只证明契约/控制流，不证明论文指标复现或企业答案提升。
