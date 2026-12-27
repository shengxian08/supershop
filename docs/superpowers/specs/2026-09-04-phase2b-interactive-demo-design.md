# Phase 2B — Interactive Demo & Portfolio Release

日期：2026-09-04。状态：已依据用户附件确定实施范围；完成状态由最终审计证明。
基线：`141b78f`，工作区初始干净，分支 `codex/phase1-3-tool-boundary`。
权威需求：本任务附件 `6807b338-c6c2-42d2-8021-6c2e2733607d/pasted-text-1.txt`。

## 目标与约束

将 Phase 2A 后端交付为可启动、浏览器可交互、完成轮次可恢复、有离线演示和可选真实 OpenAI 的作品集。最高结论是 **staging candidate + interactive demo**。不引入支付、退款、取消、库存写入、Ledger、Outbox、Queue、Worker、Redis、Kafka、RAG、向量库、Kubernetes、管理后台、WebSocket、SSE、隐藏推理展示、公网部署或真实客户数据。

保留 POST /agent/chat、GET /agent/sessions/{id}、GET /agent/sessions/{id}/runs、health、metrics、Production EntryPoint、JWT/OIDC Resolver、PersistentAgentChatService、Runtime、ModelProvider、四工具、Repository、SessionStore 和现有安全/架构合同。不得恢复或复制暂停实现；暂停代码只作历史审查参考。

## 方案比较与选择

1. **采用同源 Demo factory + React/Vite 静态构建**：生产入口不挂载 UI；浏览器只请求相对 API 路径；无 CORS 或额外代理，Docker 可多阶段构建。
2. 独立静态容器与反向代理：增加配置、网络及生命周期，当前没有独立扩缩容需要，不采用。
3. 无构建 HTML/ES Module：可作为没有 Node 时的降级，但本机 Node 24.15.0/npm 11.12.1 已有；采用类型化 React 与完整前端测试。

## 数据路径与入口隔离

```mermaid
flowchart LR
  UI[浏览器 React UI] --> API[Demo 同源 API]
  API --> Actor[服务器 StaticActorResolver / Demo only]
  Actor --> App[PersistentAgentChatService]
  App --> Store[PostgreSQL SessionStore]
  App --> Runtime[AgentRuntime]
  Runtime --> Provider[Deterministic Demo / OpenAI Responses]
  Runtime --> Registry[ToolRegistry / ToolExecutor]
  Registry --> Tools[四个只读 Tool]
  Tools --> Query[Query Service / Repository Port]
  Query --> PG[PostgreSQL Adapter]
  Prod[独立 Production EntryPoint] --> JWT[JWT/OIDC ActorResolver]
  JWT --> App
```

Demo factory 只允许 development/demo，拒绝 production，包括用户所述 `APP_ENV=production`。现有规范环境变量为 `ECOMMERCE_AGENT_ENVIRONMENT`；两者冲突时不得削弱拒绝。生产环境拒绝任何显式 Demo 设置。Demo 模块不能成为 production 入口或 Runtime 的依赖。Bootstrap 负责具体资源组合，不在 import 时创建 Settings/App/Engine/HTTP 客户端或发网络请求。

Demo lifespan 拥有真实 Engine、SessionStore、ReadinessProbe、遥测和可选模型 HTTP client；复用现有 cancellation-resilient cleanup，逆序关闭，失败输出固定安全错误。不从启动 factory 自动迁移或播种。日志使用现有安全配置，显式记录受控 demo mode 事件。

`GET /demo/config` 仅 Demo factory 提供公开只读模式说明：environment、provider、deterministic 布尔值与明确模式提示；无身份、URL、密钥、内部配置。无 HTTP seed/init 接口。静态资源仅 Demo factory 挂载，API 路径优先于静态路径，不把任意未知 API 路径回退为 HTML。

## T1 安全读取合同

现有 GET Session 保留最近十个完整对/128 KiB 的上下文与 history_truncated。它不等于可分页浏览全部历史，因此新增两条读取合同，不改旧接口。

### GET /agent/sessions

`limit` 为十进制整数 1–50，默认20；`cursor` 可空、最长256字符，严格格式检查。响应 `{sessions, has_more, next_cursor}`。列表项只包含 session_id、status、created_at、updated_at、last_activity_at、version，不包含 prompt、所有者或历史。按 `(last_activity_at DESC, session_id DESC)` 排序，用 keyset 游标继续。每次请求都用 Actor 的 tenant/customer/subject SQL 谓词；游标不是授权凭据。空列表不泄漏其他 Actor 的 Session。

