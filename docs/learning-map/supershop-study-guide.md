# Supershop 项目学习指南

> 源码核对日期：2026-11-07。这不是生产验收报告。

- [交互思维导图](<supershop-learning-map.html>)：浏览器打开，展开/聚焦/搜索节点，并标记学习进度。
- [高清总览图](<supershop-overview.png>)：快速复习八个专题。
- [可编辑 FreeMind 导图](<supershop-learning-map.mm>)：供支持此格式的软件导入；兼容性取决于软件版本。

## 怎么用这份导图

第一遍只看总览与第 1–3 步；第二遍读推荐、提案和购买闭环；第三遍用测试理解并发与恢复。不要试图第一天读完所有文件。每个节点都附“自测问题”，能用自己的话回答再标记为已学会。

交互版完全离线，无 CDN、外部字体和业务 API 调用。双击打开即可；源代码链接在文件仍位于项目内时有效，显示行号供编辑器定位，浏览器未必支持源码行跳转。学习标记只保存在浏览器本地；禁用存储时仅在本次打开期间有效。

## 一页总览

```mermaid
mindmap
  root((Supershop 电商 Agent))
    01 认识项目与启动
      业务目标与能力边界
      技术栈与基础知识
      模块化单体与依赖方向
      入口、依赖装配与生命周期
      独立 Demo 启动链
      默认配置与可选能力
    02 前端页面与状态
      入口与商城工作区
      发送与会话状态机
      请求、轮询与刷新恢复
      讨论对象与请求快照
      正文、结果卡与当前订单
      购买草稿与明确确认
    03 HTTP 契约与身份
      请求 Schema 与路由
      可信 Actor 与拥有关系
      会话、Origin、CSRF 与 Host
      依赖注入与错误边界
      健康检查不等于验收
    04 Agent 执行内核
      持久受理与请求指纹
      Worker 领取与执行终态
      有界模型—工具循环
      可替换的模型协议
      工具白名单与独立授权
      任务意图与事实核查
      展示快照与引用记忆
    05 电商业务闭环
      商品、筛选、比较与报价
      购物车提案 → 明确确认
      购物车结算与库存预占
      Demo 单品购买例外
      支付 Worker 与终态核对
      发货、运单与收货
      售后、取消与退款
    06 数据与可靠性
      四类标识与三类历史
      短事务、锁与原子提交
      金额与库存不变量
      幂等、重放与未知结果
      当前事实与历史快照
      数据库迁移与约束
    07 测试、交付与进阶
      单元测试：正常与拒绝路径
      真实 PostgreSQL 集成测试
      浏览器与模型质量验收
      CI、锁文件与容器交付
      日志、源码探索与实时核查
      选修：MCP 与协作实验
    08 七步学习路线
      第 1 步：画出系统全貌
      第 2 步：跟通一条消息
      第 3 步：读懂 Agent 循环
      第 4 步：解释推荐与追问
      第 5 步：做透一个提案闭环
      第 6 步：购买、付款与恢复
      第 7 步：用测试证明理解
```

## 配合项目已有的源码探索学习

