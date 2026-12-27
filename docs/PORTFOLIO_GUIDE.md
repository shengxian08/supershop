# 电商 Agent 作品集与面试指南

本指南帮助面试官在 5 分钟内确认项目能运行，也帮助讲解者在不同时间长度下准确说明工程价值。所有演示身份、商品、订单、运单和 provider 状态都是合成数据。作品集入口不调用真实 OpenAI、Images、微信、OIDC 或承运商，也不代表项目已投产。

## 30 秒版本

> 我做的是一个单商家自营商城 Agent。模型可以查真实 PostgreSQL 业务数据，并准备商品、购物车和发货提案，但没有确认、结算或支付工具。用户在 React 页面核对差异并明确确认后，FastAPI 应用服务会重新检查身份、权限、版本和业务事实，再用同一事务提交业务修改、回执和提案终态。这个 Demo 用 Docker 一条命令启动，顾客和商家权限分离；外部模型、微信和物流均明确本地模拟，Images 与 OIDC 禁用，核心 HTTP、PostgreSQL、事务与浏览器闭环是真实运行的。

## 3 分钟版本

| 时间 | 操作 | 要说明的工程事实 |
| --- | --- | --- |
| 0:00–0:20 | 打开 `/demo`，指出页面顶端“合成数据、本地模拟、仅限本机” | 独立 Portfolio 组合根；不依赖 `.env` 或真实密钥，不把模拟外部渠道称为真实验收。 |
| 0:20–1:20 | 顾客进入 Agent，发送购物车推荐问题，打开提案并两步确认，前往购物车 | 模型只准备提案；确认是独立受保护命令。服务端重查 tenant/customer/subject/source_run、商品和购物车版本，同事务提交数量、回执和终态。 |
| 1:20–2:10 | 切换商家，打开工作台；用 Agent 准备价格修改，展开运行详情与差异 | 商家权限来自服务端签名身份；运行详情显示可审查步骤，不暴露隐藏推理和原始工具参数；stale/expired/拒绝都有持久状态。 |
| 2:10–2:45 | 演示发货后顾客物流、整单售后和商家人工审核 | 已发货先退货验收；没有固定期限、运费归责或自动拒绝。支付与退款保持原事实和合成 provider 状态分离。 |
| 2:45–3:00 | 打开验证记录或重启恢复测试 | 真实 PostgreSQL、HTTP、Chromium 和容器重启验证；真实外部账号、生产数据库与公网部署未执行。 |

## 10 分钟版本

### 0:00–1:00：范围和威胁模型

先说明项目不是“让模型拥有后台权限”，而是把模型作为不可信计划者。浏览器和模型都不能提供可信 tenant、customer、subject 或 role。Demo 的两个身份由服务端签名、固定白名单和 Cookie 区分，写请求继续经过 CSRF、Origin、Host 与 Fetch Metadata 检查。

打开 [`src/ecommerce_agent/portfolio/app.py`](../src/ecommerce_agent/portfolio/app.py) 和 [`src/ecommerce_agent/portfolio/identity.py`](../src/ecommerce_agent/portfolio/identity.py)，指出 Demo 拒绝生产环境及真实 provider 配置，生产入口未被替换或削弱。

### 1:00–3:30：顾客购物车闭环

完成路线 A。特别展示提案中的商品名、SKU、查询时单价、原数量与目标数量。解释确认时处理四类变化：过期、权限变化、购物车版本变化和商品事实变化。网络结果未知时，前端通过原 request ID 和提案记录恢复；它不会自动创建第二次副作用。

打开 [`src/ecommerce_agent/commerce/cart_proposals.py`](../src/ecommerce_agent/commerce/cart_proposals.py) 与 [`src/ecommerce_agent/infrastructure/database/cart_proposals.py`](../src/ecommerce_agent/infrastructure/database/cart_proposals.py)，说明领域校验和 SQL 原子提交的分工。

### 3:30–5:30：商家提案与 Agent 工具边界

完成路线 B。打开 [`src/ecommerce_agent/portfolio/provider.py`](../src/ecommerce_agent/portfolio/provider.py)，展示离线 provider 只能选择已注册工具；再打开商城提案工具注册处，确认模型拥有 `propose_*`，没有 `confirm_*`、checkout 或 payment 工具。运行详情可以验证模型步骤、工具名与状态，但不会回显工具参数、原始结果或异常堆栈。

商品改价确认保存工作草稿，不自动发布。项目生产组合保留图片任务提案能力，但作品集入口禁用 Images，也不注册图片提案工具，避免把未运行的外部能力当作 Demo 验收结果。

### 5:30–7:30：发货、物流与整单售后

完成路线 C。发货提案固定订单、承运商、运单号和版本，确认时重新检查商家权限、付款事实和订单状态。顾客读取的是当前客户范围内的订单与物流。

售后保持整单人工审核：已发货订单批准后进入退货流程，验收前不发起退款。没有代码硬编码退货期限、运费归责或自动拒绝。本 Demo 的原支付记录、通知和退款 provider 都是合成事实，页面避免“真实微信成功”表述。

