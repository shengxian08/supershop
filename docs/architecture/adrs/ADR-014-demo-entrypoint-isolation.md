# ADR-014：Demo 入口与生产入口隔离

- 状态：Accepted（Phase 2B 设计）
- 日期：2026-09-04
- 依据：Phase 2B 设计规格；实现与验收状态以最终审计为准。

## 背景

浏览器作品集需要无需外部身份服务即可试用。Phase 2A 生产入口已经要求通过 JWT/OIDC 验证获得 Actor，演示便利不能成为生产认证的回退开关。

## 决策

新增独立 `entrypoints.demo:create_app`，只允许 development/demo，明确拒绝 production，包括 APP_ENV=production。已有规范变量 ECOMMERCE_AGENT_ENVIRONMENT 与 APP_ENV 冲突时不削弱拒绝。所有显式 Demo provider/身份配置在生产模式被拒绝。

Demo 使用服务端 StaticActorResolver、真实 PersistentAgentChatService、SessionStore、Runtime、四工具和 PostgreSQL。前端没有 tenant/customer/subject/role 输入或身份切换接口。配置接口只返回公开模式信息；播种只有显式 CLI，没有 HTTP 初始化或数据重置接口。生产入口不引用 Demo entrypoint，也不自动挂载其配置路由和静态资源。

具体资源在 Bootstrap 的 Demo lifespan 内创建和关闭，正常/异常/取消清理沿用已有所有权规则。没有 import-time App/Settings/Engine/client、自动 migration、后台 seed 或全局可变 Actor。

## 取舍

没有增加浏览器登录与自签 JWT 流程：这会把演示身份误包装为生产认证，并额外引入密钥分发。静态 Demo 身份明确不适合公开网络，因此启动脚本仅发布 loopback 地址。生产环境继续使用独立 Bearer 验证边界。

若以后需要公开多人试用，应新增真实登录、用户隔离与访问治理，并重新审查 Demo 数据和流量边界；不能直接将本地 Demo 端口暴露到公网。
