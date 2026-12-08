# 合成开发诊断集

10 个合成文档族、40 个开发问题。只用于开发行为诊断，不是质量评测成绩。
未人工审核、未提供金标准原文跨度；`reference_facts` 和 `gold_source_spans` 明确为 null。
不要把缺失标签按零分或正确计分。真实资料、公开资料和合成资料分开统计。

冻结测试目标为 240 题，当前已完成 0 题。后续从独立文档族准备，禁止将这里的实体替换或问题改写当作独立测试族。

重建命令：`.venv-workbench/bin/python -m scripts.prepare_specialized_diagnostics`。
使用既有 benchmark 前先按 `workbench/evaluation/benchmark.py` 的 dataset schema 做人工标注和转换；不自动伪造参考答案。
