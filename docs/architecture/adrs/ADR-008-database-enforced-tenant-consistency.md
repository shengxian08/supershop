# ADR-008: Enforce Tenant Consistency in PostgreSQL Keys

- Status: Accepted
- Date: 2026-08-31

## Context

在多租户系统中，只给子表保存一个全局 UUID 外键，不能让 PostgreSQL 证明父子记录属于同一租户。错误的应用代码可能把 tenant A 的订单关联到 tenant B 的客户，之后任何查询过滤都只能掩盖脏数据，无法恢复其真实归属。

## Decision

Phase 1 的租户数据使用包含 `tenant_id` 的复合主键与复合外键。`orders` 引用 `(tenant_id, customer_id)`，`shipments` 引用 `(tenant_id, order_id)`，`shipment_events` 引用 `(tenant_id, shipment_id)`。

Repository 的订单归属查询仍必须在同一条 SQL 中匹配 `tenant_id`、`customer_id` 和 `order_no`。数据库约束是写入时的纵深防御，不是读取授权的替代品。

## Alternatives

### 只使用全局 UUID 外键

结构较简单，但数据库无法拒绝跨租户父子关联。

### 只依赖 PostgreSQL Row-Level Security

RLS 可以提供额外读取隔离，但连接角色、事务级 tenant context、后台任务和迁移都需要额外治理。Phase 1 先建立显式谓词和结构约束，待真实认证与运维模型确定后再评估 RLS。

## Consequences

- 所有租户子表的外键和常用索引都会包含 `tenant_id`；
- 写入 Adapter 必须显式携带租户标识；
- 单列 `id` 不再能单独作为数据库外键目标；
- 查询仍需显式租户谓词，代码审查不能因存在复合外键而放松。

## Revisit Trigger

当引入生产身份系统、数据库角色隔离和跨租户运营查询时，评估在此结构之上增加 PostgreSQL RLS，而不是移除现有复合约束。
