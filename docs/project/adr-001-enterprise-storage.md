# ADR-001：首期存储、任务与解析边界

日期：2026-11-06。状态：存储基线采用；M2 产品检索接入待实施。

## 决定

采用方案 A：PostgreSQL 管业务与规范化正文；Neo4j 管带来源的图；LanceDB 0.38.0 管 Dense 与 BM25。只维护这一个向量/词法主后端，不增加 Neo4j 向量索引或第二套 BM25 服务。Redis 管 Celery broker，SQL outbox/任务/attempt 是状态账本。

| 组件 | 本机实测版本 | 当前用途 |
| --- | --- | --- |
| PostgreSQL | 17.6-bookworm | 实际业务库及真实迁移/并发测试 |
| SQLAlchemy / Alembic / psycopg | 2.0.57 / 1.20.1 / 3.3.8 | 事务、迁移与连接 |
| Redis 服务 / Python 驱动 | 7.4.5-alpine / 8.1.0 | 实际 broker、故障恢复 |
| Celery | 5.7.0 | 实际文本摄取/清理 Worker |
| Neo4j 服务 / Python 驱动 | 5.26.12-community / 6.4.1 | 真实关系/来源连接探针；产品建图待 M2 |
| LanceDB | 0.38.0 | 真实 Dense/FTS 兼容探针；产品检索待 M2 |
| LangGraph / PG checkpointer | 1.2.20 / 3.2.0 | 真实图状态落库/重连读取；产品查询图待 M2/M3 |

镜像固定版本标签；Python 新增依赖锁包含完整传递依赖和 SHA256。后续正式部署再把镜像固定到已验证 digest。

## LanceDB 实测与分词决定

实测脚本：`python -m scripts.check_enterprise_stack`。它创建临时索引，使用自制中文句子和人工三维向量；不调用 embedding 模型，不评价语义质量。

验证结果：中文“设备维护”、错误码 `E100`、版本号 `v2.3`、产品编号 `ACME-7` 均可命中；知识库和版本的 `prefilter=True` 只返回范围内记录；Dense 查询通过同样过滤；FTS 更新/删除可见；另起 OS 进程重新打开索引后仍可查询。

`jieba` 在本机缺少 `<model-home>/jieba/default` 词典时失败，没有把这个失败隐藏成通过。采用锁定版本已经实测可用的内置 `icu`，关闭 stem/stop-word/ascii-folding。官方文档说明 ICU 内置分词数据，而 Jieba 需要单独安装模型文件：[LanceDB FTS](https://docs.lancedb.com/search/full-text-search)。

本次探针只证明接入兼容。M2 还须验证真实 embedding、领域术语、编号近邻混淆、RRF、来源回查和不可变快照并发读取。任何分词配置变更必须重建新版本，不原地修改活动索引。

## 任务与一致性

上传持有知识库行锁，事务写入版本、任务和 outbox；重复哈希返回原任务。投递先发消息再标记 SQL，允许消息重复。Worker 通过行锁认领，执行 attempt 使用新 lease_token；提交检查 token 与取消/删除状态，失效执行者不能覆盖新结果。Redis 的重投递行为依据 [Celery Redis 文档](https://docs.celeryq.dev/en/stable/getting-started/backends-and-brokers/redis.html)，不宣称 exactly-once。

摄取心跳过期及已投递但未认领任务均由独立 SQL 轮询进程恢复。Redis 故障时 SQL 中仍可创建待投递任务；SQL 故障拒绝业务写入。查询前必须检查当前成员身份，删除先墓碑再清理。

当前 API/Worker 在本机独立进程运行，Compose 提供隔离的三个服务及数据卷。单机文件原件目录与数据库之间没有分布式事务；孤立文件的保留期回收和完整运行数据恢复属于 M5。

## 解析决定

M1 使用产品自有 `text-lines-v1`，仅处理 UTF-8 TXT/Markdown；保存章节、代码、表格原文、行号及 chunk→block 映射。Markdown 表格显示结构未核验，不冒充单元格定位。

Docling 保留为 M4 的首选候选，尚未安装和运行验证，不冻结其版本。OCR/VLM 也未选定。硬件只读盘点：80 逻辑 CPU、约 125 GiB 内存、4 张 RTX 4090 24 GiB；这些资源可能由其他项目使用，本轮未加载 GPU 模型或占用 GPU。

## 迁移边界

企业模式由 `WORKBENCH_DATABASE_URL` 开启，不挂载旧的无认证图/问答/会话接口。旧实现仍用于离线回归和明确的历史工作台；M2 验收后完成新默认问答，不在旧四模式上开发新功能。

历史 SQLite 只读导入为绑定账号的无损归档，原引用统一标记失效。本轮未实施可写会话/运行/checkpoint 的完整迁移；该项随 M2/M3 一起完成，不把归档等同于新的多轮问答系统。
