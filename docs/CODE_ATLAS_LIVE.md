# Agent 真实运行链路

实时入口：<http://127.0.0.1:8002/demo/learn?mode=live>。

这条入口发送真实的 `/agent/requests` 请求，连接现有 Portfolio Agent、持久 Worker、模型、工具与 PostgreSQL。当前本机按用户授权，沿用原项目的 DeepSeek Flash 配置，会产生正常 API 用量。商品、身份和订单继续使用原 Portfolio Demo 的合成业务数据；模型调用与应用执行是真实的。

## 打开与启动

服务已经启动时，直接打开上面的实时入口。未登录时点击“使用顾客演示账号登录”；也可以先在原商城中登录，再打开“实时链路”。

重新启动：

```powershell
cd D:\supershop
.\scripts\start_code_atlas_live.ps1
```

脚本使用现有 `.venv-account` Python 环境、前端 Node.js 依赖和本机 PostgreSQL 工具。可通过 `CODE_ATLAS_POSTGRES_BIN` 指定 PostgreSQL bin 目录；本机已经找到 `D:\PostgreSQL\bin`。脚本会在独立目录创建本地数据库实例、执行迁移、幂等播种、刷新源码快照和前端构建，然后启动原 Portfolio app。

默认 HTTP 端口为 8002，独立 PostgreSQL 端口为 15434，均只监听 127.0.0.1。它不连接或迁移原项目在 5432 等端口的数据库，也不依赖 Docker。可使用 `-Port` 和 `-PostgresPort` 指定其他端口。

随机数据库口令、会话密钥、已授权的模型配置、数据库与图片保存在已忽略的 `.code-atlas-live/` 中，前端构建不读取该目录。启动脚本保留已有数据；Ctrl+C 停止应用，数据库保留以供后续恢复。Windows 下启动过程取消会清理该步骤创建的进程树。

## 使用流程

1. 输入“搜索耳机。”，点击“发送”。也可以使用真实的多条件需求或继续上一会话。
2. 页面采用与参考截图一致的两列版式。顶部上一步／下一步查看原事件，默认跟随最新事件；不会重新执行请求。
3. 左侧分层架构图的灰线表示项目结构，黄色连接根据本次 span 的父子关系绘制，不因两个模块都出现过就推断它们互相调用。
4. 右侧显示该调用在服务端加载时对应的源文件、函数和行号，校验文件 SHA-256。Input 和 Output 为本次调用的允许字段摘要，例如实际筛选条件、可用工具数量、结果类型和返回条数。
5. 点击已观察模块定位原事件；未出现在本次记录的模块会明确标为源码快照，不伪造调用或输入输出。“返回实际事件”退出快照查看。
6. 实际回答与可展开的原始执行记录同时保留在源码下方，不互相替换；默认显示当前调用的数据摘要，可展开真实 Input / Output。终态结果独立于采集尾部读取。
7. 手机纵向排布，图和源码可以在各自区域内滚动。

商城顶部的“实时链路”可以发送新消息；原聊天的“运行详情”中新增“查看本次真实执行链路”，可以观察已经发送的同一个请求。

## 恢复与取消

- URL 保留原 `request` 标识。刷新、SSE 重连和“恢复观察”只读取同一请求，不重新调用提交接口。
- 提交网络结果未知时锁定新提交，保留原请求体与原请求号。“用原请求号重试提交”继续使用同一份指纹，避免创建第二次执行。
- 明确拒绝的跟进消息不会清除原会话 ID；修改后仍可以继续原会话。“新对话”才清除会话。
- “停止观察”只关闭页面订阅，后台 Agent 继续执行。“取消 Agent 执行”才调用原有取消命令，取消结果由服务端确认。
- 采集的进入/返回记录全部持久化。成功观察要核对 Worker 根调用结束、已记录 span 闭合及最终事件序号，不使用固定延时假定采集完成。
- 若进程中断或采集写入失败，页面保留已取得的真实事件并说明不完整，不补造返回步骤。业务终态与回答从原业务记录独立读取。

## 已接入的采集位置

HTTP 受理、持久服务提交、请求/运行入库、Worker 执行已领取任务、Agent Runtime 与运行循环、模型提供器调用、工具权限校验、商品目录与多条件检索、商品 SQL、结果提交，以及 Demo 购买与购物车提案事务。

定位粒度是**已接入应用函数的入口**，不是逐行调试器或全进程 profiler。输入输出为受限摘要，不保存隐藏推理、完整系统提示、认证凭据、任意局部变量或每条数据库驱动调用。未接入的辅助函数不会被推测为已执行。

Worker 的异步领取与 HTTP 受理属于同一持久请求，但并非同步函数嵌套。付款等独立业务后台任务目前也没有合并到这个请求的 span 树；未观察节点保持灰色。

源文件在服务端启动时绑定执行版本。如果运行后编辑源码而未重启，校验不一致会提示版本变化，不用新文件冒充原执行代码。事件每次最多读取 64 条，每个运行最多记录 512 个事件；达到上限会明确提示。

## 验证入口

```powershell
cd D:\supershop\frontend
npm run typecheck
npm run atlas:check
npm test -- src/learning/liveContracts.test.ts
npm run test:learning
npm run test:learning:live
```

实时浏览器测试需要已运行的本机 8002 服务，其中正常消息与取消测试会使用当前真实模型配置；网络异常与拒绝测试通过浏览器拦截验证，不重复调用模型。

后端纯测试不调用外部模型：

```powershell
cd D:\supershop
.\.venv-account\Scripts\python.exe -m pytest tests/unit/test_code_trace.py tests/test_code_atlas_stream.py tests/test_code_atlas_web.py -q
```

真实 PostgreSQL、模型、SSE 与跨身份验证需显式启用：

```powershell
$env:CODE_ATLAS_LIVE_TESTS = '1'
.\.venv-account\Scripts\python.exe -m pytest tests/test_code_atlas_live.py -q
```

实际证据与限制见 [实时链路验证记录](reviews/code-atlas-live/verification.md)。原教学模式仍可通过 <http://127.0.0.1:5174/learn> 单独启动，无需数据库或模型。
