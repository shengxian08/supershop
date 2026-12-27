# 商城完整部署包

承接完整电商/Agent目标及已授权的持续工程化改进。上一阶段Phase27为progress，当前代码、验证记录和部署文件已重新检查。现有production Compose使用不含前端的runtime镜像，缺少图片卷、浏览器/图片/支付完整配置，应用不等待迁移完成；这些是实际交付缺口。

选择独立的compose.commerce.yaml与现有commerce-web镜像目标配套，保留旧API/Demo入口兼容。单纯补旧Compose环境变量仍无法妥善分配密钥与运维工具；引入Kubernetes会扩大尚未验证的部署面。因此先完成单机Docker发行包，并以实际容器验证。

## 设计

- 新商城入口从只读secret文件加载数据库URL和闭合JSON应用配置，使用既有Settings/production factory校验，缺失/损坏/未知字段失败且不泄露内容。应用密钥直接进入Settings，不写Docker Config.Env、不加入构建参数。路径及环境模式由部署固定，文件读取有字节与普通文件限制。旧环境变量入口继续保留。
- PostgreSQL管理员连接、业务连接、应用配置、检查点密钥分为不同secret。Web只挂业务连接与应用配置；迁移只挂管理员/业务连接；恢复工具只按需取得管理员连接与检查点密钥。Compose文件没有实际密钥或默认有效商户。
- 迁移先应用Alembic，再建立/验证专用非超级用户业务角色及明确DML授权。Web不能DDL、创建角色、修改迁移版本或删除/修改恢复守卫。现有高权限/有成员继承/拥有数据库对象的同名角色拒绝接管；不自动重置已有角色密码。新角色使用SCRAM verifier，SQL不携带明文密码。真实PG验证口令登录与权限拒绝。
- Web固定非root UID/GID，根文件系统只读、cap_drop ALL、no-new-privileges、有限tmpfs与日志轮换。私有图片持久卷与静态目录分离，镜像创建正确目录所有权，实际验证卷首次创建及容器替换后仍可写/读取。
- app等待postgres健康与migrate成功完成。无需手工用启动延时猜测迁移状态。恢复守卫保持有效；普通迁移/授予运行权限不得绕过待审核恢复状态。
- commerce-ops单独镜像带原生PostgreSQL16客户端及受控运维入口，可执行检查点、权限管理与清理；web不携带管理员数据库凭证。运维工具默认不随up启动。恢复时使用独立空库/新卷，不自动覆盖旧部署。
- 独立Compose默认仅将Web绑定主机loopback，数据库不发布端口。外部HTTPS反向代理、域名、真实IdP/微信/Images与告警接收配置是后续实际环境验收，不能用合成容器测试替代。

## 验证与证据

TDD：secret边界/错误隐私、闭合配置与入口，数据库运行角色最小权限与冲突，Compose实际解析，原生客户端/运维命令存在性。构建当前源码的commerce-web/commerce-ops；隔离内部网络、随机容器/卷、合成secret验证迁移、非root及只读属性、/app和静态资源、身份未登录行为、ready/metrics、持久图片与重建、恢复守卫拒绝、ops原生备份/恢复。清理仅限本次明确创建的资源，保存镜像ID和摘要证据。不关闭用户原服务，不读取已有.env或真实密钥，不触发真实付费请求。

更新CI与部署手册，运行Ruff/mypy、受影响单元与真实PG/容器测试；新入口影响启动/配置时执行完整非集成回归。没有前端代码改动时不重复无关视觉设计。工作区已有多阶段未提交修改，继续原工作区，不提交/推送或自行部署到用户生产环境。完整产品目标保持active。

参考：Docker官方启动依赖、Compose secrets及volumes文档；PostgreSQL16 password authentication及RFC5802/7677。部署secret是文件挂载机制，不是独立密钥管理服务，主机ACL和secret轮换仍由运维负责。
