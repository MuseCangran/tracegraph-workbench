# 发布副本验证

`bash scripts/workbench.sh portfolio-check` 校验合成问答样例，`bash scripts/workbench.sh offline-test -q` 运行本地业务测试。迁移可以用 `.venv-workbench/bin/python -m scripts.check_workbench_migrations` 离线检查。前端可用 npm 运行类型检查、测试和构建。

`bash scripts/workbench.sh preview` 提供合成浏览预览，展示页面、演示回答和引用。真实资料摄取、模型问答、故障恢复及生产容量各自需要独立验收，相关范围见 [已知限制](known-limitations.md)。

发布副本在全新 Python 3.12 和 Node 22 依赖环境中通过了 1,099 项后端离线测试、71 项前端测试、TypeScript 检查和前端构建。合成样例校验覆盖 3 份资料和 10 道题，迁移离线检查编译了 90 条 DDL。HTTP 检查确认只读预览可返回合成会话和引用。

Docker 开发容器通过了 1,099 项后端离线测试、71 项前端测试和类型检查，并从宿主机代码改动触发了 FastAPI 重载。无密钥演示在实跑的 PostgreSQL、Redis、Neo4j 与应用容器中验证了手册摄取、版本发布、流式问答与引用回查。演示模型在容器网络内返回固定样例。
