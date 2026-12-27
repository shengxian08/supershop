# 本地运行、MCP 与 kind 演练

依赖采用锁定版本与带 hash 的导出文件，Python 3.14.3、官方 MCP SDK 2.3.0；本次 kind 0.33.0、kubectl 1.36.1、节点镜像与数据库镜像摘要见版本清单。只使用本任务独立 kubeconfig 与带所有权标签的 namespace，不修改全局 current-context。

```powershell
uv sync --locked --extra dev --group build
Push-Location frontend
npm ci
npm test -- --maxWorkers=2
npm run build
Pop-Location
.venv/Scripts/python.exe -m pytest -q --tb=short
.venv/Scripts/python.exe -m ruff check src tests
.venv/Scripts/python.exe -m mypy src tests
.venv/Scripts/python.exe scripts/dependency_lock.py check --uv .venv/Scripts/uv.exe
```

kind 部署入口接受显式工具路径和 kubeconfig。先核对本机 `18202` 端口空闲，创建新的隔离环境；已有 kubeconfig 会被保留，create 不覆盖。verify 校验确切 context/cluster 名、HTTPS loopback API server 与 namespace 的 `agent-deepening.owner=20261003`。

```powershell
$taskKubeconfig = '<任务专用kubeconfig绝对路径>'
$taskKind = '<kind 0.33.0绝对路径>'
$taskKubectl = '<kubectl绝对路径>'
.venv/Scripts/python.exe scripts/kind_environment.py create --kubeconfig $taskKubeconfig --kind $taskKind --kubectl $taskKubectl
docker build --target portfolio-demo -t agent-deepening-commerce:20261004-v11 .
.venv/Scripts/python.exe scripts/kind_environment.py load --kubeconfig $taskKubeconfig --kind $taskKind --kubectl $taskKubectl --image agent-deepening-commerce:20261004-v11
.venv/Scripts/python.exe scripts/kind_environment.py deploy --kubeconfig $taskKubeconfig --kubectl $taskKubectl --image agent-deepening-commerce:20261004-v11
```

清单部署 PostgreSQL、API 两副本、Agent Worker 两副本、业务 Worker 一副本。仅 API 暴露 loopback NodePort；数据库和 Worker 没有对外入口。资源、启动/存活/就绪探针、非 root、只读根目录与无 ServiceAccount token 已配置。探针带既有允许的 Host，数据库就绪与进程存活不等同于每个 Worker 持续推进任务；当前仍需要队列/租约监控核查。

数据与图片使用 owned node 上的 hostPath；它们不是生产持久卷或跨节点容灾。公开测试 Secret 是清单中明确标记的合成凭据，部署不得用于真实用户或资金。部署脚本按镜像名生成迁移 Job，已失败的同名 Job 需要先查 owned 日志，脚本不自动重置。

打开 `http://127.0.0.1:18202`，选择合成顾客或商家身份。三个任务演示分别使用：

1. 顾客 shopping：`多条件选购：数码，预算500元人民币，比较候选`。
2. 商家 merchant_ops：选择合成商品并要求准备内容草稿，查看两个子任务和独立商品修改提案。
3. 顾客 aftersales：`售后申请订单 <尚无售后申请的合成订单号>：商品损坏`，阅读政策与订单事实后独立确认申请；已有申请由既有业务规则拒绝重复。

该作品集入口采用 `portfolio-deterministic`，证明链路和守卫，不证明真实模型理解能力。固定前缀只是可重复演示适配器，实际 Runtime 的模型接口仍支持经过配置的提供器。

```powershell
.venv/Scripts/python.exe scripts/agent_protocol_demo.py
.venv/Scripts/python.exe scripts/agent_browser_demo.py
.venv/Scripts/python.exe scripts/kind_drills.py --kubeconfig $taskKubeconfig --kubectl $taskKubectl
.venv/Scripts/python.exe scripts/agent_evaluation.py
.venv/Scripts/python.exe scripts/agent_evaluation.py --export-jobs artifacts/agent-deepening/evaluation/jobs.jsonl
```

浏览器脚本可在额外安装 `playwright==1.62.0`、配置 Chromium 的工具环境执行。HTTP 协议脚本通过现有专用合成购买入口创建新测试订单，验证三模式、MCP、错误摘要拒绝、提交后响应丢失的原提案回执恢复和已有售后申请的拒绝；历史记录不重置，外部资金为模拟。浏览器验证商品卡片、重连、售后历史和商家草稿；独立确认按钮另由 UI 单测和真实 HTTP 流程覆盖。

演练依次进行滚动发布与回滚、Worker 3→1→2 扩缩容、持久领取后硬中断 Pod、同一请求重放，以及 `pg_dump -Fc` 恢复到另一个随机数据库。恢复不覆盖源数据库；当前证据对照产品、运行、政策和提案数量并保存 dump hash，目标仍在同一 PostgreSQL 实例，不能当作生产灾备演练。

原始日志与截图在 `artifacts/agent-deepening/`，精选证据在 `docs/agent-deepening/evidence/`。演练不读取真实 secrets、不调用真实模型、支付、外部联系或生产数据。
