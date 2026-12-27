# 电商 Agent：受控写入作品集 Demo

这是一个用 **React、TypeScript、FastAPI、PostgreSQL 和 Docker** 构建的单商家自营商城 Agent 项目。它重点解决一个工程问题：模型可以查询业务数据、准备写入方案；作品集 Demo 的顾客 Agent 还可以创建单品订单并触发合成自动付款。身份、权限、价格、库存和支付终态仍由服务端事务与支付 worker 控制。

作品集 Demo 使用固定合成身份与业务数据。默认情况下，模型、支付、退款和承运商均为本地模拟；也可在本机单独启用 DeepSeek Flash 作为真实 Agent 模型。外部 Images 生成服务与 OIDC 在该入口中禁用，商品照片由本地图片资产服务提供。页面只绑定 `127.0.0.1`。项目是可审查的工程作品，**不宣称 production-ready 或已经接入真实微信商户、OIDC、OpenAI、Images、承运商和生产用户**。

![生活方式陈列商城与十二款商品](docs/reviews/portfolio-demo/screenshots/editorial-shop-1440x900.png)

## 5 分钟快速启动

前置条件只有 Windows PowerShell 与正在运行的 Docker Desktop。在仓库根目录执行：

```powershell
./scripts/start_portfolio_demo.ps1
```

脚本会构建当前源码，创建独立临时 PostgreSQL，自动执行全部 Alembic 迁移，幂等播种合成数据，并等待前后端健康。首次构建需要下载镜像与依赖；之后打开：

