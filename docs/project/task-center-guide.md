# 任务与服务操作指南

在 `graphrag-specialized` 项目根目录执行命令。网页和 API 默认共用 **http://127.0.0.1:8020**；开发热更新前端是 **3010**。

只想先看界面，直接 `bash scripts/workbench.sh preview`，访问 3010，无需 Docker、数据库或登录。需要实际建库和问答时，按[开发环境配置说明](development-setup.md)准备依赖和模型，再使用以下完整服务命令。

## 个人或团队使用

1. 登录网页，在“知识库”创建按主题、项目或团队划分的知识库。
2. 上传资料并检查解析状态；点击“更新问答资料”构建并发布可检索版本。
3. 团队共享时，在知识库“成员”中添加已有账号，分配阅读者、编辑者或管理员权限。
4. 在“问答”选择资料范围并提问，查看回答引用和来源图谱。
5. 在“任务中心”查看构建与问答的进度、结果，按需停止任务。

账号由管理员通过 `manage create-user` 创建；团队成员不等同于系统配置管理员。模型连接在“管理与设置”配置。解析成功后仍需完成索引发布，才能用于问答。命令行与网页使用同一套账号和知识库权限；RAGAS 在命令行对已保存的回答进行独立评测。

## 服务前提

按[开发环境配置](development-setup.md)完成本项目原生依赖、迁移、账号、构建和后台启动。应用启动器管理 API、worker、dispatcher；原生服务另行管理。停止 Worker 可能等待任务结束，尽快结束任务应先显式取消；关闭 CLI `watch` 或浏览器不等于取消。配置和前端更新的重载步骤也统一见开发配置。

## 命令行操作任务

CLI 通过同一 HTTP API 操作网页中的任务，使用相同账号权限。密码隐藏输入，会话保存在本项目 `.local-tmp/task-cli/session.json`，权限 0600；不需要复制浏览器 Cookie。

```bash
bash scripts/workbench.sh tasks login --email your-name@example.com
bash scripts/workbench.sh tasks kbs
bash scripts/workbench.sh tasks list

# 问答和构建会使用配置的模型
bash scripts/workbench.sh tasks query '请总结这份资料' --kb KB_ID
bash scripts/workbench.sh tasks build --kb KB_ID

bash scripts/workbench.sh tasks show query/RUN_ID
bash scripts/workbench.sh tasks watch query/RUN_ID
bash scripts/workbench.sh tasks cancel query/RUN_ID
bash scripts/workbench.sh tasks retry FAILED_JOB_ID
bash scripts/workbench.sh tasks logout
```

任务标识是 `query/ID`、`ingestion/ID` 或 `ragas/ID`，`list` 会直接显示可复制的标识。RAGAS 评测只通过命令行操作，不在前端任务中心展示。`watch` 的 Ctrl+C **只退出等待**；停止任务要显式调用 `cancel`。取消运行中的任务后可能先显示“正在停止”，待执行器确认后变为终态。清理任务不能取消。

需要机器可读输出时使用 `tasks --json list`；`--json watch ...` 每行输出一个 JSON 对象。更换地址使用 `tasks --url https://your-host --session-file /private/session.json login`，后续命令保持相同选项。远程登录只允许 HTTPS；本机 HTTP 可用。全局选项放在子命令前。

提交问答或 RAGAS 时会输出“提交键”。若网络中断导致不知道提交是否成功，重复原命令并加 `--request-key 原提交键`，避免重复创建；不要为了重试响应而换新键。

## RAGAS 评测

在 [RAGAS 数据准备流程](ragas-evaluation-guide.md) 中采集实际回答，得到 `samples.jsonl`。将采集输出放在本项目 `workbench-data/evaluation/` 下，例如 `workbench-data/evaluation/techqa-H/samples.jsonl`。系统管理员可查看样本目录；普通用户仍能管理自己的问答和有权限的构建任务。

首次由本机维护者给已有账号授予系统管理权限：`bash scripts/workbench.sh manage grant-system-admin --email your-name@example.com`。这与单个知识库的成员管理员权限分开。

```bash
bash scripts/workbench.sh tasks samples

# 默认预检查：不调用裁判模型
bash scripts/workbench.sh tasks ragas --sample techqa-H/samples.jsonl
bash scripts/workbench.sh tasks watch ragas/TASK_ID
```

正式评分使用项目已登记的 `graphrag-ragas` 环境，并在 API/worker 的环境中设置 `RAGAS_JUDGE_BASE_URL`、`RAGAS_JUDGE_MODEL`、可选 `RAGAS_JUDGE_API_KEY`。可写入本项目私有 `deploy/.env`，修改后重启服务。

```bash
# 以下命令会真正调用裁判模型；20 是示例调用上限
bash scripts/workbench.sh tasks ragas --sample techqa-H/samples.jsonl --execute --max-calls 20
bash scripts/workbench.sh tasks show ragas/TASK_ID
bash scripts/workbench.sh tasks cancel ragas/TASK_ID
```

预算是 HTTP 调用次数上限，不是费用或保证完成题数。结果显示各指标有效数和失败/跳过情况。停止后已发出的请求可能已经计费，已保存的检查点保留。新的正式评测是新的评审，不自动复用上一次预算或重试中断任务。

当前注册 Conda 环境使 `WORKBENCH_RAGAS_PYTHON` 与应用 Python 相同，无需另建 RAGAS venv；显式覆盖仍有效。无注册环境时的 standalone fallback 才使用 `.local-tmp/ragas-venv/bin/python`；`WORKBENCH_EVALUATION_ROOT` 可指定评测样本根目录。容器部署需为 API/worker 提供一致的解释器路径和共享评测目录，不能仅凭本机安装推断容器已就绪。worker 只读挂载管理员授权文件，以便执行时复核权限。

## 网页入口

登录后左侧打开“任务中心”：查看问答和资料构建任务，按类型/状态筛选，打开详情或停止任务。创建入口链接到已有业务页面；命令行提交的问答、构建任务也会在此显示，刷新页面不会丢失任务。RAGAS 的样本检查、正式执行和结果查看均保留在命令行。
