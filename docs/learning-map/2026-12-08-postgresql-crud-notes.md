# 2026-12-08 学习笔记 · 看懂 SuperShop 的 PostgreSQL 和 CRUD

今天在 Windows 上手动启动了 SuperShop 学习库，用 pgAdmin 4 连到真实运行的 PostgreSQL，打开了 `public.products` 表，并自己运行了查询和改价语句。下面按操作顺序记录，方便下次从本机重新连接并重做练习。

## 1. 今天做到哪里

| 操作 | 已看到的结果 |
| --- | --- |
| 启动本机数据库 | PowerShell 显示 `server started`。实例一度收到中断并退出，后来改用前台启动，pgAdmin 成功连上。 |
| 注册 pgAdmin 连接 | 排查了连接超时和密码验证失败，最后通过 **Password file** 连进 `atlas_demo`。 |
| 查看数据库表 | `public` 有 64 张普通表。pgAdmin 的 `public.products` 表格显示 16 条商品记录。这些是学习版的演示数据。 |
| R · 查询 | 按 SKU 查询无线充电支架，结果是 `PF-DIG-CHARGER-01`、`139.00` 元。 |
| U · 更新 | 初始化失败的事务后，成功在新事务中把一条商品的价格临时改到 `149.00` 元。另一条连接仍读到 `139.00` 元，说明当时的修改还没提交。 |
| C · 新增，D · 删除 | 已准备针对一条练习商品的完整 SQL。本次记录里没有看到执行结果，可以从第 8 节继续。 |

## 2. 找到正在操作的数据库

今天使用的连接目标是 **`127.0.0.1:15434` 上的 `atlas_demo`**。PostgreSQL 的实际数据目录是 `D:\supershop\.code-atlas-live\postgres`。这是服务器保存数据文件的地方。查看记录时用 pgAdmin 或 `psql` 连接数据库，再选表或运行 SQL。

同一个项目有几套配置，连接时先对照地址、端口和库名。

| 环境 | 连接位置 | 数据放在哪里 |
| --- | --- | --- |
| 今天的本机学习库 | `127.0.0.1:15434`，库名 `atlas_demo` | `D:\supershop\.code-atlas-live\postgres` |
| 常规 Docker 开发环境 | Windows 宿主机连接 `127.0.0.1:15433`，库名 `ecommerce_agent` | Compose 卷 `postgres_data`，挂载到容器的 `/var/lib/postgresql/data` |
| Docker 作品集 Demo | 容器网络里的 `portfolio-postgres:5432`，库名 `portfolio_demo` | Compose 卷 `portfolio_demo_postgres`，挂载到容器的 `/var/lib/postgresql/data` |

`127.0.0.1` 指当前这台机器。`15434` 是学习库的 PostgreSQL 端口，`8002` 是本机商城的 HTTP 端口。数据库名 `atlas_demo` 和登录用户名 `atlas_demo` 拼写相同，分别用来选数据库和确定登录身份。`public` 是数据库里的一组对象所在的 schema，`public.products` 就是这个 schema 下的 `products` 表。

项目配置见 [本机学习版说明](../CODE_ATLAS_LIVE.md)、[学习库启动脚本](../../scripts/code_atlas_live.py)、[常规 Compose](../../compose.yaml) 和 [作品集 Demo Compose](../../compose.portfolio-demo.yaml)。

## 3. 在 PowerShell 手动启动 PostgreSQL

今天第一次手动启动用了 `pg_ctl.exe`，下面这一行可以在任意 PowerShell 目录运行。

```powershell
& 'D:\PostgreSQL\bin\pg_ctl.exe' -D 'D:\supershop\.code-atlas-live\postgres' -l 'D:\supershop\.code-atlas-live\postgres.log' -o '-h 127.0.0.1 -p 15434' -w start
```

| 部分 | 含义 |
| --- | --- |
| `&` | PowerShell 的调用运算符，用来执行后面引号中的程序路径。 |
| `pg_ctl.exe` | PostgreSQL 自带的进程管理工具，负责启动、停止和查看实例状态。 |
| `-D` 和后面的目录 | 指定要管理的现有数据目录。这里选中学习库这一套实例。 |
| `-l` 和后面的文件 | 指定启动日志文件。连接异常时可以从这里查启动和退出记录。 |
| `-o '-h 127.0.0.1 -p 15434'` | 把引号内的参数作为一组传给 PostgreSQL 服务器。`-h` 绑定本机回环地址，`-p` 让服务器监听 `15434`。 |
| `-w` | 等待启动操作完成，再返回结果。 |
| `start` | 要执行的管理动作。看到 `server started` 表示这次启动完成。 |

