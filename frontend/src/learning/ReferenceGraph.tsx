import type { NodeId, SourceId } from './catalog'

export interface DiagramNode { id: string; title: string; file: string; source: SourceId; x: number; y: number; width?: number }
export const diagramNodes: DiagramNode[] = [
  { id: 'browser', title: '浏览器', file: 'React / useWorkspace.ts', source: 'send', x: 54, y: 24 },
  { id: 'api', title: 'HTTP 接口', file: 'api/routes/sessions.py', source: 'route', x: 54, y: 144 },
  { id: 'runtime', title: 'agent-runtime', file: 'AgentRuntime.run', source: 'runtime', x: 320, y: 144 },
  { id: 'context', title: 'context-builder', file: 'ContextBuilder.build', source: 'context-builder', x: 586, y: 144 },
  { id: 'sessions', title: 'session', file: 'persistent.py', source: 'submit', x: 54, y: 244 },
  { id: 'model', title: 'model', file: 'ModelProvider', source: 'model', x: 320, y: 244 },
  { id: 'tools', title: 'tools', file: 'ToolExecutor', source: 'tools', x: 586, y: 244 },
  { id: 'worker', title: 'agent-worker', file: 'work_once / _run_claim', source: 'worker', x: 54, y: 344 },
  { id: 'provider', title: 'DeepSeek / 本地模型', file: 'openai_responses.py', source: 'model-provider', x: 320, y: 344 },
  { id: 'business', title: '业务工具', file: '选购 / 购物车 / 订单', source: 'search', x: 586, y: 344 },
  { id: 'identity', title: '身份与权限', file: 'identity.py', source: 'actor-resolver', x: 46, y: 518, width: 132 },
  { id: 'registry', title: '工具注册', file: 'registry.py', source: 'tool-registry', x: 190, y: 518, width: 132 },
  { id: 'database', title: 'PostgreSQL', file: 'session_store.py', source: 'begin', x: 334, y: 518, width: 132 },
  { id: 'verification', title: '事实核查', file: 'shopping_answers.py', source: 'verify', x: 478, y: 518, width: 132 },
  { id: 'presentation', title: '结果契约', file: 'models.py', source: 'presentation', x: 622, y: 518, width: 132 },
]
const connections = [
  ['browser', 'api', 'M136 78V144'], ['api', 'sessions', 'M136 202V244'],
  ['api', 'runtime', 'M218 173H320'], ['sessions', 'runtime', 'M218 273L320 191'],
  ['sessions', 'worker', 'M136 302V344'], ['worker', 'runtime', 'M218 373L296 373V173H320'],
  ['runtime', 'context', 'M484 173H586'], ['runtime', 'model', 'M402 202V244'],
  ['runtime', 'tools', 'M484 187L586 273'], ['model', 'provider', 'M402 302V344'],
  ['tools', 'business', 'M668 302V344'], ['business', 'database', 'M668 402V448H400V518'],
]
export function diagramId(node: NodeId): string {
  return ({ ui: 'browser', client: 'browser', api: 'api', sessions: 'sessions', worker: 'worker', runtime: 'runtime', model: 'model', tools: 'tools', business: 'business', db: 'database', payment: 'business', confirmation: 'browser' } as const)[node]
}
export function diagramFocus(node: NodeId, source: SourceId): string {
  return source === 'verify' ? 'verification' : diagramId(node)
}
export function ReferenceGraph({ active, connection, select }: { active: string; connection?: { from: string; to: string }; select: (node: DiagramNode) => void }) {
  const activeIds = new Set([active, ...(connection ? [connection.from, connection.to] : [])])
  const exact = connections.find(([from, to]) => from === connection?.from && to === connection?.to)
  let activePath = exact?.[2]
  if (!activePath && connection && connection.from !== connection.to) {
    const from = diagramNodes.find(node => node.id === connection.from), to = diagramNodes.find(node => node.id === connection.to)
    if (from && to) {
      const sx = from.x + (from.width ?? 164) / 2, sy = from.y + 29
      const tx = to.x + (to.width ?? 164) / 2, ty = to.y + 29
      activePath = `M${sx} ${sy}V${(sy + ty) / 2}H${tx}V${ty}`
    }
  }
  return <section className="reference-graph" aria-label="Supershop 分层架构图"><svg viewBox="0 0 800 620" role="group" aria-label="点击模块查看真实代码">
    <rect className="reference-module-band" x="28" y="108" width="744" height="330" rx="16" />
    <text className="reference-band-label" x="44" y="130">应用层 · 对应 Supershop 的请求、Agent 与业务模块</text>
    <rect className="reference-foundation-band" x="28" y="474" width="744" height="124" rx="16" />
    <text className="reference-band-label" x="44" y="502">基础层 · 身份、工具注册、事务与结果契约</text>
    {connections.map(([from, to, path]) => <path key={`${from}-${to}`} className="reference-connection" d={path} fill="none" />)}
    {activePath && <path className="reference-connection is-current" d={activePath} fill="none" />}
    {diagramNodes.map(node => {
      const selected = activeIds.has(node.id), width = node.width ?? 164
      return <g key={node.id} className={`reference-module ${selected ? 'is-active' : ''}`} transform={`translate(${node.x} ${node.y})`} role="button" tabIndex={0} aria-label={`查看模块 ${node.id === 'context' ? 'ContextBuilder' : node.title}`} data-node={node.id} data-active={selected} onClick={() => select(node)} onKeyDown={event => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); select(node) } }}>
        <rect width={width} height="58" rx="10" /><text className="reference-module-title" x={width / 2} y="25" textAnchor="middle">{node.title}</text><text className="reference-module-file" x={width / 2} y="44" textAnchor="middle">{node.file}</text>
        {selected && connection?.to === node.id && <circle className="reference-data-point" cx={width / 2} cy="0" r="5" />}
      </g>
    })}
  </svg></section>
}
