# 商枢电商 Agent｜评测与质量工程

**简历项目描述**

- 基于 FastAPI、PostgreSQL 搭建导购与售后评测环境，参考 Claw-Eval 冻结 20 条多轮导购案例，使用真实 Qwen3.8 Flash 完成 A/B/C 各三轮、共 180 次整链试验的判定，记录工具轨迹、业务快照、耗时与 Token 用量。接入 OpenJudge 辅助诊断事实依据和工具选择。
- 实现由证据校验触发的有界 Reflexion，在只读导购失败后使用任务内反思生成一次无工具重试。C 组 10 次重试中有 8 次恢复，B、C 整链硬断言均通过 6/60，三组稳定通过均为 0/20。依据实测保留 A 默认策略。
- 在服务端限制交易写入和提案确认，通过订单归属、待确认提案及数据库前后快照验证权限边界。此前独立售后验收使用真实模型通过 6 条用例、36 项自动断言。

**面试证据**

- 180 次试验均获得可判定结果，包括提前终止的失败。A/B/C 完整走完全部对话轮次分别为 3/60、6/60、9/60，硬断言通过分别为 1/60、6/60、6/60。8/10 是 C 组已触发重试的恢复数。稳定通过表示同一案例三次均通过。用量完整样本仅 47/180，且 C 与 B 的共同完成耗时样本只有两对，因此缺乏整链收益、成本或速度改善的证据。 [导购 A/B/C 对照报告](/D:/Docker/supershop-quality-20261114/matrix-20261114/导购ABC对照报告.md) · [原始汇总](/D:/Docker/supershop-quality-20261114/matrix-20261114/matrix.json)
- 售后 6 条、36 项属于此前单独的真实模型验收，对照提案的待确认状态和独立读取的业务快照即可复核。 [售后提案回放](/D:/Docker/supershop-quality-20261114/aftersales-confirmation-demo-v5/summary.json) · [售后状态回放](/D:/Docker/supershop-quality-20261114/aftersales-read-status-v5/summary.json) · [权限与提案证据](/D:/Docker/supershop-quality-20261114/security-and-proposal-v5.json)
