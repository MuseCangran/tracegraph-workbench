# 运行手册

环境、安装、首次配置、启动/停止、测试与构建的唯一操作入口是[开发环境配置](development-setup.md)。当前开发采用 Conda + 本项目原生 PostgreSQL/Redis/Neo4j；本页提供运行后的诊断和业务运维配方。实际执行结果见[验证记录](validation.md)，尚未验收范围见[已知限制](known-limitations.md)。

## 运行诊断

| 现象 | 检查与下一步 |
| --- | --- |
| 网页或任务无响应 | `workbench.sh status`、`logs api/worker-query/worker-ingestion/worker-ragas/dispatch`；原生依赖用 `native status`、`native logs`；完整语法见开发配置 |
| `/api/health/live` 成功、`ready` 失败 | live 只检查进程；ready 检查 PostgreSQL 迁移和 Redis，失败返回 503。检查连接与显式迁移，不回退 SQLite |
| ready 通过但不能问答 | 检查知识库发布版本和模型配置；`/api/runtime/capabilities` 分别展示已记录模型状态、三类队列心跳与授权发布版本；基础依赖连接用 `workbench.sh doctor` 检查，不主动调用模型 |
| 上传返回 202 但未处理 | 上传事务已创建版本、任务和 outbox；Redis 故障时等待 dispatcher 恢复投递，勿重复创建资料 |
| 任务取消后仍在运行 | 取消在阶段边界生效；SSE 断开不取消。清理任务不能取消；使用[任务指南](task-center-guide.md)核对任务终态 |
| 设置已保存但运行未更新 | 按[设置中心](settings-center.md)受控重载；保存文件不等于各进程已应用 |
| 模型配置校验失败 | 按[模型配置](model-providers.md)检查；`model-check` 不调用模型，`--smoke` 会调用 |

响应包含 `X-Request-ID`，排查时保存脱敏请求标识和任务/运行 ID。不要把密钥、原件或完整私有配置粘贴到公开日志。

## 执行容量与升级

入库、问答、评测分别路由到 `graphrag-specialized-ingestion`、`graphrag-specialized-query`、`graphrag-specialized-ragas`，对应独立 Worker 并发 2/2/1、prefetch=1。批量入库不占用问答的两个槽位；这是进程与队列容量隔离，不代表数据库、模型服务或内存已具备吞吐保证。SQL 租约仍是重复投递和发布的权威。页面“排队”与“执行中”分开。

升级旧共享 Worker 时，用 `bash scripts/workbench.sh stop` 等待退出，检查 `status` 后再 `start`。若仍有工作等待结束，保持数据服务在线并稍后重试；不要强杀或另开消费者。Compose overlay 同步拆成三个服务，但容器部署尚未本轮验收。

## 知识缓存与容量边界

专业检索每次访问都检查 SQL 权限、发布版本和知识哈希元数据；缓存命中跳过整份 JSON 读取、哈希计算和模型解析，返回前再次检查范围。持久数据库身份使用进程随机密钥生成的 URL HMAC，跨每任务重建的 Engine 复用；内存测试数据库按 Engine 隔离。知识库、版本、hash 和索引根目录参与身份，密码不写入缓存诊断。

每个进程最多保留 **8 个版本、64 MiB 计量对象内存**；超额版本仍可读取但不入缓存。该上限不涵盖加载、深复制、图投影和请求并发产生的瞬时内存，也不是总 RSS 或最大文档规模承诺。两个问答子进程各自有缓存。温查询仍进行独立深复制及局部筛选，避免不同请求修改共享对象。

离线合成检查的声明范围为 **2,000 命题、808,277 字节 JSON**，仅用于验证重用和有界保留：冷/热 CPU 中位数约 123.34/41.27 ms，计量驻留约 5.23 MiB，Python 冷/热峰值约 12.59/10.95 MiB。它不是业务吞吐或最大支持规模测试。更大版本、复杂媒体及并发入库问答需在目标机器实测。缓存以已发布 artifact 不可变为前提；绕过应用手改 payload 且不修改两个 hash 的数据库损坏在下一次冷读取时发现，热命中不重新全量哈希。

## 数据与任务合同

- 原件默认位于 `workbench-data/enterprise/assets/`，使用 UUID 路径，目录/文件权限 0700/0600；下载重新鉴权。版本原件独立保存。
- 同版本摄取任务唯一；SQL 行锁、租约令牌和心跳拒绝重复消息并发发布，默认最多三次执行尝试。失效 Worker 不得发布结果。
- 当前 Worker 每 40 秒续租，120 秒失联进入恢复；两分钟仍未认领的投递可重发。摄取/构建无总运行时限，问答 Celery 上限 600 秒，Redis 可见性超时 900 秒；配置和执行预算仍适用。
- 删除立即提交墓碑并撤销列表/预览/下载，后台清理资产与派生内容；失败任务保留重试。相同内容删除记录不自动复活，重传返回 409。
- 文件与 SQL 不是分布式事务；SQL 失败或硬退出可能留孤儿文件，不能据此直接删除业务目录。清理边界见[已知限制](known-limitations.md)。

## 无模型诊断与历史归档

对已解析资料执行内部词法检查，不发布完整问答索引：

```bash
bash scripts/workbench.sh lexical-preview --email your-name@example.com --kb-id KB_ID --query E100
```

