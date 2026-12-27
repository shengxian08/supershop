# ADR-003: Treat Model Tool Calls as Untrusted Requests

- Status: Accepted
- Date: 2026-08-31

## Context

模型输出可能错误、被 Prompt Injection 影响或包含伪造身份。模型没有业务权限，也不能直接选择任意 Python Callable。

## Decision

所有 Tool Call 必须经过服务器端 Registry 白名单、参数 Schema 校验、ActorContext 注入、超时和安全结果映射。模型参数不能提供可信租户、客户或角色字段。

## Consequences

- Tool Adapter 只调用明确的应用用例；
- Prompt 规则不能替代服务端授权；
- Phase 2 高风险工具将在同一边界后增加确认、幂等和审计控制。

## Revisit Trigger

不撤销此原则。接入 MCP、远程工具或动态插件时，只能加强执行边界。
