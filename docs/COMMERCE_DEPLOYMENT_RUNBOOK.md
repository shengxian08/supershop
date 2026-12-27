# 单商家商城容器部署

本入口提供完整商城静态页面、生产 FastAPI 组合、私有图片持久卷和独立运维镜像。使用 `compose.commerce.yaml`；原 API/Demo Compose 继续适用于其原有场景。售后仍由商家人工审核，已发货订单先退货验收；代码不新增期限、运费或自动拒绝规则。

本手册的命令由部署操作人员在明确的目标环境执行。本轮自动验证只使用随机隔离项目和合成凭据，没有迁移或启动用户的生产数据库。

## 镜像与文件配置

构建两个目标，并将验收后的镜像推送到自己控制的镜像仓库。生产路径文件应指定不可变镜像 digest；`local` 默认标签只方便开发构建。Python 第三方依赖和构建后端现在由统一锁文件导出，安装时校验哈希；Docker/Compose 基础镜像已固定 digest。依赖更新和扫描见[依赖与构建说明](COMMERCE_DEPENDENCIES_RUNBOOK.md)。运维镜像的 Debian 包仓库尚未固定快照，CI 主机与安装工具链也不等于完全可复现构建，因此仍需保留验收镜像及依赖清单，不把相同标签视为相同字节内容。

```powershell
docker build --target commerce-web -t ecommerce-commerce-web:release .
docker build --target commerce-ops -t ecommerce-commerce-ops:release .
docker pull postgres:16-bookworm
```

在仓库外创建受保护的密钥目录，例如 `D:/CommerceSecrets/live`。应用只按固定名称读取 `/run/secrets` 文件，不读取工作目录 `.env`，也不从环境变量回退获得凭据。

| 主机文件 | 内容 | 挂载服务 |
|---|---|---|
| `postgres_password` | 新专用数据库管理员口令 | postgres |
| `admin_database` | `postgresql+asyncpg://commerce_admin:<URL编码口令>@postgres:5432/commerce` | migrate、ops |
| `runtime_database` | `postgresql+asyncpg://commerce_runtime:<URL编码口令>@postgres:5432/commerce` | migrate、web |
| `application.json` | 下述闭合 JSON 配置 | web |
| `checkpoint_key` | 32 个随机字节的标准 Base64 表示 | ops |

两条连接指向同一专用 PostgreSQL 实例和 `commerce` 数据库，使用不同角色。业务口令采用 24–256 个可打印 ASCII 字符，不含空白；推荐密码生成器生成至少 32 字节随机值。管理员口令必须与 PostgreSQL 初始化文件一致。不要在进程参数、Compose YAML、镜像构建参数或日志中写入这些值。