导入旧会话时源 SQLite 只读打开，绑定指定账号；重复导入幂等，源内容变化时拒绝覆盖。导入后归档只读，旧引用明确不可用：

```bash
bash scripts/workbench.sh manage import-conversations \
  --email your-name@example.com --source /absolute/path/to/conversations.sqlite3
```

模型调用之前先冻结配置和预算。下面的配方描述可执行路径，不表示它们已经在当前环境通过；授权和预算针对实际执行批次确定。

## 专化建库与问答

在目标私有 `.env` 中显式配置冻结 chat/extraction/embedding 端点、模型、维度及凭据。只使用目标明确授权的服务，不启动本机推理进程。rerank 可选。先运行不发请求的 `bash scripts/workbench.sh model-check`。

设置 `WORKBENCH_SPECIALIZED=true`。`WORKBENCH_INDEX_POLICY=full` 为全量；`tiered` 加 `WORKBENCH_HEAVY_RATIO=0.3` 启用分层。轻层仍有原文全文/向量。可将 `WORKBENCH_ONTOLOGY_PATH` 指向目标内私有审核 JSON；格式见 `examples/specialized-ontology.example.json`。身份映射 key 为 `document_id:exact_name`，同一对象共享审核 ID，必须同时提供非空 `identity_reviews`；不要根据名称/相似度猜身份。来源类型/文档族也需要审核。

登录知识管理页→创建新知识库→上传→等待解析→“构建并发布索引”。也可用已认证 `POST /api/knowledge-bases/{kb}/indexes`。每次建库生成新 revision，文本、图、知识索引与 SQL/hash 校验完成才发布。“知识表示与原文”可分别查看命题、事实和点击原文。

问答 UI 选择 standard / deep、图策略和证据选择，或提交：

```json
{"question":"你的问题","kb_ids":["目标KB ID"],"request_key":"唯一请求ID","config":{"profile":"standard","graph_strategy":"proposition_ppr_beam","selection_strategy":"task_path_coverage","task_planning":true,"verify":true,"source_verification":true}}
```

提交端点 `POST /api/runs`，会话认证及 `X-Requested-With: GraphRAG` 与现有 API 一致。`graph_organization=kg2_mst` 单独启用图组织；`adaptive_routing=true` 允许 standard 简单题降 fast。`self_alignment` 仅 deep+verify 可用，默认关闭。legacy 默认行为保留。

真实模型冒烟先说明目的和上限；默认合计不超过20请求、每次输出≤2048 tokens。建议首次只做 `model-check --smoke`：chat/抽取/embedding 各一次逻辑调用，模板连接重试最多一次，至多6次尝试；没有建库/问答质量结论。如同批继续小样建库，将 `WORKBENCH_BUILD_MAX_MODEL_CALLS=8`，仅一个 revision，随后最多一次 fast 问答6次，总上限6+8+6=20；不要在同一额度内反复重建或重试新 revision。缺少额度时停止真实调用，保留离线工作。

## 诊断、评测与回放

合成开发题集 `examples/specialized-diagnostics`：40问题、10文档族、未标注。冻结测试目标240，当前0。先人工审核原文跨度/事实并转换为现有 benchmark dataset schema；不能把题集中的 null 金标签自动填成真。

```bash
# 以下默认只生成计划，不联网、不调用模型。
python -m scripts.run_rag_benchmark   --dataset workbench-data/evaluation/reviewed-dataset   --output workbench-data/evaluation/prop-matched   --strategy Prop --matched-legacy-budget --limit 40 --base-url http://127.0.0.1:8020
```

可选 H/HR/HRG/HRG-Q、OG/OG-budget、Prop、Path、KG2-organized、Specialized、Specialized-adaptive。统一上限实验使用 `--matched-legacy-budget`（6请求/6工具/2轮/120秒，6000上下文代理tokens）；各档最佳配置实验另报。批量执行另需 `--execute --kb-id ... --batch-model-budget N` 和当前用户 `RAG_BENCH_SESSION`；N至少覆盖题数×每题请求上限，**这只是后续执行参数，不表示本次已授权/消耗评测额度**。模型裁判另需预算，不能混入生成调用成本。

`scripts/evaluate_ragas.py` 默认只读 preflight；应用和 RAGAS 使用已登记的同一 Conda Python，裁判执行仍需 `--execute --max-calls`。比较用 `scripts/compare_ragas.py`，会核对相同语料、模型、预算与评分协议；只有描述性差异，不自动声称显著。历史页面/`/api/evaluation-cases` 保留原文绑定，专化 renderer 回放读取保存的实际文本与 hash，不重新生成答案。未记录的费用/未知 usage 保持未知。

## 回退与清理

`POST /api/knowledge-bases/{kb}/indexes/{revision}/activate` 只恢复同 source generation、ready 且未清理的发布快照；删除或源版本变化后的旧快照不能重启为活动版本。原文修改后应重新构建。

通过 `POST /api/indexes/{revision}/cleanup` 提交 purge job；文档删除会使受影响快照失效，再由 cleanup/purge worker 清除新 SQL 派生原文、cache、Neo4j 和 LanceDB。不要手动改 active 指针或直接删除别的项目目录。

停止当前原生开发环境时，先 `bash scripts/workbench.sh stop`，再 `bash scripts/workbench.sh native stop`；命令只控制经过归属核验的本项目进程并保留数据。为原生和容器部署分别使用独立队列。
