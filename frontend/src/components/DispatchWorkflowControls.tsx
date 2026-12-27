import { useState } from 'react'
import type { DispatchInput, WorkflowPlan } from '../api/interaction'
import type { WorkflowActionHandler } from './WorkflowTasks'
import { useMerchantOrders } from './MerchantOrderPhotos'
import { ProductThumbnail } from '../commerce/ProductPhoto'
import { money } from './ResultCards'

export function DispatchWorkflowControls({ plan, onAction, disabled }: { plan: WorkflowPlan; onAction: WorkflowActionHandler; disabled: boolean }) {
  const context = plan.dispatch_context!
  const [selected, setSelected] = useState(context.selected_order_ids), [carrier, setCarrier] = useState(context.carrier ?? ''), [reply, setReply] = useState('')
  const orders = useMerchantOrders(context.candidates.map(row => row.order_no))
  const selectedRows = selected.map(id => {
    const candidate = context.candidates.find(row => row.order_id === id)
    return { kind: 'order' as const, id, ...(candidate ? { label: candidate.order_no } : {}) }
  })
  const invoke = (operation: DispatchInput['operation']) => onAction(plan, { kind: 'resume', target: 'workflow' }, selectedRows,
    [reply.trim() || (operation === 'prepare' ? (selectedRows.length ? `为选中的 ${selectedRows.length} 笔订单准备发货提案` : '') : operation === 'next_page' ? '查看下一页待发货订单' : '刷新待发货订单'), carrier.trim() && carrier.trim() !== context.carrier ? `承运商改为${carrier.trim()}` : ''].filter(Boolean).join('；'),
    { candidate_snapshot_id: context.candidate_snapshot_id, ...(carrier.trim() && carrier.trim() !== context.carrier ? { carrier: carrier.trim() } : {}), operation })
  const pageIds = context.candidates.map(row => row.order_id)
  return <div className="dispatch-workflow-controls">
    <p>选择待发货订单，每次最多 8 笔。序号对应本页固定快照，也可以填写“1、3、4”或“1-4”。</p>
    <fieldset disabled={disabled}><legend>待发货订单 · 已选 {selected.length} / 8</legend>
      {!!selected.length && <button type="button" className="subtle" onClick={() => setSelected([])}>清除订单选择</button>}
      {pageIds.length > 0 && pageIds.length <= 8 && <label><input type="checkbox" checked={pageIds.every(id => selected.includes(id))} disabled={new Set([...selected, ...pageIds]).size > 8} onChange={event => setSelected(event.target.checked ? [...new Set([...selected, ...pageIds])] : selected.filter(id => !pageIds.includes(id)))} />选择本页全部订单</label>}
      <div className="dispatch-candidate-scroll" role="region" aria-label="待发货订单选择表，可横向滚动" tabIndex={0}><table className="dispatch-candidate-table"><thead><tr><th>选择</th><th>序号 / 订单号</th><th>商品及数量</th><th>金额</th></tr></thead><tbody>{context.candidates.map(row => {
        const candidate = orders.get(row.order_no), order = candidate?.order_id === row.order_id ? candidate : undefined
        return <tr key={row.order_id}><td><input type="checkbox" aria-label={`选择订单 ${row.ordinal} ${row.order_no}`} checked={selected.includes(row.order_id)} disabled={!selected.includes(row.order_id) && selected.length >= 8} onChange={event => setSelected(old => event.target.checked ? [...old, row.order_id] : old.filter(id => id !== row.order_id))} /></td><td><strong>{row.ordinal}</strong><span>{row.order_no}</span></td><td>{order?.items?.length ? <ul className="merchant-order-products">{order.items.map(line => <li key={line.product_id}><ProductThumbnail product={line} className="merchant-order-thumbnail" /><span>{line.name} × {line.quantity}</span></li>)}</ul> : <span className="muted">商品明细暂不可用</span>}</td><td>{order ? money(order.total_amount_minor, order.currency) : '待核对'}</td></tr>
      })}</tbody></table></div>
      {!pageIds.length && <p>本页暂无待发货订单，可刷新候选订单。</p>}
    </fieldset>
    <label className="workflow-reply">承运商<input aria-label="发货承运商" maxLength={100} value={carrier} disabled={disabled} onChange={event => setCarrier(event.target.value)} /></label>
    {context.tracking_mode === 'synthetic_auto' && <label className="workflow-reply">模拟运单号<input aria-label="模拟运单号" readOnly value="每笔订单由服务器自动生成独立模拟运单号" /></label>}
    <label className="workflow-reply">补充任务信息<textarea aria-label="补充任务信息" maxLength={2000} value={reply} disabled={disabled} onChange={event => setReply(event.target.value)} placeholder={context.tracking_mode === 'manual' ? '填写订单选择及实际运单号。' : '例如：1、3、4；或填写订单号。'} /></label>
    <div className="workflow-actions"><button disabled={disabled || !carrier.trim() || !selected.length && !reply.trim()} onClick={() => invoke('prepare')}>准备发货提案</button><button className="subtle" disabled={disabled} onClick={() => invoke('refresh_candidates')}>刷新候选订单</button>{context.has_more && <button className="subtle" disabled={disabled} onClick={() => invoke('next_page')}>下一页待发货订单</button>}</div>
    <p className="muted">准备提案尚未发货。核对每笔方案后，再明确确认登记。</p>
  </div>
}
