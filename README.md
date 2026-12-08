# TraceGraph Workbench

TraceGraph 是技术资料的 GraphRAG 工作台。上传产品手册、版本说明和参数表，发布一个可查询的知识版本，再向 Agent 提问。回答可以引用原文片段、图片区域或表格单元格，读者可点开来源核对。

![TraceGraph 来源阅读器中的合成样例](docs/portfolio/screenshots/synthetic-source-reader.png)

## 用 Docker 跑演示

需要 Git、Docker Engine 和 Compose v2。Windows 可使用 Docker Desktop 的 WSL 2 集成，在 WSL 的 Linux 目录中执行下列命令。首次构建会下载容器镜像和锁定的依赖。

```bash
git clone https://github.com/MuseCangran/tracegraph-workbench.git
cd tracegraph-workbench
bash scripts/docker.sh --demo init
bash scripts/docker.sh --demo up --build -d --wait
bash scripts/docker.sh --demo exec api python -m workbench.manage create-user --email demo@example.com
bash scripts/docker.sh --demo exec api python -m workbench.manage grant-system-admin --email demo@example.com
```

创建账号时在终端输入至少 12 个字符的密码，再访问 **http://localhost:8021**。这套演示使用隔离的容器和数据卷，带 PostgreSQL、Redis、Neo4j、后台 Worker 和固定脚本模型，无需 API Key。

1. 新建知识库，上传 [泵机手册](examples/agent-demo/pump-manual.md)，等它显示「已解析」。
2. 在知识库点「准备问答资料」，等索引发布后，点「使用此知识库提问」。
3. 输入 `What does the PUMP-A error code E17 indicate?`，再点开回答的「来源 1」查看原文。

脚本模型面向这份手册和这一道问题。用真实模型处理自己的资料时，使用下面的完整工作台模式。停止演示运行 `bash scripts/docker.sh --demo down`。

## 接入真实模型

```bash
bash scripts/docker.sh init
bash scripts/docker.sh up --build -d --wait
bash scripts/docker.sh exec api python -m workbench.manage create-user --email demo@example.com
bash scripts/docker.sh exec api python -m workbench.manage grant-system-admin --email demo@example.com
```

创建账号时在终端输入至少 12 个字符的密码，然后访问 **http://localhost:8020**。Compose 会启动 PostgreSQL、Redis、Neo4j、FastAPI 和后台 Worker，并自动迁移数据库和建立 LangGraph 检查点。初始化生成的数据库密码保存在本机 `deploy/.env`，业务数据、索引和原件保存在 Docker 卷中。

### 第一次建库和问答

1. 登录后进入「管理与设置 → 模型与连接」，为回答与向量模型填写可用的端点、模型和所需密钥。抽取默认复用回答模型，向量维度须与服务一致。图片理解与重排可以按需配置。详见 [模型配置](docs/project/model-providers.md)。
2. 保存配置后，重建使用该配置的应用容器。数据库和文件卷会继续使用。

   ```bash
   bash scripts/docker.sh up -d --wait --no-deps --force-recreate api worker-ingestion worker-query worker-ragas dispatcher
   ```

3. 新建知识库，上传 [泵机手册](examples/agent-demo/pump-manual.md) 和 [参数表](examples/agent-demo/parameters.csv)。等解析任务完成后，在知识库内发布问答资料版本。
4. 新建问答，提问「PUMP-A 泵机的 E17 告警应如何处理？」打开回答引用，核对手册或表格里的内容。任务中心可查看摄取、索引发布和问答的状态。

使用宿主机上的模型服务时，在容器配置里用 `host.docker.internal` 访问它。模型服务使用的端口需要能从 Docker 网络连接。真实建库会调用你配置的模型服务，初次试跑建议从随库的小资料开始。

如果设置页提示模型主机尚未允许，先运行下面的命令，将 `models.example.com` 替换为端点的主机名。

```bash
bash scripts/docker.sh exec api python -m workbench.manage allow-model-host --host models.example.com
```

停止容器可运行 `bash scripts/docker.sh down`，数据卷会留在本机。

## 在 Docker 中开发

```bash
bash scripts/docker.sh init
bash scripts/docker.sh --dev up --build -d --wait
```

开发界面是 **http://localhost:3010**，它通过代理连接容器中的 API。编辑宿主机源码时，前端热更新，FastAPI 自动重载。修改 Worker 或调度器的代码后，用 `bash scripts/docker.sh --dev restart worker-ingestion worker-query worker-ragas dispatcher` 重启对应进程。修改锁文件后，使用 `bash scripts/docker.sh --dev up --build -d --renew-anon-volumes` 更新依赖层与前端依赖卷。

```bash
bash scripts/docker.sh --dev exec frontend npm run typecheck
bash scripts/docker.sh --dev exec frontend npm test
bash scripts/docker.sh --dev test -q
bash scripts/docker.sh --dev down
```

开发和真实模型模式共用一个 Compose 项目和数据卷。切换前用相应命令停止当前模式。若调整页面端口，同时更新相应配置文件的 `WORKBENCH_ALLOWED_ORIGINS`。

### 只预览界面

如果已有 Node.js 22.13 或更新版本，可以直接运行下面的命令。预览提供可浏览的合成对话和引用。

```bash
npm ci --prefix web
bash scripts/workbench.sh preview
```

## 代码与架构

| 目录 | 职责 |
| --- | --- |
| [`web/`](web/) | 问答、来源阅读器、知识库、任务中心和模型设置 |
| [`workbench/`](workbench/) | FastAPI、文档摄取、版本发布、图与向量检索、LangGraph 和后台任务 |
| [`deploy/`](deploy/) | Docker 镜像、Compose 和本机配置模板 |
| [`packages/`](packages/) | 项目复用的 Microsoft GraphRAG 库 |
| [`examples/agent-demo/`](examples/agent-demo/) | 可上传的合成资料和问题 |

PostgreSQL 记录用户权限、任务状态和发布版本。Redis/Celery 把入库、问答和评测分到不同队列。Neo4j 存储图，向量索引与原始资料一起绑定到已发布版本。Agent 按版本和权限读取来源，再把引用带回回答。

更多信息见 [架构](docs/project/architecture.md)、[使用手册](WORKBENCH.md)、[原生安装](docs/project/development-setup.md)和[验证范围](docs/project/validation.md)。

## 上游与许可

本项目基于 [Microsoft GraphRAG v3.3.0](https://github.com/microsoft/graphrag/tree/5faaaf4f5685fa2056fa8c3bf9342cb089f2942f)。仓库保留其 [MIT 许可](LICENSE)、[上游文档](docs/upstream/README.md)和[复用前端组件的来源记录](workbench/frontend-provenance.json)。