Linux Compose 的文件 secret 保留绑定文件的实际宿主机所有权；不能依靠 Compose 的 `uid/gid/mode` 字段修改绑定文件权限。宿主密钥目录设为 `0700`，挂载文件需要容器 UID/GID `10001:10001` 可读，可配置对应属主/组；在父目录严格限制访问的前提下，也可使用只读 `0444` 文件。Windows 使用目录 ACL 限制为部署用户及 Docker 所需账户。目录不能通过符号链接或 junction 间接访问。不要将密钥放入共享、静态资源或版本控制目录。Compose secrets 是按服务分配的文件挂载机制，宿主权限、备份与轮换仍需单独管理。[Docker 官方说明](https://docs.docker.com/compose/how-tos/use-secrets/)

`application.json` 最小结构如下，占位内容必须替换为实际配置。文件最多 32KiB；重复键、未知字段、无效 JSON 和部署固定字段直接拒绝。所有允许的配置键来自 `Settings`，这里使用小写字段名。

```json
{
  "openai_api_key": "<真实模型密钥>",
  "openai_model": "<已验收模型标识>",
  "auth_issuer": "https://identity.example.com",
  "auth_audience": "commerce-api",
  "auth_jwks_url": "https://identity.example.com/jwks",
  "auth_browser_client_id": "commerce-browser",
  "auth_browser_client_secret": "<OIDC客户端密钥>",
  "auth_browser_origin": "https://shop.example.com",
  "auth_browser_authorization_url": "https://identity.example.com/authorize",
  "auth_browser_token_url": "https://identity.example.com/token",
  "auth_browser_csrf_key": "<至少32字节的随机字符串>"
}
```

`environment`、数据库 URL、图片/静态目录以及 `demo_*`、`development_*` 由入口固定或禁用，不接受 JSON 覆盖。微信支付、退款通知和图片生成使用既有可选字段，例如 `wechatpay_mchid`、`wechatpay_appid`、商户签名私钥、API v3 密钥、平台公钥及通知 URL、`openai_images_model`/`openai_images_api_key`。必须按各渠道运行手册配齐并验收；缺少渠道配置不代表真实渠道已接通。PEM 使用合法 JSON 换行转义。

另建不含密钥的 `deployment.paths` 文件：

```dotenv
COMMERCE_SECRETS_DIR=D:/CommerceSecrets/live
COMMERCE_WEB_IMAGE=ecommerce-commerce-web:release
COMMERCE_OPS_IMAGE=ecommerce-commerce-ops:release
COMMERCE_PORT=8080
```

每次明确使用 `--env-file` 和 ASCII 项目名 `-p`，避免从工作目录隐式读取配置；中文目录名称不能可靠地作为 Compose 项目名。

## 首次启动与升级

```powershell
docker compose -p commerce-live --env-file deployment.paths -f compose.commerce.yaml config --quiet
docker compose -p commerce-live --env-file deployment.paths -f compose.commerce.yaml up -d --no-build web
docker compose -p commerce-live --env-file deployment.paths -f compose.commerce.yaml ps --all
```

`migrate` 等待 PostgreSQL 健康，串行升级 Alembic 至当前 head，再建立或核验业务角色；`web` 等待迁移成功完成。这使用服务完成条件，不依靠固定睡眠时间。[Docker 启动依赖](https://docs.docker.com/compose/how-tos/startup-order/)

业务角色只有登记业务表的 SELECT/INSERT/UPDATE/DELETE 权限；迁移版本及恢复守卫仅可读。它没有超级用户、DDL、角色创建、对象所有权、角色成员身份或临时表权限。SQL 中使用 SCRAM 校验串，明文口令不会进入角色创建 SQL。相同配置重复运行不会重置口令；同名非托管角色、高权限角色、角色成员关系或错误口令会失败。连接文件不是自动密码轮换工具。默认 PUBLIC 数据库权限会被撤销，因此此 Compose 仅用于专用商城数据库，不能直接套在共享业务库上。[PostgreSQL 密码存储说明](https://www.postgresql.org/docs/16/catalog-pg-authid.html)

首次运行时私有图片卷从镜像目录初始化，目录 UID/GID `10001`、权限 `0700`；容器替换保留卷。应用根文件系统只读，丢弃全部 capabilities，启用 no-new-privileges，仅提供有限临时目录与轮换日志。图片位于 `/var/lib/ecommerce/images`，不在 `/app/frontend/dist` 内。不要用 `down --volumes` 作为升级命令。[Docker 卷初始化行为](https://docs.docker.com/engine/storage/volumes/)

升级前用**当前运行版本**运维镜像停机备份并验证，保存当前镜像 digest 和配置版本；再更新镜像路径文件，先运行迁移，最后启动新 web。迁移前后都检查退出状态。恢复待审核的数据库拒绝普通迁移和运行角色配置。

```powershell
docker compose -p commerce-live --env-file deployment.paths -f compose.commerce.yaml stop web
docker compose -p commerce-live --env-file deployment.paths -f compose.commerce.yaml run --rm --no-deps migrate
docker compose -p commerce-live --env-file deployment.paths -f compose.commerce.yaml up -d --no-build web
```

升级失败时保持 web 停止并检查有限错误类别，不自动降级 schema 或覆盖数据库。迁移账户仅在管理操作期间存在于对应容器挂载中。管理员口令轮换、运行角色轮换需要独立维护操作和登录核验。

默认仅绑定 `127.0.0.1:8080`，数据库不发布主机端口。部署自己的 HTTPS 反向代理，使公开 origin、OIDC 回调和微信支付/退款通知地址一致，并只向外开放所需业务路径。健康和监控端点留在受控运维网络。还需验证真实 IdP 的租户、客户和 subject 映射以及已授权商家账户；运行起来不等于已创建业务身份或授予商家角色。

## 运维和人工恢复

`ops` 在 operations profile 中，默认不随 web 启动；镜像包含原生 PostgreSQL 16 `pg_dump`/`pg_restore`。运维命令不挂载模型或支付密钥。

```powershell
docker compose -p commerce-live --env-file deployment.paths -f compose.commerce.yaml --profile operations run --rm ops --help
docker compose -p commerce-live --env-file deployment.paths -f compose.commerce.yaml --profile operations run --rm ops checkpoint status
docker compose -p commerce-live --env-file deployment.paths -f compose.commerce.yaml --profile operations run --rm ops cleanup-images
```

`access grant/revoke` 接收既有租户、客户、subject、角色和原因，继续使用当前审计事务；用 `access --help` 查看参数。恢复隔离期间，权限管理和图片清理也拒绝执行。

停掉所有连接同一库/图片卷的 web、其他写入进程后，执行维护备份。输出文件必须为新文件；下例名称需每次更换。归档不含数据库角色口令、模型/支付密钥、应用配置或检查点密钥，需单独安全保存对应配置版本及密钥。

```powershell
docker compose -p commerce-live --env-file deployment.paths -f compose.commerce.yaml stop web
docker compose -p commerce-live --env-file deployment.paths -f compose.commerce.yaml --profile operations run --rm ops checkpoint backup --maintenance --storage /var/lib/ecommerce/images --output /var/lib/ecommerce/checkpoints/maintenance-001.ecp
docker compose -p commerce-live --env-file deployment.paths -f compose.commerce.yaml --profile operations run --rm ops checkpoint verify --input /var/lib/ecommerce/checkpoints/maintenance-001.ecp --workdir /var/lib/ecommerce/checkpoints
```

恢复必须使用新 Compose 项目、独立空数据库及新图片卷，先只启动 postgres，**不要先运行 migrate 或 web**。将已验证归档传入新项目的 checkpoints 卷，密钥使用原备份密钥，数据库凭据使用新目标凭据。图片卷挂载根已经存在，因此恢复到尚不存在的 `/var/lib/ecommerce/images/restored` 子目录。不要删除原目录来满足恢复条件。

```powershell
docker compose -p commerce-recovery --env-file recovery.paths -f compose.commerce.yaml up -d postgres
docker compose -p commerce-recovery --env-file recovery.paths -f compose.commerce.yaml --profile operations run --rm ops checkpoint restore --input /var/lib/ecommerce/checkpoints/maintenance-001.ecp --storage /var/lib/ecommerce/images/restored
```

成功恢复为 `validated`，仍不能接流量。按[检查点手册](COMMERCE_CHECKPOINT_RUNBOOK.md)核对支付、退款、图片、任务及渠道状态，准备非空审核说明文件，使用返回的准确 checkpoint ID 执行 `checkpoint release --storage /var/lib/ecommerce/images/restored --checkpoint-id ... --review-note-file ...`。放行会处理旧队列和浏览器会话；不代表外部渠道自动完成核对。

放行后，创建 `recovery.promote.yaml`，将 web 和 ops 的图片挂载切换到已恢复子目录，原卷内容仍保留：

```yaml
services:
  web:
    volumes:
      - type: volume
        source: images
        target: /var/lib/ecommerce/images
        volume:
          subpath: restored
  ops:
    volumes:
      - type: volume
        source: images
        target: /var/lib/ecommerce/images
        volume:
          subpath: restored
```

此步骤需要支持 volume subpath 的 Docker Engine/Compose。以后对此恢复项目的所有 web/ops 命令同时传入 `-f compose.commerce.yaml -f recovery.promote.yaml`，防止读到父目录。先运行 migrate 建立新业务角色，后启动 web，验证数据库与图片内容，再由操作人员切换反向代理。不要同时让旧、新两个环境处理同一真实渠道的待办。

```powershell
docker compose -p commerce-recovery --env-file recovery.paths -f compose.commerce.yaml -f recovery.promote.yaml run --rm --no-deps migrate
docker compose -p commerce-recovery --env-file recovery.paths -f compose.commerce.yaml -f recovery.promote.yaml up -d --no-build web
```

## 可复现隔离验收

```powershell
python scripts/smoke_commerce_container.py --web-image ecommerce-commerce-web:release --ops-image ecommerce-commerce-ops:release --evidence commerce-container-evidence.json
```

脚本仅创建随机命名的两个临时项目、合成 secret 和内部网络，验证页面/健康/401、非 root/只读容器、数据库与私有文件写入、容器重建、原生加密备份/验证/恢复、迁移隔离、人工放行及新库角色建立，最后仅清理自己创建的项目资源。它不调用真实 IdP、微信支付、Images 或付费模型，不证明外部渠道和生产基础设施已验收。

仍需部署方完成真实渠道端到端验收、HTTPS/代理策略、镜像锁定、远端加密备份与保留策略、容量监控、RPO/RTO 演练、告警通知以及独立复审。检查点暂存与归档位于私有卷，需要额外容量；同机命名卷不等于异地灾备。