后来 pgAdmin 显示 `connection timeout expired`。当时 `15434` 没有响应，日志显示实例启动后收到了中断信号。我们改为在终端前台运行数据库，让运行状态直接显示在 PowerShell 中。

```powershell
& 'D:\PostgreSQL\bin\postgres.exe' -D 'D:\supershop\.code-atlas-live\postgres' -h 127.0.0.1 -p 15434
```

这里直接执行服务器程序 `postgres.exe`，所以 `-D`、`-h`、`-p` 直接写在它后面。看到 `database system is ready to accept connections` 后，保留这个窗口，切换到 pgAdmin。前台进程在运行时不会回到 `PS ...>` 提示符。在这个窗口按 `Ctrl+C` 会中断服务器。需要另输 PowerShell 命令时，开一个新窗口。

### 查看状态和手动停止

```powershell
& 'D:\PostgreSQL\bin\pg_ctl.exe' -D 'D:\supershop\.code-atlas-live\postgres' status
& 'D:\PostgreSQL\bin\pg_isready.exe' -h 127.0.0.1 -p 15434 -t 2
```

- `status` 查看指定数据目录对应的服务器进程，运行时会显示 PID。
- `pg_isready.exe` 检查服务器是否接受连接。`-h`、`-p` 选目标，`-t 2` 把等待时间设为 2 秒。`accepting connections` 表示实例在响应，`no response` 表示这个地址和端口没有响应。这一步只检查服务可达性。
- 今天为了改成亲手操作，先停止了此前启动的学习库。要复做这个动作，在第二个 PowerShell 里用下面的命令。`stop` 是停止，`-m fast` 会断开这个实例的连接并回滚活动事务，`-w` 等待停止完成。

```powershell
& 'D:\PostgreSQL\bin\pg_ctl.exe' -D 'D:\supershop\.code-atlas-live\postgres' -m fast -w stop
```

## 4. 在 pgAdmin 4 注册连接

从 Windows 开始菜单打开 **pgAdmin 4**。左侧右键 **Servers → Register → Server…**。在 **General** 页填写显示名，在 **Connection** 页填连接信息。

| 字段 | 今天的值 | 字段的作用 |
| --- | --- | --- |
| Name | `SuperShop 本地库` | pgAdmin 左侧显示的连接名称。 |
| Host name/address | `127.0.0.1` | 数据库服务器的地址。这里连的是当前 Windows 机器。 |
| Port | `15434` | PostgreSQL 的监听端口，对应启动时的 `-p`。 |
| Maintenance database | `atlas_demo` | pgAdmin 建立这条连接时首先登录的数据库。 |
| Username | `atlas_demo` | PostgreSQL 用来验证身份的登录角色。 |
| Password | 项目运行配置中的 `postgres_password` | PostgreSQL 用它验证该角色的身份。今天最终通过密码文件提供。 |
| Kerberos authentication? | 关闭 | 使用学习库配置的密码认证。 |
| Save password? | 关闭 | 这个开关控制 pgAdmin 是否记住直接输入的密码。 |
| Role | 留空 | 留空时连接以 `Username` 对应的登录角色操作。 |

### 两种报错分别是什么意思

| 报错 | 当时查到的情况 | 实际处理 |
| --- | --- | --- |
| `connection timeout expired` | 学习库进程已退出，`15434` 没有响应。 | 用第 3 节的前台命令重新启动，保留窗口，再切回 pgAdmin。 |
| `password authentication failed for user "atlas_demo"` | 请求已经到达 PostgreSQL。用项目配置中的密码通过 `psql` 验证可以登录，pgAdmin 密码框提交的内容未通过验证。 | 先尝试重新复制并清空密码框再粘贴，最后改用 **Password file** 成功连接。 |

### 从本机配置复制密码

可以在另一个 PowerShell 窗口执行这行，然后回 pgAdmin 的 **Password** 框粘贴一次。

```powershell
(Get-Content -LiteralPath 'D:\supershop\.code-atlas-live\runtime.json' -Raw | ConvertFrom-Json).postgres_password | Set-Clipboard
```

