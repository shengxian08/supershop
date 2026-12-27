# 商家履约与顾客收货运行说明

Phase 14 将已核实付款的订单接到商家登记发货、顾客查询物流与明确确认收货。现阶段为单商家整单履约，使用现有 PostgreSQL 订单、shipment 和 shipment_events；新的操作审计表由迁移 `20260912_0018` 创建。后续 Phase 15 已通过迁移 0019 接入 [Agent 发货提案与明确确认](COMMERCE_DISPATCH_PROPOSAL_RUNBOOK.md)，下文 Phase 14 的未接入描述属于当阶段记录；Agent 代顾客收货仍未提供。

## 商家操作

登录生产 `/app`，具备当前租户有效 `catalog_manager` 数据库权限的账号可进入“发货与履约”。商品编辑员与普通顾客没有此入口的服务端权限。角色沿用已有库存管理员授权；独立仓库/客服角色留在后续权限细化中。

列表仅显示订单号、成交金额、状态和创建时间，每页 20 条，按订单 UUID 倒序进行稳定分页。点击订单详情才读取收货人、电话、地址和商品快照；地址不进入列表、发货命令或 Agent 工具结果。商家应先确认实际准备发出的整单商品，再填写承运商、运单号并点击“确认登记整单发货”。

承运商最多 100 个字符，拒绝控制字符；运单号仅允许 1～100 个 ASCII 字母、数字和短横线。服务器拒绝未到账、支付需核实、金额/币种不匹配、库存尚未消费及已有运单的订单。商品当前价格变化不影响订单原成交快照。

此操作将订单设为 shipped，并登记 label_created 物流与“商家已登记发货，等待承运商物流更新”事件。它表示商家登记了发货信息，不证明快递公司已经揽收。当前没有拆单、多包裹、补发、修改运单、承运商实时轨迹、电子面单或自动推送。

## 顾客操作

在“购物车与订单”的订单中展开“物流与收货”，查看承运商、运单号、操作来源与时间。页面明确区分“商家录入”和“顾客确认”，不将本地操作记录伪装为承运商轨迹。

实际收到并核对全部商品后，点击“确认收货”，再次点击“我已收到全部商品，确认收货”。后台校验当前顾客完整身份、订单状态和具体 shipment_id 后，原子更新订单及物流为 delivered，并记录“顾客已确认收货”。没有按天自动收货或由商家替顾客确认的入口。

Agent 原有订单/物流查询直接读取这些业务数据，沿用 tenant/customer/subject 授权。物流查询通过一条 SQL 的同一 PostgreSQL 快照读取订单、最新运单和最新事件，避免并发发货/收货期间混合前后两个状态，同时兼容已有事务和 savepoint；不会将收货地址或操作者私有身份加入查询结果。Agent 自然语言发货/收货写入提案尚未接入本阶段。

## API 与数据保证

| 接口 | 用途 |
| --- | --- |
| GET `/commerce/merchant/orders?cursor=UUID` | 管理员履约订单摘要，最多 20 条 |
| GET `/commerce/merchant/orders/{order_id}` | 管理员读取订单快照与履约详情 |
| POST `/commerce/merchant/orders/{order_id}/dispatch` | `client_request_id`、`carrier`、`tracking_number` 登记发货 |
| GET `/commerce/orders/{order_id}/fulfillment` | 本订单顾客查询履约 |
| POST `/commerce/orders/{order_id}/receive` | `client_request_id`、`shipment_id` 确认收货 |

所有响应 no-store；Cookie 写入须有可信 Origin 与 CSRF。写请求最多 32 KiB。客户端不能通过提交 tenant、customer、subject、订单状态或付款状态获得权限；DTO 拒绝额外字段。

发货按 checkout → payment → order 加锁，校验订单 paid、支付 paid、原金额及库存 consumed。履约不再次扣减库存，也不释放库存。收货按 checkout → order → shipment 加锁，只操作已登记的整单运单。

`fulfillment_actions` 持久保存 tenant、order、shipment、actor_customer_id、actor_subject、request_id、输入指纹、operation、trace_id、occurred_at。每个订单的 dispatch/receive 操作各至多一条；完整身份和 request_id 唯一。审计不保存收货地址或请求原文。订单状态、运单、物流事件和操作审计同事务提交。

同 request_id、相同操作/订单/输入重试返回当前履约状态；内容变化返回 PURCHASE_CONFLICT。对已经发货或收货的订单使用新 request_id 不会重复执行。数据库授权在重放之前检查，已撤权的商家不能利用旧回执继续读取地址或操作。

网络结果未知时先读取服务器状态，再恢复原请求。前端保存的恢复信息位于当前身份工作空间内存，不写 localStorage；退出或强制关闭页面后不承诺保留原请求 ID。强制重开应先读取服务器已持久化的订单与履约状态，不能根据本地操作按钮推断成功。普通页面切换与分页刷新仍应保留该工作空间中的未决请求。

## 部署、回滚与未完成范围

先备份并在维护窗口迁移至 `20260912_0018`，再启动新版生产后端和前端。此阶段没有新的外部凭据，也没有运行对外物流调用；本轮只迁移隔离测试 PostgreSQL，没有迁移用户正在运行的数据库。

0018 降级会删除履约审计与幂等记录，旧订单/运单/物流事件仍存在，因此不属于无损业务回滚。已有发货业务优先向前修复；不能删除审计后重新执行发货来补状态。

真实承运商接入、拆单/补发/改运单、售后申请、退款对账、运营人工核实、独立履约角色、地址访问审计与保留策略、Agent 履约提案和生产运维仍属于 [完整产品目标](COMMERCE_PRODUCT_GOAL.md)。微信支付、真实图片模型和 IdP 的外部验收限制继续有效。

验证记录见 [Phase 14 verification](reviews/phase14/verification.md)，审查见 [Phase 14 audit](reviews/phase14/audit.md)。
