# Phase 1 只读工具使用说明

四个工具由服务器端 Registry 提供给模型，通过同一个 `POST /agent/chat` 调用链执行。它们不是四个独立 HTTP 接口。HTTP 请求体仍然只接受 `message`；tenant/customer 来自服务器端 Actor。

## 工具参数

| Tool | 模型可提交的参数示例 | 可见范围 |
|---|---|---|
| `search_products` | `{"query":"耳机","limit":5,"offset":0}` | 当前租户已上架商品 |
| `get_product_detail` | `{"product_id":"40000000-0000-0000-0000-000000000001"}` | 当前租户已上架商品 |
| `get_order` | `{"order_no":"10086"}` | 当前租户、当前客户自己的订单 |
| `get_order_status` | `{"order_no":"10086"}` | 当前租户、当前客户自己的订单及物流 |

所有参数之外的字段均被拒绝。传入 tenant_id、customer_id、role 等不能覆盖可信身份。订单不存在和没有访问权限均返回 `ORDER_NOT_FOUND`；商品不存在、下架和跨租户均返回 `PRODUCT_NOT_FOUND`，避免通过错误结果识别他人资源。

## 查询语义

商品搜索在 name/sku 上进行不区分大小写的字面子串匹配，`%`、`_`、反斜杠作为文字处理。query 去除两侧空白后长 1–100 字符；limit 必填且为整数 1–20，offset 必填且为整数 0–1000；布尔值、字符串数字和浮点数不作为合法分页整数。

结果按 sku、id 稳定排序。`items` 最多包含 limit 个商品摘要，不包含 description；`has_more` 说明后面是否仍有匹配项。可继续翻页时 `next_offset` 提供下一页 offset；到达开发期 offset 上限时，即使 `has_more=true`，`next_offset` 也为 null，应缩小搜索条件。查询期间发生商品写入时，offset 分页不承诺跨请求快照一致性。

这是面向小目录的 PostgreSQL 查询实现；没有全文索引、语义检索或大目录性能承诺。过滤条件和返回量有界不等于扫描成本恒定。

商品详情返回 product_id、sku、name、description、price_minor、currency。金额始终为最小货币单位整数。例如 CNY 的 12900 表示 129.00 元；不要对所有币种一律除以 100。

订单详情返回 order_no、status、created_at、currency、total_amount_minor、items、items_has_more。items 中的 sku_snapshot、product_name_snapshot、unit_price_minor 是下单时保存的快照，quantity 是当时的购买数量。订单不会通过当前商品目录重新计算历史价格或名称。

旧订单可能没有金额快照：此时 currency 和 total_amount_minor 均为 null，不能解释为 0 元。订单总额直接读取已保存值；它可能包含折扣、运费等，不能用展示的行项目简单重算。每次最多展示 50 项，超出时 `items_has_more=true`；当前接口不提供剩余明细分页。

## 本机验收与实际请求

先按 README 安装依赖并启动 Docker Desktop。以下确定性验收会创建可丢弃 PostgreSQL，执行真实迁移、SQL、四个工具、Runtime、HTTP 和 Responses 适配器；只模拟远端模型响应，无需 API Key：

```powershell
& .\.venv\Scripts\python.exe -m pytest tests/integration/api/test_read_tools_chat.py -q
```

其中的成功场景执行 `search_products -> get_product_detail -> get_order -> get_order_status -> answer`，验证目录当前价格与历史订单价格不同、租户隔离、协议历史回填，以及模型等待时数据库连接释放。拒绝场景覆盖他人订单、跨租户商品和下架商品。

在你自己的数据库完成迁移、已有业务数据且按 README 配置真实模型之后，可发送普通自然语言请求：

```powershell
$chatBody = @{ message = '帮我搜索耳机，并查看订单 10086 的商品明细和物流状态' } | ConvertTo-Json
Invoke-RestMethod -Uri http://127.0.0.1:8000/agent/chat -Method Post -ContentType 'application/json; charset=utf-8' -Body ([System.Text.Encoding]::UTF8.GetBytes($chatBody))
```

测试夹具的商品 UUID 和订单号不会自动写入你的本机业务数据库。上述真实模型请求会访问 OpenAI，模型具体选择哪些工具取决于输入和模型输出；确定性验收只证明工程调用链，不证明真实模型的回答质量。

当前 Runtime 默认最多 8 个模型步骤、4 次工具调用。较长的商品分页和组合查询可能触发既有预算限制；本增量没有扩大默认执行预算。
