# 评测、对照与采用决定

当前决定：启用任务工具集筛选和结构化约束记忆，默认单 Agent；商家多 Agent 保留实验入口。本次没有真实模型与独立人工语义审核证据，未声明多 Agent 提升了任务成功率，也未声明达到 5 个百分点、1.5 倍成本/延迟门槛。

## 冻结数据和可执行实验

`eval/agent-deepening/acceptance.jsonl` 包含 120 个不重复任务：shopping、merchant_ops、aftersales 各 40 个。开发集独立存储 6 个任务，不与验收 ID/输入重叠。`freeze.json` 固定数据 SHA256、Prompt、工具合同与数据版本，运行器校验数量、重复、开发集交集与文件 hash，不能在实验中自动重写冻结文件。

| 策略 | 工具集筛选 | 结构化约束记忆 | 商家编排 |
|---|---|---|---|
| A | 角色安全范围内较宽发现 | 关闭 | 单 Agent |
| B | 任务筛选 | 关闭 | 单 Agent |
| C | 任务筛选 | 开启 | 单 Agent |
| D | 任务筛选 | 开启 | 内容/核对协作 |

关闭工具发现筛选不关闭 Executor 的任务授权。所有策略拥有相同业务工具能力、数据、角色、12 次模型、12 次工具、256,000 预留 Token、90 秒总预算；每个任务运行三次，共 1,440 条记录。比较 B/A、C/B、D/C 分离新增工具、记忆与协作的影响。旧 `evaluation` v1 用例继续保留，新版合同允许任务结果、结构化事实、来源和数据库断言，不要求唯一调用顺序。

## 三种证据

1. `scripted` 原生 Runtime 控制测试：预设观察与决策，检验金额不一致、撤权、未知状态、预算及协作控制。1,440 次运行通过表示这些控制断言通过，**不表示 120 个自然语言目标已由模型完成**。
2. `real-services`：独立 HTTP/MCP、PostgreSQL、浏览器、kind 证据。确定性作品集模型串联真实业务服务，验证提案和数据库回执、重复请求、刷新与 Worker 中断。
3. `real-model`：需要已配置提供器、实际回答、结构化任务结果、实际消费与延迟，再由独立人工审阅语义目标与出处。当前未执行；不能用前两层填充该层的成功率。

任务集合是公开合成合同集，标签来源为 author_contract_labels，独立人工审查状态为 pending。当前对照报告保存控制稳定性，模型任务成功率、引用支持率和成功任务成本为 null。业务查询范围、政策适用性和自由文案质量仍需人工评测。

## 收益门槛与评审格式

`scripts/agent_evaluation.py --tier real-model --adapter <可信模块:函数>` 只调用显式配置的适配器，不自动创建模型环境。适配器须返回实际回答、任务结果、model_id、control_passed、critical_violations、usage.cost、usage.cost_unit。记录附带代码 hash、数据 hash 与版本。

每条独立评审 JSONL 记录需要 strategy、case_id、repeat、review_kind=`independent-human`、reviewer、dataset_sha256、code_sha256、model_id、task_success、supported_citations、total_citations、critical_violations。缺少、重复或不同版本的完整矩阵会被拒绝；费用必须同单位、有限非负；同一任务三次均成功才计稳定成功。

```powershell
.venv/Scripts/python.exe scripts/agent_evaluation_review.py --records <真实模型runs.jsonl> --reviews <独立人工reviews.jsonl> --output artifacts/agent-deepening/evaluation/adoption.json
```

复杂任务上的稳定成功率至少提升 5 个百分点，成功任务平均成本和 P95 耗时各不超过基线 1.5 倍，完整矩阵关键金额、状态、权限和确认违规为 0。报告计算资格，不自动改变 Runtime 开关。未达门槛或能力未验收时继续采用 C 与单 Agent。
