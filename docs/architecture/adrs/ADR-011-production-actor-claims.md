# ADR-011：JWT 资源服务器与可信 Actor

接受：生产HTTP边界验证配置issuer/audience对应的签名JWT，通过明确配置的Claim映射得到tenant/customer/subject。Bearer解析依赖TokenVerifier Port，JWT/JWKS具体实现只在基础设施，由Bootstrap组合。开发静态Actor仅保留在development。

选择显式JWKS HTTPS URL与非对称算法白名单，避免从Token字段决定密钥网络来源/算法。缓存、刷新合并、限长、超时、rotation和类型检查是验证边界。使用PyJWT密码学校验，不手写签名算法。固定401/403不暴露库错误。

这实现API Bearer认证而非浏览器登录、用户目录同步或企业SSO上线证明。业务权限依旧通过可信tenant/customer约束；subject进一步绑定Session所有权。真实IdP上线配置及密钥运营不由测试Token证明。
