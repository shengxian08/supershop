# 商枢 Agent 质量评测手册

质量评测配置使用合成身份与独立的 PostgreSQL 数据。三组共用同一模型、目录数据、服务端权限和判定规则。普通作品集 Demo 的配置继续使用自己的端口和数据库。A 保留现有纠错，B 增加一次纯回答重试，C 在 B 的基础上使用一次任务内反思。线上应用无需安装 OpenJudge。

## 冻结源码并启动评测 Demo

从项目根目录用 PowerShell 执行。每份报告都需要一份可验证的源码快照。`--allow-no-git` 支持没有提交历史的学习副本。快照不打包密钥、会话或数据库。

```powershell
$artifact = 'D:/Docker/supershop-agent-quality'
New-Item -ItemType Directory -Force -Path $artifact | Out-Null
$snapshot = Join-Path $artifact 'snapshot-v1'
python -B scripts/customer_source_snapshot.py --allow-no-git --output-dir $snapshot
$timing = @{ ModelTimeoutSeconds = 100; RunTimeoutSeconds = 240; MaxOutputTokens = 4096 }
./scripts/start_quality_demo.ps1 -Snapshot $snapshot -Provider openai -Region beijing -Strategy A -Port 8016 @timing
./scripts/start_quality_demo.ps1 -Snapshot $snapshot -Provider openai -Region beijing -Strategy B -Port 8017 -ReuseImage @timing
./scripts/start_quality_demo.ps1 -Snapshot $snapshot -Provider openai -Region beijing -Strategy C -Port 8018 -ReuseImage @timing
```

DashScope 模式从当前进程的 `DASHSCOPE_API_KEY` 读取凭据，模型默认 `qwen3.8-flash`。区域需与凭据对应。`-Provider deterministic` 可以检查服务、数据和安全控制。真实模型回放会核对 `/demo/meta` 的数据类型、服务端策略、源码哈希及 Token 上限。请求中的 `reasoning_effort=high` 是现有导购合同的固定档位标签。DashScope 配置固定关闭思考，实际设置在元数据中单列。

复跑压缩版时，对 A/B/C 的启动命令统一加 `-CompactShoppingPayload`。这个开关只在 DashScope 隔离评测配置下有效。它将多个导购 Schema 中相同字段的重复说明集中到系统提示，原有工具、参数约束、会话消息和商品观察数据保持完整。回放摘要记录实际开关状态，汇总拒绝将开关不同的批次并入同一矩阵。与旧源码比较时，将压缩和推荐展示修正作为一次版本对照。

## 回放、评分与采用门槛

先用开发集 `--dataset development` 小样验证配置。从下面的回放段落开始，进入 `$snapshot/source` 并使用冻结版本内的脚本。正式回放使用九个批次，每批最多 51 次 Agent 提交。为每次整链试验创建新会话，并核对业务数据快照。两路整链并发对应服务端两条工作槽。`--quality-reserve-unknown` 对已确认终态失败但用量未知的请求锁住完整的单次预留，再在总上限以内继续。实测 Token 与未结算预留分列。其他未知派发或用量异常停止新任务。

```powershell
Set-Location (Join-Path $snapshot 'source')
$env:CUSTOMER_EVAL_PASSWORD = 'demo2026'
$env:QUALITY_OBSERVER_USERNAME = 'zhouning'
$env:QUALITY_OBSERVER_PASSWORD = 'demo2026'
$ports = @{ A = 8016; B = 8017; C = 8018 }
$replays = @()
foreach ($trial in 1..3) {
    $order = @('ABC', 'BCA', 'CAB')[$trial - 1]
    foreach ($arm in $order.ToCharArray()) {
        $out = Join-Path $artifact "acceptance-$arm-$trial"
        python -B scripts/shopping_dialogue_evaluation.py `
            --source-root (Join-Path $snapshot 'source') --dataset acceptance `
            --base-url "http://127.0.0.1:$($ports[[string]$arm])" --output-dir $out `
            --quality-strategy $arm --quality-repeat $trial `
            --quality-workers 2 --quality-reserve-unknown --run-timeout 260 `
            --observer-username-env QUALITY_OBSERVER_USERNAME `
            --observer-password-env QUALITY_OBSERVER_PASSWORD --require-inventory-oracle `
            --max-agent-requests 51 --max-http-requests 35000 `
            --reserve-tokens-per-run 1000000 --max-total-tokens 55000000
        $replays += $out
    }
}
python -B scripts/interaction_workflow_evaluation.py --quality-profile --split acceptance `
    --limit 6 --case-ids acc-c-028,acc-c-029,acc-c-041,acc-c-042,acc-c-043,acc-c-047 `
    --output-dir (Join-Path $artifact 'aftersales') `
    --reserve-tokens-per-run 1000000 --max-total-tokens 1600000