- **顾客入口：** [http://127.0.0.1:8002/demo](http://127.0.0.1:8002/demo)，使用账号 `linxiao`、密码 `demo2026`；
- **商家入口：** 在同一登录页切换“商家登录”，使用账号 `zhouning`、密码 `demo2026`。

这两组凭据只用于本机作品集 Demo 的合成身份。服务端校验账号与所选身份后签发 8 小时会话；生产入口仍由独立的 OIDC 身份服务认证和授权。

启动诊断可直接访问 [存活检查](http://127.0.0.1:8002/health/live)、[就绪检查](http://127.0.0.1:8002/health/ready) 和 [演示配置](http://127.0.0.1:8002/demo/meta)。三者应返回 HTTP 200；就绪检查会核对数据库与迁移，演示配置会说明合成数据和当前模型提供器。失败时先查看 Docker Desktop 中本工作区 Compose 分组的 `portfolio-app` 日志，保留数据后重启。

Docker Desktop 的一个 Compose 分组代表一套部署，展开后通常包含应用 `portfolio-app` 与数据库 `portfolio-postgres` 两个容器。访问入口取应用的宿主端口；数据库容器用于持久保存商品、订单和会话。测试环境采用另一个分组和端口，名称相似的分组也有各自独立的数据卷。`kindest/node` 则是本地 Kubernetes 节点，具体应用运行在节点内的 Pod 中。

停止并精确清理本工作区 Demo 创建的容器、网络、数据卷和运行时随机密钥：

```powershell
./scripts/stop_portfolio_demo.ps1
```

调试重启时可用 `./scripts/stop_portfolio_demo.ps1 -PreserveData` 保留 Demo 数据卷。启动脚本不读取本地 `.env`；运行时数据库密码和会话签名密钥保存在已忽略的 `.portfolio-demo/` 中，清理时一并删除。脚本会先校验资源的 Compose、用途和工作区标签，不会按相似名称清理其他项目。

要在当前作品集 Demo 中启用真实 DeepSeek Flash，先运行一次启动脚本以创建 `.portfolio-demo/runtime.env`，随后只在这个已忽略的服务端文件中增加 `PORTFOLIO_MODEL_PROVIDER=deepseek` 与 `PORTFOLIO_DEEPSEEK_API_KEY=<你的密钥>`，再运行启动脚本重建应用。密钥不进入前端构建或 Git；模型 ID 固定为 `deepseek-flash`，请求发送至 DeepSeek 官方 API，可能产生费用。业务身份、商品、订单、支付和退款仍是合成或模拟数据。删除会话会永久删除该会话的聊天记录及运行历史，最近用量以不含聊天内容的记录保留供限额计算；执行中的会话须先完成或取消。

## 推荐演示路线

### A0. 顾客商城：浏览真实商品图

以合成顾客进入 **商品浏览**。首次播种有 15 件已发布商品，分为数码、家居和生活用品，全部通过受控商品图片 URL 提供本地照片；其中 3 款耳机合成样品使用对应佩戴类型的实物摄影示意图，[图片来源与许可](docs/PRODUCT_PHOTO_SOURCES.md)单独记录。样品用于验证佩戴方式、重量、续航和降噪筛选，并标明合成规格来源。助手的商品搜索、详情、比较和报价展示商品主图；售后列表和详情展示原订单商品名称、数量及当前已发布主图，完整订单编号收纳在“订单信息”中。缺少图片或公开规格时界面保留未知信息。原有充电座仍是未发布草稿。可组合品类和名称/SKU 搜索，打开商品详情、加入购物车，或从详情跳转顾客 Agent。手机为两列商品，桌面宽屏为四列。商家可以编辑草稿品类和商品图片；重复播种只为三款未被修改且没有图片的耳机样品补图，保留已有商品、订单、库存和用户改动。

![手机上的两列商品浏览](docs/reviews/portfolio-demo/screenshots/editorial-shop-390x844.png)

### A1. 自然选购、比较与售后准备

助手默认采用“自动识别”任务方向。可以发送“帮我选头戴耳机，人民币预算 350 元，不超过 250 克，续航至少 30 小时”，随后只改预算，或比较两款再选“第二款”。服务端保存明确商品 ID 与筛选条件，每次跟进重新读取当前价格、库存和规格；未知规格不能满足硬条件。商品比较、商品小计与本人订单通过卡片展示，运费、优惠和最终总价未取得时显示未知。

发送“我想申请退款，先让我选择自己的订单”会展示本人订单。选定订单并补充原因后，只准备待确认申请；提交申请继续走独立确认。右侧身份与任务栏默认收起，新建对话清除手动任务覆盖，历史与刷新恢复实际结果。相关固定场景与真实模型运行说明见 [顾客验收说明](eval/customer-experience/README.md)。

隔离的 [Agent 质量评测手册](docs/agent-quality-demo.md) 包含 A/B/C 消融、OpenJudge 语义诊断、售后提案回放和安全回归的复跑步骤。

### A. 顾客与 Agent：自然语言到受控购物车写入

1. 以合成顾客进入，打开 **Agent**。
2. 点击推荐问题“把青岚降噪耳机的购物车数量改为 2。”并发送。
3. 打开 **待确认操作**，核对商品、当时价格、原数量和目标数量。
4. 先点“核对购物车修改”，再点“已核对，确认修改购物车”。
5. 前往购物车，看到 PostgreSQL 中的最终数量为 2。

模型只有“读取购物车”和“准备提案”能力；确认按钮调用独立的受保护 HTTP 命令。确认时服务端重新校验租户、顾客、subject、来源 Run、商品事实和购物车版本，并在同一事务提交购物车、业务回执与提案终态。

![明确确认购物车提案](docs/reviews/portfolio-demo/screenshots/cart-proposal-1440x900.png)

### A2. 顾客 Agent：说出购买意图后自动完成模拟付款

1. 以合成顾客进入 **Agent**，点击“一键购买”，或发送“我想买一件青岚降噪耳机。”；不说数量时按 1 件处理。
2. Agent 读取当前商品，服务端再次检查顾客身份、商品状态、库存与现价。成功后创建只含该商品的新订单，不结算或清空原购物车。
3. 页面自动进入 **购物车与订单**，展示订单及合成付款处理状态；后台支付 worker 核对后将订单更新为“已付款”，无需点击结算或付款按钮。

此流程只在作品集 Demo 的合成顾客 Agent 开放。商家身份不能调用；每次最多 5 件，合计最多 CNY 2,000。收货信息是固定合成地址，资金流由合成支付提供器模拟，不会真实扣款。同一 Agent run 的重试返回原订单；若订单已提交但 Agent 运行记录失败，页面先核查原请求的购买回执，找到订单就打开原订单，核查不可用时暂停再次购买。真实渠道需要另外完成商户准入、顾客预授权、扣款限额、撤销与异步核查，不能直接复用 Demo 的自动付款配置。

详细／简洁回答通过独立的 `response_mode` 传递和保存，购买校验只使用用户原文。相同请求号重放返回原运行和订单；复用请求号修改回答模式会返回冲突。无法识别购买意图、数量不一致、商品不唯一、金额超限和库存不足均返回具体原因，拒绝不会新增订单或支付任务。

运行中的 Demo 可用 `cd frontend` 后执行 `npm run test:portfolio:purchase` 验证两种模式的实际请求体、订单跳转、模拟付款终态、刷新恢复、幂等重放和歧义拒绝。结果与截图写入 `docs/reviews/buy-now-reliability/`。该浏览器测试会创建两笔合成订单；若配置了真实 DeepSeek 模型，会使用当前模型配置。

### B. 商家与 Agent：提案、差异和执行步骤

1. 切换为合成商家管理员，打开 **商家工作台**，查看已发布商品和合成草稿。
2. 打开 **Agent**，发送“把青岚降噪耳机的价格改为 329 元，准备商品修改提案。”
3. 展开 **运行详情**，查看模型步骤和允许的工具调用，不显示隐藏推理或原始工具参数。
4. 打开 **待确认操作 → 商品操作提案**，核对 `CNY 299.00 → CNY 329.00` 后确认，或演示拒绝路径。

![商家查看合成商品与草稿](docs/reviews/portfolio-demo/screenshots/merchant-workspace-1440x900.png)

### C. 订单、物流与整单售后

1. 商家在 Agent 中准备合成订单发货提案，核对模拟承运商与 `SYNTH-TRACK-2026`，明确确认登记发货。
2. 顾客在 **购物车与订单** 展开物流，看到持久化的模拟运单；提交整单售后。
3. 商家打开 **售后审核**，人工核对金额和原因；已发货订单填写退货说明后批准，状态进入“等待寄回商品”。
4. 页面保留“原支付已付款”和“退款尚未发起”两个事实。支付及退款 provider 是合成状态，不会调用或伪装真实微信渠道。

## 架构

```mermaid
flowchart LR
    Browser[React + TypeScript\n顾客 / 商家] --> Demo[Portfolio FastAPI\n仅 127.0.0.1]
    Browser --> Prod[Production FastAPI\n独立组合根]
    Demo --> Persona[签名合成身份\nCSRF + Origin + Host]
    Prod --> OIDC[OIDC/JWT 校验端口]
    Persona --> App[应用服务]
    OIDC --> App
    App --> Runtime[有界 Agent Runtime]
    Runtime --> Tools[白名单查询 / 提案 / Demo 顾客购买工具]
    Tools --> Domain[商品、购物车、订单、履约、售后]
    Domain --> PG[(PostgreSQL)]
    Browser --> Confirm[明确确认 HTTP 命令]
    Confirm --> Domain
    Demo --> Sim[默认本地模拟 Model / Payment / Refund / Carrier]
    Demo --> DS[可选 DeepSeek Flash Agent 模型]
    Demo --> LocalImages[本地商品图片资产]
    Demo --> Disabled[外部 Images / OIDC 禁用]
    Prod --> Ports[真实供应商端口\n需另行配置与验收]
```

Demo 与生产入口使用不同的 FastAPI 组合根、身份服务、Cookie 名称、设置约束和 Compose 文件。作品集 Demo 配置拒绝 `production` 环境、真实 OpenAI/Images/OIDC/支付与遥测配置，只允许通过专用服务端配置启用 DeepSeek Flash；生产设置反向拒绝 Portfolio Demo 会话密钥和 DeepSeek 密钥。容器虽然在内部监听 `0.0.0.0`，宿主端口只发布到 `127.0.0.1`，应用还校验 Host、Origin/Fetch Metadata、CSRF 与合成身份白名单。

## 最有价值的三项工程设计

1. **业务事务决定写入结果。** 商品、图片、购物车和发货写入先保存版本化提案，由独立 HTTP 命令在用户确认后执行。作品集 Demo 单独注册顾客自动购买工具；它在数据库事务中创建订单、库存预留和合成支付任务，支付 worker 再确认终态。普通入口不注册该工具。
2. **身份与业务事实贯穿到 SQL。** Actor 由服务端构造，浏览器和模型不能提交可信 tenant/customer/subject/role。仓储查询、幂等回执、提案关联和状态恢复持续带上所有权边界，越权资源不会通过 UUID 暴露。
3. **未知结果按持久记录恢复。** Run、提案、支付/退款操作和业务回执存入 PostgreSQL。事务将业务修改与终态一起提交；客户端遇到网络结果未知时先读取原记录，避免盲目重放有副作用的操作。

关键代码入口：

- [`src/ecommerce_agent/portfolio/app.py`](src/ecommerce_agent/portfolio/app.py)：隔离的作品集组合根；
- [`src/ecommerce_agent/portfolio/provider.py`](src/ecommerce_agent/portfolio/provider.py)：离线确定性模型计划；
- [`src/ecommerce_agent/portfolio/buy_now.py`](src/ecommerce_agent/portfolio/buy_now.py)：Demo 顾客单品订单与合成支付任务的原子提交；
- [`src/ecommerce_agent/commerce/cart_proposals.py`](src/ecommerce_agent/commerce/cart_proposals.py)：购物车提案契约与应用服务；
- [`src/ecommerce_agent/commerce/`](src/ecommerce_agent/commerce/)：商品、购买、履约、支付与售后应用模块；
- [`frontend/src/commerce/`](frontend/src/commerce/)：顾客/商家界面和明确确认交互；
- [`frontend/portfolio-e2e/portfolio-demo.spec.ts`](frontend/portfolio-e2e/portfolio-demo.spec.ts)：三个闭环的真实浏览器验收。

## 验证

完整验收脚本会从清理后的环境构建、迁移、播种，走完三个浏览器闭环，重启应用验证状态恢复，最后精确清理资源：

```powershell
./scripts/verify_portfolio_demo.ps1
```

本轮项目检查另提供 `cd frontend` 后执行 `npm run test:portfolio:audit` 的真实 HTTP 与 PostgreSQL 验收入口，覆盖顾客提案确认、单品模拟付款与重放恢复，以及商家发货、顾客售后和人工审核。与默认完整验收一样，它需要新建的合成数据库，运行会改变种子订单的发货和售后状态。浏览器证据默认写入系统临时目录，可通过 `PORTFOLIO_AUDIT_EVIDENCE_DIR` 指定独立输出目录。

它不调用真实外部服务。最新的命令、退出码、测试数和本次新商城验收证据见 [Portfolio Demo 验证记录](docs/reviews/portfolio-demo/verification.md)；原三个闭环的截图见 [截图索引](docs/reviews/portfolio-demo/screenshots.md)，新商城桌面、平板和手机截图见验证记录。仓库级测试还覆盖 Ruff、strict mypy、后端单元与 PostgreSQL 集成、前端 ESLint/typecheck/Vitest/build，以及原生产入口的 Playwright 回归。

## 能力边界

| 已由真实本地链路验证 | 本 Demo 中明确模拟或尚未执行 |
| --- | --- |
| React 浏览器交互与 HTTP API | OpenAI / Responses 网络调用 |
| PostgreSQL 迁移、约束、事务和重启恢复 | OpenAI Images 生成/编辑 |
| 顾客与商家权限分离、CSRF、Origin 与 Host 检查 | 企业 OIDC/SSO 联调 |
| Agent 查询、提案、顾客 Demo 单品自动购买、明确确认与幂等恢复 | 微信真实商户自动扣款、预授权、通知、退款与账单 |
| 商品、库存、购物车、订单、履约和整单人工售后状态 | 真实承运商轨迹与生产物流回调 |
| Docker 一键构建、迁移、播种、重启和精确清理 | 公网部署、生产流量、生产数据库迁移和灾备演练 |

售后规则保持“整单人工审核；已发货先退货验收”。项目没有固定退货期限、运费归责或自动拒绝条件。首版保持单商家自营，数据模型继续保留租户隔离；多商家入驻不在当前范围。

## 继续阅读

- [30 秒、3 分钟和 10 分钟面试讲解](docs/PORTFOLIO_GUIDE.md)
- [产品目标与尚未完成范围](docs/COMMERCE_PRODUCT_GOAL.md)
- [Phase 1–32 实现历史索引](docs/reviews/phase32/verification.md)
- [购物车提案运行说明](docs/AGENT_CART_PROPOSALS_RUNBOOK.md)
- [整单售后与退款运行说明](docs/COMMERCE_AFTERSALES_RUNBOOK.md)
- [生产部署边界](docs/COMMERCE_DEPLOYMENT_RUNBOOK.md)
- [系统架构文档](docs/architecture/system-overview.md)

源码开发要求 Python 3.12–3.14 与 Node 24。依赖安装、完整质量门禁和供应链锁定流程见 [依赖与构建说明](docs/COMMERCE_DEPENDENCIES_RUNBOOK.md)。GitHub Actions 已配置，但本地通过不等于远端 CI 已运行或生产环境已验收。
