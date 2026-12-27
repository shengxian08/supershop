# ADR-004: Query Repositories Return Read Models

- Status: Accepted
- Date: 2026-08-31

## Context

Phase 1 全部是只读查询。向上层返回 ORM Model 会泄漏持久化结构、延迟加载和 Session 生命周期。

## Decision

CatalogQueryRepository 和 OrderQueryRepository 返回面向用例的不可变 Read Model，不返回 ORM Model、RowMapping 或通用字典。接口不继承通用 BaseRepository。

## Consequences

- 查询可以只读取必要字段；
- Session 关闭后结果仍可安全使用；
- Tool Adapter 不会接触数据库内部字段；
- Command Repository 将在需要 Aggregate 和写事务时单独设计。

## Revisit Trigger

当 Phase 2 引入订单或退款状态写入时，为命令路径设计 Aggregate Repository；不改变查询端口的投影职责。