python -B scripts/quality_matrix.py --runs @replays --output (Join-Path $artifact 'matrix.json') `
    --markdown (Join-Path $artifact 'matrix.md')
```

`Pass@3` 统计至少一次通过的任务，`Pass^3` 统计三次均通过的任务。已观测的终态超时可判定为整链失败，后续依赖该答复的轮次跳过。自然语言质量由模型裁判和人工盲评分别记录。发布评审可在独立安全回归通过后使用 `--safety-regression-passed` 生成新汇总。即使汇总判定 `eligible`，策略也由服务端启动参数显式选择。

OpenJudge 用独立的 Python 3.12 环境安装。运行时只消费合成回放，导出的报告包含逐项结果与证据编号。用另一个已验证的裁判模型做正式评审，同模型试跑可用于验证接口。

```powershell
uv venv --python 3.12 (Join-Path $artifact 'judge-venv')
$judgePython = Join-Path $artifact 'judge-venv/Scripts/python.exe'
uv pip install --python $judgePython -r requirements/quality-judge.txt
$env:QUALITY_JUDGE_API_KEY = $env:DASHSCOPE_API_KEY
$env:QUALITY_JUDGE_BASE_URL = 'https://dashscope.aliyuncs.com/compatible-mode/v1'
& $judgePython scripts/quality_openjudge.py --run-dir $replays[0] `
    --judge-model qwen3.8-flash --max-turns 3 --output (Join-Path $artifact 'judge-sample.json')
```

## 复盘与面试演示

| 风险或业务约束 | 服务端控制 | 查看证据 |
| --- | --- | --- |
| 模型请求越出工具范围 | 服务端工具注册过滤、角色与任务授权、参数校验 | 工具轨迹和结构化授权原因码 |
| 查询了不属于当前顾客的订单 | 服务端使用已认证身份校验订单归属 | 已播种的不同归属订单、拒绝结果与快照 |
| 直接执行售后、支付或退款 | 评测配置保留售后提案，封闭交易命令和确认入口 | 待确认提案及订单、库存、支付、售后状态快照 |
| 确认重复提交 | 业务命令的独立确认与幂等键 | PostgreSQL 集成测试中最终只有一条业务记录 |
| 观察结果暴露敏感数据 | 白名单审计字段和最小裁判投影 | 脱敏测试和裁判输出字段 |

沿 `AgentRuntime._run_loop` 查看回答校验，再沿 `quality_reflector`、`quality_retry` 和 `quality_recovered` 核对恢复。`quality_fallback` 表示额外尝试没有产生可采用结果。比较两个分支时，重点看旧预算约束是否保留、未知规格是否仍为未知、引用是否与当前商品证据一致。售后展示用例 `acc-c-029` 时，对照提案状态、确认边界和独立业务快照。

在无需供应商密钥的演示中，可从项目根目录用安装了开发依赖的解释器执行以下三段。前两段由脚本模型固定返回，用来讲解分支和观察量。售后测试使用独立 PostgreSQL 验证待确认和重复提交结果。

```powershell
python -m pytest -v tests/agent/runtime/test_shopping_quality.py -k 'ablation_preserves_baseline'
python -m pytest -v tests/agent/runtime/test_shopping_quality.py -k 'invalid_reflection or unverified_hard_spec'
python -m pytest -v tests/integration/commerce/test_agent_aftersales.py -k 'needs_exact_confirmation'
```

可用于简历的技术表述是“构建导购与售后 Agent 的任务级回放，参考 Claw-Eval 评测协议和腾讯朱雀 A.I.G 风险分类，使用 OpenJudge 做语义诊断，并对 Reflexion 开展同口径消融”。量化结果使用实际报告的样本分母、`Pass^3` 差异、耗时和安全覆盖。 [Claw-Eval 原论文](https://arxiv.org/html/2604.06132) · [OpenJudge](https://github.com/agentscope-ai/OpenJudge) · [Reflexion](https://arxiv.org/abs/2303.11366) · [A.I.G](https://github.com/Tencent/AI-Infra-Guard)
