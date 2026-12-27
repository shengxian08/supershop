import { useRef, useState } from 'react'
import { edges, nodes } from './catalog'
import type { NodeId } from './catalog'
import { Icon } from './Icon'
import type { IconName } from './Icon'

const nodeIcons: Record<NodeId, IconName> = { ui: 'browser', client: 'code', api: 'bolt', sessions: 'layers', worker: 'settings', runtime: 'box', model: 'brain', tools: 'tool', business: 'layers', db: 'database', payment: 'bolt', confirmation: 'check' }

export function ArchitectureGraph({ active, activeEdge, completed, playing, overview, onSelect, live = false, liveConnection }: {
  active: NodeId; activeEdge?: string; completed: Set<NodeId>; playing: boolean; overview: boolean; onSelect: (id: NodeId) => void
  live?: boolean; liveConnection?: { from: NodeId; to: NodeId }
}) {
  const [zoom, setZoom] = useState(1)
  const [pan, setPan] = useState({ x: 0, y: 0 })
  const drag = useRef<{ x: number; y: number; left: number; top: number } | null>(null)
  function changeZoom(delta: number) {
    const next = Math.max(.65, Math.min(2.2, zoom + delta))
    setZoom(next)
    if (window.matchMedia('(max-width: 850px)').matches) {
      const node = nodes.find(item => item.id === active)!
      setPan({ x: (420 - node.x - 100) * next, y: (355 - node.y - 48) * next })
    }
  }
  return <section className="atlas-graph-panel" aria-label="交互项目架构图">
    <div className="atlas-panel-heading"><h2>系统架构与请求链路</h2><span>React + FastAPI + Agent</span></div>
    <div className={`atlas-graph-stage ${playing ? 'is-playing' : ''}`}>
      <div className="atlas-canvas-caption"><span className="atlas-dot" />{live ? '本次真实调用 · 函数级采集' : overview ? '点击模块，阅读职责与源码' : '点击节点，跳转对应步骤'}<span>拖动画布以平移</span></div>
      <svg className="atlas-graph" viewBox="0 0 840 710" role="group" aria-label="模块与调用关系" onPointerDown={event => {
        if ((event.target as Element).closest('[data-node]')) return
        event.currentTarget.setPointerCapture(event.pointerId)
        drag.current = { x: event.clientX, y: event.clientY, left: pan.x, top: pan.y }
      }} onPointerMove={event => {
        if (!drag.current) return
        const bounds = event.currentTarget.getBoundingClientRect()
        const scale = 840 / bounds.width
        setPan({ x: drag.current.left + (event.clientX - drag.current.x) * scale, y: drag.current.top + (event.clientY - drag.current.y) * scale })
      }} onPointerUp={() => { drag.current = null }} onPointerCancel={() => { drag.current = null }}>
        <defs>
          <marker id="atlas-arrow" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="5" markerHeight="5" orient="auto"><path d="M1 1 7 4 1 7Z" fill="currentColor" /></marker>
          <marker id="atlas-arrow-active" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="5" markerHeight="5" orient="auto"><path d="M1 1 7 4 1 7Z" fill="#19836c" /></marker>
        </defs>
        <g transform={`translate(${pan.x + 420 * (1 - zoom)} ${pan.y + 355 * (1 - zoom)}) scale(${zoom})`}>
          <text x="35" y="50" className="atlas-layer-label">01 / 请求与界面</text>
          <text x="35" y="207" className="atlas-layer-label">02 / 持久执行与编排</text>
          <text x="35" y="378" className="atlas-layer-label">03 / 模型、工具与业务</text>
          <text x="35" y="549" className="atlas-layer-label">04 / 确认、异步任务与存储</text>
          {edges.map(edge => {
            const current = edge.id === activeEdge && !overview
            const done = !live && completed.has(edge.from) && completed.has(edge.to)
            return <g key={edge.id} className={`atlas-edge ${current ? 'is-current' : ''} ${done ? 'is-done' : ''}`}>
              <path d={edge.path} fill="none" markerEnd={`url(#${current ? 'atlas-arrow-active' : 'atlas-arrow'})`} strokeDasharray={edge.async ? '5 5' : undefined} />
              {current && <path className="atlas-flow-particle" d={edge.path} fill="none" />}
              {edge.label && <text x={edge.lx} y={edge.ly} textAnchor="middle">{edge.label}</text>}
            </g>
          })}
          {liveConnection && liveConnection.from !== liveConnection.to && (() => {
            const from = nodes.find(node => node.id === liveConnection.from)!, to = nodes.find(node => node.id === liveConnection.to)!
            const horizontal = from.x !== to.x
            const sx = from.x + (horizontal ? to.x > from.x ? 200 : 0 : 100)
            const sy = from.y + (horizontal ? 48 : to.y > from.y ? 96 : 0)
            const tx = to.x + (horizontal ? to.x > from.x ? 0 : 200 : 100)
            const ty = to.y + (horizontal ? 48 : to.y > from.y ? 0 : 96)
            const path = horizontal ? `M${sx} ${sy} H${(sx + tx) / 2} V${ty} H${tx}` : `M${sx} ${sy} V${ty}`
            return <g className="atlas-edge is-current atlas-live-connection"><path d={path} fill="none" markerEnd="url(#atlas-arrow-active)" /><path className="atlas-flow-particle" d={path} fill="none" /></g>
          })()}
          {nodes.map(node => {
            const current = node.id === active
            const done = completed.has(node.id) && !current && !overview
            return <g key={node.id} data-node={node.id} data-active={current} className={`atlas-node ${current ? 'is-active' : ''} ${done ? 'is-done' : ''}`} transform={`translate(${node.x} ${node.y})`}
              role="button" tabIndex={0} aria-label={`${node.title}模块`} aria-pressed={current} onClick={() => onSelect(node.id)} onKeyDown={event => {
                if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); onSelect(node.id) }
              }}>
              <rect className="atlas-node-shadow" x="0" y="3" width="200" height="96" rx="9" />
              <rect className="atlas-node-surface" width="200" height="96" rx="9" />
              <g transform="translate(15 18)" className="atlas-node-icon"><Icon name={nodeIcons[node.id]} width="25" height="25" /></g>
              <text className="atlas-node-title" x="49" y="30">{node.title}</text>
              <text className="atlas-node-file" x="15" y="55">{node.subtitle.length > 30 ? node.subtitle.slice(0, 29) + '…' : node.subtitle}</text>
              <circle cx="20" cy="76" r="3" className="atlas-node-state-dot" />
              <text className="atlas-node-status" x="29" y="80">{live ? current ? '当前事件' : done ? '已观察' : '未观察' : current ? overview ? '正在查看' : '当前步骤' : done ? '已经过' : node.layer === '异步' ? '异步支线' : '模块'}</text>
            </g>
          })}
        </g>
      </svg>
      <div className="atlas-graph-bottom"><div className="atlas-legend"><span><i className="current" />当前</span><span><i className="done" />已经过</span><span><i className="pending" />待经过</span><span className="atlas-legend-flow">··· 数据流</span></div>
        <div className="atlas-zoom"><button aria-label="缩小画布" disabled={zoom <= .65} onClick={() => changeZoom(-.2)}><Icon name="minus" /></button><span>{Math.round(zoom * 100)}%</span><button aria-label="放大画布" disabled={zoom >= 2.2} onClick={() => changeZoom(.2)}><Icon name="plus" /></button><button aria-label="适应画布" title="适应画布" onClick={() => { setZoom(1); setPan({ x: 0, y: 0 }) }}><Icon name="fit" /></button></div>
      </div>
    </div>
  </section>
}
