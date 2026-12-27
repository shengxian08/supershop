import rawSources from './generated/sources.json'
import type { LearningNotes } from './learningTypes'
import { shoppingLessons } from './learningCatalog'

export type SourceId = keyof typeof rawSources.references
export type NodeId = 'ui' | 'client' | 'api' | 'sessions' | 'worker' | 'runtime' | 'model' | 'tools' | 'business' | 'db' | 'payment' | 'confirmation'
export interface SourceReference { id: string; path: string; start: number; end: number; focusStart: number; focusEnd: number; highlights?: { id: string; title: string; start: number; end: number }[]; functionName?: string }
export interface SourceFile { content: string; hash: string; language: string; lines: number }
export const sources: { fingerprint: string; files: Record<string, SourceFile>; references: Record<SourceId, SourceReference> } = rawSources
export interface AtlasNode { id: NodeId; title: string; subtitle: string; layer: string; source: SourceId; x: number; y: number; description: string; depends: string[] }
export const nodes: AtlasNode[] = [
  { id: 'ui', title: 'React 界面', subtitle: 'useWorkspace · send', layer: '前端', source: 'send', x: 35, y: 64, description: '连接输入、会话、选中对象和渲染状态。发送时冻结本轮上下文，生成请求标识；刷新后继续读取原请求。', depends: ['HTTP 客户端', '结果展示契约'] },
  { id: 'client', title: 'HTTP 客户端', subtitle: 'client.ts · query', layer: '前端', source: 'client', x: 300, y: 64, description: '把页面操作转换为 HTTP 请求。先受理，再轮询终态，最后取回结果；校验请求、会话和运行标识是否一致。', depends: ['FastAPI 路由', 'watchRequest'] },
  { id: 'api', title: 'FastAPI 路由', subtitle: 'sessions.py · submit_request', layer: '接口', source: 'route', x: 565, y: 64, description: '解析可信身份，验证请求契约，调用持久应用服务，将错误或状态转换为 HTTP 响应。浏览器不能指定可信身份。', depends: ['ActorResolver', '持久请求服务'] },
  { id: 'runtime', title: 'Agent Runtime', subtitle: 'runtime.py · _run_loop', layer: '执行', source: 'runtime', x: 35, y: 235, description: '在步骤、时间和工具预算内运行模型—工具循环。工具结果成为后续上下文，候选答案还要经过事实与结构核查。', depends: ['Model Provider', '工具执行器', '答案核查'] },
  { id: 'worker', title: '后台 Worker', subtitle: 'persistent.py · work_once', layer: '执行', source: 'worker', x: 300, y: 235, description: '短事务领取任务，携带 claim_token 执行有界运行，再保存成功、失败或中断终态。等待模型时不持有业务事务。', depends: ['PostgresSessionStore', 'Agent Runtime'] },
  { id: 'sessions', title: '持久请求服务', subtitle: 'persistent.py · submit', layer: '应用', source: 'submit', x: 565, y: 235, description: '清理输入、计算请求指纹、持久受理、读取状态和结果。相同请求标识保持幂等，不把网络超时当作执行失败。', depends: ['PostgresSessionStore', '后台 Worker'] },
  { id: 'model', title: 'Model Provider', subtitle: 'ModelRequest → ModelResponse', layer: '执行', source: 'model', x: 35, y: 406, description: '接收模型上下文和当前允许的工具，返回候选答案或工具调用。Demo 默认确定性模拟，也可配置真实模型；回放不调用模型。', depends: ['模型协议', '受限上下文'] },
  { id: 'tools', title: '工具执行器', subtitle: 'executor.py · _execute', layer: '执行', source: 'tools', x: 300, y: 406, description: '检查工具白名单、当前角色、任务与写入意图，施加超时并验证参数。模型提出调用不等于获得业务授权。', depends: ['ToolRegistry', '可信 ToolContext', '业务适配器'] },
  { id: 'business', title: '业务应用服务', subtitle: '选购 / 提案 / Demo 购买', layer: '业务', source: 'search', x: 565, y: 406, description: '组织商品检索、报价、购物车提案和受控 Demo 购买。服务与仓储分工协作，价格、库存和所有权以当前数据库事实为准。', depends: ['领域契约', 'SQLAlchemy 仓储'] },
  { id: 'confirmation', title: '人工确认入口', subtitle: 'CartProposals.tsx · confirm', layer: '前端', source: 'cart-ui', x: 35, y: 577, description: '在独立界面核对提案差异和摘要，再发出确认 HTTP 命令。对话中的“确认”不执行购物车修改。', depends: ['提案摘要 digest', '独立确认路由'] },
  { id: 'payment', title: '模拟支付 Worker', subtitle: 'payment_service.py · tick', layer: '异步', source: 'payment', x: 300, y: 577, description: '独立领取支付任务、调用 Demo 合成支付提供器并核对终态。和 Agent 完成异步并行，画布播放顺序不表示实际调度顺序。', depends: ['支付仓储', '合成 PaymentProvider'] },
  { id: 'db', title: 'PostgreSQL', subtitle: 'SQLAlchemy · 短事务', layer: '数据', source: 'begin', x: 565, y: 577, description: '保存会话、运行、商品、库存、提案、订单和回执。锁、约束与事务决定最终写入结果；数据库是本地模块化单体共享的存储。', depends: ['迁移与约束', '所有权过滤', '版本与幂等'] },
]

