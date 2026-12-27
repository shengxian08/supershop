# 数据库与私有图片检查点恢复

本功能用于单商家自营商城的维护备份及恢复演练。归档包含整个应用数据库的所有租户数据，只允许受控数据库运维使用，不提供顾客或商家 HTTP 入口。检查点同时保存 PostgreSQL 数据、会话与执行步骤快照、私有图片、图片锁和退休标记；备份包使用独立密钥加密。它不替代支付、退款或权限变化的外部核对，也不是在线备份、连续归档或 PITR。

当前实现已在隔离 PostgreSQL 16 容器和 Windows 临时目录演练。没有操作用户业务数据库、调用真实微信渠道或收费图片模型。生产部署、原生客户端所在机器的权限及远端备份存储仍需实际验收。

## 部署前提

1. 普通业务库先应用 Alembic `20260913_0028`，再启动新版服务。普通升级创建空的 `operational_recovery_state` 表，不会进入恢复隔离；缺失该迁移时新版启动失败。迁移工具使用现有安全配置方式，不在命令参数中填写连接密码。
2. 运维机器安装 PostgreSQL **16** 的 `pg_dump` 与 `pg_restore`。可通过 `--pg-bin` 指定客户端目录。源库和目标库均须为 PostgreSQL 16，客户端、数据库和应用 schema 版本都要匹配。所有操作从项目根目录运行。
3. 通过运维密钥系统向进程注入 `ECOMMERCE_AGENT_DATABASE_URL`（`postgresql+asyncpg` URL）和 `ECOMMERCE_CHECKPOINT_KEY`（随机 32 字节密钥的标准 Base64）。命令不加载 `.env`；不要把密钥放进终端参数、工单、审核说明或代码库。子进程只取得 PostgreSQL 连接所需配置及最小运行环境，不继承检查点密钥或业务 provider 密钥。
4. 备份、暂存、审核说明及恢复图片的父目录必须由受控运维账户独占，位于 Web 静态目录之外。POSIX 暂存父目录不允许组/其他用户权限；Windows 必须由运维配置 NTFS ACL，`chmod` 不能代替 ACL。路径及祖先不允许符号链接或 junction。建议磁盘加密：打包/解密期间存在私有明文暂存，异常退出可能留下待人工检查的暂存文件。
5. 单个归档明文上限 4 GiB，最终密文另有 37 字节认证头/nonce/tag；manifest 上限 32 MiB，文件上限 100,000，扫描目录与文件总条目也不超过 100,000。每个图片相关文件最多 16 MiB。数据库导出边读边限制写入量，超限终止；文件内容与归档组合超限也拒绝发布。最大规模操作应准备至少 16 GiB 可用暂存空间，并按实际数据库量制定更低的运维容量阈值。

当前仅支持项目已登记的 public 业务表和 Alembic 表。额外业务表/schema 会使检查点拒绝；不能把此工具作为任意 PostgreSQL 数据库的通用备份程序。

## 创建与验证

进入维护窗口：停止业务入口和所有 worker、定时清理、保留任务及其他写库程序，核实没有外部调用仍在飞行中。CLI 的 `--maintenance` 是运维的明确声明，不会自动停止部署或外部工作进程。

先持有图片目录的 `.checkpoint.lock`，再以固定顺序对所有业务表取得 SHARE 锁；同一事务导出快照供 `pg_dump` 使用，并复制校验图片。表锁获取超时为 5 秒，原生数据库命令默认 900 秒。普通图片写入/退休也使用该全局锁，锁等待沿用 2 秒上限；图片读取不受这个全局锁影响。并发写入被全局串行化，因此应在目标负载下测量吞吐。

```powershell
.venv/Scripts/python.exe scripts/commerce_checkpoint.py backup --maintenance --storage D:/CommercePrivate/images --output D:/CommerceBackups/checkpoint-001.ecbk --pg-bin 'C:/Program Files/PostgreSQL/16/bin'
.venv/Scripts/python.exe scripts/commerce_checkpoint.py verify --input D:/CommerceBackups/checkpoint-001.ecbk --workdir D:/CommerceRecoveryWork
```

示例路径需要事先由运维创建和配置权限，`--output` 文件必须不存在，备份输出目录不能放在源图片目录内。最终文件通过同目录临时文件和硬链接发布，不覆盖已有文件。失败通常只留下有限错误码；取消会先等待本次文件/进程操作结束，再释放锁和清理暂存。若取消发生在发布之后，文件可能已存在，先执行 `verify` 核实，不能据错误响应断言“没有生成文件”。

`verify` 不连接数据库，只检查加密认证、manifest、成员顺序/路径/类型/长度/摘要。成功输出检查点 ID、schema 版本和文件数量，不输出业务内容、审核说明或连接密码。错误密钥、篡改、截断、重复成员、链接、路径穿越、PAX 扩展和未知文件均拒绝。**这不替代实际 `restore` 演练**：数据库与图片之间的业务一致性需要恢复到 PostgreSQL 后验证。

仅接受本项目可信来源的检查点。加密密钥的持有者可以制作新的有效归档；认证不能证明来源账户未被攻破。密钥须与备份分开保管并保留对应版本，否则旧备份无法解密。远端复制、不可变存储、轮换、保留和销毁策略由部署运维配置，本命令不自动上传或删除备份。

## 恢复到新目标

先保持业务入口、worker 和定时任务停止。创建**全新的空数据库**，不要对这个目标提前执行 Alembic；设置运维进程的数据库环境变量指向它，并选择全新的图片目录（仅父目录事先存在）。源库和原图片目录保持可供回切。

