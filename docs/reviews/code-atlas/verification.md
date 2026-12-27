# Code Atlas 验证记录

日期：2026-11-06。工作目录：`D:\supershop`。本目录没有 Git 历史，不创建提交或工作树。

## 已交付

- 独立学习入口：`http://127.0.0.1:5174/learn`，启动脚本 `scripts/start_code_atlas.ps1`。
- 完整 Demo 重新构建后可使用 `/demo/learn`，商城导航提供“源码探索”链接。
- 12 个架构模块，4 个教学场景。自然语言选购为 16 步，另有购买、人工确认及恢复分支。
- 19 个真实业务源码文件、29 处验证过的锚点；源文件指纹 `0fa76230`。
- 播放、暂停、倍速、步进、进度跳转、结束停止、重置、节点导航、画布缩放/拖动、模块和函数搜索、完整文件查看、位置复制及学习链接。
- 手机的步骤/架构/代码面板切换，以及减少动画偏好。

## 命令与结果

| 检查 | 结果 |
| --- | --- |
| `cd frontend; npm run atlas:check` | 退出码 0；3 项完整性测试通过，19 个源文件与磁盘一致 |
| `cd frontend; npm run typecheck` | 退出码 0 |
| `cd frontend; npm test -- src/App.test.tsx src/commerce/CommerceApp.test.tsx src/commerce/AgentWorkspaceChrome.test.tsx` | 退出码 0；实际匹配 App 和 AgentWorkspaceChrome 两个测试文件，共 101 项通过 |
| `cd frontend; npm run test:learning` | 退出码 0；9 项浏览器测试通过 |
| `cd frontend; npm run build` | 退出码 0；有超过 500 kB 的 chunk 提示，学习模块包含源码快照，商城与学习入口独立延迟加载 |
| `.venv-account/Scripts/python.exe -m pytest tests/test_code_atlas_web.py tests/test_portfolio_identity.py tests/test_portfolio_login_sessions.py -q` | 退出码 0；33 项通过，1 个现有 Starlette/AnyIO 弃用提示 |
| `.venv-account/Scripts/python.exe -m ruff check src/ecommerce_agent/portfolio/web.py tests/test_code_atlas_web.py` | 退出码 0 |
| 临时目录模拟容器源码布局后运行导出脚本 | 退出码 0；19 个文件、29 个定位均可重建；临时目录精确清理 |
| 使用构建后的 `frontend/dist` 和现有 Portfolio Web 安全中间件启动临时 FastAPI | `/demo/learn` 返回 HTTP 200；脚本、样式、资源在 CSP 下正常加载；步进与重点行可见性通过；控制台无错误 |

Browser Use 首次调用返回 `insufficient_credits`，因此使用项目已有的 Playwright Chromium 完成浏览器验证，没有安装新依赖。测试只读本机教学页，不调用业务 API。

Docker Desktop 的 Linux Engine 管道不可用，未执行真实 Docker 镜像构建或完整数据库 Demo。已修复 Dockerfile 的生成器与后端源码复制，并补齐 `.dockerignore` 的精确允许项；容器式目录模拟验证不等同于真实镜像验收。

## 浏览器覆盖

9 项用例覆盖独立加载、步骤/节点/源码同步、完整文件、切换场景清理播放状态、自动前进/结束、进度键盘跳转、URL 刷新恢复、模块搜索、真实类和函数名、手机无横向溢出、画布缩放和复位、购物车人工边界、模拟支付边界、剪贴板、业务请求零调用，以及深层重点行/末尾步骤的视窗可见性。

独立复查重复检查了手机、平板、桌面无横向溢出与控制台错误。复查发现并修正了 Docker 构建上下文遗漏、源码和时间线滚动坐标混用、隐藏面板显示后未重新定位、真实函数名搜索覆盖不足。最终没有剩余可操作问题。

## 视觉对照

使用内置 ImageGen 生成完整工作区概念，再用 `view_image` 同时检查概念和最终 Playwright 截图。两者原生尺寸均为 **1548 × 1016**。手机为 **390 × 844**，通过同一设计系统切换面板。

| 对照点 | 实际检查与处理 |
| --- | --- |
| 布局 | 保留顶部项目与视图导航、左侧步骤、中央架构、右侧代码/说明、底部播放工具；窄屏切为面板 |
| 配色 | 保留浅灰白背景、墨绿强调、细边框、深色源码窗，无新增装饰性渐变 |
| 字体 | 提高桌面代码到 12 px，说明到 12 px，避免首轮截图辅助文字过小；源码窗口可独立横向滚动 |
| 图标 | 使用一致的原生 SVG 线条图标，标识播放、模块、文件、复制、缩放与外链 |
| 间距与容器 | 统一面板边框、圆角、工具间距与数据行；修正首行架构分层标签与画布提示重叠 |
| 重点状态 | 当前节点、数据流、时间线和源码高亮同步；重点源码行必须进入可见视窗 |
| 移动端 | 保留场景、输入示例与教学说明；步骤、架构和代码可以切换，画布可放大查看 |

首屏文案按完整工作区概念实现。为准确表达实际代码，采用以下明确调整：概念中的示意路径和伪代码由真实文件替换；架构细化为 12 模块，选购拆成 16 步；增加示例输入、人工/异步边界、源码指纹、分享链接；手机采用面板切换。以上是功能与事实准确性需要的调整。保留核心布局、配色、字体层级、图标、间距和控件模型，已对照检查；没有剩余功能性遮挡或错误定位。

## 证据

- [完整工作区概念](design-concept.png)
- [桌面实际页面](screenshots/desktop.png)
- [手机架构](screenshots/mobile-architecture.png)
- [手机源码](screenshots/mobile-source.png)
- [构建后的 Demo 页面](screenshots/built-demo.png)

## 明确限制

这是教学回放，不是生产运行时 trace。输入输出为结构示意，动画时间不代表真实耗时。模型—工具可能循环，异步支付不和 Agent 终态绑定固定先后。播放不触发登录、模型调用、购买、付款或购物车变更。

源码快照打包在独立的学习资源中，因此这个学习构建只用于本机副本，不作为生产静态产物公开发布。生产组合根没有新增学习路由，但不能把这一点理解为从共享前端构建中剔除了源码资源。
