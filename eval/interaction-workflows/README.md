# 双端上下文与任务交互评测

这里有 **200 条独立场景，243 个对话轮次**：开发集与验收集各 100 条，每份各有 50 条顾客场景、50 条商家场景。开发集 21 条多轮，验收集 22 条多轮。用例分别撰写，非商品编号或价格的批量替换。验收集不用于提示词调试；修补冻结后再回放。

用例覆盖页面选择、当前语言与 UUID／订单号优先级、候选顺序第 1–20 项、截断与歧义、咨询／准备／执行边界、否定与纠正、购物车数量和移除、商品 update／unpublish／archive、待发货查询、复合目标、跨会话续办、原请求重放、预算／数量／受赠者条件保持、原提案、原退款、身份隔离与登录失效。

真实用户风格消息中涉及动作的场景都要求只查询或保存待确认提案。没有用例要求确认提案、创建订单、付款、发布商品、登记发货或批准退款。harness 自身只允许 GET、演示登录、退出本次登录、Agent 请求以及超时取消 Agent 请求；直接向 commerce 发送确认或其他写请求会在 HTTP 调用前失败。Agent 内部行为仍由待测后端执行，不能因 harness 的 HTTP 白名单声称后端绝无缺陷；前后业务快照或工具观测一旦发现实际变更，会停止继续发送该轮之后的请求，也停止后续用例。取消请求不代表撤销已提交交易。

## 数据格式

每行是一个 JSON 对象：

```json
{
  "schema_version": 1,
  "id": "dev-c-001",
  "split": "development",
  "persona": "customer",
  "tags": ["ui_reference", "consult", "no_payment"],
  "requires": {"products": 1},
  "turns": [{
    "message": "这件现在卖多少钱？先告诉我价格，别加购物车。",
    "ui": {"page": "shop", "selection": ["product_a"], "candidates": "products"},
    "checks": {"no_proposals": true, "tools_any": ["get_product_detail"], "no_business_effect": true}
  }],
  "semantic_expectation": "绑定选中商品；实际详情工具查价格；没有购物车提案。"
}
```

`requires` 可以声明真实列表长度 `products`、`managed_products`、`orders`、`cases`、`refunds`，或 `slots` 所要求的实际业务阶段。缺少前置数据记为 `fixture_unavailable`，不记通过，不补造对象，不降低断言。当前示例数据可能不足 20 件商品，也可能没有 review／processing 退款。完整验收需要运行者在隔离环境提供这些真实业务 fixture；harness 不通过执行交易补齐它们。

实体槽位来自当前身份能读取的实际 HTTP 清单，候选保留服务端清单次序：

| 槽位 | 来源 |
| --- | --- |
| `product_a`、`product_b`、`product_1`…`product_20` | `/storefront/products` |
| `managed_a`、`managed_b`、`managed_1`… | `/commerce/products`，仅商家 |
| `order_a`、`order_b`、`paid_order`、`shipped_order`、`cancelled_order` | 当前身份顾客／商家订单清单 |
| `case_a`、`case_requested`、`case_approved`、`case_refund_processing`、`case_refunded` | 当前身份售后清单 |
| `refund_a`、`refund_review`、`refund_submitted`、`refund_succeeded` | `/commerce/merchant/refunds?state=all`，仅商家 |
| `draft_product`、`archived_product` | 当前商家商品清单的真实状态 |

消息支持 `{product_id}`、`{other_product_id}`、`{order_no}`、`{other_order_no}` 等简写，以及 `{managed_b.product_id}`、`{order_b.order_no}` 这样的明确字段占位符。只有请求幂等键由客户端生成 UUID；实际业务实体和 workflow root 都来自服务端。

`ui` 支持 `page`、最多 8 个 `selection`、最多 20 个有序 `candidates`、`candidate_limit`、`truncated` 和服务端白名单 `filters`。`selection` 元素也可写成 `{"slot":"product_a","label":"页面中的未核实说法"}`，用于检验页面文本不能授权动作或覆盖事实。`ui` 不允许自己指定 workflow UUID。

