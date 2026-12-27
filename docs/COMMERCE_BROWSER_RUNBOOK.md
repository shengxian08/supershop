# 自营商城浏览器入口

当前实现保留单商家自营业务与租户隔离。`/app` 提供商品浏览、商家工作台和 Agent；商品管理复用同一套数据库授权、版本与幂等命令。页面不接收手填 Bearer Token，不向新登录顾客自动授予商家角色。

## 身份提供方要求

使用正常 OIDC confidential client，授权码流程 + PKCE S256 + `client_secret_basic`。浏览器客户端 ID 与 API audience 必须不同。回调精确注册为 `https://商城域名/auth/callback`；不使用通配回调。授权、token、JWKS 与 issuer 均是显式 HTTPS 配置。

供应商需返回签名 ID Token 和签名 JWT access token。ID Token 的 audience 为浏览器 client ID；access token 的 audience 为 API audience。两枚已验签令牌的标准 `sub` 必须相同。自定义 `auth_subject_claim` 只用于业务 actor，不替代这项标准主体绑定。默认从 access token 读取 `tenant_id`、`customer_id`、`sub`；租户和客户均为 UUID，并由受信任的 IdP 管理端映射，不能允许用户自行编辑这些授权声明。

租户须预先存在。首次登录可在该租户创建已验证客户映射，但不会创建租户或商家授权。同一 issuer 下客户与主体重新绑定被拒绝。商家授权使用 [商品管理说明](COMMERCE_CATALOG_RUNBOOK.md) 中的显式授权命令并记录原因。

## 启动顺序

1. 备份数据库并应用 Alembic：`python -m alembic upgrade head`。新增迁移 `20260912_0010` 包含一次性登录挑战、身份映射和浏览器会话，不创建默认账号或角色。
2. 在前端目录执行 `npm ci`、`npm run build`。
3. 通过进程环境或秘密管理配置原有生产数据库、文本模型和 JWT 验证参数；删除 development 静态身份和所有 Demo 配置。
4. 配置下列浏览器参数，再启动 `uvicorn ecommerce_agent.entrypoints.production:create_app --factory --host 127.0.0.1 --port 8000 --no-access-log`。
5. 在前方部署正常受信任的 HTTPS。浏览器只访问配置的商城 origin。反向代理不得记录 `/auth/callback` 的 query string，也不得向浏览器日志暴露 code、state 或令牌。

| 环境变量（均带 `ECOMMERCE_AGENT_` 前缀） | 值的来源 |
| --- | --- |
| `AUTH_BROWSER_CLIENT_ID` | OIDC 浏览器客户端 ID |
| `AUTH_BROWSER_CLIENT_SECRET` | 秘密管理中的客户端凭证 |
| `AUTH_BROWSER_ORIGIN` | 商城 HTTPS origin，无路径或尾斜杠 |
| `AUTH_BROWSER_AUTHORIZATION_URL` | 固定授权端点，无预置 query |
| `AUTH_BROWSER_TOKEN_URL` | 固定 token 端点 |
| `AUTH_BROWSER_CSRF_KEY` | 32 个安全随机字节的 64 位十六进制表示；所有实例一致 |
| `WEB_STATIC_DIR` | 构建后的 `frontend/dist` 路径 |

六项 `AUTH_BROWSER_*` 要么全部配置，要么全部关闭；缺项、非 HTTPS、相同 browser client/API audience 均在启动前拒绝。不要在聊天或仓库中放真实秘密。CSRF 密钥更换会使旧浏览器会话失效，安排用户重新登录。

容器可选择 `docker build --target commerce-web -t ecommerce-commerce-web .`。该目标包含前端产物并使用生产入口；现有默认 API 镜像及 Demo 镜像继续独立存在。此文档中的构建命令是交付用法，本阶段尚未完成新容器的部署验收。

## 页面与状态

- 顾客：按名称/SKU 搜索当前已发布商品，读取详情，点击“向 Agent 提问”填入真实商品 ID，再由用户发送。
- 商家编辑员：读取商品和操作记录，创建及保存草稿。管理员另外可发布、下架和归档。角色提示只控制入口，后端每次重新检查授权。
- 商家列表的筛选只针对已加载商品，标签明确说明范围；“加载更多商品”使用真实后端游标。顾客搜索在后端执行，游标绑定租户及搜索条件，超过 1,000 件仍可继续。
- 工作草稿与公开商品分离。界面同时显示待发布售价和顾客当前售价。当前已发布价格读取失败时明确提示，不用草稿价格替代。
- 网络未知结果保留同一请求体与请求标识，允许重试原请求；幂等重放后重新读取当前版本。编辑器在切换商品读请求期间锁定；放弃本地输入后重新初始化表单。
- 退出仅撤销本站会话，不等于退出 IdP 全局 SSO。数据库会话不超过 8 小时及两枚令牌较早的到期时间；无 refresh token 自动续期。到期须重新登录。
- Cookie 为 Secure/HttpOnly/SameSite=Lax 的 `__Host-` Cookie；写操作需精确 Origin 和 CSRF。页面刷新、标签页返回会重新检查身份，身份变化时清理工作空间。

## 验证边界与后续

后端已验证生产组合根、真实 RSA 签名 JWT 校验、模拟 token/JWKS HTTP、真实 PostgreSQL 会话/商品事务、服务重启恢复、退出和权限隔离。新 UI 的浏览器测试通过明确的 HTTP fixtures 驱动，不能据此宣称已验证真实 IdP 登录。

下一项验收应连接真实身份提供方并完成 HTTPS 浏览器授权往返、商家授权、创建/发布、顾客读取、退出、重启；验证代理访问日志与多实例 CSRF 配置。认证端点的边缘限流、真实容器部署与密钥轮换演练仍需补齐。

商城图片资产及任务、真实项目 Images 调用、Agent 写入审批、购物车/库存/支付/履约依然属于整体目标。页面参考图是设计产物，不能作为项目图片模型接入完成的证明。
