# 模型服务配置

本页维护协议与配置字段；首次配置和服务重载统一见[开发环境](development-setup.md)，不表示当前端点已就绪。

## 当前硅基流动预设

`deploy/.env.example` 按以下角色预设，统一地址为 `https://api.siliconflow.cn/v1`、服务类型为 OpenAI 兼容接口。模板密钥留空。在设置中心填写凭据后，按页面提示校验并应用配置。

| 用途 | 模型 | 设置关系 |
| --- | --- | --- |
| 对话 | `deepseek-ai/DeepSeek-V4.1-Flash` | 回答角色 |
| 图谱抽取、资料理解 | `deepseek-ai/DeepSeek-V4.1-Flash` | 继承回答的模型、参数和密钥 |
| 图片理解 | `deepseek-ai/DeepSeek-V4.1-Flash` | 图片理解角色，使用同一多模态模型 |
| 向量化 | `BAAI/bge-m3` | 1024 维；不发送可变维度参数 |
| 重排 | `BAAI/bge-reranker-v2-m3` | `/rerank` 接口 |

V4.1 Flash 的图像输入能力和模型 ID 已按[硅基流动模型中心](https://www.siliconflow.cn/models)核对；[更新公告](https://docs.siliconflow.cn/docs/release-notes/overview)说明该 ID 当前对应 1017 升级版本。文本/视觉预设关闭思考、单次输出上限 4096 tokens、请求超时 120 秒；下游任务仍有自己的总预算。请求格式依照[对话接口](https://docs.siliconflow.cn/docs/api/chat-completions-post)、[向量接口](https://docs.siliconflow.cn/docs/api/embeddings-post)和[重排接口](https://docs.siliconflow.cn/docs/api/rerank-post)。这些是文档核验与离线协议验证，尚未进行真实推理验证。

管理员在 **管理与设置 → 模型与连接** 可统一填写 SiliconFlow API Key，点击“填入草稿”，再“校验配置”“保存配置”。该操作把同一密钥写入当前硅基流动角色的既有密钥字段，抽取继承回答，无需重复填写；不会改动其他服务商或部署锁定的字段。也可以逐角色填写或直接修改私有 `deploy/.env`。网页轮询读取同一个文件，发现外部修改时合并草稿或提示冲突，密钥永不回显。

保存后到“配置同步”执行页面提供的、绑定当前版本的重载命令。所有服务确认该版本后，后续任务使用新密钥；保存本身不重启服务。没有密钥时显示“待填密钥”，模型请求在本地被拒绝，不发送到硅基流动。`model-check` 同样报告凭据缺失，绝不把格式正确等同于连接成功。摄取视觉仍是显式开关，配置视觉角色不会自动开启对每页的付费视觉处理。

企业 GraphRAG 的建图、问答和向量检索共用 `workbench/models/providers.py`。在私有 `deploy/.env` 中分别配置 `WORKBENCH_CHAT_*`（在线问答）、`WORKBENCH_EXTRACTION_*`（图谱抽取及社区报告）和 `WORKBENCH_EMBEDDING_*`（向量），三者可使用不同模型和服务商。全部 EXTRACTION 配置为空/缺省时兼容复用 CHAT；只要显式配置了抽取角色，其缺项或错误就会报错，不会静默改用对话模型。修改后重启本项目 API、worker、dispatcher。网页“模型与构建状态”显示独立模型角色、服务类型、模型和配置校验状态；密钥不返回浏览器。

三种 provider 均使用 OpenAI 兼容 HTTP 协议：生成调用 `BASE_URL/chat/completions`，向量调用 `BASE_URL/embeddings`。本次未接入 Ollama 原生 `/api/chat` 或 `/api/embed`，也不把只支持 Responses API 的服务视为 Chat Completions 兼容服务。

## 本地 Ollama

以下仅为配置示例，模型需已在自己的 Ollama 服务中准备好，名称与实际安装一致：

```dotenv
WORKBENCH_CHAT_PROVIDER=ollama
WORKBENCH_CHAT_BASE_URL=http://127.0.0.1:11434/v1
WORKBENCH_CHAT_MODEL=qwen2.5:7b
WORKBENCH_CHAT_API_KEY=
WORKBENCH_EMBEDDING_PROVIDER=ollama
WORKBENCH_EMBEDDING_BASE_URL=http://127.0.0.1:11434/v1
WORKBENCH_EMBEDDING_MODEL=nomic-embed-text
WORKBENCH_EMBEDDING_API_KEY=
WORKBENCH_EMBEDDING_DIMENSIONS=768
```

选择 `ollama` 后，留空地址使用 `http://127.0.0.1:11434/v1`；只填主机和端口时自动补 `/v1`。不要填原生 `/api` 或完整 `/chat/completions` 地址。本地无鉴权服务可留空密钥；如有鉴权代理，可填写 Bearer token。向量维度必须与实际模型输出一致，示例值不可套用到其他模型。

## 本地 vLLM

```dotenv
WORKBENCH_CHAT_PROVIDER=vllm
WORKBENCH_CHAT_BASE_URL=http://127.0.0.1:8000/v1
WORKBENCH_CHAT_MODEL=your-served-chat-model
WORKBENCH_CHAT_API_KEY=
WORKBENCH_CHAT_TIMEOUT=120
WORKBENCH_EMBEDDING_PROVIDER=vllm
WORKBENCH_EMBEDDING_BASE_URL=http://127.0.0.1:8001/v1
WORKBENCH_EMBEDDING_MODEL=your-served-embedding-model
WORKBENCH_EMBEDDING_API_KEY=
WORKBENCH_EMBEDDING_DIMENSIONS=1024
```

模型名填写服务端公布的名称或 `--served-model-name`。生成与 embedding 服务通常分别部署，端口可以不同；示例中的 1024 需改成实际维度。`vllm` 的默认地址为 `http://127.0.0.1:8000/v1`；有鉴权时填写对应密钥。

## 任意 OpenAI 兼容服务商或网关

```dotenv
WORKBENCH_CHAT_PROVIDER=openai
WORKBENCH_CHAT_BASE_URL=https://your-provider.example/compatible-mode/v1
WORKBENCH_CHAT_MODEL=your-chat-model
WORKBENCH_CHAT_API_KEY=your-private-key
WORKBENCH_EMBEDDING_PROVIDER=openai
WORKBENCH_EMBEDDING_BASE_URL=https://your-embedding-provider.example/v1
WORKBENCH_EMBEDDING_MODEL=your-embedding-model
WORKBENCH_EMBEDDING_API_KEY=your-private-key
WORKBENCH_EMBEDDING_DIMENSIONS=1024
```

`openai` 表示协议，不限定 OpenAI 公司。必须显式填写地址，完整保留服务商要求的 API 前缀；不会自动补 `/v1`、跳转或切换服务商。无需密钥的兼容端点可以留空密钥。非 OpenAI 协议、仅有生成能力而没有 embeddings 的服务，需要另外选择对应服务，不能靠修改 provider 名称转换协议。

## 服务差异与预算

| 配置后缀 | 默认 | 用途 |
| --- | --- | --- |
| `JSON_MODE` | `json_object` | `prompt` 不发送 `response_format`，追加 JSON 输出指令；下游仍校验结构，失败不会变成成功 |
| `TOKEN_PARAMETER` | `max_tokens` | 可改为 `max_completion_tokens`，适配要求新参数的模型 |
| `TEMPERATURE` | `0` | `omit` 不发送 temperature，否则允许 0–2 |
| `ENABLE_THINKING` | `omit` | 不发送服务商思考开关；支持该字段的服务可设 `true` / `false`，例如硅基流动 |
| `MAX_OUTPUT_TOKENS` | `1200` | 单次生成上限 |
| `MAX_INPUT_BYTES` | `24000` | 输入字节上限 |
| `TIMEOUT` | `40` | 单次 HTTP 超时，1–600 秒；仍受整个问答预算限制 |
| `RATE_LIMIT_RETRIES` | `0` | HTTP 429 明确拒绝后最多重试 0–5 次，按 Retry-After 或 1/2/4…秒退避，单次等待不超过 60 秒且受问答预算约束 |
| `CONNECT_RETRIES` | `1` | 仅连接失败重试 0 或 1 次；响应超时不自动重新生成 |
| `BATCH_SIZE` | `16` | embedding 每批条数，1–64 |
| `DIMENSIONS` | `0` | embedding 必填的实际维度，用于严格校验返回向量 |
| `SEND_DIMENSIONS` | `false` | `true` 才将 `dimensions` 发给服务端，仅用于支持维度选择的模型 |

例如：`WORKBENCH_CHAT_JSON_MODE=prompt`、`WORKBENCH_CHAT_TEMPERATURE=omit`。不支持原生 JSON 模式的模型仍需有可靠的结构化输出能力。没有统一参数能保证所有模型的推理效果，需按具体服务验证。

已有 `.env` 不新增 `PROVIDER` 时仍按 `openai` 运行。默认参数的配置指纹保持不变；改变模型、地址或影响请求的配置会触发已有版本校验。切换 embedding 模型/维度后需要重新构建并发布索引。

可选重排沿用 `WORKBENCH_RERANK_*`，服务须实现 `/rerank` 和 `results[index,relevance_score]` 响应。OpenAI 协议本身不保证重排支持；Ollama provider 明确不支持重排。Vision 已用于 `read_image` 和可选摄取视觉替代，配置独立的 `WORKBENCH_VISION_*` 角色；`WORKBENCH_INGESTION_VISION` 默认关闭。实际 OCR/渲染依赖见[媒体环境](media-environment.md)，真实识别质量仍待验收。

## 容器访问本地模型

在宿主机直接运行工作台时使用 `127.0.0.1`。在应用 Compose 容器中访问宿主机模型时，改用 `http://host.docker.internal:11434/v1` 或相应 vLLM 端口；应用 overlay 已添加 `host-gateway` 映射。模型服务还需监听容器可达的宿主机地址，宿主机 loopback-only 服务无法通过网关访问。容器间服务也可使用对应网络内的服务名。

## 检查

```bash
# 零模型调用：检查格式、必填项和配置范围
bash scripts/workbench.sh model-check

# 显式真实调用：一次 chat、一次抽取模型 JSON 生成、两个短文本 embedding
bash scripts/workbench.sh model-check --smoke
```

格式检查不会探测服务器，也不代表模型已加载或质量通过。HTTP 协议回归测试使用合成响应，不下载模型或访问真实端点。

协议依据：[Ollama OpenAI compatibility](https://docs.ollama.com/api/openai-compatibility)、[vLLM OpenAI-compatible server](https://docs.vllm.ai/en/stable/serving/openai_compatible_server/)。

## 整库处理规模

已取消固定的 200 chunk、20 社区、PDF 100 页、CSV 10000 数据行/200 列/128 KiB 单字段限制。默认 `WORKBENCH_BUILD_MAX_MODEL_CALLS=0` 和 `WORKBENCH_MAX_UPLOAD_BYTES=0`，分别表示构建总调用次数、上传文件大小没有应用上限；显式设置正数可恢复部署限制。前端不再拦截超过 10 MiB 的文件。摄取/构建 Celery 任务不设置总运行时限，问答任务仍保留原有预算。

取消、租约和心跳仍有效；Redis 消息可见性超时是投递机制，SQL 的 claim/租约阻止重复消息并发执行同一任务，不把它当作任务运行期限。模型单请求上下文、chunk 切分长度、问答 top-k/上下文/调用预算仍保留。文件解析和建库目前仍有全量内存数据结构，取消业务硬上限不等于内存、磁盘、服务配额无限。

切分算法及具体边界见 [chunk 切分策略](chunking-strategy.md)。

## 父子块预算

切分现改为 BGE-M3 tokenizer 计数，检索子块 1024 tokens / 8000 bytes，建图父块 3072 tokens / 16000 bytes；前缀和特殊 token 计入预算。可通过 `WORKBENCH_CHUNK_CHILD_TOKENS`、`WORKBENCH_CHUNK_PARENT_TOKENS` 及对应 `_BYTES` 调整。分词器可用本地 `WORKBENCH_CHUNK_TOKENIZER_PATH` 替换；换服务商不自动改变 tokenizer。详见 [chunk 切分策略](chunking-strategy.md)。已有文档须先 `manage rechunk --kb-id ...` 再重建索引。
