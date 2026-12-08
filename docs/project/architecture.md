# 架构与逐功能审计地图

当前能力见 [README](../../README.md)，环境与检查命令见[开发配置](development-setup.md)。本页负责“功能在哪里、数据如何流动、改动影响什么”，供后续按 All in RAG 的章节逐项核对。这里按现有实现归类，不假定教材章节与代码一一对应，也不把有代码等同于效果已验收。

## 根目录与依赖方向

```text
graphrag-specialized/
├── workbench/           应用后端，内部按功能分区
│   ├── api/            HTTP、权限入口、请求和响应
│   ├── ingestion/      解析、切分、抽取、构建与发布
│   ├── retrieval/      候选检索、融合、证据选择算法
│   ├── agent/          在线查询编排、工具决策、回答与核验
│   ├── domain/         合同、来源与权限约束
│   ├── models/         模型协议、请求预算与用量适配
│   ├── graph/          图存储和投影
│   ├── media/          图片、表格及原件存取
│   ├── storage/        SQL schema 和事务
│   ├── workers/        Celery 任务与 outbox 投递
│   ├── tasks/          任务查询、取消、重试与 CLI 服务
│   ├── configuration/  配置 schema、脱敏、校验与保存
│   ├── runtime/        请求准入和资源限额（不是查询中间状态）
│   ├── evaluation/     数据准备、回放与评测
│   ├── tests/          离线应用回归测试
│   └── integration_tests/  显式真实服务验证
├── web/                应用前端与纯前端预览
├── migrations/         PostgreSQL schema 迁移
├── deploy/             配置模板与部署资源，私有 .env 忽略
├── scripts/            启动、验证、评测等操作入口
├── examples/           合成资料、配置与演示清单
├── docs/               当前指南、研究材料及历史归档
├── packages/           保留的上游 GraphRAG 库
└── tests/              上游库测试（区别于 workbench/tests）
```

沿用 `workbench.*` Python 命名空间、CLI 和 worker 导入路径，避免将应用功能搬到根目录后引入 `api`、`models` 等通用包名冲突。根目录的功能分区与本页索引承担定位职责；`packages/`、上游 `tests/` 和上游示例不是另一套当前应用入口。

请求主要沿 `api → agent/ingestion/tasks → domain + models/retrieval/media/storage` 流动。基础模型和存储模块不导入查询编排入口。`agent/retrieval.py` 适配当前运行的权限、预算和事件；`retrieval/` 中的实现负责候选算法。`agent/context.py` 编排上下文阶段并保存结果；`retrieval/context.py` 只负责上下文选择/格式化。修改时先分清这两组同名职责。

## 查询执行与状态归属

外部入口仍为 [workflow.run_query(database, settings, run_id, checkpointer=None)](../../workbench/agent/workflow.py)。API 提交运行，worker 执行；同一运行的租约和持久化规则仍由 [runs.py](../../workbench/agent/runs.py) 维护。

```mermaid
flowchart LR
  A[claim_run] --> B[读取运行快照 / 启动心跳]
  B --> C[prepare]
  C --> D{engine}
  D -->|legacy| E[retrieve]
  E --> F[supplement]
  F -->|未停止且轮次未满| F
  D -->|agent-v1| G[controller 有界工具循环]
  F --> H[context]
  G --> H
  H --> I[generate]
  I --> J[verify / 最多一次修复]
  J --> K[save]
```

`agent-v1` 不进入 legacy 的补检索循环。生成前预算保留、任务/来源反馈、核验失败后的拒答均维持原规则。`State` 的键和 LangGraph 节点名不变，检查点恢复继续使用原 `thread_id=run_id`，已有状态用 `invoke(None, cfg)` 恢复。调用者不会获得另一套返回对象；结果仍写入数据库并通过 API/SSE 读取。

