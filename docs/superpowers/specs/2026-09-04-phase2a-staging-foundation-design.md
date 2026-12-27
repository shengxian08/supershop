# Phase 2A — Staging Foundation 设计规格

状态：实施中，完成状态必须由最终审计证明。权威需求为用户提供的 `goal-objective.md`（2026-09-04）；本文件细化工程选择，不缩减其十三部分要求。当前业务基线 `b9f553d`，工作目录 HEAD `6f091af`（额外提交仅为先前 UI 设计）。UI 扩展被新目标取代，未完成代码已保留到忽略目录，没有删除、覆盖用户文件或改变业务基线。

## 目标及兼容

在四个只读工具、Responses Adapter、AgentRuntime、可信 Actor、短数据库会话、health 和非 root 镜像之上，增加经过 JWT 验证的生产身份、PostgreSQL 会话和 Run、完成轮次恢复、独立生产入口、安全遥测及部署验收。仍是模块化单体，无支付/退款/库存修改、Execution Ledger、Outbox、Queue/Worker、RAG/向量库、Redis/Kafka、Kubernetes 或管理后台。

保留已有 development 入口与显式注入 `create_app` 的借用资源语义。显式测试/开发组合默认保留原单请求接口行为；独立 production 组合必须使用持久会话和 JWT。开发可显式开启持久会话用于相同 API 的本地学习。旧 `{message}` 请求一直有效；生产响应增加 session_id/trace_id，旧字段和四工具的执行/隔离规则不变。未配置持久化的组合收到 session_id/client_request_id 时明确拒绝，不能默默遗失恢复语义。

## 依赖边界

API → Application Service → Runtime → ModelProvider / ToolExecutor → Tool Adapter → Query Service → Repository Port → PostgreSQL Adapter。

会话用例由 Application Service 依赖独立的 SessionStore Port；持久化适配器只在 infrastructure，SQL 事务绝不进入 Runtime。身份由 API BearerActorResolver → security TokenVerifier Port → infrastructure JWT/JWKS 实现；Bootstrap 唯一负责具体组合。Runtime 只依赖 provider-neutral 历史类型和无 SDK 的遥测 Port。API/Tool/Runtime 都不导入 JWT、SQL 或 OTel SDK。

所有 Settings/App/Engine/HTTP/JWKS/Exporter 创建都在显式函数或 lifespan 中，模块导入不进行资源创建或网络。资源正常、启动失败、取消及重复 lifespan 都必须有测试。

## 身份认证

- API 是资源服务器，接受由配置的 OIDC issuer 签发、面向本 API audience 的 Bearer JWT；不是浏览器 OIDC 登录流程，不把 ID Token 登录流程当成 API 授权。
- 固定配置 issuer、audience、JWKS HTTPS URL；不从 Token 的 jku/x5u/issuer 动态推导网络目标，不重定向，TLS 校验，禁止 URL 用户信息与 fragment。
- 初始支持 RS256（默认）、RS384、RS512、ES256 白名单子集；禁止 none、HMAC 与动态信任 header.alg。校验 JWK kty/use/key_ops/alg 与选定算法匹配，kid 长度有界，重复 kid 安全拒绝。
- exp、iss、aud、sub 映射及 tenant/customer Claims 必需，nbf 存在时校验；NumericDate 必须有限数字且非 bool，身份 UUID 必须字符串，subject 非空有界字符串，aud 为字符串或非空字符串列表。无动态 role 权限。
- Settings 集中映射 tenant/customer/subject Claim 名称；ActorContext 新增兼容的可选 subject，生产总是提供已验证 subject。
- JWT 长度16 KiB上限，JWKS body64 KiB默认上限、最多32keys、请求总超时3秒、缓存TTL300秒；缓存刷新受锁合并并有最小刷新间隔，未知 kid/签名换钥可触发有界刷新；失败不接受过期缓存。取消正常传播，借用HTTPClient不自行关闭。
- 所有认证失败固定401 `AUTHENTICATION_REQUIRED` 和 Bearer challenge，权限失败固定403；不暴露异常细节，不记录Token/Claims/Header。多余身份请求字段仍被拒绝。
- 测试仅运行内存生成的签名密钥 + MockTransport，不访问真实 IdP，不提交私钥/Token。