export interface AtlasEdge { id: string; from: NodeId; to: NodeId; path: string; label?: string; lx?: number; ly?: number; async?: boolean }
export const edges: AtlasEdge[] = [
  { id: 'ui-client', from: 'ui', to: 'client', path: 'M235 104 H300', label: '用户输入', lx: 267, ly: 92 },
  { id: 'client-api', from: 'client', to: 'api', path: 'M500 104 H565', label: 'HTTP', lx: 532, ly: 92 },
  { id: 'api-sessions', from: 'api', to: 'sessions', path: 'M665 144 V235', label: '可信身份', lx: 700, ly: 193 },
  { id: 'sessions-db', from: 'sessions', to: 'db', path: 'M765 275 H789 V617 H765' },
  { id: 'sessions-worker', from: 'sessions', to: 'worker', path: 'M565 275 H500', label: '持久任务', lx: 533, ly: 263 },
  { id: 'db-worker', from: 'db', to: 'worker', path: 'M665 577 V535 H535 V330 H400 V315' },
  { id: 'worker-runtime', from: 'worker', to: 'runtime', path: 'M300 275 H235', label: '领取后执行', lx: 267, ly: 262 },
  { id: 'runtime-model', from: 'runtime', to: 'model', path: 'M115 315 V406', label: '模型上下文', lx: 72, ly: 364 },
  { id: 'model-runtime', from: 'model', to: 'runtime', path: 'M156 406 V315' },
  { id: 'runtime-tools', from: 'runtime', to: 'tools', path: 'M235 275 H265 V446 H300', label: '工具调用', lx: 263, ly: 363 },
  { id: 'tools-business', from: 'tools', to: 'business', path: 'M500 446 H565', label: '业务调用', lx: 533, ly: 434 },
  { id: 'business-db', from: 'business', to: 'db', path: 'M665 486 V577', label: '查询 / 事务', lx: 710, ly: 535 },
  { id: 'tools-runtime', from: 'tools', to: 'runtime', path: 'M335 406 V353 H195 V315' },
  { id: 'db-sessions', from: 'db', to: 'sessions', path: 'M765 600 H804 V252 H765' },
  { id: 'sessions-api', from: 'sessions', to: 'api', path: 'M690 235 V144' },
  { id: 'api-client', from: 'api', to: 'client', path: 'M565 122 H500' },
  { id: 'client-ui', from: 'client', to: 'ui', path: 'M300 122 H235' },
  { id: 'ui-confirmation', from: 'ui', to: 'confirmation', path: 'M35 104 H16 V617 H35' },
  { id: 'confirmation-api', from: 'confirmation', to: 'api', path: 'M135 577 V554 H5 V28 H665 V64' },
  { id: 'db-payment', from: 'db', to: 'payment', path: 'M565 617 H500', label: '异步领取', lx: 533, ly: 605, async: true },
  { id: 'payment-db', from: 'payment', to: 'db', path: 'M500 638 H565', async: true },
]

