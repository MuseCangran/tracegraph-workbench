# 开发 TraceGraph Workbench

环境、安装、启动、离线测试、类型检查和构建统一维护在[开发环境配置](docs/project/development-setup.md)。逐功能审计从[架构](docs/project/architecture.md)进入，检查结果写入[验证记录](docs/project/validation.md)，未解决的产品或验收边界集中更新[已知限制](docs/project/known-limitations.md)。

业务改动主要位于 `workbench/`、`web/`、`scripts/` 与 `deploy/`。上游 GraphRAG 包位于 `packages/`；不要将旧领域后端或其他项目私有资料引入本分支。开发时使用独立的环境和数据目录。

文档按责任更新，避免新增另一个“最新状态”报告：

| 信息 | 维护位置 |
| --- | --- |
| 当前能力与实现状态 | [README](README.md) |
| 环境、安装、启动、测试与构建命令 | [development-setup](docs/project/development-setup.md) |
| 日常产品使用 | [WORKBENCH](WORKBENCH.md)、[任务指南](docs/project/task-center-guide.md) |
| 代码职责、合同和逐项审计入口 | [architecture](docs/project/architecture.md) |
| 运维、故障诊断、回退与清理 | [runbook](docs/project/runbook.md) |
| 未实现项、技术边界与待验收项 | [known-limitations](docs/project/known-limitations.md) |
| 当前改动的检查范围、结果与限制 | [validation](docs/project/validation.md) |

新增功能应更新对应职责文件及适当测试。区分离线替身、真实组件、服务集成和模型效果；测试通过不能替代另一层验收。迁移必须显式执行，禁止以 API 启动自动建表替代；当前迁移头由 `alembic heads` 查询，不在多个文档硬编码。

上游库的 `uv`/`poe`、Azurite、发布与版本规则保留在[上游开发参考](docs/upstream/DEVELOPING.md)。它们不替代本分支工作台的 Conda/native 与专用离线验证路径；上游历史 Python 要求也不覆盖当前 `pyproject.toml` 的约束。
