# Phase 1 Scope

## 实施状态说明（2026-09-04）

当前仓库是 **Phase 1 四工具只读 development MVP**：Provider-neutral Runtime、真实 OpenAI Responses 开发适配器、PostgreSQL/Alembic、FastAPI Chat，以及 `search_products`、`get_product_detail`、`get_order`、`get_order_status` 均已落地。商品查询限定当前租户与上架状态；订单查询限定当前租户和客户，详情读取历史快照。测试夹具中的订单 `10086` 和商品仅用于可丢弃的端到端数据库，新的本地数据库不会自动带有该数据。

开发入口使用静态 tenant/customer 身份以支持本地演示；这不构成生产认证。liveness/readiness 也不证明 Schema 已升级、供应商连通性或模型额度。生产认证、持久状态与写操作可靠性仍在范围外。

## 目标

构建一个可离线确定性测试、可选接入真实模型、通过 PostgreSQL 查询真实电商数据的单请求 Agent Loop。

“单请求”表示一次 HTTP 请求内可以经历多次 Model 和 Tool 步骤，但不同 HTTP 请求之间没有持久化会话历史、Checkpoint 或 Resume。

## 范围内

### 业务查询

- 搜索商品；
- 查询商品详情；
- 查询当前客户自己的订单；
- 查询当前客户自己的订单与物流状态。

### Tool

- `search_products`；
- `get_product_detail`；
- `get_order`；
- `get_order_status`。

### Runtime

- Provider-neutral ModelProvider；
- ScriptedModelProvider；
- 一个真实模型 Adapter；
- 内存 AgentRunState；
- 最大步骤和最大 Tool 调用数；
- 请求总时限、模型时限和 Tool 时限；
- Observation 回填；
- 重复只读 Tool Call 检测；
- 取消和标准错误。

### 数据与工程

- PostgreSQL；
- SQLAlchemy Async Query Repository；
- Alembic；
- FastAPI；
- Pydantic v2；
- 结构化日志与关联 ID；
- Unit、Integration 和 Failure Tests；
- Docker 和 CI。

## 范围外

- 创建订单、取消订单和退款；
- 支付与库存修改；
- Redis、Queue、Worker、Lease；
- Execution Ledger、Outbox、UNKNOWN、Reconciliation；
- 持久化 Thread、Message、Run、Step 和 Tool Invocation；
- Checkpoint、Resume 和跨请求 Memory；
- Workflow 和 Human Approval；
- RAG、Embedding、Vector Store 和 Reranking；
- 多 Agent；
- 多模型自动 Router/Fallback；
- 生产 JWT/OIDC、API Gateway 和 Kubernetes。

## Phase 1 完成声明边界

四个只读 Tool 已组成受控只读电商 Agent 闭环，并具备资源归属过滤、Provider-neutral 模型接口、PostgreSQL 查询端口和确定性测试。商品搜索使用有界 offset 分页；订单明细有 50 项展示上限并显式标记截断。这些限制及工具参数见 `docs/READ_ONLY_TOOLS.md`。

完成后仍不能声称系统具备可靠退款、后台故障恢复、跨请求记忆、分布式幂等或生产身份系统。
