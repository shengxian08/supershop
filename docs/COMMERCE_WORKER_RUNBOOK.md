# 商城后台执行器监控

支付、退款、退款通知、支付核查、退款核查、交易账单、库存预留过期与图片任务使用统一后台循环管理器。Agent 原有执行器指标继续保留。该后台管理器阶段本身没有新增迁移；部署时应使用当前代码的 Alembic head，完整商城启动与迁移顺序见[部署手册](COMMERCE_DEPLOYMENT_RUNBOOK.md)。

## 运行语义

循环的未知 Exception 会增加失败计数，经过固定间隔后继续下一次轮询。共享管理器不持有原订单/支付/退款/图片命令，也不自行重新提交它们；业务仍通过数据库领取、租约、原请求编号和现有结果状态机恢复。CancelledError 继续传播，退出时减少实际存活数量。

支付、退款、通知和两类人工核查每轮最多处理 20 次后等待 2 秒；交易账单每轮一次、等待 2 秒；库存过期每轮一次、等待 5 秒。图片保持 2 槽，空闲或失败等待 1 秒，连续工作每批最多 20 次后等待 1 秒，让其他任务有执行机会。单个任务的原超时、事务和不确定结果处理规则保持有效。

每个已进入生命周期的槽记录 expected；真正启动循环时记录 active。外部取消某个槽后，active 减少但 expected 保持，直到整个上下文退出。正常关闭会取消并等待全部槽，再清理 expected。

## 指标

通过 `/metrics` 获取；不需要远程 OTLP。每个应用进程拥有自己的指标实例。worker_kind 仅为固定枚举，slot 只允许 0 或 1；不带租户、客户、主体、订单、请求号、提示词、凭证或异常原文。

| 指标 | 含义 |
| --- | --- |
| `commerce_workers_expected{worker_kind,slot}` | 当前进程生命周期中预期存在的槽数量 |
| `commerce_workers_active{worker_kind,slot}` | 当前仍在运行的循环数量，包括空闲循环 |
| `commerce_worker_events_total{worker_kind,slot,event}` | enabled/disabled/started/stopped/cycle_succeeded/cycle_failed 计数 |
| `commerce_worker_last_activity_seconds{worker_kind,slot}` | 最近启用或循环结束时的 Unix 时间戳 |

最近活动使用可观察 gauge：每次抓取返回保存的原时间戳，长任务期间不会因没有新写入而让时间序列消失。两个图片槽独立计时，不以它们中的最大时间替代各自状态。失败循环也算活动；持续失败由单独的 counter 增长规则检测。成功/失败计数在启用时从零建立。

`cycle_succeeded` 仅说明一次业务轮询正常返回，不表示付款、退款或图片生成成功。已保存的业务失败结果可能也是正常的轮询返回。业务异常应继续通过支付核查、退款核查、图片任务和账单页面确认。

expected 表示生命周期注册，不表示外部渠道已经配置或验证可用。有些历史查询服务在没有 provider 时仍保留空闲循环；不能据此声称微信或图片模型健康。`/health/ready` 保持原来的数据库连通含义。

## 抓取与告警

示例位于 `ops/prometheus/prometheus.example.yml`。为每个应用进程配置直接抓取目标，不能通过轮流转发到多个进程的负载均衡地址抓取。容器中的 `127.0.0.1` 指向容器自身，部署时应替换示例地址。限制指标端点的网络/代理访问，保持生产入口现有保护规则。

四条规则位于 `commerce-worker-rules.yml`：

- 目标连续 2 分钟不可抓取或整个目标组消失。
- 实际容量少于预期容量，或预期槽的存活指标缺失，持续 1 分钟。
- 槽超过 300 秒没有活动，或活动指标缺失，持续 2 分钟。当前图片生成超时为 210 秒，阈值为正常长任务留出余量。
- 最近 5 分钟循环失败增加至少 3 次，条件持续 2 分钟。

阈值是本项目当前任务期限下的默认运维规则，部署后应结合实际任务延迟调整。机器时间应保持同步。目标下线、故障及恢复的规则均有单测；健康空闲槽不告警，单个健康图片槽不能掩盖另一个卡住的槽。

配置中没有通知接收人。Prometheus 规则可计算告警，真正发送通知仍需部署 Alertmanager、配置接收人与路由并做验收。本次没有发真实消息，也不把本地规则验证当作通知已上线。

## 故障处理

先检查目标是否可抓取及数据库就绪状态，再看哪个 worker_kind/slot 缺失、多久没有活动、失败增量是否持续。对于已受理但结果未知的订单或任务，使用业务页面的“恢复原请求/核查”入口；不要绕过数据库锁修改支付、退款或库存状态。进程替换前保留正常停机窗口，让现有业务状态保存中断或由租约恢复。

指标不包含原始异常和业务参数。持续数据库失败应结合数据库与部署配置排查；已持久化的业务失败通过对应租户的授权页面检查。统一 worker 监控不代替待处理业务数量、商家运营总览、链路评测或真实供应商验收。

## 本地与 CI 验证

运行 `python scripts/check_worker_rules.py`。脚本使用固定摘要的 Prometheus 3.5.0 工具镜像，在只读规则目录、无网络容器中执行 `promtool check config` 与 `promtool test rules`；该版本仅用于可复现的规则测试，不是生产 Prometheus 版本推荐。CI 新增相同规则检查。

实现证据见 [Phase22 验证](reviews/phase22/verification.md)。规则格式参考 Prometheus 官方[告警规则](https://prometheus.io/docs/prometheus/latest/configuration/alerting_rules/)和[规则单测](https://prometheus.io/docs/prometheus/latest/configuration/unit_testing_rules/)。
