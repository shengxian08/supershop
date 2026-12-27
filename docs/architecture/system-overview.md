# System Overview

2026-10-04 的 shopping、merchant_ops、aftersales 任务扩展、受控 MCP、协作实验和隔离 kind 交付见 [Agent 深化架构与契约](../agent-deepening/README.md)。本页保留原有架构基线；真实模型质量、资金渠道和生产高可用仍分别验收。

## 当前实现状态（staging candidate + interactive demo）

当前仓库保留 development 和 Phase 2A production 入口，在已有 JWT/JWKS、PostgreSQL Session/Run/完成轮次、安全 metrics/tracing 上增加 Phase 2B 独立浏览器 Demo。当前验收证据与最终分类以 `docs/PHASE_2B_FINAL_AUDIT.md` 为准；不宣称 production-ready，远端 CI 不以本地结果替代。

## Phase 2B Demo path

`entrypoints.demo:create_app` → `bootstrap.create_demo_app` 在 development/demo 环境组合 StaticActorResolver、真实 PostgreSQL SessionStore、PersistentAgentChatService 和相同 Runtime/四工具。生产环境拒绝所有 Demo 配置；production factory 不挂载 `/demo/config`、`/` 或 Demo assets。配置、Engine、Provider 与遥测在 lifespan 内创建/清理，播种与迁移由外部显式命令完成。

React/TypeScript/Vite 静态文件由 Demo 同源提供，浏览器只发送 message/session_id/client_request_id，不提供身份。deterministic 仅替换模型决策，真实查询 Observation 形成最终答案；openai 显式复用 Responses Adapter，缺少服务端配置拒绝启动，不降级。

当前作品集 `portfolio-demo` 入口另注册 `portfolio_buy_now`，且只允许固定合成顾客身份执行。该工具接收商品 ID 和数量，服务端独立核对商品、库存、现价与上限；单品订单、库存预留、幂等收据和合成支付任务同事务提交，不修改购物车。现有支付 worker 通过 `processing → paid` 完成模拟付款。购买工具成功后 Runtime 直接结束运行，前端凭结构化 `portfolio_purchase` 跳转订单并轮询服务器终态；若订单已提交但 Run 失败，页面先按原请求查询该 Run 的购买回执，再决定是否允许重试。普通入口不注册此工具，商家身份调用被拒绝。此 Demo 不构成真实支付授权方案。

新增 `GET /agent/sessions` 使用 `(last_activity_at, id)` 倒序游标；`GET /agent/sessions/{id}/turns` 按会话版本正序返回成功提交的完整消息对。每页 limit 1–50，游标最长 256 字符，轮次页文本预算 128 KiB。所有读取在 SQL 中约束 tenant/customer/subject，并有事务/语句超时。原 Session 最近十轮上下文与 runs 正序 offset 合同保持兼容。前端 Run 信息只展示安全字段，内部使用已有 client_request_id 匹配当次请求，避免失败后展示旧成功记录。

## Production path

`entrypoints.production:create_app` calls `bootstrap.create_production_app`. The factory requires production environment, database, OpenAI and OIDC configuration; it rejects development static identity values. FastAPI lifespan owns the Engine, model client, JWKS client/verifier, readiness probe, persistent store, telemetry, and optional OTLP client/exporter. Bootstrap is the only concrete-composition location.

Production chat creates a short database transaction for session/run preparation, releases its connection while the model runs, and writes only a completed user/assistant pair on success. At startup it interrupts expired runs in a bounded batch; no automatic migration, scheduler, or arbitrary step resumption exists.

基础查询工具包括 `search_products`、`get_product_detail`、`get_order`、`get_order_status`；生产组合按配置增加购物车查询及购物车、商品、图片和发货提案工具。业务写入由提案确认的 HTTP 命令或独立业务服务执行，配有持久幂等回执和后台 worker。作品集入口另注入顾客单品购买工具，普通入口不注入。当前仍不提供模型中间步骤 checkpoint 或任意步骤恢复；真实供应商及生产环境端到端验收尚未完成。

## 设计目标

本系统采用模块化单体作为第一种部署形态，以清晰的应用边界隔离 Agent 控制逻辑、电商业务逻辑和基础设施。代码边界先于分布式部署边界；只有出现独立扩缩容、团队所有权或可用性需求时，才评估拆分微服务。

## 依赖方向

允许的主依赖链是：

> API → AgentChatService → AgentRuntime → ModelProvider / ToolExecutor → Tool Adapter → 业务应用服务 → Repository Port → SQLAlchemy Adapter → PostgreSQL

Bootstrap 是组合根，可以了解所有具体实现并负责对象生命周期。其他模块不能通过全局单例自行创建数据库连接、模型客户端或业务服务。

开发路径使用 `AgentChatService`；生产路径使用 `PersistentAgentChatService` 先通过 SessionStore 预约 Run，再进入相同 Runtime/Tool/业务查询链，最后短事务提交终态。`ScriptedModelProvider` 支持离线单元测试；OpenAI Responses adapter 在开发和生产组合中均可使用，E2E 仅模拟其远端 HTTP。

