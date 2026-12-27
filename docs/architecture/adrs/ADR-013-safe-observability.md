# ADR-013：白名单遥测与应用生命周期

接受：业务层只使用无SDK遥测Port，OpenTelemetry实现和可选OTLP Exporter在infrastructure，Bootstrap/lifespan创建与关闭。每个应用拥有独立遥测实例；不设置全局Actor或以SDK对象污染Runtime。

手动创建http/session/run/model/tool/persistence/readiness span，默认关闭自动异常记录；只允许受控元数据，不自动采集Header、URL query、SQL、JWT、Prompt、工具载荷、商品订单、continuation或异常原文。Span可使用关联UUID；Metric Label严禁高基数ID，只允许受控状态/错误类别/白名单工具名。

不配置OTLP仍可启动并提供安全metrics；Exporter故障不改变业务结果。traceparent传播只解析规范字段，不收集baggage。测试使用内存Exporter并用敏感sentinel验证整个链路，而不是仅测试一个formatter。