| 所有者 | 生命周期与内容 | 更新规则 |
| --- | --- | --- |
| [QuerySpec / QueryRuntime](../../workbench/agent/runtime.py) | 单次领取后的配置快照、数据库/设置依赖、租约 token、原始 deadline | 冻结字段绑定；嵌套配置约定只读，不在节点中更改。只提供权限/预算检查、provider 构造、历史重授权和事件写入 |
| [State](../../workbench/agent/state.py) | 查询/子问题、hits、ledger、轮次、context、draft、verification、stop | 节点显式返回部分更新；由 LangGraph 合并和保存。禁止另放到 Runtime 或模块全局 |
| [QueryRetrieval](../../workbench/agent/retrieval.py) | 本次调用的 query vector 字典与可选 Redis cache 客户端 | 缓存只在检索适配器内部；完成、异常和中断均关闭。候选数据通过返回值交给调用者 |
| [RunContext / controller](../../workbench/agent/tool_contracts.py) | 单工具或 Agent 控制器调用中的动作步、seed hits、工具能力 | 原有服务端构造的可变工具合同；由控制器与统一工具执行器按原合同更新，不替代 workflow State。graph adapter 每次读取最新 seed hits |
| SQL 表与 [runs.py](../../workbench/agent/runs.py) | 模型/工具尝试、事件、证据、context hash、最终答案、Turn | 写前验证租约/权限；最终提交事务内锁行，旧 worker 不能覆盖新租约。未知 usage 保持未知 |

`QueryRuntime` 不承载检索结果或草稿。上下文阶段依次显式传递 `evidence → 邻接扩展 → 重排 → 父段映射 → 媒体证据 → ContextBundle → 保存`；媒体证据在文本重排/父段扩展之后加入，不能当普通文本块处理。

## 查询模块修改位置

| 模块 | 职责与主要输入输出 | 依赖/副作用 |
| --- | --- | --- |
| [workflow.py](../../workbench/agent/workflow.py) | 领取、装配节点、执行/恢复、错误边界和资源释放 | 依赖下面各阶段；不实现检索/生成策略 |
| [runtime.py](../../workbench/agent/runtime.py) | `load_spec`、`guard/scope_guard/room_for`、provider/历史、心跳 | 数据库权威计数；deadline 从最早 run_started 计算，恢复不重置额度 |
| [planning.py](../../workbench/agent/planning.py) | `State → State`：改写、拆分、任务 DAG、补检索停止决策 | 模型提示与保留预算；调用检索适配器，返回新增 hits/ledger/轮次 |
| [retrieval.py](../../workbench/agent/retrieval.py) | `*_candidates → list[RetrievalHit]`；`search_* → (hits, used)`；`evidence_for → list[Evidence]` | text/graph/specialized 结果统一；检索日志、cache、图连接清理。候选层不计工具额度，wrapper 或 controller 通过 execute_tool 恰好计一次 |
| [context.py](../../workbench/agent/context.py) | `State → evidence/context`；各小步骤显式返回 evidence/parents/bundle | reauthorize/hydrate、邻接/父块、重排、图片/表格；保存 RunEvidence 与实际发送的 context/hash |
| [answering.py](../../workbench/agent/answering.py) | `generate/verify: State → State`；诊断与核验以显式参数传递 | 普通/流式生成、引用校验、来源诊断、实验 self-alignment、最多一次修复；缺修复额度拒答 |
| [verification.py](../../workbench/agent/verification.py) | Answer/Verification/QueryPlan 合同及纯校验 | 不负责模型调用、数据库或工作流状态 |
| [persistence.py](../../workbench/agent/persistence.py) | `save_result(runtime, state)` / `save_failure(runtime, error)` | 锁行、引用标记、最终 claims、complete；按原错误码分类，保留取消和租约栅栏 |
| [controller.py](../../workbench/agent/controller.py)、[tools.py](../../workbench/agent/tools.py) | Agent 决策、授权动作、工具统一结果 | 动作 schema 在 tool_contracts；预算在 budget；媒体实现委托 media_tools |

原 workflow 内闭包实现已经移除，没有另保留“旧版 workflow”或重复业务逻辑。仅保留少量局部回调：心跳只封闭停止信号，图路由只决定下一节点，工具 callback 适配已有调用合同；它们不共享整条查询的可变业务状态。

## 后续逐功能核对入口

下表按 RAG 功能排列，可将教材章节对应到这些行。先核实输入、持久化结果和已有测试，再决定实现差距；每次只修改一个功能边界，避免同时更改检索、生成和评测协议而无法归因。