### 7:30–9:00：持久化、隔离和恢复

打开 [`compose.portfolio-demo.yaml`](../compose.portfolio-demo.yaml) 和 [`scripts/seed_portfolio_demo.py`](../scripts/seed_portfolio_demo.py)。说明迁移与播种是不同的一次性容器，应用只在二者成功后启动；播种用稳定业务标识和数据库锁实现幂等。数据卷、网络、容器和运行时密钥都带工作区哈希与用途标签。

运行重启恢复测试，展示购物车数量 2、已发货运单和“等待寄回商品”仍存在。这里证明已提交状态恢复，不声称可以从任意模型 token 或工具调用中点继续执行。

### 9:00–10:00：验证和未完成项

打开 [验证记录](reviews/portfolio-demo/verification.md)，指出干净构建、迁移、播种、三个浏览器闭环、应用重启和精确清理的最终证据。再说明未执行项：真实 OpenAI/Images、微信商户、企业 OIDC、承运商、公网部署、生产用户迁移、真实账单对账与灾备演练。

## 面试时重点展示的文件

| 文件 | 证明什么 |
| --- | --- |
| [`README.md`](../README.md) | 新用户的启动、路线、架构和边界是否与实际行为一致。 |
| [`compose.portfolio-demo.yaml`](../compose.portfolio-demo.yaml) | 独立数据库、显式迁移/播种、loopback 端口与容器依赖关系。 |
| [`scripts/start_portfolio_demo.ps1`](../scripts/start_portfolio_demo.ps1) | 不依赖 `.env` 的随机运行配置、健康等待和安全启动。 |
| [`scripts/stop_portfolio_demo.ps1`](../scripts/stop_portfolio_demo.ps1) | 标签与工作区所有权校验后精确清理。 |
| [`src/ecommerce_agent/portfolio/app.py`](../src/ecommerce_agent/portfolio/app.py) | Demo 和生产组合根隔离，真实 provider 配置被拒绝。 |
| [`src/ecommerce_agent/portfolio/identity.py`](../src/ecommerce_agent/portfolio/identity.py) | 合成身份白名单、签名 Cookie、CSRF 和本机 Origin。 |
| [`src/ecommerce_agent/portfolio/provider.py`](../src/ecommerce_agent/portfolio/provider.py) | 可重复的离线模型决策仍消费真实工具结果。 |
| [`src/ecommerce_agent/commerce/cart_proposals.py`](../src/ecommerce_agent/commerce/cart_proposals.py) | 购物车提案状态机、确认前校验与错误语义。 |
| [`src/ecommerce_agent/infrastructure/database/cart_proposals.py`](../src/ecommerce_agent/infrastructure/database/cart_proposals.py) | 所有权过滤、锁、业务命令、回执与终态的原子提交。 |
| [`frontend/src/commerce/CommerceApp.tsx`](../frontend/src/commerce/CommerceApp.tsx) | 两种身份的导航、Demo 标识和 Agent 快捷路线。 |
| [`frontend/portfolio-e2e/portfolio-demo.spec.ts`](../frontend/portfolio-e2e/portfolio-demo.spec.ts) | 三个闭环、三视口、无横向溢出、控制台和基础无障碍检查。 |
| [`scripts/verify_portfolio_demo.ps1`](../scripts/verify_portfolio_demo.ps1) | 干净环境、重启恢复和资源清理的可重复验收。 |

## 常见技术问题与有证据的回答

### 1. 为什么不让模型直接修改购物车或商品？

模型输出不具备授权语义，也可能重复、过期或基于旧状态。工具层只允许准备固定提案；确认发生在普通 HTTP 命令中。证据是工具注册表没有确认/结算/支付工具，而提案服务在执行前重查 actor、版本、状态和业务事实。

### 2. 用户双击确认会执行两次吗？

确认命令带 client request ID，仓储保存业务回执。相同请求读取原结果；冲突请求不会复用同一键。购物车修改、回执与提案终态在一个 PostgreSQL 事务提交。证据在 PostgreSQL 仓储及 Phase 32 的幂等、未知结果和竞争集成测试。

### 3. 提案创建后购物车被别处改了怎么办？

提案记录基线版本与原数量。确认时持有数据库锁并重新比较；不一致转为 stale，要求用户基于新事实重新准备，避免覆盖并发修改。

### 4. 模型能查询另一个顾客的订单吗？

不能靠模型参数改变所有权。Actor 从服务端会话产生，订单仓储和工具查询始终同时约束 tenant 与 customer；会话和提案还约束 subject/source run。不可见与不存在使用受控错误，避免枚举。

### 5. Demo 身份是不是绕过了生产安全？

它是单独入口和组合根。只接受固定合成身份，Cookie 使用独立名称，宿主只绑定 loopback；设置同时拒绝 production 和任何真实外部 provider 配置。生产入口仍使用原 OIDC/JWT、HTTPS Cookie 和生产设置校验。