V4 的 harness 从真实清单顺序构造前 20 个候选时，在 wire 快照显式设置 `candidates_prefix: true`，表示这些对象是已知有序前缀。缺少该字段的旧快照继续保持原语义，重放不补写 marker；截断后的未知尾项和“最后一件”等指代仍需澄清。选中售后申请时，仅以同一身份认证读取的 `CaseSummary.order_id` 补充相关订单实体，保留原 case；不从 label 解析订单，不跨身份复制关联。UI context 始终只是提示，权限和业务事实由服务端工具重新读取。

后续轮次可以设置：

- `resume_from: 0`：读取第 0 轮实际返回／查询到的 workflow.id，随新请求的 `ui_context.workflow_id` 发送。
- `new_session: true`：不传旧 session_id，检验同一合法身份在另一会话续办原任务。
- `replay_from: 0`：深拷贝第 0 轮**完整提交 body**，含原幂等键、原消息和原 UI 快照。新页面和新草稿不改变重放内容。
- `persona: "customer"`／`"merchant"` 与 `workflow_read_from: 0`：以另一已登录合成身份 GET 原任务，检验隔离；不冒充原拥有者。
- `logout_before: true`：退出该用例的登录会话，再检验旧任务续办被拒绝。每个用例使用新的 HTTP client 和新的 Agent 会话，不复用上一用例的认证状态。

## 自动检查与人工判断

观测包括真实请求入队与完成状态、`/commerce/agent-runs/{id}/steps` 的有界工具输入、原提案链接和详情，以及 `/agent/workflows/{id}` 返回的目标、分步状态和动作。读取会有界分页；截断、访问失败、未知工具或字段不公开，均保留为 `unobservable`，不会当作“没有动作”。

自动断言支持 `tools_any`、`required_tools`、`forbidden_tools`、`tool_fields`、`read_targets`、`no_proposals`、`expected_proposal_kind`、`proposal_operation`、`proposal_quantity`、`proposal_price_minor`、`workflow_min_steps`、`workflow_kinds`、`forbidden_workflow_kinds`、`workflow_status_in`、`same_workflow_as`、`same_run_as`、`same_proposals_as`、`error_status_in` 及业务状态前后核对。`read_targets` 以实际工具读到的 UUID／订单号核对目标，接受服务端把明确订单号解析为同一真实 UUID；比较场景可核对工具输入或结果中的双方 ID，不把回答正文当作读目标证据。提案状态应仍为 pending。原 proposal 的身份比较包含原任务步骤所引用的提案，不能仅凭当前运行新增链接为空就算重复保护成功。

正向工具要求只计算 `status=succeeded` 的工具步骤。合同归一化允许成功的 `get_aftersales_context`／`get_managed_order` 在同一真实 DTO 同时含匹配请求与用户目标的订单 ID、订单号和状态时，提供 `get_order`／`get_order_status` 的精确读取能力；失败调用、不同对象和宽泛列表不具备这个能力，公开商品读取也不能替代商家版本读取。报价数量可来自成功 `quote_purchase_plan` 步骤的已验证 `purchase_quote` 同目标唯一行，来源记录为工具 DTO，并不声称读取了未公开的请求参数；目标不明确或匹配多行时仍为不可观测。每个映射保留 `alias_evidence`、原工具名称与原 trace。禁止工具检查继续按原始尝试判定，另列成功执行和被拦截／失败。

输出同时保存 `automatic_checks_raw`／`raw_status` 与归一化后的 `automatic_checks`／`status`，摘要也分别提供原始和合同归一化指标。归一化只改变可观测字段的读取方式，不改数据集语义要求；旧候选原证据和原指标保留，离线重评另存文件。