| 功能 | 实现入口（均在 workbench 下） | 应核对的合同/影响范围 | 回归测试（workbench/tests 下） |
| --- | --- | --- | --- |
| 上传/解析/来源定位 | [ingestion/documents.py](../../workbench/ingestion/documents.py)、[media_parser.py](../../workbench/ingestion/media_parser.py)、[office.py](../../workbench/ingestion/office.py) | 原件 → blocks/assets/locators；partial、不支持内容、版本身份 | `test_multimodal_ingestion.py`、`test_office_multimodal.py`、`test_media_contracts.py` |
| 文本与父子切分 | [ingestion/chunking.py](../../workbench/ingestion/chunking.py)、[content.py](../../workbench/ingestion/content.py) | block spans → parent/leaf chunk；token budget 与原文范围 | `test_hierarchical_chunking.py`、`test_ingestion_scale.py` |
| 抽取/知识表示 | [ingestion/extraction_v2.py](../../workbench/ingestion/extraction_v2.py)、[specialized.py](../../workbench/ingestion/specialized.py) | 事实/命题/关系必须来源绑定；批次/重试/部分失败 | `test_extraction_protocol.py`、`test_extraction_repair.py`、`test_compact_publication.py` |
| 索引/发布/复用 | [ingestion/publication.py](../../workbench/ingestion/publication.py)、[artifact_cache.py](../../workbench/ingestion/artifact_cache.py) | 活动 revision 原子发布；失败保留原完整版本；复用身份 | `test_rag_contracts.py`、`test_indexing_speed.py` |
| 向量/词法召回 | [retrieval/lance.py](../../workbench/retrieval/lance.py)、[fusion.py](../../workbench/retrieval/fusion.py) | scope/query/config/vector → RetrievalHit；embedding 空间与版本匹配 | `test_rag_contracts.py`、`test_query_workflow_contract.py` |
| 图/专业检索 | [graph/store.py](../../workbench/graph/store.py)、[retrieval/specialized.py](../../workbench/retrieval/specialized.py)、[organization.py](../../workbench/retrieval/organization.py) | 路径来源可回查；能力缺失、遍历预算和降级边界 | `test_specialized.py`、`test_graph_projection_modes.py` |
| 重排/上下文选择 | [agent/context.py](../../workbench/agent/context.py)、[retrieval/context.py](../../workbench/retrieval/context.py)、[group_selector.py](../../workbench/retrieval/group_selector.py) | Evidence → 有界 ContextBundle；实际发送文本与 hash | `test_hierarchical_chunking.py`、`test_specialized.py`、`test_query_workflow_contract.py` |
| 查询改写/多轮/Agent | [agent/planning.py](../../workbench/agent/planning.py)、[controller.py](../../workbench/agent/controller.py)、[tool_contracts.py](../../workbench/agent/tool_contracts.py) | 历史重授权、受保护 token、显式工具额度/停止条件 | `test_conversation_context.py`、`test_agent_controller.py`、`test_agent_review_regressions.py` |
| 生成/流式/核验 | [agent/answering.py](../../workbench/agent/answering.py)、[streaming.py](../../workbench/agent/streaming.py)、[source_verifier.py](../../workbench/agent/source_verifier.py) | 草稿不是最终答案；引用校验、冲突、修复和拒答 | `test_agent_streaming.py`、`test_query_workflow_contract.py` |
| 模型服务/预算 | [models/providers.py](../../workbench/models/providers.py)、[workload.py](../../workbench/models/workload.py)、[agent/budget.py](../../workbench/agent/budget.py) | 每次尝试记录、上限、未知响应、超时与重试；配置指纹 | `test_model_providers.py`、`test_model_workload.py`、`test_runtime_admission.py` |
| 任务/取消/恢复 | [workers/dispatch.py](../../workbench/workers/dispatch.py)、[tasks/catalog.py](../../workbench/tasks/catalog.py)、[agent/runs.py](../../workbench/agent/runs.py) | outbox、租约、防重复、取消与最终 Turn；任务类型差异 | `test_tasks.py`、`test_task_cli.py`、`test_query_workflow_contract.py` |
| 评测/回放 | [evaluation/replay.py](../../workbench/evaluation/replay.py)、[benchmark.py](../../workbench/evaluation/benchmark.py)、[ragas_runner.py](../../workbench/evaluation/ragas_runner.py) | 先锁语料/模型/预算；人工标签；旧答案重评不重新生成 | `test_benchmark_data.py`、`test_agent_portfolio_eval.py`、`test_eval_pack.py` |
| 配置/界面/运行图 | [configuration/](../../workbench/configuration/)、[api/admin_settings.py](../../workbench/api/admin_settings.py)、[domain/run_graph.py](../../workbench/domain/run_graph.py)、[web/components/](../../web/components/) | 配置保存≠进程生效；前后端响应合同；合成预览标识 | `test_admin_settings.py`、`test_run_graph.py`、`web/tests/*.test.mjs` |