- `Get-Content` 读取文件。`-LiteralPath` 把路径按原样解析，`-Raw` 把完整 JSON 读成一段文本。
- `|` 把左边的输出交给右边的命令。`ConvertFrom-Json` 把文本解析成 PowerShell 对象。
- 括号让读取和解析先完成。`.postgres_password` 只取该对象的数据库密码字段。
- `Set-Clipboard` 写入 Windows 剪贴板。今天核对过配置值长度是 48 个字符。这条命令不会把密码打印到终端。

### 最终成功的方式 · 使用 Password file

在另一个 PowerShell 窗口执行这四行。

```powershell
$atlasConfig = Get-Content -LiteralPath 'D:\supershop\.code-atlas-live\runtime.json' -Raw | ConvertFrom-Json
$atlasPassFile = Join-Path $env:TEMP 'supershop-atlas.pgpass'
"127.0.0.1:15434:atlas_demo:atlas_demo:$($atlasConfig.postgres_password)" | Set-Content -LiteralPath $atlasPassFile -Encoding Ascii
$atlasPassFile
```

| 代码或参数 | 含义 |
| --- | --- |
| `$atlasConfig` | 保存从 `runtime.json` 解析出来的配置对象。 |
| `$env:TEMP` | Windows 当前用户的临时目录。 |
| `Join-Path` | 把临时目录和 `supershop-atlas.pgpass` 合成完整文件路径，保存到 `$atlasPassFile`。 |
| `127.0.0.1:15434:atlas_demo:atlas_demo:…` | PostgreSQL 密码文件的一行，按顺序是 `主机:端口:数据库:用户名:密码`。两个 `atlas_demo` 分别是库名和用户名。 |
| `$($atlasConfig.postgres_password)` | 先读取对象里的密码，再把该值放进双引号字符串末尾。 |
| `Set-Content -LiteralPath $atlasPassFile` | 把这一行写到刚才的路径，已有同名文件时替换其内容。 |
| `-Encoding Ascii` | 用 ASCII 保存这行连接信息，当前密码由 ASCII 字符组成。 |
| 最后一行 `$atlasPassFile` | 在终端显示文件路径，供 pgAdmin 选取。文件内容含密码，留在本机。 |

回到 pgAdmin，清空 **Connection → Password**，切到 **Parameters**，点 **`+` → Password file**。在 **Value** 选择刚生成的文件，再点 **Save**。今天经过这一步成功打开了数据库。后续如果保留这项连接设置，pgAdmin 会继续从这个路径读密码。

### 命令行连接备用方法

```powershell
& 'D:\PostgreSQL\bin\psql.exe' -h 127.0.0.1 -p 15434 -U atlas_demo -d atlas_demo
```

`psql.exe` 是 PostgreSQL 命令行客户端。`-h` 和 `-p` 指定服务器地址和端口，`-U` 指定登录用户，`-d` 指定数据库。需要时按提示输入数据库密码。登录后，可以用 `\dt public.*` 列出 `public` 里的表，用 `\d public.products` 看表结构，输入 `\q` 退出。

## 5. 在 pgAdmin 看表和数据

1. 展开 **SuperShop 本地库 → Databases → atlas_demo → Schemas → public → Tables**。
2. 右键 **products → View/Edit Data → First 100 Rows**。上半部分显示生成的 SQL，下半部分 **Data Output** 显示查询结果。今天结果栏显示 16 行。
3. 展开 `products` 下的 **Columns** 可以看字段。`[PK]` 表示主键列。`products` 的主键是 `tenant_id` 和 `id` 的组合。`tenant_id` 表示所属的店铺数据范围，`id` 是该范围内商品的标识。
4. 要自己写 SQL，在左侧选择 `atlas_demo`，点 **Tools → Query Tool**。编辑器里写语句，点 **▶** 执行。数据出现在 **Data Output**，执行提示和错误出现在 **Messages**。

pgAdmin 打开商品表时生成了这条查询。

```sql
SELECT * FROM public.products
ORDER BY tenant_id ASC, id ASC
LIMIT 100;
```

`SELECT *` 读取所有列，`FROM` 指定表。`ORDER BY` 先按 `tenant_id` 排序，再按 `id` 排序。`ASC` 表示升序，`LIMIT 100` 表示最多取 100 行。表里实际只有 16 行，所以界面只显示 16 行。其他已确认存在的表包括 `product_drafts`（商品草稿）、`orders`（订单）、`order_items`（订单明细）、`agent_sessions`（会话）和 `conversation_turns`（对话轮次）。

## 6. R · 查一件商品

