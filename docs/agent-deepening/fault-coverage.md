# 故障覆盖与证据边界

| 故障 | 可执行覆盖 | 证据层与结果 |
|---|---|---|
| 伪造金额、错误类型、未知总价、过期观察 | `tests/agent/runtime/test_task_results.py` 与 `test_task_modes.py` | scripted；只接受当前实际成功观察的准确结构化字段，自由文本另标未验证。 |
| 超时、错误格式、预算耗尽、子任务失败与取消 | `tests/agent/runtime/`、`tests/tools/` 与 `test_merchant_cooperation.py` | scripted；有界 Runtime、执行器、两个独立只读循环、统一父预算。 |
| 商家撤权与历史泄露 | `tests/integration/sessions/test_task_access.py`、`test_shared_identity.py` | PostgreSQL；运行前/工具前/回放当前角色检查，测试会话跨实例撤销。 |
| 模型等待与终态提交期间撤权 | `test_final_review_contracts.py`、`test_task_access.py`、`test_persistent_service.py` | scripted + PostgreSQL；模型返回、保存终态和同步持久回放分别重新检查角色。 |
| 实际提供器格式、子任务观察、输出预留及实际超额用量 | `test_final_review_contracts.py`、`test_openai_responses_protocol.py` | 本地协议 + scripted；一个首位系统消息，不伪造子任务 continuation，输出 cap 与真实用量受父预算约束。闭合 strict schema 与动态非 strict schema 独立覆盖，真实模型质量未验证。 |
| 跨商品查询、商品列表换序与同实体变价 | `test_task_results.py` | scripted；以实体身份核对观察，其他商品和换序不误使事实失效，同商品当前值变化使旧事实失效。 |
| 商品或政策版本变化、摘要错误、申请重复确认 | `tests/integration/commerce/test_agent_aftersales.py`、既有购物车/商品提案回归 | PostgreSQL；不可变提案、当前版本、确认事务、稳定单据回执。 |
| 同请求号改模式、重复投递 | `tests/integration/api/test_agent_tasks.py`、`test_durable_queue.py`、`scripts/kind_drills.py` | HTTP + PostgreSQL + kind；原请求返回同运行，改模式 409。 |
| 提交后响应丢失 | `scripts/agent_protocol_demo.py` 与既有业务提案集成回归 | real-services；丢弃确认响应后通过原提案 GET 与重复确认核对唯一 case_id。 |
| 停止领取与安全退出 | `test_background_workers.py`、`test_durable_queue.py` | PostgreSQL + scripted；先停止新循环，2 秒完成当前循环，超时取消并记录中断。 |
| Worker 领取后硬中断 | `scripts/kind_drills.py`、`ops/kind/fault_worker.py` | kind；实际持久 Worker、公开等待适配器、Pod UID、领取日志、超时 INTERRUPTED、重放同运行。无实际模型或业务工具提交。 |
| 滚动、回滚、扩缩容、数据库恢复 | `scripts/kind_drills.py` | kind；API 会话跨副本、Worker 3→1→2；另一个数据库恢复与四类表数量对照，源库不覆盖。 |
| 浏览器重连、草稿、售后确认界面 | `scripts/agent_browser_demo.py`、`AgentAftersaleProposal.test.tsx`、`agentTasks.test.tsx` | 浏览器 + scripted；卡片、刷新、历史和草稿，确认按钮由 UI 单测及实际 HTTP 覆盖。 |
| MCP 独立协议客户端 | `scripts/agent_protocol_demo.py`、`tests/tools/test_task_mcp.py` | real-services + scripted；当前任务授权和受限提案，资金执行不向通用客户端暴露。 |

具体结果见 `verification.json`、`evidence/protocol-evidence.json`、`evidence/drill-evidence.json`。本地故障证据不证明所有工具的中途崩溃组合，真实模型能力、生产容量、资金渠道、跨实例灾备及目标环境指标仍待验收。