涉及 schema 的修改放 `migrations/`，不得只改 ORM；对外合同修改同时检查 `web/lib/` 与 API 测试。新增检索策略只在已有算法/适配边界扩展，不让 API 或 workflow 直接访问 Lance/Neo4j。测试替身应位于模型 HTTP、存储等外部边界，断言保存状态、事件、引用和调用额度，不绑定拆分后的私有函数布局。

## 文档归属

- 当前能力：根 [README](../../README.md)。
- 环境、启动和检查命令：[development-setup](development-setup.md)。
- 功能用法：[WORKBENCH](../../WORKBENCH.md) 链接到设置、任务等专项指南。
- 模块边界与修改位置：本页；运行操作：[runbook](runbook.md)。
- 仍有效的问题：[known-limitations](known-limitations.md)；实际验证及提交状态：[validation](validation.md)。
- 上游文档保留在 `docs/upstream/`。

修改功能时更新其唯一归属文档，不再新增同一能力的“最终版”“最新版”总结。未来按教材改造时，在已有功能行上记录证据与决定；若需要行为改变，单独提交对应测试、实现和合同变化。


### usability-v1 请求与离线回放

2026-11-16 harness agent-v5 使用 `verification-v3.2`：实际批核验提示保留用户问题范围、简单比较、场景前提和条件约束。核心 `partial` 显式表达有限覆盖；`fulfilled` 仍要求绑定的所有必要主张通过。对可疑覆盖最多追加一次只评覆盖的核验，不能提升主张支持状态；格式失败重试同一草稿核验，空拒答最多一次有据修订再核验，修复失败保留此前已核验输出。没有新增核验后返回 Agent 检索的循环。 `workers/query_deadline.py` 将保存的查询预算送入 Celery（standard soft 595 / hard 600 秒）；恢复运行在进程池提交前按原绝对截止时间扣除等待，Linux prefork 主线程 timer 辅助截止处理，硬时限由 Celery 进程池执行。超时不能撤回远程提供者已经收到的请求，未完成回执保留 unknown，禁止自动重复付费。

`domain/source_identity.py` 从服务器内容寻址清单绑定文档版本、原件 SHA256 和来源身份；`Evidence.source_metadata` 与正文分别存储和核验。`QueryScope.document_ids/allowed_chunk_ids` 由服务器校验并固定，限制文本候选、图算法和路径 embedding、正文/媒体读取及诊断。`evaluation/source_identity.py` 只使用原任务提供的上下文绑定和全语料元数据，参考答案与 gold 不进入请求。旧发布索引复用，清单版本独立冻结；原运行没有清单时保持原有来源展示。

`domain/budgets.py` 定义不可变版本预算，API 在新 run 中冻结策略，`models/request_budget.py` 对最终 JSON 构造与计量使用同一个 body。`models/token_proxy.py` 只读附带的 cl100k_base 资源并校验 SHA-256；这是完整请求工程代理，检索选材仍使用原 BGE-M3。资源变化进入启动器源码指纹。没有 tokenizer 网络下载回退。

`agent/verification_payload.py` 保留完整 source_table，事实/组/绑定按表引用；重复字符串共用 value_table，表列名只发送一次。纯图标识符采用不含业务含义的短别名，完整标识符映射保存在核验回执的 identifier_table，可与完整检查点展开核对；条件和值不被当成标识符压缩。`verification_batches.py` 先检查全部分片及 coverage 容量，再发模型请求。coverage 保留全来源，只保留一份原主张与已接收支持状态，不能创造支持。

`evaluation/request_replay.py` 的导出阶段只读 SQL/checkpoint，CLI 回放阶段禁止 socket/provider 调用；保存候选上的实际选材与最终请求容量分别审计。可复用同一冻结包上已完成的选材结果，需逐项验证 fixture/source hash 并重新渲染、计数、展开语义和构造全部请求，不能用倍数估算。
