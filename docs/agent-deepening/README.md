# 电商系统：受控任务 Agent 交付

本次实现保留原有有界 Runtime、Tool Registry、Executor、业务服务、PostgreSQL、会话引用和独立提案确认。三个任务方向复用同一授权与业务状态机，模型组织任务，程序核算事实并执行经确认的动作。

```mermaid
flowchart LR
  UI[顾客 / 商家工作台] --> Admission[持久请求：角色、任务模式、稳定身份]
  Admission --> Runtime[有界 Runtime：共享预算]
  Runtime --> Shopping[shopping：查询 / 比较 / 小计]
  Runtime --> Merchant[merchant_ops：内容 / 独立核对]
  Runtime --> AfterSale[aftersales：订单 / 政策 / 申请]
  Shopping --> Executor[工具策略 + 执行器独立授权]
  Merchant --> Executor
  AfterSale --> Executor
  Executor --> Verify[结构化事实核对]
  Executor --> Proposal[固定提案：版本、摘要、过期时间]
  Proposal --> Confirm[独立确认 + 当前权限与版本复核]
  Confirm --> Service[既有业务服务：短事务、回执]
  Service --> Verify
  Verify --> UI
```

## 三个任务方向

| 方向 | 实现与边界 |
|---|---|
| 选购 | 名称/SKU、品类、币种、价格范围、可售与库存过滤；当前商品比较；整数最小货币单位核算商品小计，返回库存观察时间。库存不预留，运费、优惠、兼容性未知时不进入确定报价。多商品方案先进入购物车等独立提案。 |
| 商家运营 | 内容 Agent 与核对 Agent 各自独立读工具循环，核对 Agent 读取实际草稿并重新核查商品。主控制器只有两者存在有效事实才可准备提案。草稿作为待人工核对文本展示；图片复用长任务服务；运营读取现有非财务待处理队列数量及截断标记。 |
| 售后 | 商家发布不可变、带适用期间与来源的政策版本，关键词检索当前适用版本。按拥有的订单 ID 或订单号读取事实，准备持久申请提案；确认调用现有整单售后服务。人工审核、已发货先退货验收、退款与资金核查规则保留。 |

任务请求可选 `task_mode=shopping|merchant_ops|aftersales`；省略走旧兼容路径。同一请求号加入模式指纹，不能重放时改变动作。商家任务必须拥有当前角色，运行和历史展示均重新检查撤权。结构化约束是模型解释，不成为授权依据；旧商品引用仅帮助重新查当前事实。

## 结果、协作与执行契约

显式模式最终结果包含 `TaskOutcome`：结果类型、通过核对的事实、出处/工具调用身份、观察时间、解释约束、缺口、子任务记录与可选商家草稿。结果类型为 verified、needs_input、needs_confirmation、unknown 或 failed。自由文本支持始终标记 unverified，程序对照准确金额、状态和字段不会自动证明整段文案正确。

内容和核对阶段按草稿依赖顺序执行，使用不同上下文与工具循环。父任务统一计入模型次数、工具次数、UTF-8 输入及输出 Token 预留、总时间、取消。子 Agent 只有只读工具；主控制器映射已有商品与图片提案，不绕过确认。默认采用 single，multi 是实验入口。

售后申请固定版本 1、摘要、到期时间、订单观察、政策引用与稳定动作身份。独立确认重新检查拥有关系、当前订单/政策、提案摘要与版本；申请与提案回执在同一短事务中保存。业务提交后丢失响应，通过原提案 GET 与回执恢复；重复确认不产生第二张售后单。MCP 客户端只能查询或准备提案，不能确认支付、批准退款或调用作品集合成购买。

官方 MCP SDK 为 2.3.0。HTTP 挂载 `/agent-mcp/shopping/mcp`、`/agent-mcp/merchant_ops/mcp`、`/agent-mcp/aftersales/mcp`，复用应用身份与 Executor。远端提案还需要拥有的活跃主任务及匹配模式；真实资金和后台确认继续留在业务服务与独立确认界面。

## 持久化与运行职责

迁移 `0035_agent_tasks` 保存模式与撤权终态；`0036_agent_sources` 保存政策和售后提案；`0037_agent_progress` 扩展严格工具白名单。历史迁移回归采用对应 schema 的静态 SQL，不用新版 ORM 操作旧表。

`runtime_role=all|api|agent-worker|business-worker` 分离启动职责。API 不领取后台任务。Worker 停止领取后等待当前循环最多 2 秒，再取消并保留明确中断；任务级恢复与稳定回执有效，尚无节点级自动续跑。作品集测试会话存入已有 PostgreSQL 身份存储，在多 API 与滚动发布间可验证并全局撤销。

关键代码：`agent/models/tasks.py`、`agent/runtime/{runtime,budget,task_results}.py`、`commerce/{shopping,agent_aftersales}.py`、`infrastructure/database/agent_*`、`infrastructure/mcp/`、`portfolio/task_demo.py`、`frontend/src/commerce/AgentAftersaleProposal.tsx`。均位于 `src/ecommerce_agent/`，除特别标明的前端。

[运行与演练](runbook.md)、[评测采用报告](evaluation.md)、[故障覆盖](fault-coverage.md)、[版本清单](versions.json) 和 `evidence/` 保存交付记录。真实支付、生产高可用、实际模型质量与统计收益另行验收；本次使用公开合成数据和确定性模型。

最终一次复核的发现、TDD 修复及未独立判断范围见 [final-review.md](final-review.md)；所有实现裁决和代价在 [execution-ledger.md](execution-ledger.md) 留档。

提供器输入只含一个首位系统消息；子任务观察作为数据进入控制器。父预算按实际提供器最大输出预留并核对真实返回用量。模型完成、数据库终态和同步读取分别检查当前商家角色；事实过期判断使用实体身份。闭合工具 schema 使用 strict 模式，动态结构明确选择非 strict 模式，执行器仍独立验证。
