# TraceGraph Workbench · 可追溯技术资料多模态 GraphRAG 工作台

**TraceGraph Workbench** 是一个面向企业技术手册、版本规范、架构图示与参数表的**多模态知识管理与可追溯问答工作台**，基于 [Microsoft GraphRAG v3.3.0](https://github.com/microsoft/graphrag/tree/5faaaf4f5685fa2056fa8c3bf9342cb089f2942f)（保留于 `packages/`）进行工程化扩展。系统打通「**多模态解析建库 → 版本化知识发布 → 权限隔离的图谱与向量混合检索 → LangGraph 有界工具循环 → 逐条来源核验与三栏溯源阅读**」完整闭环，让专业资料的每一条回答都能精确回到原文段落、图像区域、表格单元格及适用边界条件。

> `Python 3.12` · `FastAPI` · `LangGraph` · `LanceDB` · `Neo4j` · `PostgreSQL` · `Redis / Celery` · `React / TypeScript`

[核心痛点与设计目标](#为什么做-tracegraph) · [系统架构与数据流](#系统架构与查询数据流) · [五大核心工程设计](#五大核心工程设计) · [产品界面预览](#产品界面与核心工作流一览) · [代码结构导航](#代码结构与延伸文档) · [快速体验](#快速开始)

![TraceGraph 三栏溯源阅读器：Markdown 回答、相关知识图谱与完整证据组、原文片段同屏联动](docs/portfolio/screenshots/tracegraph-source-reader.png)

*上图为 `TraceGraph 知识空间` 当前前端界面在合成设备手册样例（`PUMP-A`）下的三栏溯源展示：左侧呈现带行内引用的回答，中间展示本次回答检索到的实体关系图谱及完整证据组条件，右侧定位至对应原文区间。*

---

## 为什么做 TraceGraph

在设备运维手册、产品变更说明、研发规范与参数表等专业场景中（例如提问：**“V2.0 的 `PUMP-A` 出现 `E17` 告警应如何处理？有哪些前置条件与参数限制？”**），传统朴素切片 RAG 常在三个环节失效：

1. **长尾专业术语漏召回与多版本规则串味**：型号、故障码、配置项等精确符号容易在纯向量检索中漏召回；同时传统切块常把“适用条件、版本范围、单位与例外条款”切散，导致不同版本规则混淆或断章取义。
2. **跨模态、多跳证据难以一次查全，无约束 Agent 又易失控**：答案往往分散在正文条款、示意图与 CSV/Excel 参数表中，单轮检索难以覆盖；但若放任 Agent 无边界多轮调工具，极易在检索收益归零后仍不断空转，挤占生成与核验预算。
3. **缺少细粒度来源核验与工程隔离边界**：无法追溯到具体页码、图片框选或表格单元格；成员权限变更或资料重新发布时若不做作用域隔离，历史缓存和会话仍可能泄漏已失效内容；长耗时建库任务若与在线问答共用队列，会互相拖垮响应延迟。

TraceGraph Workbench 围绕上述痛点，将核心链路构建在**版本化知识边界、完整证据组选材、有界多模态 Agent 循环**与**异步状态机治理**之上。

---

## 系统架构与查询数据流

```mermaid
flowchart LR
    UI["TraceGraph 知识空间<br/>(Web 工作台 / CLI)"] --> API["FastAPI<br/>账号鉴权 · 知识版本作用域"]
    API --> SQL[("PostgreSQL<br/>业务状态 · Outbox · 预算账本")]
    SQL --> Dispatcher["Outbox 调度器"]
    Dispatcher --> Redis["Redis 三类隔离队列"]
    Redis --> Ingest["入库 Worker ×2"]
    Redis --> Query["问答 Worker ×2"]
    Redis --> Eval["评测 Worker ×1"]
    Ingest --> Index["版本化发布产物<br/>LanceDB · Neo4j · 原文与媒体定位"]
    Query --> Agent["LangGraph agent-v1<br/>5 类工具循环 → 完整证据组 → 生成与逐条核验"]
    Agent --> Index
    Agent --> SQL
```

---

## 五大核心工程设计

### 1. 多模态解析、事实/命题双层表示与紧凑抽取复用

- **多模态解析与原文定位**（[`workbench/ingestion/`](workbench/ingestion/)）：支持 TXT、Markdown、CSV、PDF、图片（PNG/JPEG/WebP）及 Office 文档（DOCX/XLSX/PPTX）解析，保留原件行号区间、PDF 页码坐标框或表格单元格定位；按标题结构与 Token 预算进行父子切块，避免规则上下文断裂。
- **事实与命题双层知识建模**：除常规实体关系图外，构建面向业务规则的**事实（Fact）与命题（Proposition）表示**，将适用条件、版本号、计量单位、极性及例外条款显式绑定到原文区间。
- **紧凑抽取协议与指纹复用**：针对本地/受限算力下长文档抽取耗时高的问题，模型仅输出块编号与短引文锚点，由确定性代码物化实体 ID 与原文区间；支持按文档内容与配置指纹缓存并复用抽取产物，避免重复全量调用模型。

### 2. 权限与版本隔离的混合检索及完整证据组选材

- **多路混合召回与图谱扩展**（[`workbench/retrieval/specialized.py`](workbench/retrieval/specialized.py)、[`workbench/graph/`](workbench/graph/)）：融合 LanceDB Dense 向量检索、BM25 词法检索、RRF 融合与 Rerank 重排，并结合 Neo4j 专业图谱做跨段落线索扩展。
- **版本与权限代次硬隔离**：每次问答锁定当前已发布的知识库 revision 与成员权限 epoch；检索命中与缓存读取前均复核权限与版本，确保草稿态或已撤权资料不可穿透。
- **按完整证据组（Evidence Group）选材**（[`workbench/retrieval/group_selector.py`](workbench/retrieval/group_selector.py)）：上下文构建不再孤立截断单条 Chunk，而是把互相支撑的规则正文、条件、例外与参数表片段**成组选入**有界 `ContextBundle`，防止遗漏关键限制条件。

### 3. 有界多模态 Agentic 工具循环与逐条来源核验

- **5 类受控工具按缺口动态补证**（[`workbench/agent/workflow.py`](workbench/agent/workflow.py)）：基于 LangGraph 编排 `agent-v1` 控制器，按当前证据缺口动态调度 `search_text`、`search_graph`、`read_source`、`read_image`、`query_table`，支持文本、图像与结构化参数表的联合查证（同时保留 `legacy` 模式可显式切换）。
- **SQL 预算账本与早停机制**：执行前通过预算账本预留生成与核验额度，限制模型调用轮次、工具调用次数与单次请求截止时间；当连续轮次无新增有效证据时触发早停，避免无效循环。
- **草稿/终稿分离与逐条核验**：流式生成阶段保存持久草稿，最终发布前对结论与引用逐条核验来源支撑；若存在失配则触发最多一次定向修复或安全拒答。当知识库权限被撤销（HTTP `410`）时，前端即时清理已展示的回答、图谱与原文面板。

### 4. 原子知识版本发布与三队列异步执行治理

- **解析与发布分离、原子版本切换**（[`workbench/ingestion/publication.py`](workbench/ingestion/publication.py)）：文档上传解析与问答索引构建发布显式解耦；新版本构建失败时保留当前正在服务的完整版本，仅在全部向量、图谱与来源映射物化完成后原子切换活动 revision，并支持历史版本切换与过期派生索引清理。
- **PostgreSQL Outbox 与租约栅栏（Lease Fencing）**（[`workbench/workers/routing.py`](workbench/workers/routing.py)）：任务投递基于 SQL 事务 Outbox 与 Worker 租约校验，防止消息重复投递或失效 Worker 在重启后覆盖新任务状态；入库、在线问答、RAGAS 评测通过 Redis 分离至独立容量池，互不阻塞。

### 5. 可持续交互工作台、受控配置同步与回放评测

- **断点恢复与任务中心**（[`web/`](web/)）：问答、建库任务均在服务端持久化状态；用户离开对话页或刷新浏览器后自动恢复正在执行的会话，无需重复提交请求，支持显式请求取消并诚实反馈执行器确认状态。
- **配置保存与服务生效分离**（[`workbench/configuration/activation.py`](workbench/configuration/activation.py)）：管理员设置中心支持对模型密钥脱敏展示、CAS 并发版本校验、变更历史与恢复草稿；界面显式区分“配置文件已保存版本”与“各运行进程实际生效版本”，避免修改配置后误以为服务已热生效。
- **离线回放与策略评测**（[`workbench/evaluation/`](workbench/evaluation/)）：内置基于锁定语料的任务轨迹回放、B0–B4 策略消融及 RAGAS 评测命令行工具，支持在固定数据与预算口径下对比不同检索与核验策略。

---

## 产品界面与核心工作流一览

| 问答与多模态工作空间 | 知识库管理与版本发布 |
| :---: | :---: |
| ![问答工作空间](docs/portfolio/screenshots/tracegraph-chat-workspace.png) | ![知识库与版本发布](docs/portfolio/screenshots/tracegraph-knowledge-hub.png) |
| 支持按知识库版本限定问答范围、上传会话图片附件、切换快速/自动/深入三档预算模式，并在高级面板查看检索与证据诊断。 | 集中管理多格式原件、解析行号预览、成员角色（管理员/编辑者/阅读者）与版本化索引发布记录。 |
| **异步任务中心** | **管理员模型与设置中心** |
| ![任务中心](docs/portfolio/screenshots/tracegraph-task-center.png) | ![管理与设置中心](docs/portfolio/screenshots/tracegraph-settings-center.png) |
| 统一跟踪文档解析、知识图谱抽取与后台问答的执行阶段，支持任务过滤、详情追溯与受控停止。 | 统一配置回答、资料理解（支持共用回答模型）、向量检索、重排与视觉模型，密钥脱敏保存并联动配置同步校验。 |

---

## 代码结构与延伸文档

| 目录 / 文件 | 职责说明 |
| --- | --- |
| [`workbench/`](workbench/) | 应用后端核心：`api/` 鉴权与接口、`ingestion/` 解析切分与原子发布、`retrieval/` 与 `graph/` 混合及图检索、`agent/` LangGraph 工具循环与核验、`workers/` Outbox 调度与三队列路由、`configuration/` 设置校验与同步、`evaluation/` 回放与 RAGAS 评测 |
| [`web/`](web/) | 基于 React / TypeScript / Next.js（vinext）构建的 `TraceGraph 知识空间` 前端与纯前端只读预览模式 |
| [`packages/`](packages/) | 保留并复用的上游 Microsoft GraphRAG v3.3.0 核心库 |
| [`migrations/`](migrations/) | PostgreSQL 数据库 Schema 显式迁移脚本 |
| [`deploy/`](deploy/) | Docker 镜像定义、Compose 编排（演示 / 真实模型 / 热更新开发）与配置模板 |
| [`examples/agent-demo/`](examples/agent-demo/) | 内置可上传的合成设备手册（[`pump-manual.md`](examples/agent-demo/pump-manual.md)）与参数表（[`parameters.csv`](examples/agent-demo/parameters.csv)）及脚本模型桩 |

**延伸文档：**
- [系统架构与逐功能审计地图](docs/project/architecture.md) · [工作台完整操作手册](WORKBENCH.md)
- [模型预设与配置指南](docs/project/model-providers.md) · [RAGAS 评测与对比指南](docs/project/ragas-evaluation-guide.md)
- [原生环境安装](docs/project/development-setup.md) · [当前验证范围](docs/project/validation.md) · [已知限制与待验收边界](docs/project/known-limitations.md)

---

## 快速开始

### 1. Docker 零密钥演示（内置脚本模型）

需要 Git、Docker Engine 与 Compose v2（Windows 可在 WSL 2 的 Linux 目录中运行）。演示模式使用隔离容器与数据卷，包含 PostgreSQL、Redis、Neo4j、后台 Worker 及固定脚本模型，无需配置 API Key：

```bash
git clone https://github.com/MuseCangran/tracegraph-workbench.git
cd tracegraph-workbench
bash scripts/docker.sh --demo init
bash scripts/docker.sh --demo up --build -d --wait
bash scripts/docker.sh --demo exec api python -m workbench.manage create-user --email demo@example.com
bash scripts/docker.sh --demo exec api python -m workbench.manage grant-system-admin --email demo@example.com
```

访问 **http://localhost:8021** 登录后：
1. 新建知识库并上传 [泵机手册](examples/agent-demo/pump-manual.md)，等待状态变为「已解析」；
2. 点击「准备问答资料」等待索引发布，随后点击「使用此知识库提问」；
3. 提问 `What does the PUMP-A error code E17 indicate?`，点击回答中的「来源 1」核对原文。

停止演示：`bash scripts/docker.sh --demo down`。

### 2. 接入真实模型（完整工作台模式）

```bash
bash scripts/docker.sh init
bash scripts/docker.sh up --build -d --wait
bash scripts/docker.sh exec api python -m workbench.manage create-user --email demo@example.com
bash scripts/docker.sh exec api python -m workbench.manage grant-system-admin --email demo@example.com
```

访问 **http://localhost:8020**，在「管理与设置 → 模型与连接」中填写回答、向量等模型的端点与密钥（详见 [模型配置](docs/project/model-providers.md)），保存后按需重载应用容器即可上传 [泵机手册](examples/agent-demo/pump-manual.md) 与 [参数表](examples/agent-demo/parameters.csv) 建库提问：

```bash
# 如需允许自定义模型域名，先执行放行命令
bash scripts/docker.sh exec api python -m workbench.manage allow-model-host --host models.example.com
# 应用保存后的配置
bash scripts/docker.sh up -d --wait --no-deps --force-recreate api worker-ingestion worker-query worker-ragas dispatcher
```

### 3. Docker 开发测试与纯前端预览

```bash
# 启动代码热更新开发环境（前端 http://localhost:3010）
bash scripts/docker.sh init
bash scripts/docker.sh --dev up --build -d --wait
bash scripts/docker.sh --dev exec frontend npm run typecheck
bash scripts/docker.sh --dev exec frontend npm test
bash scripts/docker.sh --dev test -q
bash scripts/docker.sh --dev down

# 仅需 Node.js 22.13+ 即可离线预览前端界面与合成溯源图谱
npm ci --prefix web
bash scripts/workbench.sh preview
```

---

## 上游来源与许可

本项目基于 [Microsoft GraphRAG v3.3.0](https://github.com/microsoft/graphrag/tree/5faaaf4f5685fa2056fa8c3bf9342cb089f2942f) 构建，仓库保留其 [MIT 许可](LICENSE)、[上游文档](docs/upstream/README.md) 及 [前端组件复用来源记录](workbench/frontend-provenance.json)。
