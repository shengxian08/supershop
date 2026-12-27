import { useUiContext } from '../context/UiContext'
import type { ContextPage, UiEntity } from '../api/interaction'
import './discussion-context.css'
import { useEffect, useId, useRef, useState } from 'react'
import { DiscussionPreview } from './DiscussionPreview'
import type { DiscussionPreview as Preview } from '../context/UiContext'

export const contextPageLabels: Record<ContextPage, string> = { agent: '助手', shop: '商品浏览', merchant: '商品管理', purchases: '购物车与订单', fulfillment: '发货与履约', 'payment-reviews': '支付核查', aftersales: '我的售后', 'merchant-aftersales': '售后审核', 'refund-reviews': '退款核查', marketing: '营销文案', reconciliations: '交易账单', 'reconciliation-reviews': '账单差异' }
const entityKey = (entity: UiEntity) => `${entity.kind}:${entity.id.toLowerCase()}`
const entityName = (entity: UiEntity) => entity.label || `${{ product: '商品', order: '订单', aftersale: '售后申请', refund: '退款' }[entity.kind]} ${entity.id.slice(0, 8)}`

export function DiscussionContext() {
  const { context, previews, clear, replaceSelection } = useUiContext()
  if (!context?.selection.length) return null
  return <section className="discussion-context" aria-label="当前讨论对象">
    <div className="discussion-heading"><span className="discussion-source">来自{contextPageLabels[context.page]}</span>
      <strong className="discussion-count" aria-live="polite">已选 {context.selection.length} 项</strong>
      <button className="discussion-clear" type="button" onClick={clear} aria-label="清除讨论对象">清除全部</button></div>
    <div className="discussion-chips">{context.selection.map(entity => <span className="discussion-chip" key={entityKey(entity)}>
      <DiscussionName entity={entity} preview={previews[entityKey(entity)]} />
      <button type="button" aria-label={`取消选择${entityName(entity)}`} onClick={() => replaceSelection(context.page, context.selection.filter(item => entityKey(item) !== entityKey(entity)))}><span aria-hidden="true">×</span></button>
    </span>)}</div>
  </section>
}

function DiscussionName({ entity, preview }: { entity: UiEntity; preview?: Preview }) {
  const [open, setOpen] = useState(false), anchor = useRef<HTMLSpanElement>(null), id = useId()
  const closeTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const show = () => { if (closeTimer.current) clearTimeout(closeTimer.current); setOpen(true) }
  const hide = () => { closeTimer.current = setTimeout(() => setOpen(false), 150) }
  useEffect(() => () => { if (closeTimer.current) clearTimeout(closeTimer.current) }, [])
  useEffect(() => {
    if (!open) return
    const outside = (event: PointerEvent) => {
      const node = event.target as Node
      if (!anchor.current?.contains(node) && !document.getElementById(id)?.contains(node)) setOpen(false)
    }
    document.addEventListener('pointerdown', outside)
    return () => document.removeEventListener('pointerdown', outside)
  }, [open, id])
  return <><span ref={anchor} className="discussion-name" title={preview ? undefined : entityName(entity)} tabIndex={preview ? 0 : undefined}
    aria-describedby={open && preview ? id : undefined} onMouseEnter={show} onMouseLeave={hide}
    onFocus={show} onBlur={() => setOpen(false)} onClick={show}
    onKeyDown={event => { if (event.key === 'Escape' && open) { event.preventDefault(); event.stopPropagation(); setOpen(false) } }}>{entityName(entity)}</span>
    {open && preview && <DiscussionPreview value={preview} anchor={anchor} id={id} onMouseEnter={show} onMouseLeave={hide} />}</>
}
