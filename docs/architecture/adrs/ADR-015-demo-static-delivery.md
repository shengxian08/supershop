# ADR-015：由 Demo 应用同源交付静态前端

- 状态：Accepted（Phase 2B 设计）
- 日期：2026-09-04

## 背景

当前项目是模块化单体，没有前端独立扩缩容需求。浏览器需要完成会话、聊天和 Run 读取，额外静态服务器、反向代理及 CORS 会增加本地启动成本。

## 决策

采用 React、TypeScript、Vite 和原生 fetch。构建输出为静态文件，仅由 Demo factory 显式挂载；后端 API 保持原路径，同源相对请求，无通配 CORS。生产 factory 不自动提供 Demo 页面或配置。

只交付构建后的必要资产，禁止把 .env、暂停工作、node_modules、Python 配置或测试凭据暴露为静态目录。Docker 的独立 `demo` target 从 Node 构建阶段取得产物并继承非 root runtime；默认 `final` target 继续只提供原 Python 运行环境。前端构建不注入服务器环境变量，资源不使用 CDN、远程字体或分析脚本。未知 API 不回退为前端 HTML。

启动脚本先执行 `docker build --target demo`，再执行 Compose `up --no-build -d app-demo`。当前 Windows Unicode 工作区中 Compose v5 Bake 的 gRPC session header 构建路径实际失败；直接 Docker build 成功。分开这两个命令保留当前工作区和显式服务依赖，不需要全局修改 Compose 或移动源码。

浏览器通过专用类型化 Client 接收白名单字段，文本用 React 默认转义。会话 UUID 可以在 URL 中表示当前选择，它不是授权信息；不在浏览器持久存储生产 JWT、OpenAI Key、数据库凭据或对话请求体。

## 取舍

前后端发布同一 Demo 版本，简化兼容和 Docker 验收；代价是静态资产更新需要重新构建应用镜像。暂不增加独立 Nginx 服务、CORS 配置或大型客户端状态管理。未来有独立缓存/发布需求时可分离静态托管，同时维持同源和身份边界。

工具链参考：[Vite 构建与项目入口](https://vite.dev/guide/)、[Vitest 测试配置](https://vitest.dev/guide/)。版本以本仓库新 lockfile 与实际安装验证为准，不能复用暂停 node_modules 作为安装证据。