```sql
SELECT sku, name, ROUND(price_minor / 100.0, 2) AS price_yuan
FROM public.products
WHERE sku = 'PF-DIG-CHARGER-01';
```

- `sku` 是商品编码，`name` 是商品名称。`SELECT` 指定结果里要显示哪些列或计算值。
- `price_minor` 用整数记录货币的最小单位。对 `CNY` 来说，`13900` 分就是 `139.00` 元。
- `/ 100.0` 做十进制除法，保留小数部分。`ROUND(计算结果, 2)` 的第二个参数 `2` 表示保留两位小数。
- `AS price_yuan` 给计算出来的结果列取名，对应下方结果表的列标题。
- `WHERE` 过滤行，`=` 表示相等。单引号里的 `PF-DIG-CHARGER-01` 是待匹配的 SKU。

今天执行后返回一行 `PF-DIG-CHARGER-01 | 无线充电支架 | 139.00`。当前库里该 SKU 只查到这一行。同一套数据库如果包含多个租户，跟下面的更新一样加上 `tenant_id` 可以明确限定范围。

## 7. U · 临时改价，并理解事务

第一次尝试把 `BEGIN` 和按租户、SKU 定位的 `UPDATE` 一起执行，后来界面显示 `SQL state: 25P02` 和 `current transaction is aborted`。这表示前面的语句已经让事务进入失败状态，接下来的普通 SQL 都会被拒绝。仅凭这条报错无法确定最初是哪条语句失败。处理时在**原来的 Query Tool 标签页**先单独执行 `ROLLBACK;`，然后每段 SQL 分开执行。

```sql
ROLLBACK;
```

```sql
BEGIN;
```

```sql
UPDATE public.products
SET price_minor = 14900
WHERE tenant_id = 'e1000000-0000-4000-8000-000000000001'
  AND id = '67e6645c-3737-55af-a030-4d05e431d1a6'
RETURNING sku, name, ROUND(price_minor / 100.0, 2) AS price_yuan;
```

| SQL 部分 | 含义 |
| --- | --- |
| `ROLLBACK` | 结束当前事务并撤销其中未提交的修改，也能退出 `25P02` 对应的失败事务。 |
| `BEGIN` | 开启一个新事务。后面的改动由当前数据库连接管理。 |
| `UPDATE public.products` | 对 `public` 下的商品表执行更新。 |
| `SET price_minor = 14900` | 把匹配到的商品价格设成 14900 分，也就是 149.00 元。 |
| `WHERE tenant_id = … AND id = …` | 两个条件同时满足才修改。这里用已核对的租户 ID 和商品 ID 对准无线充电支架，组合起来是该表的主键。 |
| `RETURNING` | 把这次成功更新的行返回给 pgAdmin。这里显示 SKU、名称和计算成元的价格。 |

今天截图里已经看到 `149.00`，说明更新语句在当前事务中成功。用另一条连接查询时仍读到 `139.00`。在同一个标签页再次执行 `ROLLBACK;` 就能撤销这次改价，再运行第 6 节的 `SELECT` 检查原价。`COMMIT` 则会提交事务，之后其他连接的新查询可以读到这次已提交的修改。

### 为什么浏览器里的商品没有涨价

当时有两处区别。第一，pgAdmin 截图里的 `149.00` 是当前事务里的值，独立连接读到的已提交价格还是 `139.00`。第二，截图打开的是公网 `zqzaidawa.xyz`，pgAdmin 连接的是本机 `127.0.0.1:15434`。当时本机的商城端口 `8002` 没有响应，公网部署实际连接的数据库也未核实。

