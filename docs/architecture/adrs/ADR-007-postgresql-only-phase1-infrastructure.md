# ADR-007: Use PostgreSQL as the Only Phase 1 Data Infrastructure

- Status: Accepted
- Date: 2026-08-31

## Context

四个 Phase 1 Tool 都是同步只读查询。Redis、Queue 和 Worker 没有需要解决的副作用或后台任务问题。

## Decision

Phase 1 只引入 PostgreSQL、SQLAlchemy 和 Alembic。Redis、Queue、Worker、Execution Ledger 和 Outbox 延后到第一个高风险写操作。

## Consequences

- MVP 依赖更少，故障范围清晰；
- 不能把 Phase 1 描述为具备后台退款可靠性；
- PostgreSQL 查询和租户隔离会获得更充分测试。

## Revisit Trigger

Phase 2 加入 `refund_order` 或 `cancel_order` 时，引入 Execution Ledger、Outbox、Queue、Worker、Lease 和 Reconciliation。