项目还提供两种独立学习界面：[CODE_ATLAS.md:21](<../../docs/CODE_ATLAS.md#L21>)说明不执行任何业务的教学回放；[CODE_ATLAS_LIVE.md:24](<../../docs/CODE_ATLAS_LIVE.md#L24>)说明提交真实请求、观察实际函数事件的实时模式。先用离线导图理解全貌，再按文档逐步进入回放或实时观察。

**注意：实时模式会执行真实 Agent 请求，使用真实模型时可能收费，也可能产生合成业务写入。本次只核对源码，没有启动服务、读取密钥或替你发送请求。**

## 三条必须讲清的主链

### 1. 一条消息如何得到答案

```text
App / useWorkspace.send
  → api.query: POST /agent/requests
  → submit_request: 解析 Actor + Schema 校验
  → PersistentAgentChatService.submit: 输入、指纹、Run 入库
  → Worker.work_once / claim_next: 短事务领取，写 claim_token
  → AgentRuntime.run / _run_loop
      → ModelProvider → ToolExecutor → Adapter → 业务服务 → Repository → PostgreSQL
      ← Observation；必要时受限纠正；形成答案 + Presentation
  → _finish: 持久终态 / 成功完整轮次
前端同时 GET 状态；成功后 GET /result → 正文 + ResultCards
```

关键区分：API 受理不是完成；读取状态不重启模型；商城聊天使用 HTTP 轮询；独立实时学习页另有执行事件 SSE，不是逐 Token 文本输出。模型等待不占用领取事务。
源码入口：[useWorkspace.ts:298](<../../frontend/src/hooks/useWorkspace.ts#L298>) → [client.ts:80](<../../frontend/src/api/client.ts#L80>) → [sessions.py:153](<../../src/ecommerce_agent/api/routes/sessions.py#L153>) → [persistent.py:189](<../../src/ecommerce_agent/agent/application/persistent.py#L189>) → [runtime.py:460](<../../src/ecommerce_agent/agent/runtime/runtime.py#L460>)。

### 2. 购物车提案如何安全写入

```text
模型/页面准备提案
  → 保存 owner + 来源 Run + 旧事实/版本 + digest + 期限
  → UI 核对并点击独立 confirm 按钮
  → 服务端重查权限 / digest / 商品事实 / 购物车版本 / 到期时间
      ├─ 变化或过期：stale / expired，不覆盖当前数据
      └─ 一致：同一事务修改绝对数量 + cart receipt + proposal.applied
  → GET 原提案 / 购物车恢复结果；没有 Worker、下单、预占或支付
```

源码入口：[routes/cart_proposals.py:138](<../../src/ecommerce_agent/api/routes/cart_proposals.py#L138>) → [commerce/cart_proposals.py:95](<../../src/ecommerce_agent/commerce/cart_proposals.py#L95>) → [database/cart_proposals.py:239](<../../src/ecommerce_agent/infrastructure/database/cart_proposals.py#L239>)。

### 3. Demo 购买怎样达到已付款

```text
点击购买卡片 → 只填草稿 → 用户发送
  → 持久 Agent 请求 → 读取当前商品 → portfolio_buy_now
  → 服务端复核固定顾客 / 购买意图 / 活跃 Run / 现价库存 / 数量金额上限
  → 一个事务：新单品订单 + 库存 reserve + 合成支付任务 + 幂等回执
  → 返回 pending_payment（不是 paid；不动原购物车）
  → 支付 Worker：claim → provider create/query → 核对金额/币种/流水
  → 一个事务：paid + 库存 consume + 订单更新
  → 前端读取匹配订单，才显示付款成功

未知结果：先读原 request/result；若可能已购买，再查 purchase-outcome
  → 找到原订单则打开它；查不到或核查失败时不能盲目再买
```

源码入口：[App.tsx:353](<../../frontend/src/App.tsx#L353>) → [buy_now.py:330](<../../src/ecommerce_agent/portfolio/buy_now.py#L330>) → [payment_service.py:30](<../../src/ecommerce_agent/commerce/payment_service.py#L30>) → [payments.py:323](<../../src/ecommerce_agent/infrastructure/database/payments.py#L323>) → [PaymentProgressDialog.tsx:7](<../../frontend/src/commerce/PaymentProgressDialog.tsx#L7>)。

**两个容易遗漏的例外：**

1. Portfolio 普通购物车 checkout 也通过 hook 原子安排模拟支付；并非只有 buy_now 才自动模拟付款。通用 checkout 的默认 hook 不这样做。见 [portfolio/purchasing.py:109](<../../src/ecommerce_agent/portfolio/purchasing.py#L109>)。
2. 普通整单售后通常人工审核，但当前发货前取消规则允许已付未发货订单自动排全额退款；它是通用实现，不只用于 Demo。退款排队不等于到账。见 [aftersales.py:551](<../../src/ecommerce_agent/infrastructure/database/aftersales.py#L551>)。

## 学习完成标准与练习顺序

| 步骤 | 重点 | 必须留下的产出 |
| --- | --- | --- |
| 1 | 全貌与边界 | 五层依赖图 + 真实/模拟清单 |
| 2 | 页面到结果 | 标注三个 ID 的请求时序图 |
| 3 | Agent 内核 | 模型—工具循环 + 停止条件 |
| 4 | 推荐与追问 | 有序指代 + 3 条未知事实反例 |
| 5 | 购物车提案 | 正常/stale/expired/重放状态图 |
| 6 | 下单与支付 | 订单/支付/库存/Run 的四线状态图 |
| 7 | 证据与复述 | 一个故障复盘 + 3 分钟项目讲解 |

## 完整节点手册

### 01 认识项目与启动

先知道它解决什么问题、怎样分层、从哪里运行。

- 顾客端做选购、订单和售后；商家端做商品管理、发货和审核。
- 当前重点是单商家自营 Demo；数据模型仍保留租户隔离。
- 不要按目录字母顺序阅读，也不要从庞大的事实校验文件第一行开始。

**自测：** 为什么先选模块化单体，而不是拆成多个微服务？

**代码入口：** [README.md:1](<../../README.md#L1>)；[START_HERE.md:39](<../../START_HERE.md#L39>)。

#### 业务目标与能力边界

这是受控业务 Agent，不是只包一层模型调用的聊天框。

- 覆盖商品 → 购物车 → 订单 → 支付 → 履约 → 售后。
- 模型查询和准备方案；真实身份、价格、库存、权限及资金终态由服务端控制。
- Demo 支付、退款和外部物流为合成/模拟；不能据此宣称真实商户接入或 production-ready。

**自测：** 哪些环节是真实本地工程链路，哪些外部渠道是模拟？

**代码入口：** [README.md:145](<../../README.md#L145>)；[portfolio/app.py:225](<../../src/ecommerce_agent/portfolio/app.py#L225>)。

#### 技术栈与基础知识

用现有依赖理解实现，不套用项目里不存在的框架。

- 前端：React 19、TypeScript 6、Vite 8；状态主要由 hooks 与 Context 管理。
- 后端：Python 3.12–3.14、FastAPI、Pydantic 2、asyncio。
- 持久层：SQLAlchemy 2 async + asyncpg、PostgreSQL 16、Alembic；Node 要求 >=24.13 且 <25。
- 先补齐 HTTP/JSON、Promise/async-await、React state、SQL事务与索引这些前置知识。

**自测：** async/await 与数据库事务分别解决什么问题？

**代码入口：** [pyproject.toml:10](<../../pyproject.toml#L10>)；[package.json:6](<../../frontend/package.json#L6>)；[compose.portfolio-demo.yaml:1](<../../compose.portfolio-demo.yaml#L1>)。

#### 模块化单体与依赖方向

API、应用编排、Runtime、工具、业务服务、仓储各有职责。

- 主方向：API → 应用服务 → Runtime → Tool Adapter → 业务服务 → Repository → PostgreSQL。
- 组合根可以知道具体实现；Runtime 不应直接操作 SQLAlchemy。
- modules/catalog 与 modules/ordering 侧重查询端口/读模型；commerce 承载更多交易应用能力。

**自测：** 如果新增一种模型提供器，应改组合根/适配器还是订单规则？

**代码入口：** [system-overview.md:29](<../../docs/architecture/system-overview.md#L29>)；[bootstrap.py:595](<../../src/ecommerce_agent/bootstrap.py#L595>)。

#### 入口、依赖装配与生命周期

先从 Portfolio ASGI factory 走到组合根，再观察 lifespan。

- create_app → create_portfolio_demo_app → create_http_app。
- lifespan 创建数据库、模型客户端、服务和 Worker，退出时逆序清理。
- runtime_role 可区分 all / api / agent-worker / business-worker，但这不自动等于微服务架构。

**自测：** 谁负责创建资源和启动 Worker？为何不能 import 时连接数据库？

**代码入口：** [create_app:12](<../../src/ecommerce_agent/entrypoints/portfolio_demo.py#L12>)；[create_portfolio_demo_app:71](<../../src/ecommerce_agent/portfolio/app.py#L71>)；[Worker 生命周期:272](<../../src/ecommerce_agent/portfolio/app.py#L272>)。

#### 独立 Demo 启动链

Compose 先准备数据库，再迁移、播种，最后启动应用。

- 依赖顺序：PostgreSQL healthy → Alembic upgrade → seed → portfolio-app。
- 默认宿主端口只绑定 127.0.0.1；脚本默认 8002，也接受 -Port。
- 不要为了阅读源码启动或清理已有实例；先识别本目录已有运行配置和数据。
- 已有运行配置的端口不能随意改；脚本会检测冲突并拒绝。

**自测：** 迁移和播种在启动链的哪一步？端口绑定为何是回环地址？

**代码入口：** [compose.portfolio-demo.yaml:21](<../../compose.portfolio-demo.yaml#L21>)；[start_portfolio_demo.ps1:1](<../../scripts/start_portfolio_demo.ps1#L1>)。

#### 默认配置与可选能力

源码存在、开关启用、端到端验收，是三个不同层次。

- 默认模型 deterministic；专用服务端配置可改用 DeepSeek Flash，可能产生费用。
- 切换真实模型不会把合成支付、退款或身份变成真实渠道。
- shopping_dialogue_v2 默认关闭；merchant_strategy 默认 single；MCP 默认关闭。
- 早期文档与历史迁移仅作背景；实际能力以当前源码和启用配置为准。

**自测：** 为什么看到推荐校验或 MCP 的源码，还不能说默认实例正在使用它？

**代码入口：** [compose.portfolio-demo.yaml:65](<../../compose.portfolio-demo.yaml#L65>)；[settings.py:239](<../../src/ecommerce_agent/core/settings.py#L239>)；[portfolio/app.py:71](<../../src/ecommerce_agent/portfolio/app.py#L71>)。

### 02 前端页面与状态

学习用户动作怎样形成请求，以及页面如何恢复可信结果。

- 当前主链是 api.query，而不是兼容的 api.chat。
- 浏览页面、显式选择、填入购买草稿、真正提交，是不同动作。

**自测：** 前端保存哪些交互状态，服务端保存哪些权威状态？

**代码入口：** [App.tsx:336](<../../frontend/src/App.tsx#L336>)；[useWorkspace.ts:298](<../../frontend/src/hooks/useWorkspace.ts#L298>)。

#### 入口与商城工作区

入口先区分学习页与业务页，再由业务入口选择 App 或 CommerceApp。

- main.tsx 将 /learn、/demo/learn 分流到独立学习入口，其余进入 application.tsx。
- application.tsx 中 /app、/demo/app 进入 CommerceApp，其余进入 App；商城嵌入同一个聊天 App。
- 学习入口按 mode=live 区分真实链路与教学回放；不要将两者当作相同执行。
- CommerceApp 处理登录、角色业务页和身份变化；前端显隐不替代服务端授权。

**自测：** 学习入口、业务入口和共享聊天组件分别在哪一层决定？

**代码入口：** [src/main.tsx:1](<../../frontend/src/main.tsx#L1>)；[application.tsx:7](<../../frontend/src/application.tsx#L7>)；[learning/main.tsx:5](<../../frontend/src/learning/main.tsx#L5>)；[Workspace:133](<../../frontend/src/commerce/CommerceApp.tsx#L133>)。

#### 发送与会话状态机

useWorkspace 管理 sessions、turns、runs、pending 和 retry。

- send 冻结本次输入和界面上下文，生成或保留 client_request_id。
- 同步 ref 锁、AbortController 与 selectionVersion 处理连点和迟到响应。
- 未知结果重用原请求身份；已明确 failed/interrupted 后的重试才按逻辑换新 ID。

**自测：** 如何防止旧会话的迟到响应覆盖刚切换的新会话？

**代码入口：** [useWorkspace.send:298](<../../frontend/src/hooks/useWorkspace.ts#L298>)；[useWorkspace.test.ts:140](<../../frontend/src/hooks/useWorkspace.test.ts#L140>)。

#### 请求、轮询与刷新恢复

POST 受理一次，GET 观察状态，成功后 GET 完整结果。

- POST /agent/requests → GET /agent/requests/{id} → GET /result。
- 前端轮询观察窗口与后端执行截止时间不同；观察超时不等于服务端失败。
- 刷新可用 URL 中的原 request/purchase 标识与 /input 恢复观察。
- 完成状态和完整结果不是同一份数据；需读取 result 或对应持久 turn。

**自测：** 为什么网络断开后不能直接重新 POST 一条购买请求？

**代码入口：** [createApiClient.query:80](<../../frontend/src/api/client.ts#L80>)；[watchRequest:14](<../../frontend/src/api/requestProgress.ts#L14>)；[recover:184](<../../frontend/src/hooks/useWorkspace.ts#L184>)。

#### 讨论对象与请求快照

当前普通页面只发送显式选择，不自动附带整个页面候选。

- UiContextProvider.publish 对普通页面只保留 selection；snapshot 复制并冻结对象。
- 发送后消费本轮选择；重试不应误清用户后来新增的选择。
- 工作流继续请求可显式构造候选；不能把普通页面规则泛化为所有请求。
- 界面对象 ID 是指代线索，不是权限凭证。

**自测：** “第二款”应绑定上次已展示的有序结果，还是一次新搜索的第二行？

**代码入口：** [publish / snapshot:58](<../../frontend/src/context/UiContext.tsx#L58>)；[工作流继续上下文:287](<../../frontend/src/App.tsx#L287>)；[UiContext.test.tsx:9](<../../frontend/src/context/UiContext.test.tsx#L9>)。

#### 正文、结果卡与当前订单

Presentation 是结构化显示契约，而非从自然语言里猜商品。

- ResultCards 按 blocks.kind 渲染商品、报价、购物车、订单、物流与任务。
- 推荐正文和商品卡应来自同一份核查后的有序结果。
- 历史展示快照与当前订单只读同步分开；当前订单事实可以更新历史卡片的状态展示。

**自测：** 为什么不能把助手说的“付款成功”直接变成绿色成功状态？

**代码入口：** [ResultCards:112](<../../frontend/src/components/ResultCards.tsx#L112>)；[presentation/models.py:1](<../../src/ecommerce_agent/presentation/models.py#L1>)；[task_models.py:1](<../../src/ecommerce_agent/presentation/task_models.py#L1>)。

#### 购买草稿与明确确认

点击快捷购买先填消息；发送后才提交 Agent 购买请求。

- preparePurchase / buyFromCard 填草稿，startPurchase 才发送。
- 付款弹窗按匹配的服务端订单及无错误/取消等条件显示成功，不能靠模型文字。
- 购物车提案使用独立核对与确认按钮；聊天中的“确认”不直接应用提案。
- 当前成功弹窗不定时自动跳订单；用户显式点击查看。

**自测：** 购买草稿、修改购物车、创建订单和已付款分别在哪一步发生？

**代码入口：** [preparePurchase / startPurchase:353](<../../frontend/src/App.tsx#L353>)；[PaymentProgressDialog.tsx:7](<../../frontend/src/commerce/PaymentProgressDialog.tsx#L7>)；[CartProposals.tsx:157](<../../frontend/src/commerce/CartProposals.tsx#L157>)；[CheckoutDialog.tsx:67](<../../frontend/src/commerce/CheckoutDialog.tsx#L67>)。

### 03 HTTP 契约与身份

API 是输入与权限边界，不是业务规则的堆放处。

- Pydantic 校验不可信输入；可信 Actor 由服务端解析。
- 依赖注入连接已装配服务；错误映射避免泄露内部异常。

**自测：** 请求里的商品 ID 与服务端 Actor 有什么信任差别？

**代码入口：** [api/app.py:50](<../../src/ecommerce_agent/api/app.py#L50>)；[sessions.py:153](<../../src/ecommerce_agent/api/routes/sessions.py#L153>)。

#### 请求 Schema 与路由

读取 DurableChatRequest 和 submit_request 的输入/输出。

- 消息、session_id、client_request_id、任务/回答模式及 UI 上下文属于请求数据。
- 当前持久请求运行中返回 202；读原请求不触发新模型执行。
- 按 schema → route → service 顺序看，避免将 HTTP 细节扩散到业务服务。

**自测：** 为什么重用请求号却修改内容应当冲突，而不是执行新动作？

**代码入口：** [agent_chat.py:1](<../../src/ecommerce_agent/api/schemas/agent_chat.py#L1>)；[submit_request:153](<../../src/ecommerce_agent/api/routes/sessions.py#L153>)；[request_result:249](<../../src/ecommerce_agent/api/routes/sessions.py#L249>)。

#### 可信 Actor 与拥有关系

身份不是由浏览器或模型自己声明的 tenant/customer/subject。

- PortfolioActorResolver 从已验证的会话取得 Actor，并拒绝 Authorization 头混用。
- 私有会话、请求、订单和提案持续按 tenant/customer/subject 约束。
- UUID 不可猜不等于已授权，digest 匹配也不等于拥有资源。

**自测：** 拿到另一个用户的订单 UUID，为什么仍必须读取失败？

**代码入口：** [PortfolioActorResolver:188](<../../src/ecommerce_agent/portfolio/identity.py#L188>)；[actor.py:1](<../../src/ecommerce_agent/security/actor.py#L1>)；[session_store.py:965](<../../src/ecommerce_agent/infrastructure/database/session_store.py#L965>)。

#### 会话、Origin、CSRF 与 Host

本地 Demo 也必须防跨站请求和身份混淆。

- Portfolio 会话有签名、期限与持久注册状态。
- 写请求验证 Origin 与 CSRF；应用入口限制 Host 与回环地址。
- 生产入口使用独立身份配置；不能把固定合成角色当真实认证方案。

**自测：** 为什么有 Cookie 还要校验 CSRF 和 Origin？

**代码入口：** [verify_write:169](<../../src/ecommerce_agent/portfolio/identity.py#L169>)；[resolve:192](<../../src/ecommerce_agent/portfolio/identity.py#L192>)；[web.py:1](<../../src/ecommerce_agent/portfolio/web.py#L1>)。

#### 依赖注入与错误边界

组合根造对象，API 通过依赖获得服务并映射受控错误。

- create_http_app 安装业务路由、Trace 中间件、大小限制和异常清理。
- 业务服务返回业务错误，不把数据库/模型的原始异常暴露给浏览器。
- 模型超时、鉴权失败、冲突和存储不可用是不同故障类别。

**自测：** 出现一次 409 冲突时，应先找 API Schema 还是业务幂等约束？

**代码入口：** [create_http_app:50](<../../src/ecommerce_agent/api/app.py#L50>)；[dependencies.py:1](<../../src/ecommerce_agent/api/dependencies.py#L1>)；[error_mapping.py:1](<../../src/ecommerce_agent/api/error_mapping.py#L1>)。

#### 健康检查不等于验收

live、ready、实际业务闭环分别验证不同事情。

- live 检查存活；当前 PostgresReadinessProbe 运行有时限的 SELECT 1。
- 仅 ready 成功不能证明迁移版本、模型 API、身份提供器或支付渠道已通过验收。
- Compose 中迁移任务成功是另一层启动条件，不要与 ready 混淆。

**自测：** 为什么一个 ready=200 的应用仍可能无法完成购物？

**代码入口：** [_check_operation:47](<../../src/ecommerce_agent/infrastructure/database/readiness.py#L47>)；[compose.portfolio-demo.yaml:29](<../../compose.portfolio-demo.yaml#L29>)。

### 04 Agent 执行内核

把模型决策限制在可解释、可授权、可停止的运行里。

- 持久服务负责受理/领取/终态；Runtime 负责当前模型和工具循环。
- 不要把 Agent 的运行成功等同于订单已付款。

**自测：** 如果模型不停调用工具，哪些代码负责终止它？

**代码入口：** [persistent.py:136](<../../src/ecommerce_agent/agent/application/persistent.py#L136>)；[runtime.py:273](<../../src/ecommerce_agent/agent/runtime/runtime.py#L273>)。

#### 持久受理与请求指纹

submit 保存输入、指纹和 Run，而不是在 API 请求中直接等完整执行。

- 请求指纹纳入消息、会话及提供的模式/上下文等字段。
- 同一身份下同 ID 同内容重放原记录；改变内容不应复用旧 ID。
- 成功轮次、展示快照和运行状态由服务端保存。

**自测：** 幂等为什么不能只靠前端 disable 按钮？

**代码入口：** [_request_fingerprint:71](<../../src/ecommerce_agent/agent/application/persistent.py#L71>)；[submit:136](<../../src/ecommerce_agent/agent/application/persistent.py#L136>)。

#### Worker 领取与执行终态

从持久请求中有界领取任务，执行后写回终态。

- work_once → claim_next → _controlled_execute → _execute → _finish。
- 领取用 SKIP LOCKED 与 claim_token；已领取任务不会被另一轮重新领取续跑。
- 模型等待发生在领取事务之外；取消、截止时间和终态写回受控。

**自测：** Worker 丢失后，为什么不能随意从最后一个工具调用重跑？

**代码入口：** [work_once:189](<../../src/ecommerce_agent/agent/application/persistent.py#L189>)；[claim_next:911](<../../src/ecommerce_agent/infrastructure/database/session_store.py#L911>)；[_finish:665](<../../src/ecommerce_agent/agent/application/persistent.py#L665>)。

#### 有界模型—工具循环

AgentRuntime.run 建状态，再由 _run_loop 调模型、工具和核查器。

- 模型返回 ModelToolCall 或 ModelAnswer，而不是天然可信的业务命令。
- 工具结果以 Observation 回填下一轮上下文。
- 总步骤、工具次数、时间、输入/输出与 Token 预算限制无限循环。

**自测：** 模型给出一个答案后，为什么还可能进入纠正轮？

**代码入口：** [AgentRuntime.run:273](<../../src/ecommerce_agent/agent/runtime/runtime.py#L273>)；[_run_loop:460](<../../src/ecommerce_agent/agent/runtime/runtime.py#L460>)。

##### 上下文与短期运行状态

ContextBuilder 用当前输入、完成历史、引用和工具观察构建模型请求。

- 运行内的工具协议/continuation 与持久完成历史不是同一类状态。
- 保存可见完整轮次，不承诺保存隐藏推理或从任意 Token 继续。

**自测：** Session 历史、Run 状态和 ModelContinuation 有何不同？

**代码入口：** [context.py:1](<../../src/ecommerce_agent/agent/runtime/context.py#L1>)；[state.py:1](<../../src/ecommerce_agent/agent/runtime/state.py#L1>)；[contracts.py:84](<../../src/ecommerce_agent/agent/models/contracts.py#L84>)。

##### 预算、超时与取消

程序在外部调用前预留和检查资源预算。

- 区分模型调用超时、整个 Run 超时和前端观察超时。
- 服务端取消是持久控制动作；浏览器停止观察不是业务回滚。

**自测：** 取消发生在订单事务已提交之后，能否认为订单不存在？

**代码入口：** [budget.py:8](<../../src/ecommerce_agent/agent/runtime/budget.py#L8>)；[_controlled_execute:422](<../../src/ecommerce_agent/agent/application/persistent.py#L422>)；[test_execution_control.py:13](<../../tests/agent/application/test_execution_control.py#L13>)。

#### 可替换的模型协议

ModelProvider.generate 把运行时与具体模型 HTTP 协议分开。

- 统一的 ModelRequest / ModelAnswer / ModelToolCall 契约。
- 默认 PortfolioDemoProvider 用确定性计划；DeepSeek 通过 Responses 适配器接入。
- 提供器切换不改变工具授权和业务事务。

**自测：** 单元测试怎样不联网也能复现一段模型—工具对话？

**代码入口：** [ModelProvider:170](<../../src/ecommerce_agent/agent/models/contracts.py#L170>)；[provider.py:1](<../../src/ecommerce_agent/portfolio/provider.py#L1>)；[portfolio/app.py:184](<../../src/ecommerce_agent/portfolio/app.py#L184>)。

#### 工具白名单与独立授权

模型提出工具调用，不等于获准执行。

- Registry 只注册服务端允许的工具，拒绝重复注册。
- Executor 核对任务、角色、当前操作意图、参数、超时和结果大小。
- Adapter 调用业务端口，不直接绕开业务服务写 SQL。

**自测：** 为什么提示词写“不要越权”还远远不够？

**代码入口：** [ToolRegistry:8](<../../src/ecommerce_agent/tools/registry.py#L8>)；[ToolExecutor.execute:215](<../../src/ecommerce_agent/tools/executor.py#L215>)；[bootstrap.py:595](<../../src/ecommerce_agent/bootstrap.py#L595>)。

##### 读工具、提案工具与购买例外

把三种能力分开标注，避免把所有工具都当成只读或可支付。

- 读工具：查询商品、本人订单、购物车、政策或管理侧范围内数据。
- 提案工具：准备固定快照，待独立 HTTP 确认。
- portfolio_buy_now：仅隔离 Demo 合成顾客注册，受严格购买意图与金额/数量限制。

**自测：** 给普通入口意外注册 Demo 购买工具会破坏哪一层边界？

**代码入口：** [bootstrap.py:595](<../../src/ecommerce_agent/bootstrap.py#L595>)；[portfolio/app.py:205](<../../src/ecommerce_agent/portfolio/app.py#L205>)；[portfolio_buy_now.py:100](<../../src/ecommerce_agent/tools/adapters/portfolio_buy_now.py#L100>)。

#### 任务意图与事实核查

shopping / merchant_ops / aftersales 有各自的工具范围与结果契约。

- 识别推荐、修正、解释、比较与详情，不把选择商品误当成购买授权。
- 查询硬条件、模型选择和最终答案核查是三个独立环节。
- JSON 结构正确不代表金额、规格、商品身份或引用正确。
- V2 导购代码存在，但默认配置未启用该开关。

**自测：** 有续航数据，能否推出“蓝牙连接、不受线缆限制”？

**代码入口：** [dialogue.py:1](<../../src/ecommerce_agent/agent/runtime/dialogue.py#L1>)；[verify_shopping_answer:1308](<../../src/ecommerce_agent/agent/runtime/shopping_answers.py#L1308>)；[test_connection_evidence_v61.py:90](<../../tests/agent/runtime/test_connection_evidence_v61.py#L90>)。

##### 事实、未知与受限纠正

事实必须属于同一商品、来自有效工具观察，并符合本轮条件。

- 未知规格不能满足硬筛选条件；描述性用途不自动证明性能或兼容性。
- 不合格答案进入受限纠正或保守 fallback；fallback 不是自然回答质量已过关。

**自测：** 如何写一个反例测试，证明不能把另一商品的规格用在本商品上？

**代码入口：** [connection_evidence.py:1](<../../src/ecommerce_agent/agent/runtime/connection_evidence.py#L1>)；[shopping_answers.py:1308](<../../src/ecommerce_agent/agent/runtime/shopping_answers.py#L1308>)；[test_connection_evidence_v61.py:97](<../../tests/agent/runtime/test_connection_evidence_v61.py#L97>)。

#### 展示快照与引用记忆

Presentation、TaskOutcome 和 SessionReferences 连接当前回答与后续追问。

- 保存核查后的有序选择，正文与商品卡保持同序。
- “上次第二款”绑定已展示对象；重新查询只用于核实当前价格、库存等事实。
- 解释过去依据和获取当前事实是两类任务，不能混为一谈。

**自测：** 为什么旧推荐能用于解释，却不能直接作为下单价格？

**代码入口：** [recommendation_presentation:2077](<../../src/ecommerce_agent/agent/runtime/shopping_answers.py#L2077>)；[reference_projection.py:1](<../../src/ecommerce_agent/sessions/reference_projection.py#L1>)；[recommendation_memory.py:1](<../../src/ecommerce_agent/sessions/recommendation_memory.py#L1>)。

### 05 电商业务闭环

先跟一条小写入，再看购买、支付、履约和售后。

- 购物车确认、结算、下单、付款和退款各有自己的状态与事务。
- 浏览器看到的成功必须对应具体业务层级，不可互相替代。

**自测：** 把“提案已应用”“订单已创建”“支付已确认”分别放在哪个闭环？

**代码入口：** [commerce/cart_proposals.py:81](<../../src/ecommerce_agent/commerce/cart_proposals.py#L81>)；[payment_service.py:30](<../../src/ecommerce_agent/commerce/payment_service.py#L30>)。

#### 商品、筛选、比较与报价

顾客读已发布商品；商家管理需要角色与当前版本核查。

- Shopping 提供过滤、比较和商品小计；库存观察不等于预留库存。
- 金额以最小货币单位整数和币种表示，不用浮点推算支付金额。
- 运费、优惠、最终总价未知时保留未知，不把商品小计说成最终扣款额。
- 图片资产/图片提案是扩展主题；外部 Images 在 Portfolio 入口被禁用。

**自测：** 为什么 quote_purchase_plan 不能直接表示“已经锁库存”？

**代码入口：** [shopping.py:1](<../../src/ecommerce_agent/commerce/shopping.py#L1>)；[bootstrap.py:521](<../../src/ecommerce_agent/bootstrap.py#L521>)；[storefront.py:1](<../../src/ecommerce_agent/commerce/storefront.py#L1>)。

#### 购物车提案 → 明确确认

propose 只保存快照；confirm 才把目标数量应用到购物车。

- 保存 owner、来源 Run、旧数量、版本、digest 与有效期。
- 确认重查 digest、权限、商品事实与购物车版本，变化时标 stale，过期标 expired。
- 业务修改、cart receipt 与 proposal.applied 在同一事务完成。
- 数量是最终总数量，不是加几件；0 表示删除。不下单、不预占、不支付。

**自测：** 如果用户在另一个页面改了购物车，旧提案还能覆盖吗？

**代码入口：** [confirm:138](<../../src/ecommerce_agent/api/routes/cart_proposals.py#L138>)；[PostgresCartProposalRepository.confirm:239](<../../src/ecommerce_agent/infrastructure/database/cart_proposals.py#L239>)；[test_cart_proposals.py:215](<../../tests/integration/commerce/test_cart_proposals.py#L215>)。

#### 购物车结算与库存预占

结算锁定当前事实并形成历史订单快照。

- POST /commerce/checkout 带 client_request_id、cart_version、quote_digest 和地址。
- 库存行锁防超卖；同事务保存订单、价格/地址快照、预占、回执并清空购物车。
- 通用仓储不自动排支付；Portfolio 通过 _checkout_payment hook 同事务排模拟支付。

**自测：** 为什么不同客户各自的锁还不够，还需要库存行锁？

**代码入口：** [checkout:665](<../../src/ecommerce_agent/infrastructure/database/purchasing.py#L665>)；[_checkout_payment:109](<../../src/ecommerce_agent/portfolio/purchasing.py#L109>)；[test_purchasing.py:113](<../../tests/integration/commerce/test_purchasing.py#L113>)。

#### Demo 单品购买例外

明确购买意图可创建单商品订单并安排合成支付，不动原购物车。

- 仅固定 Portfolio 合成顾客；服务端重解析持久消息、当前商品和购买意图。
- 严格整数 1–5 件，CNY，正金额且合计不超过 200000 分。
- 订单、库存预占、合成支付任务和幂等回执原子提交。
- 同 Run 重放原订单；Agent 失败时先读 purchase-outcome，不据此断言未下单。

**自测：** 为什么模型传进来一个合法商品 ID，服务端仍要重查用户购买意图？

**代码入口：** [PostgresPortfolioBuyNow.buy:330](<../../src/ecommerce_agent/portfolio/buy_now.py#L330>)；[recover:267](<../../src/ecommerce_agent/portfolio/buy_now.py#L267>)；[test_buy_now.py:170](<../../tests/integration/portfolio/test_buy_now.py#L170>)。

#### 支付 Worker 与终态核对

创建支付任务不是已付款，通知也不是最终资金事实。

- claim → 事务外 provider create/query/close → apply/fail。
- 租约与 SKIP LOCKED 控制并发；apply 核对渠道金额、币种与交易流水。
- 确认 paid 后才消耗库存并更新订单；notify 只保存事件、唤醒查询。
- Demo 的 SyntheticPaymentProvider 本地模拟资金；真实渠道必须单独配置与验收。

**自测：** 收到支付回调时，为什么不直接把订单设置成 paid？

**代码入口：** [PaymentService.tick:30](<../../src/ecommerce_agent/commerce/payment_service.py#L30>)；[apply_locked:323](<../../src/ecommerce_agent/infrastructure/database/payments.py#L323>)；[notify:408](<../../src/ecommerce_agent/infrastructure/database/payments.py#L408>)。

#### 发货、运单与收货

履约状态必须满足订单、支付、库存和售后的共同约束。

- 发货需已付、预占已消耗、金额币种一致且无活动售后/取消/既存运单。
- 商家登记运单与顾客确认收货分开，分别改变本地履约状态。
- Demo 登记的模拟物流不代表真实承运商轨迹。

**自测：** 为什么订单有 paid 字样还可能不允许发货？

**代码入口：** [lock_dispatch:539](<../../src/ecommerce_agent/infrastructure/database/fulfillment.py#L539>)；[dispatch_locked:571](<../../src/ecommerce_agent/infrastructure/database/fulfillment.py#L571>)；[receive:611](<../../src/ecommerce_agent/infrastructure/database/fulfillment.py#L611>)。

#### 售后、取消与退款

普通整单售后与发货前取消是不同入口，不能说所有退款都人工审批。

- 普通整单申请由商家审核；已发货通常先退货，再验收、安排退款。
- 发货前取消：无支付时释放；支付状态未知时先核验；已付未发货走自动整单退款规则。
- 退款排队不等于已到账，回库不等于退款成功；由退款 Worker 核查终态。

**自测：** 取消与支付成功同时发生时，如何避免漏退款或重复回库？

**代码入口：** [cancel_before_dispatch:551](<../../src/ecommerce_agent/infrastructure/database/aftersales.py#L551>)；[AfterSaleService.tick:33](<../../src/ecommerce_agent/commerce/aftersales_service.py#L33>)。

##### 已付未发货的自动退款

当前通用代码通过取消回执授权自动规则，不是仅 Demo 特例。

- _cancel_paid 保存 cancelled_before_dispatch 售后、回库和全额退款队列，审计角色为 system。
- reconcile_cancellations 处理取消后支付才成功的竞态；仍需等待退款真正完成。

**自测：** 为什么旧的支付关单标记不能自动当作新取消规则的授权？

**代码入口：** [_cancel_paid:515](<../../src/ecommerce_agent/infrastructure/database/aftersales.py#L515>)；[reconcile_cancellations:611](<../../src/ecommerce_agent/infrastructure/database/aftersales.py#L611>)；[20261023_0048_pre_dispatch_cancellation.py:14](<../../migrations/versions/20261023_0048_pre_dispatch_cancellation.py#L14>)。

### 06 数据与可靠性

把可靠性拆成拥有关系、事务、并发、幂等和未知结果恢复。

- PostgreSQL 是本项目的持久权威，而不是浏览器 localStorage。
- 模型运行状态与业务副作用必须分别核查。

**自测：** 哪些约束需要数据库兜底，哪些属于应用层状态机？

**代码入口：** [session_store.py:106](<../../src/ecommerce_agent/infrastructure/database/session_store.py#L106>)；[20260912_0016_purchasing.py:15](<../../migrations/versions/20260912_0016_purchasing.py#L15>)。

#### 四类标识与三类历史

会话 ID、运行 ID、请求 ID 和业务回执身份各自负责不同问题。

- session_id：会话；run_id：一次运行；client_request_id：同一次客户端请求及重放。
- 业务操作 ID/receipt 关联已提交副作用，不能靠一次 HTTP 响应成功与否判断。
- Run 状态、完成 Turn 与 Presentation 分开保存，恢复时按所有权读取。

**自测：** 一个 Agent Run 已失败，但它是否仍可能关联一个已提交订单？

**代码入口：** [sessions/models.py:1](<../../src/ecommerce_agent/sessions/models.py#L1>)；[persistent.py:71](<../../src/ecommerce_agent/agent/application/persistent.py#L71>)；[sessions.py:76](<../../src/ecommerce_agent/api/routes/sessions.py#L76>)。

#### 短事务、锁与原子提交

不要在等待模型或外部支付时一直占用业务事务。

- 受理、领取、查询、终态写回用各自短事务。
- 商品/购物车版本用于发现过时修改；库存行锁避免超卖；Worker 租约防过期结果应用。
- 关键业务修改和回执一起提交：失败则一起回滚。

**自测：** 如果订单保存成功而幂等回执保存失败，应发生什么？

**代码入口：** [session_store.py:911](<../../src/ecommerce_agent/infrastructure/database/session_store.py#L911>)；[database/cart_proposals.py:239](<../../src/ecommerce_agent/infrastructure/database/cart_proposals.py#L239>)；[test_cart_auto_payment.py:180](<../../tests/integration/portfolio/test_cart_auto_payment.py#L180>)。

#### 金额与库存不变量

用明确状态变化解释库存，不把购物车当预留。

- available = on_hand − reserved；购物车修改不 reserve。
- checkout reserve：reserved 增加；支付 consume：on_hand 与 reserved 同减。
- release：释放 reserved；return：增加 on_hand。
- 金额用整数最小货币单位与币种；Demo buy_now 限额与通用支付限额不同。

**自测：** 最后一件商品被两个客户同时结算时，哪一层阻止超卖？

**代码入口：** [20260912_0016_purchasing.py:15](<../../migrations/versions/20260912_0016_purchasing.py#L15>)；[_consume:261](<../../src/ecommerce_agent/infrastructure/database/payments.py#L261>)；[_release:789](<../../src/ecommerce_agent/infrastructure/database/purchasing.py#L789>)。

#### 幂等、重放与未知结果

同一操作返回原回执，不能盲目复制副作用。

- 请求号结合 owner 和内容指纹；复用请求号修改内容应冲突。
- 提案 execution_request_id、购买 operation/run 和支付派生 ID 约束不同层的重试。
- 响应丢失：先 GET 原请求/提案/购买回执；确认未完成后再决定下一步。
- 取消观察不等于撤销事务；请求终态失败不等于副作用不存在。

**自测：** 前端连续点三次确认，为什么最终只允许改一次购物车？

**代码入口：** [persistent.py:71](<../../src/ecommerce_agent/agent/application/persistent.py#L71>)；[buy_now.py:267](<../../src/ecommerce_agent/portfolio/buy_now.py#L267>)；[test_cart_proposals.py:215](<../../tests/integration/commerce/test_cart_proposals.py#L215>)。

#### 当前事实与历史快照

历史用于解释和恢复，当前事实用于新的业务决策。

- 订单保存下单时名称、数量、单价与地址，不用当前商品价格重算过去订单。
- 提案固定旧事实与版本，确认重查；过时不是静默覆盖。
- 推荐保存有序结果和依据；购买必须再查现价、库存和资格。

**自测：** 商品后来涨价，历史订单金额和新购买报价应分别显示什么？

**代码入口：** [system-overview.md:59](<../../docs/architecture/system-overview.md#L59>)；[database/purchasing.py:665](<../../src/ecommerce_agent/infrastructure/database/purchasing.py#L665>)；[recommendation_memory.py:1](<../../src/ecommerce_agent/sessions/recommendation_memory.py#L1>)。

#### 数据库迁移与约束

迁移是结构演进记录，不是当前运行功能的开关。

- 0016 购买/库存；0017 支付；0031 购物车提案；0048 发货前取消。
- 复合租户外键、唯一索引和 check 约束为应用规则兜底。
- 0044 账号迁移历史保留，不代表当前已启用真实账号功能。
- 本次仅查看源码，未连接数据库，不能断言任何本机数据库已升级到某版本。

**自测：** 为什么修改 ORM 模型后还需要 Alembic 迁移和真实 PG 测试？

**代码入口：** [20260912_0017_payments.py:14](<../../migrations/versions/20260912_0017_payments.py#L14>)；[20260913_0031_cart_proposals.py:15](<../../migrations/versions/20260913_0031_cart_proposals.py#L15>)；[20261023_0048_pre_dispatch_cancellation.py:14](<../../migrations/versions/20261023_0048_pre_dispatch_cancellation.py#L14>)；[START_HERE.md:214](<../../START_HERE.md#L214>)。

### 07 测试、交付与进阶

不同测试层验证不同风险，不用一种通过替代全部证明。

- 单元测契约；真实 PG 测事务与并发；浏览器测交互与恢复。
- 真实模型语义效果、真实资金渠道和生产运维必须分别验收。

**自测：** 如何证明系统不会超卖，又如何证明推荐理由符合事实？

**代码入口：** [ci.yml:52](<../../.github/workflows/ci.yml#L52>)；[package.json:9](<../../frontend/package.json#L9>)。

#### 单元测试：正常与拒绝路径

用 ScriptedModelProvider 和假仓储隔离外部服务。

- Runtime 测工具调用、结束条件、超时和预算。
- 前端测试只 POST 一次、旧响应过滤、明确选择和购买草稿。
- 每读一个功能，至少找正常、拒绝、未知结果恢复三个用例。

**自测：** 一个只测成功回答的 Agent 测试集遗漏了什么？

**代码入口：** [test_runtime.py:86](<../../tests/agent/runtime/test_runtime.py#L86>)；[test_execution_control.py:13](<../../tests/agent/application/test_execution_control.py#L13>)；[durable.test.ts:37](<../../frontend/src/api/durable.test.ts#L37>)；[CommerceApp.buyNow.test.tsx:7](<../../frontend/src/commerce/CommerceApp.buyNow.test.tsx#L7>)。

#### 真实 PostgreSQL 集成测试

锁、并发、约束和事务回滚不能靠内存 Fake 完全证明。

- 并发确认只应用一次；事实变化导致 stale；中途失败一起回滚。
- 最后一件商品不可超卖；同一购买操作只能产生同一个订单。
- 测试应使用专属数据库，不在已有业务实例随意跑写入验收。

**自测：** 并发测试为什么需要不同事务，而不只是循环调用同一个函数？

**代码入口：** [test_cart_proposals.py:215](<../../tests/integration/commerce/test_cart_proposals.py#L215>)；[test_purchasing.py:113](<../../tests/integration/commerce/test_purchasing.py#L113>)；[test_buy_now.py:170](<../../tests/integration/portfolio/test_buy_now.py#L170>)；[test_cart_auto_payment.py:124](<../../tests/integration/portfolio/test_cart_auto_payment.py#L124>)。

#### 浏览器与模型质量验收

交互正确、数据正确和模型回答质量是三个维度。

- Playwright 覆盖真实 HTTP 页面、购买状态、刷新恢复与明确确认。
- 部分验收会创建合成订单、改变发货/售后状态，必须先确认隔离环境。
- 离线模型控制测试不等于真实 DeepSeek 的自然语言质量已验证。

**自测：** 为什么浏览器测通模拟购买，仍不能证明真实支付商户可用？

**代码入口：** [package.json:21](<../../frontend/package.json#L21>)；[portfolio-demo.spec.ts:1](<../../frontend/portfolio-e2e/portfolio-demo.spec.ts#L1>)；[README.md:133](<../../README.md#L133>)；[test_connection_evidence_v61.py:46](<../../tests/agent/runtime/test_connection_evidence_v61.py#L46>)。

#### CI、锁文件与容器交付

固定依赖和自动化门禁让结果可复现。

- 后端 Ruff、strict mypy、pytest；前端 lint、typecheck、Vitest 和 build。
- CI 另有依赖审计、迁移一致性、容器与浏览器检查。
- GitHub Actions 配置存在不代表远端本轮已运行；本地成功也不等于生产验收。

**自测：** 为什么同一份源码还要固定 Python/Node 版本与依赖锁？

**代码入口：** [pyproject.toml:54](<../../pyproject.toml#L54>)；[package.json:9](<../../frontend/package.json#L9>)；[ci.yml:11](<../../.github/workflows/ci.yml#L11>)；[COMMERCE_DEPENDENCIES_RUNBOOK.md:1](<../../docs/COMMERCE_DEPENDENCIES_RUNBOOK.md#L1>)。

#### 日志、源码探索与实时核查

分清普通安全日志、教学回放和已鉴权的真实执行记录。

- trace_id、run_id、tool_execution_id 关联步骤、耗时与受控失败类别；progress_sequence 过滤旧进度。
- 普通安全日志不应记录消息原文、完整工具参数、连接串或原始异常；不展示隐藏推理。
- 源码探索教学回放不执行业务；实时 mode=live 才提交真实请求，并用 SSE 观察已接入的函数事件。
- 学习 trace 与普通日志不同，受控记录可能包含用户消息与经校验参数；需鉴权并保护，不当作无敏感内容的公开资料。
- 实时观察不是逐行调试器，也不把付款等独立 Worker 自动合并为本次 Agent 调用树；真实模型模式可能收费。

**自测：** 如何判断一个高亮节点来自真实事件，还是只在浏览源码快照？

**代码入口：** [源码探索：教学回放:21](<../../docs/CODE_ATLAS.md#L21>)；[真实执行：事件与恢复:24](<../../docs/CODE_ATLAS_LIVE.md#L24>)；[EventSource 观察:67](<../../frontend/src/learning/useLiveRun.ts#L67>)；[trace SSE:128](<../../src/ecommerce_agent/portfolio/code_atlas.py#L128>)；[_tool_event_fields:130](<../../src/ecommerce_agent/tools/executor.py#L130>)。

#### 选修：MCP 与协作实验

先学单 Agent 主链，再看受控协议接入和商家多角色协作。

- MCP 复用身份与 Executor，按任务模式挂载；默认关闭。
- 商家 multi 为内容/核对独立读循环，按依赖顺序执行，共享父预算。
- 默认 single；子任务只读，不能绕过提案确认或直接授权真实资金操作。
- 商城聊天主链仍使用 HTTP 轮询；新实时学习页使用 SSE 观察执行事件，不是逐 Token 文本输出。
- 专门 RAG 与任意节点续跑不计入现有主链；教学回放也不是真实调用采集。

**自测：** 多角色协作为什么不应拥有比主任务更宽的写权限？

**代码入口：** [install_task_mcp:92](<../../src/ecommerce_agent/infrastructure/mcp/http.py#L92>)；[_merchant_cooperation:1390](<../../src/ecommerce_agent/agent/runtime/runtime.py#L1390>)；[settings.py:239](<../../src/ecommerce_agent/core/settings.py#L239>)。

### 08 七步学习路线

按闭环学，不按代码文件数量学；每一步留下一个可复述的产出。

- 基础较弱：先补 React 状态、async/await、HTTP 和 SQL 事务，再推进。
- 每次记录输入、调用者、输出、持久位置、拒绝条件和恢复路径。
- 完成标准是能解释一个正常分支、一个拒绝分支和一个结果未知分支。

**自测：** 学完后能否脱离导图，手画出一次购买与失败恢复？

**代码入口：** [START_HERE.md:197](<../../START_HERE.md#L197>)。

#### 第 1 步：画出系统全貌

先辨角色、模块、数据权威和启动依赖。

- 阅读项目说明、技术栈、Portfolio 组合根；不用先通读所有历史文档。
- 产出：一张五层依赖图，列出 3 项真实本地能力与 3 项模拟边界。

**自测：** 一句话说明这个项目最核心的工程问题。

**代码入口：** [README.md:1](<../../README.md#L1>)；[pyproject.toml:10](<../../pyproject.toml#L10>)；[portfolio/app.py:71](<../../src/ecommerce_agent/portfolio/app.py#L71>)。

#### 第 2 步：跟通一条消息

用“帮我找一款耳机”追踪从输入到卡片的整条链。

- 按 App.send → useWorkspace.send → api.query → submit_request → submit 阅读。
- 继续跟 Worker、Runtime 与 /result，标出前后端各自何时返回。
- 产出：10 个左右步骤的时序图，标清请求号、会话号和运行号。

**自测：** POST 返回 202 时，模型是否已经完成？

**代码入口：** [useWorkspace.ts:298](<../../frontend/src/hooks/useWorkspace.ts#L298>)；[client.ts:80](<../../frontend/src/api/client.ts#L80>)；[sessions.py:153](<../../src/ecommerce_agent/api/routes/sessions.py#L153>)；[persistent.py:189](<../../src/ecommerce_agent/agent/application/persistent.py#L189>)。

#### 第 3 步：读懂 Agent 循环

先抓住状态、输入输出、工具边界和停止条件。

- 先看 ModelProvider 契约与 Runtime.run/_run_loop，再看 Registry/Executor。
- 从现有 Runtime 测试选择一个“工具→答案”和一个预算/超时失败用例。
- 产出：解释为什么一个 tool call 不能直接写数据库。

**自测：** 你会在哪一层增加新查询工具，在哪一层检查权限？

**代码入口：** [contracts.py:170](<../../src/ecommerce_agent/agent/models/contracts.py#L170>)；[runtime.py:460](<../../src/ecommerce_agent/agent/runtime/runtime.py#L460>)；[executor.py:215](<../../src/ecommerce_agent/tools/executor.py#L215>)；[test_runtime.py:86](<../../tests/agent/runtime/test_runtime.py#L86>)。

#### 第 4 步：解释推荐与追问

学习明确选择、历史顺序、硬条件和事实核查。

- 例子：预算 350 元 → 改预算 → 比较两款 → 第二款 → 为什么推荐。
- 查看导购开关边界；用离线证据测试理解“未知不能当已知”。
- 产出：列出 3 条不应从现有商品规格推出的断言。

**自测：** 解释历史选择时为什么可能不需要重新搜索？

**代码入口：** [UiContext.tsx:58](<../../frontend/src/context/UiContext.tsx#L58>)；[shopping_answers.py:1308](<../../src/ecommerce_agent/agent/runtime/shopping_answers.py#L1308>)；[test_connection_evidence_v61.py:90](<../../tests/agent/runtime/test_connection_evidence_v61.py#L90>)。

#### 第 5 步：做透一个提案闭环

先选购物车数量改为 2，不要一开始就同时研究所有交易流程。

- 追踪 propose → UI 核对 → confirm → 仓储事务 → receipt。
- 比较正常应用、stale、expired、重复确认和回滚分支。
- 产出：一张提案状态图，明确“不下单、不预占、不支付”。

**自测：** 确认前价格变了、购物车变了、响应丢了，分别如何处理？

**代码入口：** [commerce/cart_proposals.py:81](<../../src/ecommerce_agent/commerce/cart_proposals.py#L81>)；[database/cart_proposals.py:239](<../../src/ecommerce_agent/infrastructure/database/cart_proposals.py#L239>)；[test_cart_proposals.py:215](<../../tests/integration/commerce/test_cart_proposals.py#L215>)。

#### 第 6 步：购买、付款与恢复

把订单、支付、库存、Agent 四条状态线分开再连接。

- 比较普通 checkout、Demo checkout hook 与 Demo buy_now 三条路径。
- 追踪 reserve → processing → paid/consume，以及 purchase-outcome 恢复。
- 再读发货前取消，解释支付成功竞态与自动退款例外。
- 产出：一个失败案例复盘——订单已提交但 Agent 终态失败。

**自测：** 付款弹窗等待确认期间，你能保证哪些事实，又有哪些未知？

**代码入口：** [buy_now.py:330](<../../src/ecommerce_agent/portfolio/buy_now.py#L330>)；[payment_service.py:30](<../../src/ecommerce_agent/commerce/payment_service.py#L30>)；[aftersales.py:551](<../../src/ecommerce_agent/infrastructure/database/aftersales.py#L551>)；[test_buy_now.py:170](<../../tests/integration/portfolio/test_buy_now.py#L170>)。

#### 第 7 步：用测试证明理解

在隔离环境选择性跑测试，用证据替代“应该没问题”。

- 先读/跑单元测试，再读真实 PG 并发与回滚测试，最后做浏览器闭环。
- 准备 3 分钟讲解：问题 → 分层 → 权限 → 事务/幂等 → 已知限制。
- 产出：每个模块写一张卡：入口、关键规则、失败分支、代表测试。
- MCP、协作、图片、对账、生产身份等作为下一轮选修，不阻塞主链学习。

**自测：** 给你一个重复订单问题，能否指出应查的请求号、业务回执和数据库约束？

**代码入口：** [ci.yml:52](<../../.github/workflows/ci.yml#L52>)；[test_purchasing.py:113](<../../tests/integration/commerce/test_purchasing.py#L113>)；[package.json:21](<../../frontend/package.json#L21>)。

## 先读这些代表测试（本次未运行项目测试）

| 测试 | 要回答的问题 |
| --- | --- |
| [durable.test.ts:37](<../../frontend/src/api/durable.test.ts#L37>) | 为什么只 POST 一次？为什么结束观察不等于取消后端？ |
| [useWorkspace.test.ts:140](<../../frontend/src/hooks/useWorkspace.test.ts#L140>) | 重试如何保留原上下文，又不清掉后续新选择？ |
| [CommerceApp.buyNow.test.tsx:7](<../../frontend/src/commerce/CommerceApp.buyNow.test.tsx#L7>) | 为何连点购买卡片不会立即产生订单？ |
| [test_execution_control.py:13](<../../tests/agent/application/test_execution_control.py#L13>) | 取消和存储故障如何停止执行？ |
| [test_connection_evidence_v61.py:90](<../../tests/agent/runtime/test_connection_evidence_v61.py#L90>) | 为什么续航不能证明无线连接？ |
| [test_cart_proposals.py:215](<../../tests/integration/commerce/test_cart_proposals.py#L215>) | 并发确认为什么只应用一次且不预占库存？ |
| [test_purchasing.py:113](<../../tests/integration/commerce/test_purchasing.py#L113>) | 最后一件商品如何防超卖？ |
| [test_buy_now.py:170](<../../tests/integration/portfolio/test_buy_now.py#L170>) | 订单已创建与付款已确认差在哪一步？ |
| [test_cart_auto_payment.py:124](<../../tests/integration/portfolio/test_cart_auto_payment.py#L124>) | Demo checkout hook 如何与订单、回执原子提交？ |

## 可选的练习命令

以下只作为学习时手动执行的参考，本次没有安装依赖、启动 Demo、迁移数据库、运行项目测试或调用模型。应先按项目依赖说明准备受支持的 Python 与 Node；测试命令需要已安装对应依赖。

依赖与质量门禁参考：[COMMERCE_DEPENDENCIES_RUNBOOK.md:1](<../../docs/COMMERCE_DEPENDENCIES_RUNBOOK.md#L1>)；[ci.yml:52](<../../.github/workflows/ci.yml#L52>)。

```powershell
# 从项目根目录，先选择无数据库的后端测试
python -m pytest tests/agent/application/test_execution_control.py -q

# 前端只选一个已有单元测试
npm --prefix frontend test -- src/api/durable.test.ts
```

真实 PG integration 与 Playwright 可能创建订单、改变库存、发货或售后状态，先建隔离测试环境，不对已有实例直接执行。真实 DeepSeek 模型还可能产生调用费用。

首次独立 Demo 可参考下面命令，但**先确认本目录没有另一端口的既有运行配置，且 8010 空闲**；脚本发现已保存端口不一致会拒绝。不要为了换端口删除数据或运行清理脚本。

```powershell
.\scripts\start_portfolio_demo.ps1 -Port 8010
```

## 易混淆术语速查

| 概念 | 本项目中的意义 | 不等于 |
| --- | --- | --- |
| Actor | 服务端解析的租户/顾客/主体上下文 | 浏览器或模型自报身份 |
| Run | 一次有界 Agent 执行 | 一笔已支付订单 |
| Tool call | 模型提出的工具请求 | 授权已经通过 |
| Proposal | 固定事实、版本与摘要的待确认方案 | 业务修改已提交 |
| Presentation | 可保存的结构化展示快照 | 实时业务权威 |
| Receipt | 已执行业务操作的幂等回执 | 前端临时提示 |
| Worker | 领取持久任务并推进状态的后台循环 | 必须有 MQ 的独立微服务 |
| 已恢复 | 读回已保存状态/结果/回执 | 从任意模型 Token 或工具步骤续跑 |
| ready=200 | 当前 DB 可达性检查通过 | 迁移/模型/资金/生产全面验收 |

## 阅读范围与验证边界

本图根据当前前端发送与恢复代码、HTTP/组合根、持久服务、Runtime/工具、核心交易仓储/Worker、迁移和代表测试生成。没有逐行审计整个仓库，也没有把归档快照、依赖目录或旧发布记录当作当前功能。

本次验证针对导图文件：节点结构、源码链接与行号范围、离线网页交互、XML 导图和总览图片。它不替代项目测试、真实模型评测、运行中配置核查或生产验收。