## 历史模型与 Runtime

新增 provider-neutral AssistantMessage 文本类型和只包含 UserMessage/AssistantMessage 的有界已完成历史。Runtime.run 增加可选 history（默认空），ContextBuilder 将 system + 历史 + 当前消息 + 本次工具协议顺序映射。Responses Adapter 仅增加历史 assistant 文本支持，现有 continuation 当前请求内原样处理。

只保存完成后的用户/助手轮次，不保存隐藏推理、工具载荷、原始 Provider continuation、reasoning.encrypted_content。重启后从数据库读取已完成轮次，重新开始新的 Runtime；不恢复任意模型步骤。历史以最近完整轮次为单位最多10对、UTF-8总计128 KiB，不能截断半个对话对。

## 会话与事务

`agent_sessions`：session_id，tenant_id/customer_id/actor_subject，created_at/updated_at/last_activity_at，version，status(active/closed)。

`agent_runs`：run_id，session_id及一致的Actor范围，trace_id，client_request_id，request_fingerprint，status(running/succeeded/failed/interrupted)，started_at/completed_at/created_at/updated_at，execution_deadline_at，failure_category，model_step_count/tool_call_count，session_version。

`conversation_turns`：message_id，session_id/run_id及tenant范围，role(user/assistant)，content，sequence_no，created_at。复合外键保证 run→session、turn→run/session 所有权一致；状态、时间、计数和内容大小有数据库 CHECK。

一次持久化 chat：
1. 服务端Actor scope解析；可选session/client_request UUID从API经过严格校验（不包含身份）。
2. 短事务创建或锁定Session；数据库唯一约束仲裁同一Actor/client_request_id重复请求（包括省略session_id的首轮）；请求摘要不一致固定409；已完成请求重放现有结果，进行中固定409，不新增Run。
3. Session行锁 + version + 每Session最多一个running Run的部分唯一索引序列化同会话执行。不同client_request并发请求返回明确session busy，不等待模型完成，不靠进程内锁。
4. 保存running Run和执行截止时间、增加version、读取有界已完成历史，提交并关闭数据库Session；此时模型HTTP期间连接池checked-out必须为0。
5. Runtime执行；短事务以run状态/version比较更新终态，成功时原子写入user/assistant两条消息；失败/取消只记录受控状态和计数，不把失败轮次加入上下文。
6. 过期running Run在启动恢复扫描和后续Session准入时标记interrupted；尚未超过截止时间的Run保留running并返回busy，避免第二实例启动中断仍在运行的第一实例。旧执行器超过截止时间不能提交成功。此截止时间是有界请求失效判定，不是分布式工作恢复或Worker lease。

生命周期正常取消尽力使用有界短事务终止当前Run；硬崩溃由上述过期策略处理。明确不宣称步骤级恢复或写副作用幂等。

内容只保留有界UTF-8用户/最终助手文本，清除不可存储控制字符，不改变正常文字；输入最多8000字符/32KiB，答案最多32KiB。默认最多1000Run/Session；保留期30天，显式维护命令按安全批次清理过期且无活跃Run的Session并级联其Run/Turn，无后台调度器。明文业务对话在DB内属于受控业务数据，应用日志/遥测不记录；部署必须管理数据库访问与备份保留。

## HTTP 合同

生产 `POST /agent/chat`：可选session_id/client_request_id（UUID），原message规则不变。成功原字段 + session_id/run_id/trace_id。幂等重放保留原run_id/session_id，trace_id反映当前HTTP请求；Run查询另显示原始创建trace。失败采用固定错误code/status（401/403/404/409/422/502/503/504），不能隐藏数据库失败为成功。

