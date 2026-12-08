# TraceGraph Workbench

TraceGraph Workbench 是面向技术手册、版本说明与参数表的多模态 GraphRAG 工作台。上传资料、发布可查询的知识版本，再向 Agent 提问。答案中的引用可回到文档片段、图片区域或表格单元格。

![工作台来源阅读器，使用合成资料](docs/portfolio/screenshots/synthetic-source-reader.png)

## 先看界面

需要 Node.js 22.13 或更新版本。在仓库根目录运行：

```bash
npm ci --prefix web --no-audit --no-fund
bash scripts/workbench.sh preview
```

打开 **http://127.0.0.1:3010**，在“最近对话”查看示例回答及其来源。这一模式使用随库的合成资料，无需数据库、登录或模型密钥。

## 工作台如何运行

1. **摄取与发布**。Worker 异步解析资料，保存文档版本和结构化来源。发布步骤将文本、向量和图索引绑定到一个可查询版本。
2. **检索与问答**。LangGraph 编排文本与图检索、原文回读、图片和表格工具。运行固定知识版本，读取时按访问权限核验来源。
3. **任务与运维**。PostgreSQL 持久化业务状态，Redis/Celery 分派入库、问答和评测任务，Neo4j 保存图。可从网页查看任务和模型配置状态。

完整运行需要 PostgreSQL、Redis、Neo4j 和兼容的模型端点。按 [开发环境配置](docs/project/development-setup.md)准备，再用 [工作台手册](WORKBENCH.md)走一遍上传、发布和问答。首轮可以使用 [合成泵机手册](examples/agent-demo/README.md)。

## 离线检查

需要 Python 3.12、uv 和 Node.js 22.13 以上。

```bash
bash scripts/setup_workbench.sh
bash scripts/workbench.sh portfolio-check
bash scripts/workbench.sh offline-test -q
.venv-workbench/bin/python -m scripts.check_workbench_migrations
npm --prefix web run typecheck
npm --prefix web test
npm --prefix web run build
```

进一步阅读 [架构](docs/project/architecture.md)、[部署与诊断](docs/project/runbook.md)、[验证记录](docs/project/validation.md)和[已知限制](docs/project/known-limitations.md)。

## 上游与许可

上游为 [Microsoft GraphRAG v3.3.0](https://github.com/microsoft/graphrag/tree/5faaaf4f5685fa2056fa8c3bf9342cb089f2942f)，其 [MIT 许可](LICENSE)、代码归属与 [上游文档](docs/upstream/README.md)保留在仓库中。上游库位于 [packages/](packages/)，工作台业务后端与网页分别位于 [workbench/](workbench/) 和 [web/](web/)。复用的前端组件记录在 [frontend-provenance.json](workbench/frontend-provenance.json)。
