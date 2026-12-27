# Agent 实时链路验证

日期：2026-11-06。工作区：`D:\supershop`。本目录没有 Git 历史，直接在用户指定学习副本实现。

## 真实运行环境

- 页面：`http://127.0.0.1:8002/demo/learn?mode=live`。
- 使用现有 Portfolio FastAPI 组合根、持久请求、Agent Worker、AgentRuntime、工具执行器和 SQLAlchemy 仓储。
- 用户明确授权沿用 `D:\电商系统` 原项目已配置的 DeepSeek Flash，并接受正常 API 用量。只将所需模型配置复制到已忽略的 `.code-atlas-live/runtime.json`，没有打印密钥或写入前端。
- PostgreSQL 17 使用独立的本机学习实例，监听 `127.0.0.1:15434`；迁移到 `20261106_0049` 并幂等播种原有合成业务数据。没有修改系统原有 PostgreSQL 数据库。
- HTTP 只监听 `127.0.0.1:8002`。无需 Docker。

## 自动检查

| 检查 | 实际结果 |
| --- | --- |
| Python trace/source/SSE、Portfolio 身份和入口、执行控制与持久服务相关回归 | 49 项通过；包含真实 PostgreSQL/DeepSeek 请求、工具与 SQL 调用、源文件匹配、SSE cursor、未登录与跨身份拒绝 |
| 无模型 SSE 时序回归 | 延迟数据库返回和根 Worker 返回 0.8 秒，以及生命周期元数据领先事件页两个用例通过；最终都发送完整的 4 条事件才结束 |
| `npm test -- src/learning/liveContracts.test.ts src/App.test.tsx src/commerce/AgentWorkspaceChrome.test.tsx` | 3 个文件、111 项通过；其中实时契约 10 项 |
| `npm run test:learning:live` | 3 项通过：真实消息与刷新、未知提交原号重试、停止观察与显式取消 |
| `npm run test:learning` | 原有 9 项教学回放浏览器验收通过 |
| `npm run atlas:check` | 19 个源码文件、29 处定位与当前磁盘一致；3 项完整性测试通过 |
| `npm run typecheck` | 退出码 0 |
| `npm run build` | 退出码 0；学习与商城独立延迟加载，仍有原有大于 500 kB chunk 提示 |
| `python -m mypy src/ecommerce_agent --follow-imports=silent` | 352 个源文件严格类型检查通过 |
| 本次变更 Python 文件的 Ruff | 通过 |

浏览器验证使用已有 Playwright Chromium。Browser Use 在前一轮调用返回 `insufficient_credits`，没有重试该付费不可用路径或安装新浏览器依赖。

## 真实消息闭环

实际发送“搜索耳机。”，页面在 Agent 终态前收到 SSE，随后出现模型调用、`search_products_filtered`、业务应用服务、商品 SQL 与返回事件。真实模型的循环次数没有固定；截图记录的一次运行产生 34 个事件、17 次函数调用。SQL 查看器展示实际 `ProductFilter` 摘要和 `ProductFacts` 返回条数；只读复查该条记录时 `returned_count=4`。

页面的回答来自原 `/agent/requests/{id}/result`，刷新后复用相同请求 ID。浏览器监听提交请求，证明刷新前后没有额外 POST。点击旧请求中的 SQL 调用只读取已保存 trace 和经 SHA-256 核对的源码，不再调用模型。

后续消息的两次 HTTP 422 拒绝通过浏览器拦截验证，均保留原 `session_id`。HTTP 503 未知提交也由拦截模拟，界面锁定新提交，重试的请求体和 nonce 完全相同；这部分测试没有再次调用模型。

实际取消验收在收到模型函数进入事件后停止观察，服务端运行状态没有因此变成 interrupted。恢复观察后点击“取消 Agent 执行”，经服务端进入 interrupted，并显示实际中断信息。

## 正确性与复查修正

1. 为 API 受理前缓冲和后台领取后的执行分别建立采集上下文，始终按已认证的 tenant/customer/subject 和请求标识绑定运行。
2. Trace 写入单独短事务，使用原运行行锁分配序号，按 span/phase 幂等处理重试；不改变业务事务的提交语义。
3. SSE 每次读取重新核对会话和所有权，重连沿游标读取，不重新提交业务。source 路由只能读取当前身份有权访问的事件所指源码，验证路径、大小与 SHA-256。
4. 事件时间和真实调用持续时间由服务端采集。模型提示、隐藏推理、认证信息与任意 locals 不进入事件。
5. 复查发现并修正了终态先提交、尾部 trace 尚未持久化时过早关闭 SSE 的竞争。现在根据 Worker 根返回、全部已记录 span 闭合和同一生命周期查询得出的最终序号判定；游标读完才关闭。
6. 终态回答独立读取，采集未闭合不会隐藏已保存的回答；采集不完整会提示并保留原请求。
7. 实时模式只把真实 span 关系画成绿色连接，结构图不因为两个端点都出现过就被当成调用关系。
8. 初始 URL 恢复和未知提交期间锁定新提交，保留原请求体；明确拒绝跟进后保留独立的会话 ID。
9. Windows 启动取消会按所创建的子进程 PID 清理其进程树，覆盖 npm 构建的 cmd/node 后代。

独立复查曾报告的事项均已处理。拒绝跟进导致会话丢失的最后一项也已修正，并由真实消息后的浏览器回归验证。

## 视觉与交互证据

沿用上一轮完整工作区设计系统，不生成新的视觉方向。桌面原生尺寸 **1548 × 1016**，手机 **390 × 844**。使用 `view_image` 查看实际截图，检查三栏布局、浅色/墨绿配色、深色源码、字体与时间显示、数据摘要的滚动范围、函数定位及窄屏面板。

针对实时模式，增加消息输入、实际模型标识、连接状态、调用时间与耗时、继续跟随、停止观察、显式取消和实际回答；保留原图与源码窗口。Input 中的受控 JSON 摘要按结构显示，Output 保留实际类型与条数。移动端可切换事件、架构和代码，没有页面横向溢出。

- [正在运行的真实事件](screenshots/live-running.png)
- [真实请求完成](screenshots/live-complete.png)
- [SQL 输入输出与真实源码](screenshots/live-data-flow.png)
- [手机源码与数据](screenshots/live-mobile-data.png)

## 能力边界

采集粒度为已接入应用函数入口，不是逐行断点调试。所列主要路径会记录实际进入、返回、异常和取消；未接入辅助函数不会推测补齐。

付款等独立后台任务没有合并到请求 span 树。商品、身份、订单和支付仍属于本机合成业务环境；DeepSeek 网络请求和 Agent/工具/数据库执行是真实的。

单运行最多 512 条事件，每次读 64 条，超限或采集写入错误会提示。进程中断可能缺少返回记录；已保存的业务状态和回答独立读取。源文件编辑后必须重启服务，新请求才绑定新执行版本；旧版本不匹配会明确拒绝源码对照。

当前服务和独立数据库保留运行，供用户直接打开。没有发布公网或变更原项目数据。