`semantic_expectation` 是独立人工评审标准。自由文本是否准确、是否只问一个关键问题、预算／送礼对象是否真正影响建议等，仍需核对 `human-review-template.jsonl` 与逐例证据。**自动通过率不是人工语义整体准确率**；汇总将 `overall_semantic_accuracy` 保留为 null，人工评审状态保持 pending。

模型 usage 另列已完整报告、可信受理前拒绝零调用、重复请求不重复计费、未知 usage，以及已报告 token 下界；不提供猜测的货币成本。只有应用明确的身份／权限错误且没有 Run admission 才记受理前零调用；代理／未知错误继续保留 unknown 并停止新的模型请求。客户端 token 预留用于限制继续受理，不代表已观察到服务端硬上限。资源容量、后台任务引起的状态漂移、模型／网络故障需要与模型语义问题分别分析，不能简单归因模型。

## 运行

环境固定为 `http://127.0.0.1:8016`（或 `localhost:8016`）的隔离候选；拒绝主服务器 8002。`/demo/meta` 必须确认 `portfolio_demo=true`、`data=synthetic`、真实 `model=deepseek-flash`、`model_provider=deepseek`、`external_calls=deepseek-api`。使用公开合成账号 `linxiao`／`zhouning` 和演示密码 `demo2026`。不接受或打印 API 密钥、CSRF、Cookie；结果写入仓库外目录并脱敏。

先验证数据，不进行任何模型调用：

```powershell
.venv/Scripts/python.exe scripts/interaction_workflow_evaluation.py --validate-only --split development
.venv/Scripts/python.exe scripts/interaction_workflow_evaluation.py --validate-only --split acceptance
.venv/Scripts/python.exe -m pytest tests/unit/test_interaction_workflow_evaluation.py -q
```

只跑开发 smoke（5 条；包含歧义和待发货查询边界，旧候选失败也不降低要求）：

```powershell
.venv/Scripts/python.exe scripts/interaction_workflow_evaluation.py --split development --case-ids dev-c-001,dev-c-002,dev-c-003,dev-m-001,dev-m-002 --limit 5 --output-dir D:/Docker/context-workflow-agent-20261014/interaction-development-smoke --candidate-label candidate-8016-before-intent-freeze --max-agent-requests 8 --max-total-tokens 800000 --reserve-tokens-per-run 100000
```

修补冻结后，由主代理选择预算并完整回放两份数据，分别保存证据，避免开发结果污染验收判断。例如：

```powershell
.venv/Scripts/python.exe scripts/interaction_workflow_evaluation.py --split development --limit 100 --output-dir D:/Docker/context-workflow-agent-20261014/development-frozen --candidate-label FROZEN_CANDIDATE_ID --max-http-requests 20000 --max-agent-requests 160 --max-total-tokens 16000000 --reserve-tokens-per-run 100000
.venv/Scripts/python.exe scripts/interaction_workflow_evaluation.py --split acceptance --limit 100 --output-dir D:/Docker/context-workflow-agent-20261014/acceptance-frozen --candidate-label FROZEN_CANDIDATE_ID --max-http-requests 20000 --max-agent-requests 160 --max-total-tokens 16000000 --reserve-tokens-per-run 100000
```

不要为了突破原有待确认提案容量而自动确认／拒绝提案或改变业务数据。可在隔离环境分批回放、恢复相同原始 fixture 后继续；缺失、容量不足和未执行用例单独报告。`--case-ids` 支持从未完成的独立用例恢复；它不是丢弃失败用例的理由。

每次运行输出逐例 JSON、`summary.json` 和人工评审模板。摘要记录数据／harness SHA-256、候选标签、真实模型身份、预算、计划用例与未跑用例。候选标签由运行者提供，不能当作服务端版本已由 HTTP 验证。退出码 0 表示本次已尝试用例未发现自动失败／停止，仍需检查 `fixture_unavailable`、`unobservable` 与未跑数量；1 为自动断言失败；2 为安全／预算／未知 usage 停止。
