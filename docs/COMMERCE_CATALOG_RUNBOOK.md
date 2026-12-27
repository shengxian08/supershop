# 自营商品写入与图片适配器运行说明

本轮建立真实商品命令、数据库权限和审计基础，业务模式为单商家自营，数据仍按租户隔离。商家 UI、正常登录入口、图片作业/资产、Agent 写入审批和交易履约尚未交付。完整目标见 [持续验收清单](COMMERCE_PRODUCT_GOAL.md)。现有 Demo 页面仍用于查询回归，未自动获得写权限。

## 启动与授权

先在目标环境配置现有 `ECOMMERCE_AGENT_DATABASE_URL`，运行 `python -m alembic upgrade head`，再启动后端。新增迁移为 `20260912_0009`；它为旧商品回填工作草稿，保留可见状态、价格和订单历史，不创建商家授权。受控回滚使用 Alembic，但降到 `0008` 会移除新草稿、权限及审计表，应在备份和维护窗口内操作。

生产 API 继续使用服务器配置的 issuer/audience/JWKS 验证 Bearer JWT，不能将未验证的 token payload 当身份。授予写权限由有数据库管理权限的运维人员执行，目标客户必须已存在，subject 必须与身份提供方签发的 subject 一致：

```powershell
python scripts/manage_catalog_access.py grant --tenant-id <tenant-uuid> --customer-id <customer-uuid> --subject <verified-subject> --role catalog_manager --reason "商家管理员开通"
python scripts/manage_catalog_access.py revoke --tenant-id <tenant-uuid> --customer-id <customer-uuid> --subject <verified-subject> --reason "商家权限撤销"
```

这些尖括号值是部署时填写的参数，不是默认身份。脚本只输出 `catalog_access=changed` 或 `catalog_access=unchanged`，不显示连接串；授权与权限事件同事务提交。事件记录目标身份、结果角色、启停状态、原因和时间；当前脚本是数据库运维入口，并未把自由填写的原因冒充经过身份验证的操作员身份。

`catalog_editor` 可以读取、创建和编辑商品工作草稿；`catalog_manager` 另外可以发布、下架和归档。同租户中获授商家角色的人共同管理自营目录；客户 ID 和 subject 用于精确匹配授权，商品仍归租户所有。无授权身份不能读取商家草稿或审计；具有其他租户商家授权的身份读取本租户商品得到 404。

## 商品协议

| 动作 | 接口 | 输入与结果 |
| --- | --- | --- |
| 创建草稿 | `POST /commerce/products` | `client_request_id`、sku、name、description、price_minor、currency；首次 201，成功重放 200 |
| 保存工作草稿 | `PUT /commerce/products/{product_id}` | `client_request_id`、`expected_version` 和完整业务内容，SKU 不可修改 |
| 发布/下架/归档 | `POST /commerce/products/{product_id}/{publish\|unpublish\|archive}` | `client_request_id`、`expected_version` |
| 商品列表/详情 | `GET /commerce/products`、`GET /commerce/products/{product_id}` | 含草稿/当前状态、版本、是否有未发布修改 |
| 操作记录 | `GET /commerce/products/{product_id}/audit` | 受控业务前后快照、操作、身份、请求和 trace 标识 |

列表与审计使用 limit（默认 20、最多 50）和 `next_cursor`；has_more 为真时将游标传给下一页的 cursor。不要用页号或从游标猜测权限。游标验证租户、查询类型及审计产品，并且每页重新检查权限。

金额单位是分等最小货币单位，必须是非负整数，最大 9,000,000,000,000。名称最多 200 字符，SKU 64，描述 2,000；描述保留段落和制表符。HTTP 商品请求限制 32KiB，请求收包最长 10 秒。响应均为 no-store，敏感原始请求、数据库错误和工具原始记录不出现在业务错误响应中。

发布前商品不可由客户查询。已发布商品的修改先进入 `product_drafts`；只有显式 publish 才替换客户可见的名称、描述和当前售价。订单历史行项目继续使用成交时快照。归档为终态。版本不匹配返回 `PRODUCT_VERSION_CONFLICT`，调用方需重新读取和比较后再发送新请求，不能静默覆盖。

每次新的业务意图使用新 `client_request_id`。网络结果未知时使用相同 ID 和相同内容重试；服务返回原始成功快照，即使商品后来又被修改。重复 ID 改内容返回 `IDEMPOTENCY_CONFLICT`。失败事务不保留成功回执，可修正输入后再次使用。权限检查发生在回放前，撤权不能借旧回执绕过；已经取得授权锁的事务先完成，撤权返回后新请求被拒绝。

## 图片能力的当前范围

`media.ImageProvider` 独立于文本模型，`OpenAIImagesProvider` 实现官方 Images 生成/编辑请求。模型和密钥必须显式在服务端配置，端点固定，编辑输入为经验证的 PNG/JPEG/WebP 字节；不接受任意远程图片 URL。HTTP 客户端由调用方管理，适配器不自动重试或跟随重定向。

默认限制：单张输入 10MiB、输入合计 20MiB、最多 4 张参考图、响应 24MiB、输出 16MiB、解码 1,600 万像素、总期限 180 秒。字节、媒体类型、帧数、像素、解码完整性、尺寸和透明通道均校验。未知或畸形用量统计记为未知，不能当作零；有效图片不会因此被丢弃。超时和传输结果未知不自动重发，避免重复付费。

目前只有适配器和隔离测试，未接入启动配置、任务表、资产存储、商品图片关联或页面。没有发起真实付费图片请求，MockTransport 测试只证明协议与边界处理，不能证明供应商账号、模型权限和出图质量已验收。

## 验证入口

```powershell
python -m pytest tests/integration/api/test_production_catalog.py tests/integration/modules/catalog/test_catalog_management.py tests/integration/commerce/test_catalog_access.py tests/integration/database/test_catalog_migration.py -q
python -m pytest tests/infrastructure/models/test_openai_images.py -q
python -m ruff check .
python -m mypy
```

生产组合测试只模拟远端模型/JWKS/遥测传输；JWT 签名验证、HTTP 路由、商品命令、PostgreSQL 持久化和 Agent 商品工具都实际运行。测试还覆盖应用重启、晚期回执失败回滚、并发同键/同版本、撤权竞争、跨作用域、旧库迁移以及超过 1,000 件商品的分页。
