# Agent请求时序、确认写入与恢复边界

本说明与[START_HERE中的主时序图](../START_HERE.md#第一条阅读路线-从发送消息到显示结果)配套，依据当前学习副本源码整理。图描述当前实现；SSE和专门的知识文档检索作为扩展点列出，没有加入已实现链路。此次只更新学习文档，没有修改运行时或接口行为。

## 人工确认写入

以下使用已经存在的购物车、商品和发货提案作例。准备提案会保存待确认数据，尚不应用提案中的购物车、商品或发货变更；最终执行由独立HTTP确认入口触发。

```mermaid
sequenceDiagram
    participant Runtime as AgentRuntime
    participant Tools as ToolExecutor
    participant Business as 业务服务与仓储
    participant DB as PostgreSQL
    participant UI as React确认界面
    participant API as FastAPI

    Runtime->>Tools: 请求准备获准的变更提案
    Tools->>Tools: 再次检查任务、角色、意图与参数
    Tools->>Business: propose_cart_change等提案用例
    Business->>DB: 保存输入、事实或版本快照、摘要与有效期
    DB-->>Business: pending提案
    Business-->>Tools: 提案标识与待确认内容
    Tools-->>Runtime: 提案Observation
    Runtime-->>UI: 经Run结果读取展示待确认提案
    Note over Runtime,UI: 聊天中的同意不替代独立确认；模型没有确认执行工具

    UI->>API: 用户核对后提交proposal_id与digest
    API->>API: 重新认证，检查CSRF与Origin等写请求防护
    API->>Business: 使用当前可信身份调用confirm
    Business->>DB: 短事务锁定并重读提案及当前业务状态
    Note over Business,DB: 复核所有权、当前权限、摘要、有效期、版本与状态
    alt 已有终态或回执
        DB-->>Business: 返回原状态与原结果
    else 待确认且复核通过
        Business->>DB: 同事务提交业务变更、幂等回执和提案终态
        DB-->>Business: applied与结果快照
    else 权限失效、过期、冲突或业务状态不允许
        DB-->>Business: 明确拒绝或expired、stale等状态
    end
    Business-->>API: 当前提案状态与可恢复结果
    API-->>UI: 展示确认结果
    opt 提交后响应丢失
        UI->>API: 按原proposal_id查询提案
        API->>Business: 以当前身份读取原提案
        Business->>DB: 在所有权范围读取原状态和结果
        DB-->>Business: 原提案与持久结果
        Business-->>API: 原状态与原结果
        API-->>UI: 恢复展示，不重新创建提案
    end
```

这里不能把所有写入笼统归为同一合同：

- 地址簿当前有独立的HTTP变更及回执接口；这张图不宣称已经存在“Agent修改地址提案”工具。
- 作品集Demo另外注册`portfolio_buy_now`，只允许固定合成顾客的明确单品购买。它重新核对运行状态、用户意图、商品、现价、数量和库存，在同一事务保存订单、库存预留、模拟支付任务与回执，不经过上面的提案确认流程。
- 购买工具提交成功不代表支付成功；后续支付状态以服务器查询为准。支付、退款与物流外部渠道在当前作品集Demo中模拟。

源码入口：[工具执行器](../src/ecommerce_agent/tools/executor.py)、[购物车提案确认](../src/ecommerce_agent/infrastructure/database/cart_proposals.py)、[发货提案接口](../src/ecommerce_agent/api/routes/dispatch_proposals.py)、[地址簿接口](../src/ecommerce_agent/api/routes/address_book.py)、[Demo购买事务](../src/ecommerce_agent/portfolio/buy_now.py)。

## 失败、取消与恢复

前端网络状态、Agent Run状态和业务交易结果需要分别确认。下面“允许重试”表示在符合各业务规则时允许用户发起重试，不表示系统自动重放整轮Agent。

```mermaid
flowchart TD
    A["请求超时、断网或页面刷新"] --> Q["按原client_request_id查询Run"]
    Q --> K{"状态查询是否成功？"}
    K -- "否" --> U["保留原请求标识与未知状态；恢复查询，阻止结果未明的重复购买"]
    U --> Q
    K -- "是" --> S{"Run状态"}
    S -- "running" --> P["继续观察原Run，过滤旧进度快照"]
    P --> Q
    S -- "succeeded" --> R["读取已保存结果；如有订单继续查询服务器业务状态"]
    S -- "failed或interrupted" --> B{"本次是否可能提交购买？"}
    B -- "否" --> F["展示失败或中断；按规则允许用户重试"]
    B -- "是" --> C["按原请求调用purchase-outcome，查业务回执"]
    C --> O{"业务结果是否明确？"}
    O -- "已有订单回执" --> V["恢复原订单与支付进度，避免再买一次"]
    O -- "Run已终止且明确没有购买回执" --> F
    O -- "查询失败或仍未明" --> U

    X["用户发起取消"] --> Y["待领取任务可直接中断；执行中任务写入cancel_requested"]
    Y --> Z["执行监控观察取消并停止协程；已提交业务仍需查回执"]
    Z --> Q

    W["Worker宕机或丢失执行"] --> L{"任务是否已领取？"}
    L -- "未领取" --> N["后续Worker可领取仍有效的任务"]
    N --> Q
    L -- "已领取" --> I["截止后由清理或状态读取标记interrupted；不自动重领或续跑模型步骤"]
    I --> Q
```

工具超时通常先形成失败Observation，再由运行时在剩余预算内处理；不能把每个工具错误都画成整轮立即失败。整轮超时、模型超时、外部取消和Worker丢失执行也各有处理分支。取消不会撤销已经提交的订单或其他业务事务。

任务领取使用`FOR UPDATE SKIP LOCKED`，只领取没有`claim_token`的任务；执行截止时间和领取标识约束后续进度与终态提交。当前实现不把已领取的任务重新投入任意模型步骤执行，也不承诺从某个模型token恢复。

源码入口：[持久服务与取消监控](../src/ecommerce_agent/agent/application/persistent.py)、[领取及状态控制](../src/ecommerce_agent/infrastructure/database/session_store.py)、[购买结果接口](../src/ecommerce_agent/api/routes/sessions.py)、[购买回执恢复](../src/ecommerce_agent/portfolio/buy_now.py)、[前端轮询](../frontend/src/api/requestProgress.ts)、[前端购买恢复](../frontend/src/App.tsx)。

## 当前能力与可扩展点

| 项目 | 当前实现及表述边界 |
| --- | --- |
| 状态与进度 | HTTP轮询Run与结果，使用递增进度序号过滤旧快照并防止终态回退；页面刷新继续查询原请求。 |
| SSE | 当前这条链路未使用SSE。可以扩展进度事件推送，但仍要保留身份授权、状态快照、断线恢复与结果读取。 |
| 人工确认 | 购物车、商品、图片任务和发货等提案采用独立确认与执行前复核；具体命令以各自合同为准。 |
| Demo购买 | 固定合成顾客的受控单品购买另走原子购买与模拟支付任务路径，有独立回执恢复。 |
| 持久恢复 | 保存输入、Run、进度、完成轮次与结果；支持未领取任务后续执行及业务回执恢复。已领取任务中断不自动续跑模型中间步骤。 |
| 自动重试 | 不概括为任意任务或写操作的自动重试；业务Worker对原订单、支付或退款作业的处理遵循各自幂等合同。 |
| 知识文档RAG | 当前主链没有独立的知识文档检索器或向量检索组件。政策关键词查询仍按既有业务工具解释；需要时可增加检索工具或在模型调用前组装带来源的检索上下文。 |

**面试口述：FastAPI负责受理与可信身份，Worker负责领取，Runtime在预算内推进模型与工具循环，业务服务在权限和事务约束下处理查询与变更，数据库保存状态与回执，前端通过轮询展示并恢复原请求；提案执行依赖独立确认，SSE和专门的知识文档检索另行扩展。**
