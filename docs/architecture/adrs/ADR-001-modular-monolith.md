# ADR-001: Use a Modular Monolith for the Initial System

- Status: Accepted
- Date: 2026-08-31

## Context

项目需要展示清晰的 Catalog、Ordering、Agent 和 Tool 边界，但当前由一个开发者建设，也没有独立扩缩容、独立团队或独立数据所有权需求。

## Decision

第一种部署形态使用一个 Python 代码库和一个 FastAPI 应用，通过模块边界隔离业务。未来的 Worker 可以是同一代码库的独立进程，并复用应用服务。

## Consequences

- 本地开发和端到端调试简单；
- 模块边界必须通过依赖规则和 Review 维持，而不是依赖网络隔离；
- 不提前承担服务发现、RPC 和分布式事务成本。

## Revisit Trigger

当模块需要独立扩缩容、独立部署节奏、独立团队所有权或不同可用性等级时，评估拆分服务。
