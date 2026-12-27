# ADR-002: Keep the Agent Runtime Provider-neutral

- Status: Accepted
- Date: 2026-08-31

## Context

不同模型供应商具有不同的消息、Tool Schema、错误和 Usage 类型。让 Runtime 直接依赖某个 SDK 会使测试和供应商替换变得困难。

## Decision

Runtime 依赖项目定义的 ModelProvider 和标准化响应类型。具体供应商 Adapter 位于 Infrastructure。默认测试使用可编排的 ScriptedModelProvider。

## Consequences

- Runtime 测试不需要外部 API Key；
- 供应商 Adapter 负责协议转换和错误归一化；
- 公共模型类型必须保持小而明确，不能变成所有供应商字段的并集。

## Revisit Trigger

当两个以上 Provider 暴露无法由当前公共类型表达的重要能力时，重新审查公共模型协议，而不是把 SDK 类型直接泄漏给 Runtime。
