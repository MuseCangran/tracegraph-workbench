# TraceGraph Workbench 使用手册

本说明面向个人和团队使用者：在网页中建立知识库、上传资料、发布问答资料并核对回答来源；需要脚本操作时，通过命令行提交、查看和取消任务。RAGAS 评测保留在命令行，不放入前端。

以下以已配置好的本机开发环境 **`graphrag-ragas`** 为例，使用原生 PostgreSQL、Redis、Neo4j，无需 Docker。基础服务和应用依赖已准备；**开始真实建库、问答前，还需填写自己的对话模型和 Embedding 模型配置**。新机器安装、迁移与依赖清单见[开发环境配置](docs/project/development-setup.md)。

第一次使用的顺序是：**启动 → 登录 → 配置模型 → 新建知识库 → 上传并检查解析 → 发布问答资料 → 提问并核对引用**。已有可用知识库后，日常只需启动、登录和提问。

## 1. 启动工作台并登录

### 在开发机上启动

在项目目录执行：

```bash
conda activate graphrag-ragas

# 后台启动本项目的 PostgreSQL、Redis、Neo4j
bash scripts/workbench.sh native start

# 后台启动 API、任务执行器和任务调度器
bash scripts/workbench.sh start

# 在当前终端运行开发前端，保留此终端
bash scripts/workbench.sh frontend
```

`start` 要求已有前端构建。首次运行或更新构建版网页时先执行 `bash scripts/workbench.sh build`。后端代码或模型配置变化后，可用 `bash scripts/workbench.sh restart` 重载应用服务；配置变更推荐复制设置页的 `apply-config --revision ...` 命令，以核对各服务生效版本。

| 地址或端口 | 用途 |
| --- | --- |
| **http://127.0.0.1:3010** | 开发前端，修改前端代码后热更新；日常开发优先打开这里 |
| **http://127.0.0.1:8020** | 后端 API 与构建好的网页；只使用构建版时不必运行 `frontend` |
| 25432 / 26379 | 本项目 PostgreSQL / Redis，由启动器使用 |
| 27687 / 27474 | 本项目 Neo4j Bolt / HTTP；普通问答不需要直接操作数据库 |

确认后台进程状态，可另开终端执行：

```bash
bash scripts/workbench.sh native status
bash scripts/workbench.sh status
```

`native status` 应列出三个数据库进程；`status` 应列出 `api`、`worker-ingestion`、`worker-query`、`worker-ragas`、`dispatch`。进程显示 `running` 说明进程在运行，模型连接是否可用还需按下一节检查。

第一次运行时按开发配置执行 `migrate`、`checkpoints`、创建账号等步骤；不要用模板覆盖已有 `deploy/.env`。

### 从自己的电脑访问服务器

如果项目运行在远程开发机，在自己的电脑上转发端口，将 `SERVER` 替换为开发机地址：

```bash
ssh -L 3010:127.0.0.1:3010 user@SERVER
```

保留连接，在自己电脑的浏览器打开 http://127.0.0.1:3010。开发前端会代理 API 请求，浏览器使用这一条转发即可。VS Code Remote SSH 也可以在“端口”面板转发 3010。使用构建版网页时，改为转发并访问 8020。

### 登录账号

首次登录使用[开发环境配置](docs/project/development-setup.md)中创建的账号。只有系统管理员可以修改模型和连接设置。

团队成员应使用各自账号，创建方式见第 5 节。登录后左侧主要入口是“问答”“知识库”“知识探索”“任务中心”和“管理与设置”。

如果只是看界面，可以单独运行 `bash scripts/workbench.sh preview`。它使用合成演示数据，无需登录，不能真正上传、保存配置或执行问答。`preview` 和 `frontend` 都使用 3010，切换前先在原终端按 `Ctrl+C` 关闭。

## 2. 配置建库和问答所需模型

### 配置哪些能力

系统管理员打开“管理与设置”中的“模型与连接”，填写已获授权使用的服务：

