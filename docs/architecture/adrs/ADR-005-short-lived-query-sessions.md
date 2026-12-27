# ADR-005: Use Short-lived Sessions for Agent Queries

- Status: Accepted
- Date: 2026-08-31

## Context

Agent Run 在数据库查询之间还会等待模型。如果一个请求级 Session 在首次查询后保持事务，可能长期占用连接并产生 idle-in-transaction。

## Decision

Async Engine 和 Connection Pool 由应用生命周期共享；每个 Phase 1 Query Repository 方法通过 Session Factory 创建短 Session，执行查询、映射 Read Model 并立即关闭。模型调用期间不持有数据库 Session。

## Consequences

- 一个 Agent Run 的多个 Tool 查询彼此独立；
- 查询端口不能返回依赖 Session 的 ORM 对象；
- Phase 2 多表写入不能沿用每方法独立提交，而应引入 Unit of Work。

## Revisit Trigger

当一个读取用例必须获得跨多个查询的一致快照时，设计显式 Read Transaction，而不是扩大所有 Session 的默认生命周期。
