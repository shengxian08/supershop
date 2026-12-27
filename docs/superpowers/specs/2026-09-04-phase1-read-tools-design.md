# Phase 1 完整只读查询增量

依据已批准的 `docs/architecture/phase-1-scope.md` 和用户“依据上下文给出的方案架构，继续完善”执行。保持 development MVP 定位，补齐原定的四个工具；不扩大到写入、认证或持久会话。

## 取舍与依赖

采用现有 Query Service / Port / SQLAlchemy Repository / Tool Adapter 的垂直切片。直接在 Tool 写 SQL 会破坏既定边界；引入独立搜索服务会增加当前不需要的部署依赖。继续使用 PostgreSQL。

1. `get_order`：当前 tenant/customer 的订单详情与历史行项目快照。
2. `search_products`：当前 tenant 内已上架商品的有界文字搜索。
3. `get_product_detail`：当前 tenant 内已上架商品的详情。
4. 保留现有 `get_order_status` 行为。

Runtime、API schema、ModelProvider 接口不变。Bootstrap 注册四个 Tool。数据库 Session 在 Repository 返回前释放；模型等待期间没有数据库事务。

## 订单详情

`get_order` 参数仅 `order_no`（去首尾空白，1–64 字符）。SQL 同时过滤 tenant_id、customer_id、order_no。未知订单、他人订单、其他租户订单统一 `ORDER_NOT_FOUND`。

返回 order_no、status、created_at、currency、total_amount_minor，以及按 line_no 升序排列的 items。行项目包含 line_no、sku_snapshot、product_name_snapshot、quantity、unit_price_minor。金额采用最小货币单位整数，不用 float。订单总额是持久化快照，不从行项目或当前目录重算。

已有订单缺失金额时 currency 和 total_amount_minor 均为 null；不能回填虚构金额。数据库约束要求二者同时为空或同时有效，金额非负，币种为三个大写英文字母。行项目数量必须为正，单价非负，公开文本有长度限制。每次最多返回 50 项，多出的记录通过 `items_has_more=true` 明确表示，避免伪装成完整清单。

新增 order_items 表，复合 FK `(tenant_id, order_id)` 指向 orders，同订单 line_no 唯一。没有指向 Catalog 的 FK 或查询依赖，商品改名、改价、下架不改变历史订单。

## 商品目录

新增 Catalog 业务模块和 products 表。数据库主键 `(tenant_id, id)`，唯一 `(tenant_id, sku)`，tenant FK。列：sku（64）、name（200）、description（2000）、price_minor（非负整数）、currency（3 个大写英文字母）、is_active（boolean）。商品 ID 以 UUID 字符串公开，不公开 tenant_id。

`search_products` 参数：query（去首尾空白后 1–100 字符）、limit（严格整数 1–20）、offset（严格整数 0–1000）。三项均为必填，便于严格函数 schema。按 name 或 sku 做不区分大小写的字面子串匹配；`%`、`_` 和反斜杠作为文字，不能变成 SQL 通配符。SQL 同时限定 tenant 与 is_active，按 sku、id 排序；取 limit+1 判定 has_more，返回 items、has_more、next_offset（有更多且不超过 offset 上限时返回整数，否则 null）。文档明确这是一种小目录开发实现，不是大规模全文检索。

`get_product_detail` 参数仅 product_id（UUID 字符串）。结果包含 product_id、sku、name、description、price_minor、currency；未知、跨租户、下架均 `PRODUCT_NOT_FOUND`。Search item 不含 description，以控制 Observation 长度。

## 错误、安全与测试

所有工具拒绝额外参数（tenant/customer/role 等），复用 ToolExecutor 的限时、结果大小限制和安全错误；不记录原始参数或业务结果。迁移可从当前 head 升级，支持 downgrade/re-upgrade，Alembic metadata 检查必须一致。

验收：Query Service 的 Actor 范围传递；严格工具 schema；跨客户/租户隔离；下架不可见；字面搜索与稳定分页；历史快照；旧数据兼容；数据库复合 FK/金额约束；真实 PostgreSQL + HTTP + Runtime + 四工具 + Responses MockTransport 的单请求多步骤闭环；Ruff、严格 Mypy、pip check、全量 pytest。

不需要真实 Key、付费模型请求或外部发布。测试中的远端响应是模拟，数据库与应用调用链是真实实现。
