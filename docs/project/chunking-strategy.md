# 当前 chunk 切分策略

更新：2026-11-11。企业知识库主链路使用 `structure-tokens-parent-child-v1`：结构优先、token 预算、父子分层。上游 GraphRAG CLI 的独立配置不受此改动影响。

## 当前默认值

| 用途 | token 上限 | UTF-8 字节上限 |
| --- | ---: | ---: |
| 子块：向量和 BM25 检索 | 1024 | 8000 |
| 父块：图谱抽取、回答上下文回填 | 3072 | 16000 |

两项约束同时生效，包含检索标题前缀；token 计数还包含分词器的特殊 token。这些是上限，不强行填满，不限制整库 chunk 数量。默认没有常规滑动窗口 overlap，长表格可重复真实表头。

使用当前 embedding 模型 **BAAI/bge-m3 的真实 tokenizer**，固定 revision `5617a9f61b028005a4858fdac845db406aefb181`。分词器压缩文件随代码保存，首次载入校验 SHA-256，运行和离线测试均不需要网络，也不加载模型权重。出处、哈希及上游 MIT 许可在 `workbench/ingestion/assets/`。这些 token 数不代表 DeepSeek/Qwen 的计费 token 数。

`deploy/.env` 可调整：

```dotenv
WORKBENCH_CHUNK_CHILD_TOKENS=1024
WORKBENCH_CHUNK_PARENT_TOKENS=3072
WORKBENCH_CHUNK_CHILD_BYTES=8000
WORKBENCH_CHUNK_PARENT_BYTES=16000
# 更换 embedding 分词器时，可提供本地 Hugging Face tokenizer.json 或 .json.gz：
# WORKBENCH_CHUNK_TOKENIZER_PATH=/absolute/path/tokenizer.json
```

改参数后需重启工作进程并重新解析、构建索引。分词器内容哈希、预算和算法版本都会写进内容版本指纹。切换模型服务商不自动猜测其 tokenizer；当前默认固定为 BGE-M3，可显式替换本地 tokenizer 文件。

## 边界与不同文档

- TXT/Markdown 先解析标题、段落、代码和表格。新标题开始新的分组，不跨标题路径拼接。相邻普通段落可合并；代码和表格独立处理。
- 先生成父块，再在父块内生成子块。超长结构块优先在预算窗口后半段的换行、句末标点、空白处切分；最后才按 Unicode 字符切开。所有正文字符都有来源跨度，不丢弃超长单行。
- 普通代码块整体保留；超长代码优先按行切，单行过长也允许拆开。当前没有 AST/函数级解析。
- Markdown 表格使用现有 `|` 启发式识别。正常表头在续块中重复，并引用真实原文；超长行及表头允许拆分，以避免整份资料失败。极宽表格的拆分结果不保证是可独立渲染的完整 Markdown 表格。
- CSV 仍按数据行解析，保留表头、单元格和行号，再按上述预算处理。原生文字 PDF 保留页码和 bbox；读取顺序仍需核验。扫描 PDF 仍需配置 OCR，切分器不会补造文字。
- 标题路径仅作为检索前缀，最多 64 tokens / 512 bytes（小预算时进一步缩小）；完整标题和原文始终保存在结构块中。

## 检索、建图和引用

- 仅子块进入向量库和 BM25；父块用于图谱抽取。社区报告消费抽取出的图，并非直接再次切全文。
- 短父块只有一个子块时复用同一条记录，避免重复存储和重复抽取。多子块父块单独保存，子块通过 `parent_id` 关联。
- 回答默认启用“父段落回填”：先检索、可选重排子块，再尝试加入完整父块。父块放不下时保留命中的子块；能放下时去除其重复子块。前端可关闭此开关做对照测试。
- 两层均保存 `source_spans`，引用只能从数据库原文重建；父块同样受知识库权限、索引版本、内容版本和来源校验约束。检索诊断保留原始子块，并区分父块回填、是否进入上下文和最终引用。
- 在线问答沿用已有上下文预算（当前 `utf8_bytes_upper_bound` 保守估计）和请求字节限制，没有把 BGE token 数当成所有生成模型的实际 token 数。1024/3072 是离线切分预算。

## 现有文档升级

数据库迁移 `a82d136f90bd` 为旧 chunk 补默认 `leaf` 角色，保留全部旧 ID。仅升级代码或重新建索引不会重切已解析文档。

```bash
bash scripts/workbench.sh migrate
# 无模型调用；重读原件并追加内容版本。知识库有排队/执行中任务时拒绝执行。
bash scripts/workbench.sh manage rechunk --kb-id <知识库ID>
# 随后在界面重新构建索引；这一步使用已配置的模型服务。
```

重新切分会增加知识库 generation，使下一次构建生成新快照；旧内容和历史引用保留。无需修改或覆盖测试资料包。

代码入口：`workbench/ingestion/chunking.py`、`content.py`、`publication.py` 和 `workbench/retrieval/context.py`。`build_chunks(..., limit=字符数)` 仅保留显式调用的旧字符切分兼容接口；生产默认和数据预检均使用新策略。

## 本次离线资料预检

| 资料 | 文档 | 问题 | 检索子块 | 抽取块 | 最大 embedding bytes | 最大抽取提示词 bytes |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| TeleQuAD | 536 | 100 | 644 | 545 | 4669 | 19688 |
| MultiHop | 609 | 100 | 2009 | 784 | 4753 | 20387 |
| TechQA | 1000 | 100 | 1940 | 1124 | 5085 | 20472 |

原文和上传文本均通过解析、来源重建、token/字节预算检查。预检无模型调用，不包含真实抽取准确率、社区报告大小或供应商端可用性验证。完整报告保存在本机 `.local-tmp/dataset-preflight-20261111/parent-child-1024-3072.json`。