当前项目已预设硅基流动：回答、抽取和图片理解使用 `deepseek-ai/DeepSeek-V4.1-Flash`，向量使用 `BAAI/bge-m3`（1024 维），重排使用 `BAAI/bge-reranker-v2-m3`。模型名和地址无需重新填写，密钥仍留空。在首次使用卡片中输入 SiliconFlow API Key、点击“填入草稿”，再校验和保存即可同步到后台文件。抽取继承回答，其他角色的密钥由该入口一起填写。角色表和参数依据见[当前预设](docs/project/model-providers.md#当前硅基流动预设)。

| 角色 | 用途 | 首次使用需要填写 |
| --- | --- | --- |
| 回答模型 | 生成问答内容 | 服务类型、接口地址、模型名、需要时填写密钥 |
| 抽取模型 | 从资料中抽取知识并生成社区报告 | 可以选择“与回答模型共用”；独立使用时填写完整连接 |
| Embedding 模型 | 将资料与问题转换为检索向量 | 服务类型、接口地址、模型名、密钥及**实际向量维度** |

回答模型不一定能提供 Embedding 能力，二者可以使用不同服务。`openai` 表示兼容协议，不限定供应商；生成接口需兼容 Chat Completions，向量接口需支持 Embeddings。地址保留服务要求的 `/v1` 等前缀，不填写完整的 `/chat/completions` 或 `/embeddings` 路径。

网页配置新模型主机时，如果提示主机未获允许，由本机维护者先执行以下命令，替换为真实主机名；它只登记允许目标，不测试连接：

```bash
bash scripts/workbench.sh manage allow-model-host --host models.example.com
```

也可以在本机编辑私有 `deploy/.env`。下面只展示模型字段，`YOUR_*` 都是需要替换的占位值；保留文件内已有数据库配置：

```dotenv
WORKBENCH_CHAT_PROVIDER=openai
WORKBENCH_CHAT_BASE_URL=https://YOUR_CHAT_HOST/v1
WORKBENCH_CHAT_MODEL=YOUR_CHAT_MODEL
WORKBENCH_CHAT_API_KEY=YOUR_CHAT_KEY

WORKBENCH_EMBEDDING_PROVIDER=openai
WORKBENCH_EMBEDDING_BASE_URL=https://YOUR_EMBEDDING_HOST/v1
WORKBENCH_EMBEDDING_MODEL=YOUR_EMBEDDING_MODEL
WORKBENCH_EMBEDDING_API_KEY=YOUR_EMBEDDING_KEY
WORKBENCH_EMBEDDING_DIMENSIONS=YOUR_ACTUAL_DIMENSION
```

维度必须换成服务实际返回的正整数，不能保留占位值或照抄别的模型。无鉴权服务可以留空密钥。全部 `WORKBENCH_EXTRACTION_*` 字段为空或缺省时复用回答模型；若选择独立抽取服务，需要完整配置该角色。协议差异和高级参数见[模型服务配置](docs/project/model-providers.md)。

### 保存、检查并重载

网页中先点“校验配置”，查看变更，再点“保存配置”。**保存写入文件，不会自动重启 API 或任务执行器。** 在“配置同步”复制绑定当前保存版本的受控重载命令，等待现有任务结束后应用：

```bash
# 检查格式和必填字段，不调用模型
bash scripts/workbench.sh model-check

# 使用页面显示的真实 revision 替换下方占位值
bash scripts/workbench.sh apply-config --revision SAVED_REVISION
```

`configuration_incomplete` 表示配置仍有缺项；`configuration_validated_only` 表示通过配置检查，尚未验证实际连接。原生服务通过受控启动器确认后，网页可显示各服务已生效版本；未确认或手动/容器启动时仍可能未知，不能只凭“已保存”判断生效。

需要小规模连接验证时，可在确认端点和调用预算后单独执行：

```bash
# 会真实调用回答、抽取和 Embedding 服务
bash scripts/workbench.sh model-check --smoke
```

首次建库先用下一节的小文本。`WORKBENCH_BUILD_MAX_MODEL_CALLS` 可限制构建的模型请求次数，模板的 `0` 表示没有该总次数上限；按自己的预算设置正整数，不能把次数上限当作金额上限或完成保证。更换 Embedding 模型或维度后，需要重新构建并发布索引。

## 3. 用一份小资料完成第一次问答

### 新建知识库并上传

下面是虚构的操作练习资料。将其保存为本地 `workspace-demo.md`，不必先准备正式业务文件：

```markdown
# 演示项目资料规范

本文件仅用于练习知识库操作。

青禾项目的周报每周五提交，由项目协调员汇总。
周报应包含本周完成事项、下周安排和需要协助的问题。
资料更新后，维护者需要重新发布问答资料，团队再使用新版内容提问。
```

1. 登录后打开“知识库”，点击“新建知识库”，命名为“操作练习”。
2. 进入该库，点击“上传资料”，选择 `workspace-demo.md`。当前上传控件一次选择一个文件。
3. 等待文档处理完成。点击文档行的“查看”，检查解析结果是否包含上面的正文，并核对原文件来源。
4. 若显示失败或部分解析，先查看文档详情中的任务状态与原因；不要把有缺失的内容当成完整资料。

TXT、Markdown 适合首次操作。项目也支持 CSV、PDF、图片及 DOCX/XLSX/PPTX，但 OCR、渲染工具和视觉能力有额外条件。扫描件可能只有部分解析结果，XLSX 公式只读取保存值、不现场计算。相关配置见[媒体依赖](docs/project/media-environment.md)。

### 发布可用于问答的版本

**文档解析完成后，还不能直接当作已经可问答。** 在知识库的“问答资料”区域，首次点击“准备问答资料”；已经有可用版本时，按钮为“更新问答资料”。这一步会调用已配置的模型，生成索引和图谱等派生资料。

等待后台构建并发布完成，在“发布记录与版本”中确认当前问答使用的版本。可以同时打开“任务中心”查看构建进度。构建失败时查看任务详情，修正原因后重试，不需要因此重复上传同一份原件。

更新过程中，仍有效的旧发布版本可继续使用；新构建失败不会替换它。但删除文档、修改来源版本等操作可能使旧快照失效，不能保证任何旧版本都始终可用。

### 提问并核对来源

1. 打开“问答”，新建对话，选择“操作练习”知识库。
2. 选择“快速”或“自动”，输入：**“青禾项目的周报什么时候提交，需要包含哪些内容？”**
3. 点击“发送”。此时会调用真实模型；等待最终回答。
4. 点击回答中的引用，打开来源阅读器，核对提交时间和周报内容是否确实来自上传的原文。

练习资料提供了这些事实，但不保证任何模型都会正确回答。若回答补充了原文没有的流程，应核对引用，而不是把额外内容当作项目要求。资料中没有答案时，拒答或指出缺少依据也属于需要检查的结果。

## 4. 日常问答、图谱和资料更新

“回答模式”提供三档：“快速 · 适合简单问题”“自动 · 适合日常提问”“深入 · 适合多步梳理”。先用快速或自动；需要跨资料梳理时再尝试深入，并留意更高的调用预算和等待时间。选择深入不意味着答案必然更准确。

回答生成过程中可能先显示草稿，最终结果会替换它。核对时以最终回答及引用为准。回答图谱用于查看该次回答关联的实体、关系和来源；“知识探索”用于查看知识库图谱，不能仅凭图上存在一条关系就认定本次回答有充分依据。

上传新版文档时，进入文档详情选择“上传修订版”，检查新版本解析结果，再更新问答资料。已有回答保留原来的来源版本；新发布的内容不会改写历史回答。需要切换发布版本时，在“发布记录与版本”中选择符合条件的“用于后续问答”。被清理、来源已变化或权限失效的历史版本可能无法再打开。

会话中附加的图片属于该会话，不会自动进入知识库。需要团队长期使用的资料应通过知识库上传，或使用已有的显式导入操作。阅读图片或表格证据时，区分原件、OCR/视觉观察和实际引用的区域、单元格；不要将模型观察当作原文逐字内容。

“停止回答”或任务中心的停止操作会提交取消请求。关闭网页、断开连接或切换页面，只停止查看，不等于取消后台任务。

## 5. 团队账号和知识库权限

由本机维护者创建团队成员账号，替换示例邮箱；密码在终端隐藏输入，至少 12 位：

```bash
bash scripts/workbench.sh manage create-user --email member@example.com
```

知识库管理员进入该库的“成员”，填写已经创建的账号邮箱并分配角色：

| 知识库角色 | 日常职责 |
| --- | --- |
| 阅读者 | 阅读获授权资料，基于可用版本提问和核对来源 |
| 编辑者 | 在阅读权限基础上上传、修订资料，并执行资料构建等写操作 |
| 管理员 | 管理该知识库资料和成员权限 |

**系统设置管理员是另一项权限。** 如果某位成员还需要配置模型或使用服务器 RAGAS 样本入口，再由本机维护者执行：

```bash
bash scripts/workbench.sh manage grant-system-admin --email member@example.com
```

这不会自动授予所有知识库的访问权限。网页和 CLI 都使用同一套账号与权限；查看问答任务、来源时仍会检查当前授权。移除成员或删除来源后，相关历史内容可能变为不可访问。

团队跨机器使用时，各成员可通过自己的 SSH 连接转发网页端口。共享网络部署还需配置 HTTPS、允许来源和安全 Cookie，见[开发环境配置](docs/project/development-setup.md)；本机启动命令不等于已经完成公网部署。

## 6. 在命令行提交和控制任务

网页适合建库、上传和查看来源；CLI 适合脚本化提交、等待和取消任务。CLI 登录不需要复制浏览器 Cookie：

```bash
bash scripts/workbench.sh tasks login --email developer@local.test
bash scripts/workbench.sh tasks kbs
bash scripts/workbench.sh tasks list
```

从 `kbs` 输出复制知识库 ID，把下方占位值换成实际值：

```bash
KB_ID='替换为实际知识库ID'

# 会调用配置的模型；已有资料解析完成后再提交构建
bash scripts/workbench.sh tasks build --kb "$KB_ID"
```

先用返回的任务标识等待构建发布成功，再提交问答；问答同样会调用模型：

```bash
bash scripts/workbench.sh tasks query '周报什么时候提交，需要包含哪些内容？' --kb "$KB_ID"
```

使用返回的任务标识查看、等待或取消；下面各条按需要分别执行：

```bash
TASK_REF='query/替换为实际运行ID'
bash scripts/workbench.sh tasks show "$TASK_REF"
bash scripts/workbench.sh tasks watch "$TASK_REF"
bash scripts/workbench.sh tasks cancel "$TASK_REF"
```

任务标识分为 `query/ID`、`ingestion/ID` 和 `ragas/ID`。上传解析与构建使用 `ingestion/ID`；`tasks list` 会显示可复制的标识。CLI 提交的问答、构建也可以在网页任务中心查看，RAGAS 任务只在 CLI 操作。

`watch` 中按 `Ctrl+C` **只退出等待**，停止任务必须调用 `cancel`。运行中的任务可能先进入“正在停止”，需要等执行器确认；已经发送的模型请求无法撤销，可能仍然计费。清理任务不能取消。

重试失败或取消的构建任务时，`retry` 接收的是原始 Job ID，不带 `ingestion/` 前缀：

```bash
JOB_ID='替换为失败构建任务的原始ID'
bash scripts/workbench.sh tasks retry "$JOB_ID"

# 全局选项放在子命令前
bash scripts/workbench.sh tasks --json list
bash scripts/workbench.sh tasks logout
```

提交问答或 RAGAS 时，CLI 会输出“提交键”。如果响应丢失、不知道是否提交成功，使用原命令加 `--request-key 原提交键`，避免重复创建任务。构建命令没有这个参数，不要套用。

关闭应用进程用的是 `workbench.sh stop`，取消单个任务用的是 `tasks cancel`。二者用途不同，停止进程不会自动把任务标记为取消。完整选项和远程 CLI 配置见[任务指南](docs/project/task-center-guide.md)。

## 7. 接入 RAGAS 评测

评测分为两次独立工作：**先让应用回答问题并保存实际上下文，再让 Judge 模型给这些已保存结果评分。** 两者使用不同配置和预算。应用与 RAGAS 共用 `graphrag-ragas` 环境，无需另建评测环境。

### 准备资料、参考答案并发布

先准备本地数据集，记录真实来源版本，并核对参考答案。以下以已自行下载的 TechQA 文件为例；路径和 `YOUR_COMMIT` 均需替换，输出目录必须是新的：

```bash
python -m scripts.prepare_rag_dataset \
  --dataset techqa --source /absolute/downloads/techqa.json \
  --revision YOUR_COMMIT --output .local-tmp/eval-data/techqa
```

该步骤不调用模型，生成 `documents/`、`corpus.jsonl`、`cases.jsonl` 和 `manifest.json`。在网页建立专用评测知识库，只上传 `documents/` 中的原文，完成解析并发布索引。不要上传参考答案所在的 `cases.jsonl`，也不要只上传某一道题的正确文档。

自己的业务资料也可评测，但需要按准备工具支持的格式提供人工复核的问题和参考答案，不能把模型自答当成金标准。格式、数据适配器和完整准备流程见[数据准备与 RAGAS 评测](docs/project/ragas-evaluation-guide.md)。

### 采集两道题的实际回答

将评测库 ID 填入变量。先生成执行计划，不访问应用或调用模型：

```bash
KB_ID='替换为已发布评测知识库ID'
python -m scripts.run_rag_benchmark \
  --dataset .local-tmp/eval-data/techqa --split dev --limit 2 \
  --strategy H --kb-id "$KB_ID" \
  --output workbench-data/evaluation/techqa-H
```

`H` 是混合检索策略。计划中应包含实际选中的题目；如果数据没有 `dev` 划分，按真实数据选择，不能随意重标。两道题用于熟悉流程，不构成质量结论。

批量采集器使用 `RAG_BENCH_SESSION`，与 `tasks login` 的本地会话文件**不会自动共享**。在浏览器开发者工具的 Cookies 中找到自己登录后的 `graphrag_session` 值，在当前终端隐藏输入：

```bash
read -rsp '输入本机浏览器中自己的 graphrag_session 值: ' RAG_BENCH_SESSION
printf '\n'
export RAG_BENCH_SESSION
```

确认模型和预算后执行；这一步会真正触发应用问答：

```bash
python -m scripts.run_rag_benchmark \
  --dataset .local-tmp/eval-data/techqa --split dev --limit 2 \
  --strategy H --kb-id "$KB_ID" \
  --output workbench-data/evaluation/techqa-H \
  --execute --batch-model-budget 12
```

这里 H 策略每题模型请求上限为 6，2 题对应批次上限 12；这不是费用估算，也不保证回答成功。采集完成后得到 `samples.jsonl`，同时保存运行 ID、实际上下文和结果。若等待超时，按详细指南使用相同参数加 `--resume` 读取原运行，不要通过更换输出目录反复生成。会话过期时更新同一账号的 Cookie。

### 预检查与正式评分

使用系统管理员账号登录任务 CLI，检查样本。`--sample` 填评测根目录下的相对 ID，不填绝对路径：

```bash
bash scripts/workbench.sh tasks login --email developer@local.test
bash scripts/workbench.sh tasks samples

# 样本预检查，不调用 Judge
bash scripts/workbench.sh tasks ragas --sample techqa-H/samples.jsonl
```

根据返回的 `ragas/ID` 用 `tasks watch` 或 `tasks show` 检查结果。若 `samples` 没有列出文件，先检查采集是否完成、格式是否有效，以及文件是否位于 `workbench-data/evaluation/` 下。

正式评分前，在私有 `deploy/.env` 中配置供 API 和 worker 使用的 Judge，并重启应用。以下仍为占位值；免鉴权服务可留空密钥：

```dotenv
RAGAS_JUDGE_BASE_URL=https://YOUR_JUDGE_HOST/v1
RAGAS_JUDGE_MODEL=YOUR_JUDGE_MODEL
RAGAS_JUDGE_API_KEY=YOUR_JUDGE_KEY
```

```bash
bash scripts/workbench.sh restart

# 正式评分，会真实调用 Judge；20 仅为示例请求上限
bash scripts/workbench.sh tasks ragas \
  --sample techqa-H/samples.jsonl --execute --max-calls 20
```

复制新任务标识，按需要查看或取消：

```bash
RAGAS_TASK='ragas/替换为实际评测任务ID'
bash scripts/workbench.sh tasks watch "$RAGAS_TASK"
bash scripts/workbench.sh tasks show "$RAGAS_TASK"
bash scripts/workbench.sh tasks cancel "$RAGAS_TASK"
```

Judge 的 20 次预算与前面应用问答的 12 次预算独立。一道题的多个指标可能调用 Judge 多次，20 次不保证全部指标完成。任务式评分不自动重试中断请求；新的正式评测是新评审，需重新考虑预算，不能把独立评分脚本的 `--resume` 参数加到 `tasks ragas` 上。

查看结果时，同时看指标分数、有效题数、失败与跳过数量。Faithfulness 检查答案是否有上下文支持，Factual Correctness 对照参考答案，Context Precision/Recall 检查送入模型的上下文；它们不能替代人工核查。失败、缺失和未知用量不能当成零分或零费用。逐题文件、指标定义和策略对照见[详细评测指南](docs/project/ragas-evaluation-guide.md)。

## 8. 停止服务与常见问题

### 正常结束开发

如果有希望立即停止的任务，先明确取消并确认状态。然后在前端终端按 `Ctrl+C`，再执行：

```bash
bash scripts/workbench.sh stop
bash scripts/workbench.sh native stop
```

第一条停止 API、worker、dispatcher，第二条停止原生数据库。停止 Worker 可能等待正在执行的任务结束。停止服务会保留数据；不要通过删除业务目录来清理进程。

文档、解析产物和索引主要位于 `workbench-data/enterprise/`，数据库数据位于 `workbench-data/native/`，均在 Conda 环境之外。私有配置位于 `deploy/.env`，设置状态位于 `deploy/.settings-state/`；环境包清单不等于这些数据的备份。备份、回退和清理见[运行手册](docs/project/runbook.md)。

### 先看状态，再看对应日志

```bash
bash scripts/workbench.sh status
bash scripts/workbench.sh logs
bash scripts/workbench.sh native status
bash scripts/workbench.sh native logs
bash scripts/workbench.sh native logs neo4j --follow
```

| 现象 | 下一步 |
| --- | --- |
| `Target database configuration required` | 确认在正确项目中，`deploy/.env` 存在且含本项目数据库连接；缺失时按开发配置恢复，不连接旧项目数据库 |
| 3010 被占用 | 检查是否已有 `preview` 或 `frontend`；使用已有前端，或在对应终端关闭后切换 |
| 能登录，但不能问答 | 检查所选库是否已发布、模型是否配置；解析完成后还需“准备问答资料” |
| `model-check` 返回配置不完整 | 按输出补齐模型地址、名称、实际向量维度；不是重新安装数据库的问题 |
| Embedding 维度不匹配 | 核对服务返回维度和配置；更换模型或维度后重新构建发布 |
| 任务长时间排队 | 检查对应的 `worker-ingestion` / `worker-query`、`dispatch` 和 Redis 状态及日志，保留任务 ID，不反复创建相同任务 |
| 构建失败或部分解析 | 打开文档/任务详情确认失败阶段；先解决解析、依赖或模型错误，再重试对应任务 |
| 设置页或 RAGAS 样本操作返回 403 | 检查系统管理员授权；知识库管理员不自动具备系统设置权限 |
| 设置保存后行为未改变 | 使用设置页的 `apply-config --revision ...`；等待各服务确认，配置校验不代表模型已连接 |
| RAGAS 找不到样本 | 用 `tasks samples` 查看实际 ID，确认采集产物完整并在评测根目录内；不要提交绝对路径 |
| 来源打不开或权限失效 | 检查成员权限、文档是否删除、版本是否清理；历史回答不绕过当前授权 |

排查时记录任务 ID 和脱敏错误信息。需要更深入处理，查[运行手册](docs/project/runbook.md)；当前能力和待验收项分别以 [README](README.md) 和[已知限制](docs/project/known-limitations.md)为准。

## 9. 日常速查

- **开始使用**：激活 `graphrag-ragas` → `native start` → `start` → `frontend`，打开 3010。
- **新增或更新资料**：上传/修订 → 检查解析 → 准备或更新问答资料 → 确认发布 → 提问。
- **修改模型**：校验并保存配置 → `apply-config --revision ...` → 核对各服务版本；更换 Embedding 后重建索引。
- **控制任务**：网页“任务中心”，或 CLI `tasks list/show/watch/cancel`；RAGAS 只用 CLI。
- **结束使用**：前端 `Ctrl+C` → 应用 `stop` → 数据库 `native stop`。

安装与依赖见[开发环境配置](docs/project/development-setup.md)，任务参数见[任务指南](docs/project/task-center-guide.md)，模型协议见[模型服务配置](docs/project/model-providers.md)，评测细节见[RAGAS 指南](docs/project/ragas-evaluation-guide.md)。
