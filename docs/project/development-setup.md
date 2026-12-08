# 开发环境：从看界面到实际使用

## 环境与适用范围

完整工作台在 Linux 上运行，使用 Conda 和独立的 PostgreSQL、Redis、Neo4j。先完成下方的原生环境安装，再从模板创建私有配置。仅预览界面时，可以直接跳到[前端预览](#一只看前端不需要-docker-或数据库)。

在仓库根目录开始：

```bash
conda activate graphrag-ragas
```

激活钩子将当前仓库写入 `PYTHONPATH`，并设置 `WORKBENCH_PYTHON`、`WORKBENCH_RAGAS_PYTHON`、`WORKBENCH_NODE_BIN`、`WORKBENCH_NATIVE_PREFIX` 和 `JAVA_HOME`（环境内 `lib/jvm`）。GPU 保持禁用，CPU 线程数有界，`RAGAS_DO_NOT_TRACK=true`。工作台入口也会自动查找登记属于本仓库的环境；显式 `WORKBENCH_*` 覆盖仍有效。未找到匹配环境时，应用解释器才回退到 `.venv-workbench`。

## 推荐操作入口

原生环境安装、项目绑定和私有配置准备完成后，推荐使用以下顺序（密码和模型信息自行填写，不覆盖已有文件）：

```bash
bash scripts/workbench.sh doctor --no-probes
bash scripts/workbench.sh bootstrap --start-app
bash scripts/workbench.sh manage create-user --email you@example.com
bash scripts/workbench.sh manage grant-system-admin --email you@example.com
bash scripts/workbench.sh doctor
```

`bootstrap --start-app` 串联本项目原生服务、迁移、checkpoint、前端构建和应用启动；不创建/修改账号或配置，不清空数据，失败停在具体步骤，可修复后重跑。已有账号跳过创建和授权。它仅接受本项目 loopback 端口，外部依赖需显式执行迁移/checkpoint，不会启动本机数据库去代替外部服务。

`doctor --no-probes` 只读环境、文件和进程归属，不连接依赖；`doctor` 额外执行有超时的 PostgreSQL 只读 schema 检查、Redis PING、Neo4j 连接检查，始终不调用模型。模型 configured 只说明格式完整。应用就绪还需查询队列 Worker、模型以及知识库已发布，诊断分层返回，不合并成“全部健康”。

应用进程为 `api`、`worker-ingestion`、`worker-query`、`worker-ragas`、`dispatch`。三类 Worker 的执行槽分别为 2/2/1，每个仅消费本项目相应队列，CPU 线程仍限为 1。旧版 `worker` 记录可查看和安全停止；升级前先停止旧应用，再启动新应用，不能让旧 Worker 持续与新队列共存。已经误投递到旧入库队列的问答/评测消息由新 Worker 转发到正确队列后才领取 SQL 租约。

配置保存后使用设置页生成的 `apply-config --revision ...` 命令确认每个服务实际加载版本；详情见[设置中心](settings-center.md)。日常停止顺序为 `workbench.sh stop` 然后 `workbench.sh native stop`。Worker 未结束时不强杀，也不自动取消任务。

## 安装与依赖归属

推荐使用 Python 3.12、Node 22 和 Java 21。激活环境后可检查 `python --version`、`node --version` 和 `python -m pip check`。

新机器必须区分三层安装材料：

| 层次 | 真值与范围 |
| --- | --- |
| Python 应用 | `workbench/requirements.lock`、`enterprise-requirements.lock`、`media-requirements.lock`；当前仓库 Python 范围以 `pyproject.toml` 为准 |
| 前端 | `web/package-lock.json`；Node >=22.13.0，由 `web/package.json` 约束 |
| 原生运行时 | `workbench/conda-native-linux-64.explicit.txt` 固定 Linux x86-64 Conda 包；Neo4j 发行包、项目绑定、Python 应用包与私有配置另行准备 |

仅需安装独立 Python fallback 与前端时，使用已有兼容 Python/Node/uv：

```bash
bash scripts/setup_workbench.sh
```

该脚本安装上述三份 Python 锁到 `.venv-workbench` 并执行 `npm ci`；它不创建原生数据库，不安装完整 Conda/native 栈，也不启动服务或模型。已有注册 Conda 环境时启动器仍优先使用其解释器。`WORKBENCH_UV`、`WORKBENCH_PYTHON_VERSION`、`WORKBENCH_NODE_BIN` 可显式指定工具位置。

### 新机器的原生环境安装配方（本轮未重新安装验证）

以下针对 Linux x86-64、有 Conda 与 uv 的新机器，使用新环境名，不能覆盖当前已登记环境。Conda 清单只负责原生运行时；Python 锁、Neo4j 和项目绑定分别安装。执行任何启动命令之前，还需完成本页后续私有配置与迁移步骤。

```bash
conda create --name graphrag-ragas \
  --file workbench/conda-native-linux-64.explicit.txt
conda activate graphrag-ragas
uv pip install --python "$CONDA_PREFIX/bin/python" -r workbench/requirements.lock
uv pip install --python "$CONDA_PREFIX/bin/python" \
  --default-index https://pypi.org/simple --require-hashes \
  -r workbench/enterprise-requirements.lock
uv pip install --python "$CONDA_PREFIX/bin/python" --require-hashes \
  -r workbench/media-requirements.lock
# 同环境使用 RAGAS 时追加其固定依赖；不能用 pip sync 删除应用包。
uv pip install --python "$CONDA_PREFIX/bin/python" --require-hashes \
  -r workbench/evaluation/ragas-requirements.lock
uv pip check --python "$CONDA_PREFIX/bin/python"
npm ci --prefix web --no-audit --no-fund
python -m scripts.configure_conda_workbench --prefix "$CONDA_PREFIX"
conda deactivate
conda activate graphrag-ragas
```

这些锁来自不同安装层次，按顺序安装后必须检查依赖兼容性，再执行本页离线测试；失败时保留错误并检查锁约束，不能通过无版本批量升级掩盖冲突。当前复用环境验证通过不等于上述全新组合已重新验证成功。

原生启动器固定从 `.local-tmp/native-tools/neo4j` 查找 Neo4j。新机器下载并校验固定发行包，再建立该路径；已有目录或链接时先检查，不覆盖：

```bash
mkdir -p .local-tmp/native-tools/downloads
curl --fail --location \
  https://dist.neo4j.org/neo4j-community-5.26.12-unix.tar.gz \
  --output .local-tmp/native-tools/downloads/neo4j-community-5.26.12-unix.tar.gz
printf '%s  %s\n' \
  63a686fc7cd28cbbfeb7cb5a98c6d47569914546f23a571390a9d1a1a65bd286 \
  .local-tmp/native-tools/downloads/neo4j-community-5.26.12-unix.tar.gz | sha256sum --check
tar -xzf .local-tmp/native-tools/downloads/neo4j-community-5.26.12-unix.tar.gz \
  -C .local-tmp/native-tools
ln -s neo4j-community-5.26.12 .local-tmp/native-tools/neo4j
```

校验不通过时不要解压使用。媒体系统工具按[媒体依赖](media-environment.md)另行准备。安装依赖不创建应用账号或迁移数据库，也不授权真实模型调用。

如果使用自定义 Conda 环境名，在启动前手动激活该环境。

## 一、只看前端：不需要 Docker 或数据库

```bash
bash scripts/workbench.sh preview
```

打开 **http://127.0.0.1:3010**。自动进入只读演示空间，可以查看知识库、文档、成员、示例回答、回答图谱、知识探索、设置与任务页面。示例回答在左侧“最近对话”。页面顶部标明“前端演示预览”。

演示数据是合成的，不读写数据库、不调用模型。上传、保存、提问等写操作会提示需要真实后端，不会假装完成。Ctrl+C 关闭预览。若从另一台电脑访问服务器，先转发端口：

```bash
# 在自己的电脑执行，SERVER 替换为服务器地址
ssh -L 3010:127.0.0.1:3010 user@SERVER
```

然后在自己电脑打开 http://127.0.0.1:3010。若使用 VS Code Remote SSH，也可以在“端口”面板转发 3010。

## 二、实际建立 RAG：需要哪些配置

当前原生启动器负责本项目 PostgreSQL、Redis、Neo4j 的独立初始化和进程管理。启动保护固定要求下列本机端口，避免连到旧项目数据；不要直接填另一项目的默认端口或改动他人的实例。首次运行从模板创建并填写私有 `deploy/.env`。

| 项目 | 用途 | 必须配置的内容 |
| --- | --- | --- |
| PostgreSQL | 账号、权限、文档版本、任务、会话、检查点 | 本项目独立数据库/用户/密码；`WORKBENCH_DATABASE_URL`，端口 **25432** |
| Redis | Celery 队列与任务投递 | `WORKBENCH_REDIS_URL`，端口 **26379**；实例/队列与其他项目隔离 |
| Neo4j | 知识图谱存储和查询 | `WORKBENCH_NEO4J_URI`、`NEO4J_PASSWORD`，Bolt **27687**；用户默认 `neo4j` |
| 对话模型 | 在线回答；默认也用于知识抽取 | `WORKBENCH_CHAT_PROVIDER/BASE_URL/MODEL/API_KEY` |
| Embedding 模型 | 文档向量与检索 | `WORKBENCH_EMBEDDING_PROVIDER/BASE_URL/MODEL/API_KEY/DIMENSIONS` |
| 数据目录 | 原件、解析产物和索引 | 默认 `workbench-data/enterprise/`，运行用户需要读写权限 |
| 应用账号 | 登录网页和 CLI | 通过 `manage create-user` 创建；密码由终端隐藏输入 |

对话和 embedding 是两种能力，不一定由同一个模型提供。服务需要兼容本项目调用的 Chat Completions 和 Embeddings HTTP 接口。`PROVIDER=openai` 表示兼容协议，可以使用自己已有的服务，不限定供应商。可连接远程模型，无需在这台机器启动推理进程。

抽取角色 `WORKBENCH_EXTRACTION_*` 全部留空时复用 CHAT，无须先配置第三个模型。若单独配置抽取模型，则需完整填写该角色。Embedding 的维度必须填服务真实返回的维度，不能保持模板中的 `0`。

`native start` 会在首次运行时初始化本项目 PostgreSQL 数据库/角色、Redis 数据目录和 Neo4j 配置，再启动依赖；修改连接字符串本身不会创建服务。项目默认不使用 SQLite 代替 PostgreSQL。现有启动保护也不直接支持把基础数据库地址改成远程机器；需要远程数据库时应单独调整部署与隔离配置。

## 三、配置文件与启动顺序

首次运行创建私有配置，已有文件直接编辑：

```bash
cp -n deploy/.env.example deploy/.env
chmod 600 deploy/.env
# 用编辑器填写 deploy/.env，不要把密码或密钥贴进聊天。
```

在配置文件中填写连接、数据库和模型字段。将示例里的 `YOUR_*` 替换为自己的连接参数和凭据。

```dotenv
POSTGRES_PASSWORD=YOUR_DB_PASSWORD
WORKBENCH_DATABASE_URL=postgresql+psycopg://graphrag:YOUR_DB_PASSWORD@127.0.0.1:25432/graphrag
WORKBENCH_REDIS_URL=redis://127.0.0.1:26379/0
WORKBENCH_NEO4J_URI=bolt://127.0.0.1:27687
NEO4J_PASSWORD=YOUR_NEO4J_PASSWORD

WORKBENCH_CHAT_PROVIDER=openai
WORKBENCH_CHAT_BASE_URL=https://YOUR_CHAT_ENDPOINT/v1
WORKBENCH_CHAT_MODEL=YOUR_CHAT_MODEL
WORKBENCH_CHAT_API_KEY=YOUR_CHAT_KEY

WORKBENCH_EMBEDDING_PROVIDER=openai
WORKBENCH_EMBEDDING_BASE_URL=https://YOUR_EMBEDDING_ENDPOINT/v1
WORKBENCH_EMBEDDING_MODEL=YOUR_EMBEDDING_MODEL
WORKBENCH_EMBEDDING_API_KEY=YOUR_EMBEDDING_KEY
WORKBENCH_EMBEDDING_DIMENSIONS=YOUR_ACTUAL_DIMENSION
```

无鉴权的本机模型服务可以留空 API_KEY。数据库 URL 中的密码如果包含 `@`、`:`、`/` 等字符，需要做 URL 编码；`POSTGRES_PASSWORD` 保持原始密码。dotenv 采用数据解析，填写字面值，不写 `${变量}`、`$(命令)` 或 `source`。

先启动原生依赖，再初始化应用表与账号；这些步骤不要求调用模型：

```bash
conda activate graphrag-ragas
bash scripts/workbench.sh native start     # 首次初始化并启动本项目 PostgreSQL / Redis / Neo4j
bash scripts/workbench.sh native status
bash scripts/workbench.sh migrate          # 迁移本项目 PostgreSQL 业务表
bash scripts/workbench.sh checkpoints      # 初始化 LangGraph 检查点 schema
bash scripts/workbench.sh manage create-user --email you@example.com
bash scripts/workbench.sh manage grant-system-admin --email you@example.com
```


开发时，先关闭占用 3010 的 preview，然后启动真实后端及热更新前端：

```bash
bash scripts/workbench.sh start            # 后台运行 API、worker、dispatcher，端口 8020
bash scripts/workbench.sh frontend         # 当前终端运行热更新前端，端口 3010
```

`start` 要求已有前端构建，首次或更新前端代码后执行 `bash scripts/workbench.sh build`。只想使用构建好的网页，可直接访问 **http://127.0.0.1:8020**，不必再启动 frontend。

修改模型配置后优先使用设置页的 `bash scripts/workbench.sh apply-config --revision ...`，核对各服务生效版本；`restart` 仍可用于一般后端重启；仅修改前端代码，frontend 会热更新。应用与原生依赖分别管理：

```bash
bash scripts/workbench.sh status
bash scripts/workbench.sh logs             # API、worker、dispatcher 日志
bash scripts/workbench.sh native status
bash scripts/workbench.sh native logs      # PostgreSQL、Redis、Neo4j 日志
bash scripts/workbench.sh native logs neo4j --follow
# 结束开发时先关闭 frontend 终端，再按下列顺序停止后台进程
bash scripts/workbench.sh stop
bash scripts/workbench.sh native stop
```

`native` 可选 `postgres`、`redis`、`neo4j` 或 `all`；默认操作全部原生依赖。停止命令保留数据，并只控制启动器能验证归属的本项目进程；不会停止旧 Docker 容器。

数据与环境分开保存：

| 路径 | 内容 |
| --- | --- |
| `workbench-data/native/` | 本项目 PostgreSQL、Redis、Neo4j 持久化数据 |
| `workbench-data/enterprise/` | 文档原件、解析产物和索引 |
| `.local-tmp/native-services/` | 原生服务状态、生成配置和日志 |
| `.local-tmp/workbench-services/` | API、worker、dispatcher 状态与日志 |
| `.local-tmp/native-tools/neo4j/` | Neo4j 发行包 |

这些目录位于仓库内、Conda 环境外。替换 Conda 工具环境不等于备份或恢复业务数据。

开发前端和完整服务的启动是分开的：`preview/frontend/build` 不读取后端私有配置文件。

网页设置中心在后端和账号就绪后才可用，不能替代首次数据库连接配置。知识库管理员与系统配置管理员是不同权限。新增模型主机若被设置中心拒绝，可由本机维护者执行 `manage allow-model-host --host 主机名` 加入允许列表。

## 四、最小真实验收与团队使用

模型配置仍未完成。填好授权的模型服务后，先做不调用模型的配置检查：

```bash
bash scripts/workbench.sh model-check
# 缺少必填模型配置时返回非零退出码；这不表示数据库启动失败。
```

需要实际模型调用的 `model-check --smoke`、建库、问答和 RAGAS 评分应在端点、权限与预算确定后执行。先用一个小 TXT/Markdown 文档：登录 → 新建知识库 → 上传 → 等待解析 → 点击“更新问答资料” → 等待发布完成 → 在问答里选择该库并提问 → 检查引用原文。解析完成不等于索引发布完成。

这一步建库与问答会调用真实模型。可先设置 `WORKBENCH_BUILD_MAX_MODEL_CALLS` 控制首次建库调用预算；模板默认 `0` 表示没有构建总调用次数上限。更换 embedding 模型或维度后必须重建索引。

团队成员先有独立账号，再由知识库管理员分配阅读者/编辑者/管理员角色。当前默认仅监听本机；跨机器开发可使用 SSH 端口转发。共享网络部署还需 HTTPS、访问地址和 `WORKBENCH_ALLOWED_ORIGINS`、安全 Cookie 等部署配置，不要只把监听地址改成公网就当作完成部署。

## 五、可后置配置

- **Reranker**：可选重排服务，不影响先打通基本流程。
- **图片/扫描件**：需要 OCR 工具和语言包；图片语义问答还需 vision 模型。首次验收可用纯文本，避免把模型/OCR问题混在一起。
- **专业知识表示与提速策略**：`WORKBENCH_SPECIALIZED`、构建 profile、缓存、本体等，基本链路通过后再调整。
- **RAGAS**：只在 CLI 使用。准备已保存回答与参考答案的 `samples.jsonl`，使用已经激活的 `graphrag-ragas`；`WORKBENCH_RAGAS_PYTHON` 与应用解释器同为 `$CONDA_PREFIX/bin/python`，无需运行 `scripts/setup_ragas.sh` 另建环境。设置 `RAGAS_JUDGE_BASE_URL/MODEL/API_KEY`，先 `tasks ragas --sample ...` 检查，再显式 `--execute --max-calls N` 正式评测。见[任务指南](task-center-guide.md)。

实际检查结果统一见[验证记录](validation.md)，产品与验收边界见[已知限制](known-limitations.md)。


## 六、统一验证入口

以下在仓库根目录、项目环境已激活时执行，不启动真实服务、不调用模型。`offline-test` 跳过私有 `.env`，设置 GPU 不可见与有界 CPU 线程，并使用测试网络保护。

```bash
conda activate graphrag-ragas
bash scripts/workbench.sh offline-test -q
npm --prefix web run typecheck
npm --prefix web test
npm --prefix web run build
python -m scripts.check_workbench_migrations
```

`test` 是 `offline-test` 的兼容别名。只跑专项时直接使用 `python -m pytest -c workbench/pytest.ini workbench/tests/test_NAME.py -q` 并设置 `WORKBENCH_OFFLINE=1`、`CUDA_VISIBLE_DEVICES=''` 及有界线程；启动器的 `offline-test` 固定包含整个业务目录，追加文件参数不表示只跑该文件。完整检查期间保持源码稳定，避免动态导入混用版本。

真实服务集成是独立命令，需已按上节启动本项目原生依赖并迁移：

```bash
bash scripts/workbench.sh integration -q
# 合成向量/关系存储探针，不调用模型；需要真实服务
python -m workbench.configuration.launch -- python -m scripts.check_enterprise_stack
```

集成测试使用独立 PostgreSQL schema/专用队列和测试 Worker，检查前确认连接的是本项目端口；不能指向旧业务数据库或队列。离线迁移结构检查不等于真实 PostgreSQL 升级：继承迁移包含反射，不能用全链 `--sql` 输出替代。迁移头通过 `python -m alembic heads` 查询。

真实模型检查、建库问答和裁判评测另记端点、数据、预算与结果；不混入离线成绩。当前结果只写入[验证记录](validation.md)，不在入口页复制容易过期的测试数量。
