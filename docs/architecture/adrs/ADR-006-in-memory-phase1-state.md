# ADR-006: Keep Phase 1 Agent State In Memory

- Status: Accepted
- Date: 2026-08-31

## Context

Phase 1 的目标是证明单个请求内的 Model、Tool、Observation 和 Answer 闭环。持久化 Thread、Message、Step 和 Checkpoint 会同时引入恢复、版本、清理和隐私问题。

## Decision

Phase 1 AgentRunState 只存在于当前请求内存中。运行标识和步骤结果通过结构化日志观察，不实现跨请求历史、Checkpoint 或 Resume。

## Consequences

- Phase 1 不能可靠理解“刚才那个订单”；
- 进程崩溃后当前 Run 不恢复；
- Runtime 控制逻辑可以先被确定性测试验证。

## Revisit Trigger

当单请求 Loop 稳定且需要跨请求对话、长任务恢复或人工暂停时，进入 Phase 3 设计持久化状态和 Checkpoint。
