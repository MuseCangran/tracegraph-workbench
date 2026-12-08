# 合成 RAG 开发样例

真实数据集由用户自行下载。四类本地适配器、应用运行采集、Ragas 评分与对照命令见[本地数据与 Ragas 使用说明](../../docs/project/ragas-evaluation-guide-2026-11-09.md)；候选选择见[数据集清单](../../docs/project/rag-dataset-catalog-2026-11-09.md)。本目录以下合成样例仍仅用于开发检查。

`dataset_manifest.json` 固定 12 份资料的 SHA256，`cases.jsonl` 包含 15 道开发功能题。资料由 `create_fixtures.py` 生成，CC0-1.0，ACME 产品/组织/故障均为虚构，不能用于真实设备操作。

题目覆盖术语、依赖链、版本、条件、代码、CSV、原生 PDF、追问和无答案。当前案例 `human_reviewed=false`、未评分；没有留出集，也没有模型效果数字。模型验收前不能把预置参考内容展示成模型回答。

在知识管理页上传 `corpus/` 的文件，解析后可打开原文位置。真实 chat/embedding 配置完成后再构建发布索引，在证据问答中运行案例；选择“加入待标注题集”，核对每个必要事实的原文集合后复评。历史复评读取原运行；策略比较创建新运行，固定原语料/模型/预算。OCR/VLM 题尚未激活。

内部 BM25 检查不调用模型、不发布完整索引：

```bash
bash scripts/workbench.sh lexical-preview --email your-name@example.com --kb-id <知识库ID> --query E100
```

生成或核对样例：`.venv-workbench/bin/python examples/rag-evaluation/create_fixtures.py`。本轮浏览器只上传了其中 MD/CSV/PDF 三份资料验证解析；没有运行全部 15 道真实问答。