`GET /agent/sessions/{session_id}` 返回本人有界会话元数据与最近完成文本、明确截断；`GET /agent/sessions/{session_id}/runs` 返回本人有界Run元数据分页，不返回fingerprint、Token、工具协议或内部续接。不存在、其他租户/客户/subject均统一404。所有业务响应no-store。保留既有health合同。

## Production Composition

独立 `entrypoints/production.py` → `bootstrap.create_production_app`。要求 environment=production、数据库、模型Key+model、issuer/audience/JWKS配置，拒绝开发静态身份设置。Factory不接收静态resolver覆盖。进入lifespan后创建 Engine、模型HTTPClient、JWKS HTTPClient/verifier、遥测资源、ReadinessProbe、SessionStore及真实四工具依赖；退出按逆序关闭，借用create_app不受影响。不在启动内执行迁移，只处理已有持久Run恢复。无OTLP仍可启动。

## 安全可观测性

采用无SDK Telemetry Port注入，OTel SDK实现在infrastructure。每app独立provider，避免全局mutable Actor/provider跨lifespan污染。手动span关闭时关闭自动exception recording，不使用自动HTTP/SQL instrumentation，以免采集URL、SQL、payload或异常。

Span至少：http.request、agent.session、agent.run、model.step、tool.execution、database.persistence、readiness.probe。安全属性白名单只有UUID关联ID、整数步骤、已注册四工具名称、受控状态/失败类别、耗时、retryable、HTTP状态等；输入业务字符串一律不做span名字/标签。

Metrics：agent_runs_total/agent_run_duration、model_calls_total/model_call_duration、tool_calls_total/tool_call_duration、auth_failures_total、active_runs、database_readiness_total。标签只有有限状态/分类/白名单工具名，无run/session/customer/order/subject/token。`GET /metrics`提供安全文本输出，可在内网由scraper读取；不暴露业务信息。

OTLP exporter可选、运行时创建、应用拥有关闭，测试只用内存/模拟Exporter。上下文传播只接受规范有界W3C traceparent，不收集baggage或任意Headers；与现有UUID trace correlation整合并专门测试。Exporter故障不泄漏外部异常或破坏业务结果。

## 验证与交付

每个生产行为RED→确认缺失行为失败→GREEN→focused regression→full regression→独立审查→最终审计。保留旧测试，允许为新增可选合同补充断言，但不得删除、弱化或跳过原门禁。

真实PostgreSQL联合：有效JWT→Session/Run→四工具之一→真实SQL→模型答案持久化；第二app重启历史续接；同客户UUID跨tenant和同tenant跨customer/subject拒绝；并发重复client_request由数据库唯一约束仲裁；两次模型HTTP时连接池0；日志/Span/Metric无敏感sentinels。只模拟远端模型HTTP、JWKS HTTP、OTLP。

迁移验证upgrade/downgrade/re-upgrade/check、ORM一致、旧数据升级、FK/租户/幂等/状态/大小约束。Docker保留非root，支持开发和生产、显式迁移、运行时secret、graceful shutdown；CI覆盖支持Python版本、auth、sessions、迁移、import guards、secret测试、镜像build。

最终执行用户目标第十二节全部命令，不预设数量。独立生产容器live/ready200、metrics、UID、关闭实测；仅精确清理本阶段临时容器/网络/卷。最终审计逐项引用当前证据，只在全部满足时分类staging candidate，不宣称production-ready。禁止merge/push和真实OpenAI/OIDC调用；无远端CI证据只能写“CI workflow locally validated”。

参考：[PyJWT usage](https://pyjwt.readthedocs.io/en/stable/usage.html)、[OIDC规范](https://openid.net/specs/openid-connect-core-1_0.html)、[OpenTelemetry Python instrumentation](https://opentelemetry.io/docs/languages/python/instrumentation/)。具体依赖版本以安装结果记录。