export interface AtlasStep { title: string; subtitle: string; node: NodeId; source: SourceId; edge?: string; description: string; input: string; output: string; note?: string; kind?: 'manual' | 'async' | 'recovery'; learning?: LearningNotes }
function step(title: string, subtitle: string, node: NodeId, source: SourceId, edge: string | undefined, description: string, input: string, output: string, extra: Partial<AtlasStep> = {}): AtlasStep {
  return { title, subtitle, node, source, edge, description, input, output, ...extra }
}
const opening: AtlasStep[] = [
  step('发送用户消息', '冻结本轮输入与讨论对象', 'ui', 'send', 'ui-client', 'send 为本轮输入创建 client_request_id，冻结已选商品等上下文，清空输入框并进入忙碌状态。后续重试保留原请求快照。', '{ message, session_id?, ui_context? }', '{ client_request_id, message, response_mode, … }'),
  step('构造 HTTP 请求', 'POST /agent/requests', 'client', 'client', 'client-api', 'query 校验请求体后提交持久请求。返回的是受理状态；它继续观察终态，再读取结果，并核对 run_id 和 session_id。', 'ChatRequest + AbortSignal', '202 / 200 · RunResponse'),
  step('身份与请求校验', '服务端构造可信 Actor', 'api', 'route', 'api-sessions', 'FastAPI 先解析当前会话身份，再把已验证输入交给持久服务。可信 tenant、customer、subject 来自服务端，不来自用户消息。', 'DurableChatRequest + 会话', 'RequestContext(actor, trace_id, run_id)'),
  step('持久化受理', '请求指纹与幂等标识', 'sessions', 'submit', 'sessions-db', 'submit 清理输入并计算请求指纹，调用 _begin 保存请求。相同标识的相同请求返回原运行，冲突请求由仓储拒绝。', 'message + client_request_id', 'BeginRunCommand → RunView'),
  step('保存待处理请求', '短事务保存运行与输入', 'db', 'begin', 'sessions-db', 'begin_run 在所有权范围内读取并锁定现有记录，处理幂等重放与冲突，再持久化运行。模型执行不占用这个事务。', 'BeginRunCommand', 'StartedRun / ExistingRun'),
  step('Worker 领取任务', '领取、执行、保存终态', 'worker', 'worker', 'db-worker', 'work_once 调用 claim_next 领取一条持久任务，恢复可信身份，携带领取令牌执行。领取事务结束之后才等待模型或工具。', '待处理 Run + claim_token', '有界执行上下文 + deadline'),
  step('Agent 运行循环', '上下文、权限与步骤预算', 'runtime', 'runtime', 'worker-runtime', '运行循环逐次检查任务权限与步骤上限，再构建模型请求。实际运行可能多次往返模型与工具；教学链路展开其中一轮。', 'AgentRunState + ToolContext', 'ModelRequest(context, permitted tools)'),
  step('调用模型', '上下文 → 答案或工具调用', 'model', 'model', 'runtime-model', '运行时通过可替换模型协议发出请求，记录允许公开的执行事件。模型返回候选答案或工具调用；页面不展示隐藏推理。', 'ModelRequest', 'ModelAnswer / ModelToolCall'),
  step('工具权限校验', '白名单、角色、意图与超时', 'tools', 'tools', 'runtime-tools', 'ToolExecutor 再次核对任务与角色、工具是否存在、写入动作是否符合当前意图，再执行受限调用。模型不能靠写出工具名绕过授权。', 'ToolCallRequest + 可信 ToolContext', 'ToolSuccess / ToolFailure'),
]
const closing: AtlasStep[] = [
  step('结果持久化', '运行终态与展示快照', 'db', 'finish', 'db-sessions', '运行结束后，finish_run 在事务内核对所有权、领取令牌和状态，保存运行终态及成功轮次。正文和展示卡片使用同一份持久结果。', 'FinishRunCommand + claim_token', '终态 Run + answer + presentation'),
  step('轮询读取结果', '读取原请求，不重新执行', 'client', 'poll', 'api-client', 'watchRequest 通过 HTTP 轮询观察递增 progress_sequence，忽略较旧快照，直到终态。页面观察超时只停止观察，不宣判后台失败。', 'GET /agent/requests/{request_id}', 'Run(status, progress_sequence)'),
  step('取回结果快照', 'GET …/result', 'api', 'result', 'sessions-api', '结果路由重新解析可信身份，按 client_request_id 读取已保存结果。查询结果不会触发第二次模型执行。', 'actor + client_request_id', 'PersistentSuccessResponse'),
  step('渲染结果卡片', '正文与结构化卡片同步', 'ui', 'cards', 'client-ui', 'ResultCards 把经服务端验证的 presentation.blocks 变成商品、比较、报价或订单组件。未知价格、规格和支付状态不会被浏览器补成事实。', 'answer + Presentation.blocks', '正文、商品卡与业务操作入口'),
]