### GET /agent/sessions/{session_id}/turns

`limit` 默认20、范围1–50，单位为**完整 user/assistant 对**，不允许拆开一轮。响应 `{turns, has_more, next_cursor}`；每项只含 run_id、completed_at、messages（恰好 user、assistant 两条 role/content）。按完成轮次序号升序。只读取 SUCCEEDED Run 的完整文本对；页面累积不影响 Runtime 的历史裁剪。整页文本预算仍为128 KiB，触及预算在完整对边界截断并返回下一页游标；单条文本遵守原持久化限制。

游标是版本化、有长度限制、类型和用途校验的 base64url 位置，Turn 游标绑定 session_id；不含身份或文本。游标内部的位置不能代替 SQL 所有权检查。无效游标/limit 固定422，不回显输入。跨 tenant/customer/subject 与不存在统一404。稳定排序保证静止数据集无重复/遗漏；Session 活动更新会改变排名，不承诺跨请求数据库快照。

SessionStore Port 增加明确只读返回类型；Application 包装读调用并复用遥测；API 只访问 Application。所有查询在带 statement/lock timeout 的短事务内完成，返回前释放连接，原生连接拒绝继续归一化为503。Run 复用既有有界 limit/offset 接口，不扩展为推理轨迹。

## T2 演示数据与模型决策

固定演示租户 A/B、客户和商品 UUID；商品和物流名称明确含 Demo，全部合成。显式 `seed_demo_data.py --tenant-id <allowlisted-demo-UUID>` 一次仅操作指定租户；启动脚本按需分别调用 A/B。当前 Tenant 表只有 UUID，没有名称/标志列；已有 allowlisted tenant 必须同时具有预期的规范 Demo 商品 ID/SKU/名称与客户锚点，否则拒绝，避免将普通租户的 UUID 碰撞当成演示环境。不为此增加 Demo-only Schema。播种不清库、不删数据、不覆盖其他 tenant，重复执行不增加行数并保留原始记录。

数据涵盖多个上架商品、下架商品、同 SKU/订单号的双租户记录、自己的订单、其他客户订单、与目录当前价不同的历史价格快照、物流事件，以及只存在于 B 的商品。无真实姓名、地址、电话、邮箱、支付信息。

`ECOMMERCE_AGENT_DEMO_PROVIDER` 只允许 deterministic/openai，Demo 缺省 deterministic；身份仅由服务端 Demo 配置读取，默认固定演示 Actor。Settings 中 Demo 字段缺省为空，生产环境显式配置任一字段均拒绝。

deterministic provider 是无共享 Run 可变状态的 ModelProvider，仅替换模型决策；从当前请求消息与 ToolResult 选择下一工具并生成基于真实结果的可读答案。它不能无视失败 Observation 返回虚构成功，也不能直接查询 DB。综合场景顺序为 search_products → get_product_detail → get_order → get_order_status → answer（五模型步、四工具）。其余场景为单工具或有界组合，支持他人订单、跨租户和下架商品安全拒绝。未识别输入返回能力范围提示。页面显示“离线确定性演示，不代表真实模型效果”。不建立远端 HTTP client 或 OTLP 出网；不使用 CDN、远程字体、分析脚本。

openai 模式复用现有 Responses Adapter，服务端 key/model 必需；缺失拒绝启动，无自动回退。用户可以选择该模式，但本阶段验收不发真实付费调用；配置方式和费用明确说明。前端无模式切换 API、Key 输入或身份选择器。

## T3/T4 浏览器功能与安全

全屏工作台：顶部项目名、Demo 明显标志、deterministic/openai、live/ready；左侧新建会话、当前 Actor 会话时间/状态和分页；中部 user/assistant 完成消息、快捷场景、输入/发送、加载/错误/重试；右侧安全 Run 元数据。窄屏堆叠侧栏/聊天/Run，保持可访问操作。

新建会话先创建本地空白草稿，首次发送通过原 POST /agent/chat 分配服务端 Session。无需额外空 Session 写 API。历史与列表来自服务器，页面刷新从 URL 中的 session UUID 或用户选择重新读取；URL 非授权。消息只用 React 文本节点，不用 dangerouslySetInnerHTML 或不受控 Markdown。Run 显示 session_id/run_id/trace_id/status/started_at/completed_at/model_step_count/tool_call_count/failure_category，缺值显示明确空态，不伪造耗时或成功指标。