### 6. 为什么用模块化单体而不是微服务？

商品、库存、订单、提案和售后需要清晰的本地事务边界，当前团队与吞吐没有证明拆分收益。模块通过应用服务、端口和仓储分层；需要独立扩缩容或所有权时再依据测量结果拆分。

### 7. Agent 运行时如何避免长时间占数据库连接？

Run 接收、工具查询和完成提交使用短事务；等待模型时不持有业务事务。持久队列领取与执行租约也用独立短事务。集成测试对连接释放、租约、超时与重启状态做真实 PostgreSQL 验证。

### 8. 历史订单价格为什么不会被商品改价污染？

订单项保存下单时名称与单价快照，商品目录保存当前售价。UI 和结构化展示分别标明当前售价与成交价。修改商品草稿不会重写已有订单。

### 9. 已发货售后为什么不立即退款？

业务决定是整单人工审核，已发货先退货验收。批准后进入 `return_required`，顾客登记退货，商家验收时决定是否恢复库存，之后才排队退款。项目没有自行添加期限、运费判断或自动拒绝。

### 10. 微信支付在这个项目里是真的吗？

真实适配器、签名通知、查单/关单、退款与对账结构存在，但本作品集 Demo 只使用 `portfolio-synthetic-wechatpay` 的合成 provider；没有真实商户密钥和网络请求，也不能作为真实微信验收证据。

### 11. 应用重启后能恢复到什么程度？

已提交的会话轮次、展示快照、提案、购物车、订单、发货、售后和操作记录可从 PostgreSQL 恢复。验收会在三个闭环后重启应用并通过浏览器复查。它不承诺从任意未完成模型 token 或工具步骤续跑；已领取任务进程丢失会进入明确的恢复/中断语义。

### 12. 如何证明测试不是全 Mock？

Portfolio E2E 通过宿主 Chromium 调真实 FastAPI HTTP，并读写容器中的 PostgreSQL；迁移、约束、事务和重启恢复均参与。模型、微信与承运商是有意模拟的系统边界，Images 与 OIDC 在作品集入口禁用；验证记录将“真实本地链路”“模拟外部供应商”和“禁用能力”分开列出。

### 13. 日志会不会泄露 Prompt、密钥或工具数据？

日志和 span 使用字段白名单，记录 run/trace、状态、计数和受控错误类别，不记录消息正文、密钥、连接串、原始工具参数、Observation 或 traceback。运行详情也只显示允许的步骤摘要。

### 14. 为什么金额用整数？

领域和持久层使用最小货币单位整数与显式币种，避免二进制浮点误差。格式化只发生在 UI；缺失历史金额保持 `null/暂无记录`，不会推算。

## 哪些是真的，哪些是模拟的

| 能力 | 验证方式 | 准确表述 |
| --- | --- | --- |
| PostgreSQL schema、锁、事务、隔离、幂等和重启恢复 | Docker PostgreSQL、Alembic、集成测试、浏览器重启复查 | “在临时真实 PostgreSQL 上验证” |
| FastAPI 路由、Cookie/CSRF、角色权限与错误映射 | 真实 HTTP 和 Chromium | “本地 HTTP/浏览器验证” |
| React 顾客/商家交互、响应式与基本无障碍 | 1440×900、976×644、390×844 Playwright | “三视口浏览器验证” |
| Agent 工具选择和结果消费 | 离线确定性 ModelProvider + 真实应用工具/数据库 | “模型决策模拟，工具与持久化真实” |
| 图片生成/编辑 | Portfolio 入口禁用；生产适配器只保留在代码和受控测试中 | “本次未调用 Images” |
| 支付、退款和通知 | 合成 provider 状态与本地应用流程 | “微信渠道模拟，未做真实商户验收” |
| 物流 | 合成承运商与运单，真实业务持久化 | “承运商模拟，履约状态真实写入本地数据库” |
| 身份 | 签名合成 persona；生产 OIDC 仅有接口与受控测试 | “合成身份演示，未做企业 IdP 联调” |

## 简历表述建议

- 构建 React/FastAPI/PostgreSQL 电商 Agent，采用“模型准备版本化提案、用户明确确认、服务端重新授权并事务执行”的受控写入设计，覆盖商品、图片、购物车和订单发货。
- 将 tenant/customer/subject/source run 边界贯穿应用与 SQL，实现幂等回执、过期/stale 状态、未知结果恢复及顾客/商家权限分离，并通过真实 PostgreSQL 集成测试验证。
- 提供隔离的 Docker 作品集入口，自动迁移和幂等播种合成数据，以 Chromium 完成顾客 Agent、商家提案及订单售后三个闭环和重启恢复；外部模型、微信与承运商使用模拟 provider，Images 与 OIDC 明确禁用。

避免使用“生产级已上线”“真实微信支付已投入使用”“企业 OIDC 已联调”“真实模型准确率已验证”等表述。