export interface AtlasFlow { id: string; title: string; number: string; description: string; message: string; steps: AtlasStep[] }
export const flows: AtlasFlow[] = [
  { id: 'shopping', title: '自然语言选购', number: '01', description: '从一句需求，走到有依据的商品卡片。', message: '帮我找 350 元以内的耳机', steps: [
    ...opening,
    step('调用商品查询', '业务服务读取候选事实', 'business', 'search', 'tools-business', 'AgentShoppingService.search 规范化筛选条件，进入 _read 查询公开商品。比较和报价也复用这里的当前商品事实。', 'ProductFilter', 'ProductFacts(items, has_more)'),
    step('查询商品与库存', '所属范围、当前价格与规格', 'db', 'query', 'business-db', 'SQL 约束当前租户、已发布有效商品，并计算可用库存。硬规格条件还要由有来源的类型化规格检查，未知规格不能满足硬条件。', 'actor + ProductFilter', '当前商品、价格、库存与有来源规格'),
    step('核查候选答案', '身份、硬条件与引用核对', 'runtime', 'verify', 'tools-runtime', '工具观察返回运行时并再次进入模型循环。verify_shopping_answer 对候选推荐进行结构、商品身份、金额和规格依据核查，不合格时受限纠正或保守结束。', '候选答案 + 工具事实 + 当前需求', '已验证正文 + 有序推荐 Presentation'),
    ...closing,
  ].map((item, index) => ({ ...item, learning: shoppingLessons[index] })) },
  { id: 'purchase', title: '一键购买', number: '02', description: 'Demo 单品下单，以及独立的模拟支付支线。', message: '我想买一件青岚降噪耳机。', steps: [
    ...opening,
    step('调用 Demo 购买工具', '专用工具适配器', 'business', 'buy-tool', 'tools-business', 'PortfolioBuyNowTool 解析商品和数量，把可信 ToolContext 交给购买仓储。此工具只在作品集 Demo 的合成顾客入口注册。', 'product_id + quantity + ToolContext', 'BuyNowOutput / 受控购买错误'),
    step('重新校验购买意图', '所有权、数量与幂等回执', 'business', 'buy', 'tools-business', 'buy 在事务内重新读取运行、识别购买意图并核对商品。限制单次最多 5 件、合计最多 CNY 2,000；原请求重试读取已有操作。', 'actor + run_id + product_id + quantity', '经服务端确认的购买参数'),
    step('原子创建订单', '库存、订单与支付任务一起提交', 'db', 'buy-transaction', 'business-db', '按当前现价计算金额，在同一业务事务中建立单品订单、订单行、库存预留和合成支付任务。不结算或清空已有购物车。', '当前商品事实 + quantity', 'order + reservation + payment operation'),
    step('异步模拟付款', '独立 Worker 核对支付状态', 'payment', 'payment', 'db-payment', 'PaymentService.tick 独立领取支付任务，在仓储事务之外调用提供器，再 apply 核对终态。此分支可能早于或晚于 Agent 结果，教学顺序不表示实际调度。', '合成支付任务', '已核对的模拟支付状态', { kind: 'async', note: '异步支线 · 仅 Demo 合成付款，不产生真实扣款。' }),
    ...closing,
  ] },
  { id: 'cart', title: '购物车确认', number: '03', description: '提案、人工核对，再由独立命令提交事务。', message: '把青岚降噪耳机的购物车数量改为 2。', steps: [
    ...opening,
    step('保存待确认提案', '快照与摘要，不修改购物车', 'db', 'propose', 'business-db', 'propose 保存旧数量、目标数量、商品事实、购物车版本和摘要。准备提案并不修改购物车，也不预留库存或下单。', 'CartProposalInput(quantity: 2)', 'pending 提案 + snapshot + digest'),
    step('用户核对差异', '独立弹窗确认', 'confirmation', 'cart-ui', 'ui-confirmation', '用户在界面核对商品、单价、原数量与目标数量后，再点击明确确认按钮。这是另一个用户动作和 HTTP 请求，不属于模型自动执行。', '待确认提案和事实差异', '明确确认动作 + proposal_id + digest', { kind: 'manual', note: '人工边界 · 教学播放展示后续代码，不会点击商城按钮或修改数据。' }),
    step('提交确认 HTTP 命令', '携带原提案摘要', 'client', 'cart-client', 'confirmation-api', '确认 API 发送 proposal_id 和原 digest。幂等恢复沿用原动作，并核对响应的提案标识、摘要和终态。', 'POST /commerce/cart-proposals/{id}/confirm', '{ digest }'),
    step('独立确认路由', '再次解析可信身份', 'api', 'cart-route', 'api-sessions', '确认路由通过独立业务服务执行，不给模型开放直接改购物车的能力。会话身份、请求保护和服务端所有权检查仍然适用。', '可信 Actor + proposal_id + digest', 'CartProposalService.confirm'),
    step('事务提交购物车修改', '复核版本、事实与有效期', 'db', 'cart-confirm', 'business-db', 'confirm 锁定提案与购物车，验证摘要、有效期、旧事实和版本。在同一事务中保存购物车、业务回执与提案终态；变化时返回 stale。', '当前购物车版本 + 提案快照', 'applied / stale / expired 等明确状态'),
  ] },
  { id: 'recovery', title: '异常与恢复', number: '04', description: '观察超时后，如何沿原请求恢复持久结果。', message: '消息已经发出，但网络断开了。刷新后会重复下单吗？', steps: [
    ...opening.slice(0, 6),
    step('页面观察超时', '客户端不知道最终结果', 'client', 'poll', 'api-client', 'watchRequest 有独立的观察期限。网络错误或超过观察期限，会停止当前观察，但后台任务可能仍然在执行。不能因此生成新请求再次购买。', 'HTTP 观察超时 / 网络错误', '原 client_request_id + 未知结果', { kind: 'recovery', note: '观察停止 ≠ 后台取消，也不等于业务失败。' }),
    step('刷新恢复原请求', '先读取持久状态', 'ui', 'recover', 'ui-client', 'useWorkspace.recover 从保留的标识读取原请求输入和状态，继续观察，并在成功后取回原结果。执行与观察是两个独立生命周期。', 'URL 中的 session / request 标识', '原请求状态与持久结果', { kind: 'recovery' }),
    step('读取已有结果', '没有重新调用模型', 'sessions', 'result', 'api-sessions', 'GET result 读取原记录；调用者仍受身份和所属范围约束。若购买结果未知，业务页面另查原购买回执，而不是盲目再次下单。', 'actor + 原 client_request_id', '原 run / answer / presentation'),
    step('明确取消是另一条命令', '取消也要由服务端核对', 'sessions', 'cancel', 'api-sessions', 'cancel_request 是独立服务命令，和关闭页面、取消 HTTP 观察不同。对已提交的业务副作用还要读取业务回执和终态，不能假设已经撤销。', 'POST /agent/requests/{id}/cancel', '经服务端确认的运行状态', { kind: 'manual' }),
    step('恢复原卡片', '保存结果与历史一致', 'ui', 'cards', 'client-ui', '成功恢复后，用数据库中保存的展示契约重建正文与卡片。历史状态和商品当前事实分开，支付、订单等动态状态仍以业务查询为准。', '已保存的 Presentation', '可继续学习和操作的会话界面'),
  ] },
]