快捷按钮只填自然语言，不直接调用 Tool。五个主要按钮：搜索耳机、查看商品详情、查看订单、查看物流、综合四工具查询；拒绝演示在可见场景说明或附加按钮中提供。

类型化 fetch client 校验允许的响应字段，丢弃未知字段，禁止打印响应或异常。请求体只构造 message/client_request_id/可选 session_id。每次**新操作**生成 UUID；超时/网络失败后的手动重试复用完整原始请求体及 request ID，首次无 Session 的重试仍不补 Session ID。保留一个待重试请求并防止重复提交；无无限重试。HTTP timeout 明确，AbortController 在卸载/选择变化时释放请求；过期响应不能覆盖新选择。

401/403/404/409/422/429/502/503/504 及网络错误均映射固定中文消息；409 可区分受控 code，不渲染服务器任意 message。用户可以重试或开始新请求；按钮状态与键盘 focus 可预期，Enter 发送、Shift+Enter 换行、中文 IME 合成时不发送。无浏览器存储 Secret/JWT/Prompt；不把 Key、私钥、连接串、Header、continuation、原始 Tool 参数/Observation 放到 bundle/console/日志/span/metric 标签。

视觉使用统一背景、字体、间距和细边框，将技术元数据局限于用户要求的 Run 区；不增加营销页、商品直查后台或虚构统计。Image Gen 概念及桌面/移动截图将作明确视觉验收证据。

## T5 Docker 与启动停止

多阶段前端构建仅消费前端源码/lockfile，无服务器环境注入。Demo runtime 非root；production 默认镜像/入口行为保持兼容，静态 Demo 资源不在 production 自动暴露。Compose 增加清晰 Demo profile/独立资源名，避免 Demo seed 指向既有业务数据库。提供 PowerShell `start_demo.ps1` 和 `stop_demo.ps1`，不全局安装软件。

启动步骤：生成或复用受控本地 Demo 凭据 → 构建 → PostgreSQL健康 → 显式migration → 对指定Demo tenant幂等seed → Demo API/静态资源 → live/ready/首页200 → 输出loopback浏览器地址。停止仅处理已标记的本项目 Demo 资源；默认保留Demo数据，明确参数才删其专用卷；不全局prune、删除未知资源或影响其他项目。生产Compose密码仍需显式注入，中文目录用稳定project name。

## 验收矩阵

| 范围 | 必需证据 |
|---|---|
| 基线 | 当前 Git/依赖/949项实际基线/类型检查/迁移/Compose/Node npm，记录真实失败与复验 |
| API | 真PG读取隔离三维、分页limit/cursor、稳定顺序/字节预算、无prompt列表、短连接/timeout/503 |
| Demo | production拒绝、production无Demo路由/static、配置严格、import无资源、生命周期清理、deterministic无公网、openai缺key失败 |
| Seed/Provider | 重复计数不变、其他tenant不变、四工具数据快照和拒绝、答案消费真实Observation |
| 前端 | 类型和固定错误、新/旧会话、发送/重复禁用、手动重试ID、刷新、Run白名单、XSS/隐藏字段/console、键盘可访问性 |
| 浏览器A | 真PG+迁移+Store+Application+Runtime+Registry+四Tool+Repository；五步四工具结果、ID、数据库完整对 |
| 浏览器B/C | 刷新恢复；关App1后同PG启动App2继续旧会话 |
| 浏览器D | 第二Actor访问同Session与不存在同404，界面不反射差异 |
| 浏览器E | bundle/console/server logs/span/metric labels 中无各类敏感sentinel，远端仅模型行为替换 |
| Docker | 当前源码新镜像、migration/seed、首页/live/ready、非root、graceful、专属资源精确清理 |
| 文档 | 三ADR、README首段五边界、运行手册、架构图、3分钟演示、面试问答、2–3条真实简历描述 |
| 完成 | 全部Python/Node/Playwright命令、独立审查闭环、最终逐项审计、commit和status、外部调用/部署/资源事实 |

所有生产行为更改先 RED 并检查失败原因，再 GREEN、聚焦回归、完整回归、独立审查。不得修改测试只为迁就不同终态，不用旧镜像证据替代当前构建。不得 merge/push/rebase；保留未涉及文件和其他Docker资源。
