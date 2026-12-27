# ADR-016：离线确定性决策与真实模型模式显式分离

- 状态：Accepted（Phase 2B 设计）
- 日期：2026-09-04

## 背景

面试演示需要可以离线重复运行，也应保留接入真实 OpenAI 的路径。固定最终答案不能证明工具或数据访问正确；共享 ScriptedModelProvider 的全局脚本索引也不适合长时间、多会话演示。

## 决策

Demo provider 只有 deterministic/openai 两种。deterministic 使用无共享 Run 可变状态的实现，从当前请求 transcript 推导下一工具调用；仅模型决策被替换。工具、授权、查询、Repository、数据库与会话存储全部为真实代码。最终答案必须消费真实工具结果，失败不能转换成预设成功。

综合场景顺序为搜索商品、商品详情、订单详情、物流状态，再返回答案；保持已有五模型步/四工具的有界执行。单工具、他人订单、跨租户商品和下架商品场景也走 Runtime/Registry。完成的历史与当前 Run 工具协议分开，旧对话不能消费新的脚本步骤。

deterministic 不要求模型 Key，不建立模型/JWKS/OTLP 外网调用，不使用远程网页资源。镜像与依赖的首次构建可能需要下载，不能把“运行时离线”描述成“全新电脑无需预备依赖”。页面明确显示“离线确定性演示，不代表真实模型效果”。

openai 复用已有 Responses Adapter 和 lifespan-owned HTTP client；Key/model 只在服务端运行时配置。缺失时拒绝启动，不自动降级为 deterministic，也不提供浏览器 Key 输入或模式修改 API。用户主动发起真实请求可能产生费用。

Docker 基础 Demo 配置完全省略 Key/model 字段；显式 `compose.demo-openai.yaml` overlay 才注入必填的服务端运行时变量。启动脚本 `-Provider openai` 选择该 overlay。不能用空字符串作为“未设置 model”：现有 Settings 会严格拒绝空 model，保留该校验。

## 取舍与证据

确定性场景证明受控工程行为与结果回填，不证明真实模型正确率、泛化、成本或延迟。真实模式的配置/Adapter 合同可用受控远端 HTTP 替身验证；只有实际远端调用证据才能声称真实模型连通。本阶段不为验收触发付费 OpenAI、真实企业 IdP 或公网部署。