```powershell
.venv/Scripts/python.exe scripts/commerce_checkpoint.py restore --input D:/CommerceBackups/checkpoint-001.ecbk --storage D:/CommerceRecoveryWork/images-new --pg-bin 'C:/Program Files/PostgreSQL/16/bin'
.venv/Scripts/python.exe scripts/commerce_checkpoint.py status
```

完整认证和安全解包发生在连接目标数据库之前。命令拒绝非空数据库和已有图片目录，不执行 `--clean`、DROP DATABASE 或覆盖旧目标。空库先独立提交恢复守卫，随后使用 `pg_restore --single-transaction --exit-on-error` 恢复其余表。守卫表不在 dump 中，避免恢复覆盖守卫。

| 状态 | 含义 | 是否允许服务启动 |
| --- | --- | --- |
| normal（没有守卫行） | 普通已迁移数据库 | 允许 |
| restoring | 已设置隔离，恢复尚未完成或失败 | 拒绝 |
| validated | schema、表计数、ready 图片长度/摘要、退休标记通过 | 拒绝 |
| released | 明确审核、待处理任务隔离和审核记录已原子提交 | 允许，但运维仍须控制业务入口 |

生产、开发和演示应用都在创建 provider、worker 和 API 依赖之前检查守卫。守卫不可读也拒绝启动。该机制是应用启动门禁，**不是数据库 ACL**：拥有 SQL 权限的运维工具及其他版本程序仍需按维护流程停止。没有自动修改现有部署连接配置。

恢复失败保留 `restoring`，可能留下部分新资产目录；不要删除守卫来绕过。检查有限错误码与基础设施状态，保留失败目标供检查，另建空库/新目录重试。不得用旧版本应用绕过守卫。Alembic 降级也拒绝移除尚未放行的守卫。

## 人工审核与放行

先比较检查点时间与故障时间，核对微信商户账单、原支付/退款标识、已发货记录、未知图片调用和身份权限变化。核对范围包括检查点中已成功、已关闭的记录，以及检查点之后才创建而备份里没有的订单。数据库回退不会撤销微信交易、包裹发出或人员撤权。

`release` 重新检查原快照的 schema、表计数和图片，因此审核前不要直接对恢复库补写业务事件、清理记录或修改 schema。将待修复项记录在私有审核文件中；如需修复业务记录，应在放行后、重新开放入口前通过受控业务路径处理，并留下原有审计，不靠人工猜测金额状态。人员授权同样要与当前 IdP/岗位核对，必要时先使用现有权限管理命令撤销/重授，再启动业务入口。外部差异无法确认时继续保持隔离。

UTF-8 审核文件最多 8,000 字节，合并空白后的说明为 1–2,000 字符。不要写密钥、个人地址或原始 provider 响应。

```powershell
$checkpointStatus = .venv/Scripts/python.exe scripts/commerce_checkpoint.py status | ConvertFrom-Json
.venv/Scripts/python.exe scripts/commerce_checkpoint.py release --storage D:/CommerceRecoveryWork/images-new --checkpoint-id $checkpointStatus.checkpoint_id --review-note-file D:/CommerceRecoveryWork/review.txt
.venv/Scripts/python.exe scripts/commerce_checkpoint.py status
```

审核记录保存检查点 ID、时间、说明和各类处置数量，CLI 不回显说明。同一检查点、同一规范化说明重复放行返回原结果，不重复改状态；不同说明拒绝，避免覆盖审核记录。只接受 `validated` 或对已 `released` 的同参数重试。

放行事务执行以下处置；事务失败全部回滚，服务继续拒绝启动：

| 备份中的工作 | 放行时的处置 |
| --- | --- |
| 浏览器会话、待完成登录 | 删除，旧浏览器会话失效，需要重新登录 |
| 排队或执行中的 Agent 运行 | interrupted；保留历史输入输出和步骤证据，旧 claim 不再领取 |
| 待确认商品、图片、发货提案 | rejected，保留提案内容与历史记录 |
| queued/running 图片任务及 pending 资产 | interrupted / failed，清除租约，保留已 ready 资产 |
| creating/open/processing 支付 | review，清除付款码和租约，库存继续保持占用，等待人工核实 |
| queued/processing 退款及对应售后 | review，清除租约，新增系统退款复核事件，不重复回补库存 |
| queued/running 支付、退款复核请求 | cancelled，必须重新提交明确复核请求 |
| pending 退款回调收件箱 | failed，标为需退款复核，不把旧消息当作新的渠道证明 |
| queued/running 账单下载对账 | cancelled，按需要重新发起只读核对 |

已记录的终态付款/退款不重写。检查点后的外部变更不能由本地自动推断。首次恢复后启动应处于运维受控网络，再核对与处理异常、验证身份及当前权限、执行只读冒烟，最后开放入口。

售后政策仍按用户选择：整单售后、退款由商家审核；已发货先退货验收。没有固定期限或运费自动拒绝规则。本功能中的超时都是技术操作期限。

## 演练与参考

```powershell
.venv/Scripts/python.exe -m pytest tests/operations tests/integration/operations -q
```

真实集成演练启动独立 PostgreSQL 16 容器，使用合成商品/订单/会话/步骤、真实文件字节和容器内原生 `pg_dump`/`pg_restore`。只有命令传输经过 Docker；加密、解包、数据库恢复和守卫逻辑均为正式实现。测试不会替生产准备数据库或触发真实渠道交易。

证据见 [Phase27 验证](reviews/phase27/verification.md) 和 [审计](reviews/phase27/audit.md)。PostgreSQL 的导出快照与 custom archive 参数参考 [pg_dump 官方文档](https://www.postgresql.org/docs/16/app-pgdump.html)，单事务恢复参考 [pg_restore 官方文档](https://www.postgresql.org/docs/16/app-pgrestore.html)。