const moduleSearchIndex = new Map(nodes.map(node => {
  const ids = new Set([node.source, ...flows.flatMap(flow => flow.steps.filter(item => item.node === node.id).map(item => item.source))])
  const paths = new Set([...ids].map(id => sources.references[id].path))
  const symbols = [...paths].flatMap(path => [...sources.files[path].content.matchAll(/(?:\bclass\s+|\bdef\s+|\bfunction\s+)([A-Za-z_]\w*)|(?:^|\n)\s*([A-Za-z_]\w*)\s*:\s*(?:async\s*)?\(/g)].map(match => match[1] ?? match[2]))
  return [node.id, `${node.title} ${node.subtitle} ${node.layer} ${node.description} ${[...paths].join(' ')} ${symbols.join(' ')}`.toLocaleLowerCase()]
}))

export function searchNodes(query: string): AtlasNode[] {
  const term = query.trim().toLocaleLowerCase()
  return nodes.filter(node => moduleSearchIndex.get(node.id)!.includes(term))
}

export function readLocation(search: string): { flow: AtlasFlow; index: number } {
  const params = new URLSearchParams(search)
  const flow = flows.find(item => item.id === params.get('flow')) ?? flows[0]
  const value = Number(params.get('step') ?? 0)
  return { flow, index: Number.isInteger(value) ? Math.max(0, Math.min(flow.steps.length - 1, value)) : 0 }
}