## 分层职责

### API

负责 HTTP Schema、Bearer/开发身份适配、请求上下文、中间件和错误映射。API 不包含订单规则，也不直接调用模型 SDK、Tool Handler 或 Repository。聊天请求接受 `message` 和可选 `session_id`、`client_request_id`；后两者仅在配置持久服务时启用。客户端不能指定可信身份。开发 `StaticActorResolver` 不是认证，并且在 production 入口被拒绝。

### Agent Application

Application 把 HTTP 无关的 ActorContext 和用户消息交给 Runtime，再转换结果。持久服务依赖 SessionStore Port，负责完整 Actor 所有权、只读请求重放、历史映射、成功文本清理、失败/取消终态；不直接依赖数据库 SDK。

### Agent Runtime

负责当前 Run 的 State、Context、模型调用、Tool 调度、Observation 回填、步骤限制、超时和终止。Runtime 不理解订单号、商品价格、租户 SQL 或退款规则。它接受可选有界完成历史，当前 Run 的推理 continuation 和工具协议仍只在内存中；不会自行读写 Session、保存隐藏推理或从任意步骤恢复。

### Tool Boundary

Registry 是服务器端白名单；Executor 负责参数校验、执行上下文和超时；Adapter 把 Tool 参数转换为业务查询请求，并把业务结果转换为安全 Observation。Tool 不直接访问 SQLAlchemy。

### Business Modules

Catalog 和 Ordering 提供面向用例的 Query Service、不可变 Read Model 和 Repository Port。Catalog 负责租户内上架商品搜索与详情，Ordering 负责客户订单详情和物流查询；`commerce` 中的应用服务另处理商品管理、购买、支付、履约与售后写入。`order_items` 保存下单时的 SKU、名称、数量和单价快照，没有指向当前 Catalog 的外键或查询依赖。

商品搜索采用 PostgreSQL 字面子串匹配和稳定的 sku/id 排序，有界 offset 分页不代表全文检索。订单总额读取持久化快照，不从目录或当前展示的明细重算；旧订单未知金额保留 null。具体返回上限及分页规则见 `docs/READ_ONLY_TOOLS.md`。

### Infrastructure

基础设施层实现 PostgreSQL Query Repository 和具体 Model Provider Adapter。ORM Model 和供应商 SDK 类型不能泄漏到上层接口。

## 禁止的依赖

- Agent Runtime → Catalog/Ordering Repository；
- Agent Runtime → SQLAlchemy；
- Tool Adapter → SQLAlchemy Session 或 ORM Model；
- Query Service → FastAPI HTTPException；
- Query Service → 模型 SDK；
- Repository → API Schema；
- Repository → 完整 ActorContext；
- Ordering → 当前 Catalog 数据来重建历史订单；
- import-time 数据库连接或模型客户端初始化。

## 身份和授权

身份来自服务器端 Actor Provider，不来自模型参数。Tool 参数不能包含可信的 `tenant_id`、`customer_id`、角色或管理员标记。订单查询把明确的租户 ID、客户 ID 和公开订单号传给 Repository，并在同一个 SQL 查询中完成范围过滤。

## 数据库生命周期

Async Engine 和 Connection Pool 由应用生命周期共享。Phase 1 的每个只读 Repository 方法创建短生命周期 Session，映射为与 ORM 解耦的 Read Model 后立即释放 Session。模型等待期间不能持有数据库事务。

持久 SessionStore 用短事务预约 Run、读取完成历史和提交终态；业务查询和提案工具使用各自的服务边界。确认命令及 Demo 单品购买由仓储在独立事务中提交业务状态、幂等回执和待处理作业；Agent 等待模型期间不占用数据库事务。

## 运行与可观测性边界

FastAPI lifespan 拥有 Async Engine/连接池、ReadinessProbe、应用依赖图，以及入口创建的 HTTP client。生产入口另拥有独立 JWKS client、验证器、Telemetry 和可选 OTLP client；资源逆序关闭，启动失败和取消也必须清理。Repository 内部临时创建 Session，返回不可变 Read Model 后释放；模型调用期间不持有数据库事务或连接。

`/health/live` 只证明进程能响应，`/health/ready` 只通过一次有时限的数据库 `SELECT 1` 判断可达性。ready 不验证 Alembic migration、OpenAI 连通性或模型许可。

日志仅使用允许字段。`trace_id`、`run_id`、服务器生成的 `tool_execution_id`、步骤数、耗时与受控错误码可关联一次执行；模型协议的原始 `tool_call_id` 不会写入日志。消息正文、Tool payload、连接串、密钥、原始异常和 traceback 均不应进入项目日志。

## 部署结论

Compose 提供独立 development/production profile，端口绑定回环地址；生产入口仅接受服务端验证的 JWT 身份，开发入口保留静态身份。确定性 E2E 使用真实 PostgreSQL，仅替换模型/JWKS HTTP 和 OTLP exporter。健康检查不能证明真实模型/OIDC可用性；所有阶段验收通过后的最高结论为 staging candidate。
