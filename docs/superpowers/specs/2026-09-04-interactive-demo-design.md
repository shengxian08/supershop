# 交互开发版设计

在已验证的四个只读工具上交付本地可运行的中文电商工作台，复用模块化单体、可信 Actor、工具边界及资源生命周期。用户已要求执行、工程化和完成交互，本设计采用可逆的常规实现决策直接推进。

## 用户流程

- 助手工作台：支持商品搜索、商品详情、订单明细和物流；输入、快捷提问、处理中、成功、失败与重试；中文输入法确认不误发送。当前请求独立运行，页面保留本次打开的聊天记录。
- 商品目录：实际数据库分页浏览、关键词检索、空结果、商品详情和向助手提问。
- 我的订单：订单号查询、历史商品快照、金额、当前物流及最新事件；未知/无权访问显示统一错误。无物流、旧订单缺金额可正确展示。
- 本地演示与真实模型开发入口明确区分。演示助手是确定性规则提供者，但经真实 Runtime → Tool → QueryService → PostgreSQL 读取，不伪造模型能力。

## 分层与接口

增加独立 `application/commerce.py` 门面，API 只依赖该门面，不依赖 ORM、业务模块或 Tool。Agent application 保持原有边界。

- `GET /api/catalog?q=&limit=8&offset=0`：q 最大100字符；limit 1–20；offset 0–1000。空 q 表示浏览；不改变 Tool 的非空查询规则。
- `GET /api/catalog/{product_id}`：商品详情。
- `GET /api/orders/{order_no}`：订单详情。
- `GET /api/orders/{order_no}/status`：物流状态。
- `GET /api/config`：`mode: demo|openai|custom`、`demo_order_numbers: string[]`，只公开用户界面配置。
- `POST /agent/chat`：保持现有请求/响应契约。

读接口成功直接返回现有业务 View 对应字段；金额字段（price_minor、total_amount_minor、unit_price_minor）以十进制字符串传输，避免浏览器丢失 BigInteger 精度；空金额保持 null。错误 `{"error":{"code":"PRODUCT_NOT_FOUND|ORDER_NOT_FOUND|...","message":"...","retryable":false}}`，适当 HTTP 状态；既有安全校验错误结构不变。所有业务接口从同一可信 ActorResolver 取身份，拒绝多余身份查询参数，缓存使用 no-store。配置及健康无业务数据。

## 演示数据和启动

独立 demo entrypoint，生产环境 fail-closed。固定演示 tenant/customer、8–12款真实记录、订单 DEMO-20260901（已发货）与 DEMO-20260902（已支付无物流）。种子幂等、事务化，仅插入固定记录、不覆盖已有内容、不清空表；冲突安全退出。迁移和种子由显式初始化入口执行，绝不放入 Web lifespan。

专用 compose.demo.yaml、独立命名卷、数据库不映射宿主机；应用仅绑定 127.0.0.1:8000。启动脚本生成并保留随机数据库密码到 gitignored `.local/demo.env`，不输出秘密。Docker 多阶段构建前端并由 FastAPI 同源提供静态文件。开发用 Vite proxy；保留原 OpenAI 开发入口，浏览器不获取模型密钥。

## 视觉与前端

React + Vite + TypeScript，主 App 只组合 shell、assistant、catalog、orders；共享 API client 和金额/日期格式工具。无额外状态框架。AbortController、请求时禁用重复提交、过期结果不覆盖新页面；网络失败可重试。语义表单、label、焦点、aria-live、移动适配、减少动画偏好。

设计源 `docs/design/interactive-workspace-concept.png`：1536×1024，白色侧栏约274px、顶部98px，灰白底 #f7f8fa；中间对话和右侧快速查询两块白色薄边框，24px间距，16px圆角；深绿 #235847、浅绿 #eaf2ed、深灰 #24322e。主标题约34px、内容20px（概念画布尺度），实际小屏按比例降低。轮廓图标以 lucide 家族实现。无照片或商品栅格，无需独立栅格资产。移动侧栏改为顶部品牌和三项导航，详情顺序排列。

允许首屏文案以概念为准：电商助手；助手工作台；商品目录；我的订单；本地演示；示例数据 · 无需模型密钥；只读查询；你好，今天想了解什么？；查找商品、了解订单，或追踪配送进度。；查找商品；查看订单；追踪物流；对应示例；输入问题，例如：帮我找无线耳机；Enter 发送 · Shift + Enter 换行；发送；演示助手使用固定规则，回答来自实际查询结果。；快速查询；输入订单号，查看商品和配送进度。；订单号；可以试试；浏览全部商品；查看演示订单。模型模式和错误状态允许功能所必需的替换文案。

## 验收

后端单元/真实 PostgreSQL 集成、现有749项回归、Ruff/strict Mypy；前端 typecheck/build；Playwright Chromium（当前无 Browser 插件）真实浏览器验证三个导航、查询/详情/分页/空态/错误恢复、三类聊天、中文输入、移动无横向溢出；额外固定失败路径测试允许拦截网络。Docker全栈启动并验证 readiness。对概念和最新浏览器截图执行 view_image，记录至少五项视觉比对与有意偏差。CI增加前端和全栈烟测；只声明本地实际跑过的证据。