想在下次用本机页面观察价格变化，可以结束练习事务，再在新的 PowerShell 手动运行以下命令，然后浏览 [本机商城](http://127.0.0.1:8002/demo)。

```powershell
cd D:\supershop
.\scripts\start_code_atlas_live.ps1
```

`cd` 切换到项目根目录，`.\` 从当前目录查找脚本。这个脚本的 `-Port` 默认是 `8002`，用于商城 HTTP 页面。`-PostgresPort` 默认是 `15434`，用于学习库。完整启动流程还会运行迁移和演示数据播种。做页面对照时先连接本机商城，再从同一个本机数据库做一次已提交的改价，并刷新页面。今天到此为止，未执行这次页面验证。见 [本机启动脚本](../../scripts/start_code_atlas_live.ps1) 和 [学习版运行说明](../CODE_ATLAS_LIVE.md)。

## 8. C 和 D · 新增后删掉练习商品

这是最后准备的两条练习语句。复做时用同一个 Query Tool 标签页，每段单独点一次 **▶**。先执行 `ROLLBACK;` 结束任何上一次的事务，再单独执行 `BEGIN;`。

### C · 新增

```sql
INSERT INTO public.products (
    tenant_id, id, sku, name, description, price_minor, currency, is_active
)
VALUES (
    'e1000000-0000-4000-8000-000000000001',
    gen_random_uuid(),
    'SQL-PRACTICE-001',
    'SQL 练习商品',
    '用于练习新增和删除',
    9900,
    'CNY',
    false
)
RETURNING sku, name, ROUND(price_minor / 100.0, 2) AS price_yuan;
```

`INSERT INTO` 后面是目标表以及要填写的列。`VALUES` 里的值与列名按照顺序一一对应。

| 列 | 值 | 含义 |
| --- | --- | --- |
| `tenant_id` | `e1000000-0000-4000-8000-000000000001` | 让记录属于今天练习用的现有租户。数据库通过外键检查该租户存在。 |
| `id` | `gen_random_uuid()` | 调用 PostgreSQL 函数生成一个 UUID 作为新商品 ID。 |
| `sku` | `SQL-PRACTICE-001` | 练习记录的专用商品编码。今天已查过这个租户目前没有这个 SKU。 |
| `name` | `SQL 练习商品` | 商品名称。 |
| `description` | `用于练习新增和删除` | 商品描述，这张表要求描述有内容。 |
| `price_minor` | `9900` | 以分存储，相当于 99.00 元。 |
| `currency` | `CNY` | 人民币的三字母币种代码。 |
| `is_active` | `false` | 布尔值，创建时把练习商品设为未启用。 |

其他列由表的默认值或空值规则填入，例如版本默认为 `1`，时间字段默认为 `now()`。`RETURNING` 让 pgAdmin 显示新增的那行。预期结果是 `SQL-PRACTICE-001 | SQL 练习商品 | 99.00`。

### D · 删除

```sql
DELETE FROM public.products
WHERE tenant_id = 'e1000000-0000-4000-8000-000000000001'
  AND sku = 'SQL-PRACTICE-001'
RETURNING sku, name;
```

`DELETE FROM` 指定要删行的表，`WHERE` 限定租户和刚才的练习 SKU，`AND` 要求两个条件同时满足。`RETURNING sku, name` 显示刚删除的那行。看到 `SQL-PRACTICE-001` 后，在同一标签页单独执行 `ROLLBACK;`，把整个练习事务结束。运行下面的查询可以确认练习记录不存在。

```sql
SELECT sku, name
FROM public.products
WHERE tenant_id = 'e1000000-0000-4000-8000-000000000001'
  AND sku = 'SQL-PRACTICE-001';
```

预期结果是 `0` 行。这个练习针对刚插入、没有订单引用的记录。

## 9. SQL 练习和商城代码的关系

今天用 pgAdmin 直接观察 PostgreSQL 的记录和事务。项目里要给商家提供同样的产品能力时，路径是 **HTTP 路由 → 商品管理服务 → SQLAlchemy 仓储 → PostgreSQL**。现成的商品接口包括 `POST /commerce/products` 新建，`GET /commerce/products` 和 `GET /commerce/products/{product_id}` 查询，`PUT /commerce/products/{product_id}` 保存更新，以及 `POST /commerce/products/{product_id}/delete` 执行商品移除。商家编辑先保存草稿，发布是单独的操作。项目的商品移除会停用商品并写入删除记录，保留业务历史。

| 想找什么 | 项目位置 |
| --- | --- |
| HTTP 请求入口 | [商品管理路由](../../src/ecommerce_agent/api/routes/commerce.py) |
| 业务逻辑和命令 | [商品管理服务](../../src/ecommerce_agent/commerce/application.py) |
| SQLAlchemy 写入、定位和事务 | [商品管理仓储](../../src/ecommerce_agent/modules/catalog/adapters/sqlalchemy_commands.py) |
| 顾客商品列表对价格和可见性的读取 | [商城查询仓储](../../src/ecommerce_agent/modules/catalog/adapters/sqlalchemy_storefront.py) |
| 表模型和历史迁移 | [数据库模型](../../src/ecommerce_agent/infrastructure/database/models.py) · [Alembic 迁移](../../migrations/versions) |
