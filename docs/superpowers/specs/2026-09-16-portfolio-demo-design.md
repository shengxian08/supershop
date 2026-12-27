# 作品集 Demo 设计

## 目标

让面试官从 README 复制一条命令，在五分钟内启动一个明确标注为合成环境的电商 Agent Demo，并通过顾客、商家两个入口看到查询、受控写入、订单履约与人工售后闭环。Demo 复用正式业务服务、PostgreSQL 仓储、权限和事务边界；身份、模型、支付、退款和承运商使用本地确定性替身，Images 与 OIDC 在该入口禁用。

## 隔离与安全

- 使用独立 Compose 文件、项目名、私有网络、命名数据卷和随机运行时数据库口令。
- 只绑定 `127.0.0.1`，应用同时校验 Host 与 Demo 标识；生产环境变量存在时拒绝启动。
- 使用独立 `portfolio_demo` 组合根。生产组合根不引用 Demo 身份、离线模型或合成供应商。
- 顾客和商家入口只接受服务端允许列表中的固定角色；浏览器不能提交 tenant、customer、subject 或权限声明。
- 登录后仍使用服务器保存的会话、CSRF、tenant/customer/subject 和目录成员关系检查。
- 停止脚本只操作匹配工作区哈希、Compose 项目标签和 Demo 用途标签的资源，不执行全局清理。

## 运行结构

```mermaid
flowchart LR
  B[Browser\nReact + TypeScript] -->|same-origin HTTP + CSRF| A[Portfolio FastAPI]
  A --> I[Synthetic identity adapter]
  A --> M[Deterministic Agent provider]
  A --> C[Commerce application services]
  C --> P[(Temporary PostgreSQL)]
  M --> T[Allowlisted query/proposal tools]
  T --> C
  C --> X[Simulated payment/refund/carrier providers]
```

Compose 依次执行数据库健康检查、Alembic 升级、幂等播种，最后启动包含已构建 React 资源的 FastAPI 服务。启动脚本轮询 `/health/live`、`/health/ready` 和 Demo 元数据端点后输出两个入口。

## 合成数据

固定租户名为“青岚自营商城（合成）”，固定顾客为“林晓（合成顾客）”，固定商家为“周宁（合成商家管理员）”。商品、库存、购物车、订单、配送、付款事实和售后历史使用可读编号，所有外部状态都带“合成”或“模拟”标签。播种采用事务、租户级数据库锁和逐行快照校验；重复执行不得覆盖用户在演示中产生的状态。

## 三个闭环

1. 顾客入口：浏览“青岚降噪耳机”，进入 Agent，发送固定提示生成购物车修改提案，核对摘要并明确确认，再进入购物车检查数量。
2. 商家入口：查看商品草稿与已发布商品，进入 Agent 生成商品修改提案，查看执行步骤和差异，再确认或拒绝。只有目录成员可读取与执行；Images 在作品集入口禁用。
3. 订单与售后：顾客查看合成订单；商家通过发货提案登记模拟运单；顾客查看物流并提交整单售后；商家人工审核。付款和退款只展示合成 provider 事实，不发出微信请求。

## 前端呈现

`/demo` 是入口页，说明环境边界并提供顾客、商家按钮；`/demo/login/customer` 与 `/demo/login/merchant` 创建对应服务器会话并重定向 `/demo/app`。工作区顶部持续显示“作品集 Demo · 全部数据为合成数据 · 仅限本机”，并提供“切换身份”链接。小屏沿用现有响应式布局。

## 验收证据

新增容器验收脚本验证迁移、播种、两个身份的权限分离、三条业务路线、重启恢复和资源清理。Playwright 使用真实 Demo HTTP 与 PostgreSQL，不拦截业务接口，输出 1440×900、976×644、390×844 的稳定截图。验证记录注明：数据库、HTTP、浏览器行为是真实执行；模型决策和外部渠道是本地模拟。
