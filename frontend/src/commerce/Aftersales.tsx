import { useSuccessFeedback } from './SuccessNotice'
import { useCallback, useEffect, useRef, useState } from 'react'
import { money } from '../components/ResultCards'
import { displayProductName } from '../components/resultFormatting'
import { CommerceError, confirmedAccessDenied } from './api'
import { definiteAdmissionFailure, missingRecovery } from './recoveryErrors'
import type { Page } from './api'
import { normalizeAfterSaleText } from './aftersalesApi'
import type { AftersalesApi, AfterSaleAction, AfterSaleActionInput, AfterSaleDetail, AfterSaleRecovery, AfterSaleSummary, CaseState } from './aftersalesApi'
import { ProductThumbnail } from './ProductPhoto'
import './commerce-layout.css'
import { AftersaleDialog } from './AftersaleDialog'
import { usePageContext, useUiContext } from '../context/UiContext'

export const aftersaleLabels: Record<CaseState, string> = { requested: '等待人工审核', return_required: '等待寄回商品', return_in_transit: '退货运输中', refund_queued: '退款已排队', refund_processing: '渠道退款处理中', refunded: '已原路退款', rejected: '申请已拒绝', withdrawn: '申请已撤回', review: '退款待核实' }
const actionLabels = { create: '提交售后申请', approve: '批准售后', reject: '拒绝申请', accept_return: '验收退货并退款', withdraw: '撤回申请', ship_return: '提交退货运单', resume_refund: '恢复原退款处理', refund_processing: '渠道退款处理中', refund_succeeded: '渠道已确认退款', refund_review: '退款转人工核实' }
const emptyPage: Page<AfterSaleSummary> = { items: [], has_more: false, next_cursor: null }
type AftersalesProps = {
  api: AftersalesApi; merchant: boolean; recovery: Map<string, AfterSaleRecovery>;
  onForbidden: () => void; onCaseChanged?: (value: AfterSaleDetail) => void
} & ({ presentation: 'dialog'; initialCaseId: string; onClose: () => void } | {
  presentation?: 'page'; initialCaseId?: string | null; onClose?: undefined
})
export function Aftersales({ api, merchant, recovery, onForbidden, initialCaseId, presentation = 'page', onClose, onCaseChanged }: AftersalesProps) {
  const success = useSuccessFeedback()
  const { invalidatePreviews } = useUiContext()
  const detailOnly = presentation === 'dialog'
  const [page, setPage] = useState(emptyPage), [cursors, setCursors] = useState<(string | null)[]>([null]), [refresh, setRefresh] = useState(0)
  const [selected, setSelected] = useState<string | null>(initialCaseId ?? null), [detail, setDetail] = useState<AfterSaleDetail | null>(null), [detailRefresh, setDetailRefresh] = useState(0)
  const [detailOpen, setDetailOpen] = useState(!!initialCaseId)
  const selectedCase = detail?.case.case_id === selected ? detail.case : page.items.find(item => item.case_id === selected)
  const previewProducts = detail?.case.case_id === selected
    ? detail.case.items.map(item => ({ ...item, images: detail.case.products?.find(product => product.product_id === item.product_id)?.images ?? item.images }))
    : selectedCase?.products ?? []
  usePageContext(merchant ? 'merchant-aftersales' : 'aftersales', { selection: selected ? [{ kind: 'aftersale', id: selected, label: `售后 · ${selectedCase?.order_no ?? selected.slice(0, 8)}` }, ...(selectedCase?.order_id ? [{ kind: 'order' as const, id: selectedCase.order_id, label: selectedCase.order_no }] : [])] : [], candidates: page.items.map(item => ({ kind: 'aftersale', id: item.case_id, label: `售后 · ${item.order_no}` })), truncated: page.has_more,
    previews: selectedCase ? [
      { kind: 'aftersale', id: selectedCase.case_id, products: previewProducts, amount_minor: selectedCase.amount_minor, currency: selectedCase.currency, amount_label: '售后金额', status: aftersaleLabels[selectedCase.status] },
      { kind: 'order', id: selectedCase.order_id, products: previewProducts, amount_minor: selectedCase.amount_minor, currency: selectedCase.currency, amount_label: '关联售后金额', status: `关联售后：${aftersaleLabels[selectedCase.status]}` },
    ] : [] }, !detailOnly)
  const [loading, setLoading] = useState(true), [detailLoading, setDetailLoading] = useState(false), [busy, setBusy] = useState(false), [error, setError] = useState(''), [notice, setNotice] = useState('')
  const [pending, setPending] = useState(() => [...recovery.values()].filter(p => p.merchant === merchant)), [visible, setVisible] = useState(() => document.visibilityState !== 'hidden')
  const read = useRef<AbortController | null>(null), detailRead = useRef<AbortController | null>(null), write = useRef<AbortController | null>(null)
  const listBody = useRef<HTMLDivElement>(null)
  const refreshList = () => { setCursors([null]); setRefresh(v => v + 1) }
  const sync = () => setPending([...recovery.values()].filter(p => p.merchant === merchant))
  const fail = useCallback((cause: unknown) => {
    setError(cause instanceof CommerceError ? cause.message : '暂时无法确认售后结果，请查询并恢复原请求。')
    if (confirmedAccessDenied(cause)) { invalidatePreviews(); setDetail(null); setPage(emptyPage); onForbidden() }
  }, [onForbidden, invalidatePreviews])
  useEffect(() => {
    const change = () => { setVisible(document.visibilityState !== 'hidden'); if (document.visibilityState === 'hidden') { write.current?.abort(); write.current = null; setBusy(false) } }
    const protect = (event: BeforeUnloadEvent) => { if (recovery.size) { event.preventDefault(); event.returnValue = '' } }
    document.addEventListener('visibilitychange', change); window.addEventListener('beforeunload', protect)
    return () => { read.current?.abort(); detailRead.current?.abort(); write.current?.abort(); document.removeEventListener('visibilitychange', change); window.removeEventListener('beforeunload', protect) }
  }, [recovery])
  const cursor = cursors.at(-1)
  useEffect(() => {
    if (!visible || detailOnly) return
    const controller = new AbortController(); read.current = controller
    setLoading(true)
    void api.list(merchant, cursor, controller.signal).then(p => { if (!controller.signal.aborted) { setPage(p); if (listBody.current) listBody.current.scrollTop = 0 } }).catch(c => { if (!controller.signal.aborted) { setPage(emptyPage); fail(c) } }).finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [api, merchant, cursor, refresh, visible, fail, detailOnly])
  useEffect(() => {
    if (!selected || !visible || !detailOpen || busy) return
    const controller = new AbortController(); detailRead.current = controller
    let timer: ReturnType<typeof setTimeout> | undefined
    async function poll(initial = false) {
      if (initial) setDetailLoading(true)
      try { const value = await api.detail(selected!, merchant, controller.signal); if (controller.signal.aborted) return; setDetail(value); onCaseChanged?.(value)
        if (['refund_queued', 'refund_processing'].includes(value.case.status)) timer = setTimeout(() => void poll(), 2000)
      } catch (cause) { if (!controller.signal.aborted) { setDetail(null); fail(cause) } }
      finally { if (!controller.signal.aborted) setDetailLoading(false) }
    }
    void poll(true)
    return () => { controller.abort(); clearTimeout(timer) }
  }, [api, selected, merchant, visible, busy, detailRefresh, fail, detailOpen, onCaseChanged])
  async function execute(value: AfterSaleRecovery, recover = false) {
    if (write.current || !visible || !recover && [...recovery.values()].some(p => p.merchant === merchant)) return
    const controller = new AbortController(); write.current = controller; detailRead.current?.abort()
    recovery.set(value.body.client_request_id, value); sync(); setBusy(true); setError(''); setNotice('')
    let stage = recover ? 'read' : 'submit'
    try {
      let result = null
      if (recover) { try { result = await api.recover(value, controller.signal) } catch (cause) { if (!missingRecovery(cause, 'PURCHASE_NOT_FOUND')) throw cause } }
      if (controller.signal.aborted) return
      if (!result) { stage = 'submit'; result = await api.submit(value, controller.signal) }
      if (controller.signal.aborted) return
      if (result.action === 'create') setCursors([null])
      recovery.delete(value.body.client_request_id); sync(); success({ eventKey: `aftersale:${value.body.client_request_id}`, title: `${actionLabels[result.action]}已确认`, detail: `已确认：${actionLabels[result.action]}。正在读取最新售后状态；退款结果以渠道核实为准。` }); setSelected(result.case_id); setDetailOpen(true); setDetail(null); setDetailRefresh(v => v + 1); setRefresh(v => v + 1)
      onCaseChanged?.(result.result)
    } catch (cause) { if (!controller.signal.aborted) {
      if (stage === 'submit' && definiteAdmissionFailure(cause)) { recovery.delete(value.body.client_request_id); sync(); setDetail(null); setDetailRefresh(v => v + 1); setRefresh(v => v + 1); setNotice('请求未被受理。请核对最新状态和版本后重新操作。') }
      fail(cause)
    } } finally { if (write.current === controller) { write.current = null; if (!controller.signal.aborted) setBusy(false) } }
  }
  const blocked = busy || pending.length > 0, c = detail?.case
  const feedback = <>
    {error && <p role="alert" className="safe-error">{error}</p>}{notice && <p role="status" className="purchase-notice">{notice}</p>}
    {pending.map(p => <section className="commerce-card purchase-panel" aria-label="售后待恢复请求" key={p.body.client_request_id}><h2>原售后请求结果尚未确认</h2><p>已保留原操作“{actionLabels[p.action]}”及完整内容。先读取回执；仅原请求不存在时，以同一编号和内容重试。</p><p className="muted">请求编号 {p.body.client_request_id}</p><button disabled={busy} onClick={() => void execute(p, true)}>查询并恢复原售后请求</button></section>)}
  </>
  const detailDialog = <AftersaleDialog open={detailOpen} busy={busy} onClose={() => { setDetailOpen(false); onClose?.() }} actions={selected && <button type="button" disabled={busy || detailLoading} onClick={() => setDetailRefresh(v => v + 1)}>刷新售后详情</button>}>
      {detailOpen && feedback}
      <section aria-label="售后详情">
      <div className={`commerce-panel-body${!detail ? ' commerce-panel-empty' : ''}`}>
      {!selected && <p className="commerce-empty">选择申请后，按需读取私密原因、退货说明与处理记录。</p>}{detailLoading && <p role="status">正在读取售后详情…</p>}
      {c && <><h3>申请商品</h3><p className="payment-review-total">整单退款金额 {money(c.amount_minor, c.currency)}</p><p role="status" className="catalog-notice">{aftersaleLabels[c.status]}</p><p>原支付：已付款（收款事实）</p><p>退款结果：{c.refund_state ? { queued: '已排队，尚未确认到账', processing: '渠道处理中，尚未确认到账', succeeded: '已确认原路退款成功', review: '待核实，尚未确认退款成功' }[c.refund_state] : '尚未发起退款'}</p>
        {c.items.map(i => <div className="aftersale-product aftersale-detail-product" key={i.product_id}><ProductThumbnail product={{ ...i, images: c.products?.find(p => p.product_id === i.product_id)?.images ?? i.images }} /><div className="product-info"><h4>{displayProductName(i.name)}</h4><p className="muted">数量 × {i.quantity}</p></div><strong>{money(i.line_total_minor, i.currency)}</strong></div>)}
        <dl className="shipment-facts"><div><dt>申请原因</dt><dd>{c.reason}</dd></div><div><dt>商家处理说明</dt><dd>{c.merchant_note ?? '尚无说明'}</dd></div><div><dt>退货说明</dt><dd>{c.return_instructions ?? '尚未要求寄回'}</dd></div><div><dt>退货运单</dt><dd>{c.carrier ? `${c.carrier} · ${c.tracking_no}` : '尚无退货运单'}</dd></div><div><dt>库存恢复</dt><dd>{c.restocked ? '已恢复可售库存' : '尚未恢复可售库存'}</dd></div></dl>
        {c.failure_code && <p className="safe-error">退款需要核实：{{ REFUND_UNAVAILABLE: '渠道暂不可用', REFUND_VERIFICATION_FAILED: '渠道结果未通过验证', REFUND_REVIEW_REQUIRED: '需要人工核实原交易', REFUND_STORAGE_UNAVAILABLE: '退款记录暂不可用' }[c.failure_code]}。请保留原退款编号继续查询。</p>}
        {['refund_queued', 'refund_processing'].includes(c.status) && <p className="muted">当前可见详情每 2 秒刷新；退款排队后不能撤销或重复申请。</p>}
        <CaseActions key={`${c.case_id}:${c.version}`} detail={detail!} merchant={merchant} blocked={blocked || detailLoading} submit={body => void execute(api.action(c.case_id, merchant, body))} />
        <h3>最近 20 条处理记录</h3>{detail!.events.map(e => <article key={e.event_id} className="payment-review-operation"><h4>{c.cancelled_before_dispatch && e.action === 'approve' && e.actor_role === 'system' ? '未发货取消已受理' : actionLabels[e.action as keyof typeof actionLabels] ?? '售后状态更新'}</h4><p>{e.actor_role === 'customer' ? '顾客' : e.actor_role === 'merchant' ? '商家' : '系统'} · {new Date(e.occurred_at).toLocaleString('zh-CN')}</p>{e.note && <p>{e.note}</p>}</article>)}
        <details className="aftersale-order-info"><summary>订单与售后信息</summary><p>订单编号：{c.order_no}</p><p>售后：{c.case_id}</p><p>原订单：{c.order_id}</p><p>原退款：{c.refund_id ?? '尚未生成'}</p><p>当前版本：{c.version}</p></details>
      </>}
      </div>
      </section>
    </AftersaleDialog>
  if (detailOnly) return detailDialog
  return <main className="commerce-main aftersales-workspace commerce-layout">
    <div className="commerce-heading"><div><p className="eyebrow">{merchant ? '商家售后处理' : '我的售后'}</p><h1>{merchant ? '售后审核' : '售后与退款'}</h1><p>整单申请，人工审核。申请状态、退货物流与原路退款结果分别记录。</p></div></div>
    <div className="catalog-notice commerce-list-toolbar"><p>原支付“已付款”保留收款事实。退款只有经渠道核实成功后才显示“已原路退款”。</p><button disabled={busy || loading} onClick={refreshList}>刷新售后列表</button></div>
    {!detailOpen && feedback}
    <div className="payment-review-grid commerce-split commerce-split-aftersales aftersales-list-layout"><section className="commerce-card purchase-panel commerce-panel" aria-label="售后列表"><div className="commerce-panel-header"><h2>{merchant ? '待处理与历史申请' : '本人售后记录'}</h2></div>
      <div ref={listBody} className={`commerce-panel-body${!page.items.length ? ' commerce-panel-empty' : ''}`}>
      {loading && <p role="status">正在读取售后记录…</p>}{!loading && !page.items.length && <p className="commerce-empty">暂无售后记录。{!merchant && '请从“购物车与订单”的实际订单卡片申请。'}</p>}
      {page.items.map(item => <article key={item.case_id} className={`merchant-order-summary aftersale-summary${selected === item.case_id ? ' aftersale-selected commerce-record-selected' : ''}`}>
        <div className="card-title"><span className="muted">整单售后{item.products?.length ? ` · ${item.products.reduce((sum, p) => sum + p.quantity, 0)} 件商品` : ''}</span><span className="catalog-badge">{aftersaleLabels[item.status]}</span></div>
        {item.products?.length ? item.products.map(product => <div className="aftersale-product" key={product.product_id}><ProductThumbnail product={product} /><div className="product-info"><h3>{displayProductName(product.name)}</h3><p className="muted">数量 × {product.quantity}</p></div></div>) : <h3>整单售后申请</h3>}
        <p className="payment-review-total"><span className="aftersale-amount-label">退款金额</span>{money(item.amount_minor, item.currency)}</p>
        <p className="muted">更新于 {new Date(item.updated_at).toLocaleString('zh-CN')}</p>
        <div className="aftersale-summary-actions"><button aria-pressed={selected === item.case_id} disabled={busy || loading} onClick={() => { setSelected(item.case_id); setDetailOpen(true); setDetail(null); setDetailRefresh(v => v + 1); setError('') }}>查看售后详情</button><details className="aftersale-order-info"><summary>订单信息</summary><p>订单编号：{item.order_no}</p></details></div>
      </article>)}
      </div>
      <nav className="payment-review-pagination commerce-panel-footer" aria-label="售后分页"><button disabled={loading || busy || cursors.length === 1} onClick={() => setCursors(v => v.slice(0, -1))}>上一页售后</button><span>第 {cursors.length} 页</span><button disabled={loading || busy || !page.has_more} onClick={() => setCursors(v => [...v, page.next_cursor])}>下一页售后</button></nav>
    </section></div>
    {detailDialog}
  </main>
}
function CaseActions({ detail, merchant, blocked, submit }: { detail: AfterSaleDetail; merchant: boolean; blocked: boolean; submit: (body: AfterSaleActionInput) => void }) {
  const c = detail.case
  const available: AfterSaleAction[] = merchant ? c.status === 'requested' ? ['approve', 'reject'] : c.status === 'return_in_transit' ? ['accept_return'] : c.status === 'review' ? ['resume_refund'] : [] : c.status === 'requested' ? ['withdraw'] : c.status === 'return_required' ? ['ship_return', 'withdraw'] : []
  const [action, setAction] = useState<AfterSaleAction>(available[0] ?? 'withdraw'), [note, setNote] = useState(''), [instructions, setInstructions] = useState(''), [carrier, setCarrier] = useState(''), [tracking, setTracking] = useState(''), [restock, setRestock] = useState(''), [confirmed, setConfirmed] = useState(false)
  if (!available.length) return null
  const requiresNote = ['approve', 'reject', 'accept_return', 'resume_refund'].includes(action), requiresReturn = action === 'approve' && ['shipped', 'delivered'].includes(c.order_status)
  const normalizedNote = normalizeAfterSaleText(note), normalizedInstructions = normalizeAfterSaleText(instructions, 1000), normalizedCarrier = normalizeAfterSaleText(carrier, 100)
  const valid = (!requiresNote || !!normalizedNote) && (!requiresReturn || !!normalizedInstructions) && (action !== 'ship_return' || !!normalizedCarrier && /^[A-Za-z0-9-]{1,100}$/.test(tracking)) && (action !== 'accept_return' || restock !== '')
  const impact = action === 'approve' ? requiresReturn ? '批准后要求顾客寄回；验收前不发起退款。' : '批准后恢复原订单库存，并将整单退款排队。资金结果仍需渠道确认。' : action === 'accept_return' ? `验收后整单退款排队，${restock === 'yes' ? '恢复可售库存' : restock === 'no' ? '不恢复可售库存' : '必须明确选择库存处理方式'}。` : action === 'resume_refund' ? `恢复原退款 ${c.refund_id} 的处理：先查询，仅在渠道认证原退款不存在时，按原编号和原金额恢复提交；不重复入库，不人工标记成功。` : action === 'reject' ? '拒绝后该申请结束，原订单可继续履约。' : action === 'withdraw' ? '撤回后该申请结束，原订单可继续履约。' : '提交后登记退货运输信息，等待商家验收。'
  return <form className="product-form aftersales-action" onSubmit={e => { e.preventDefault(); if (blocked || !confirmed || !valid) return; submit({ client_request_id: crypto.randomUUID(), expected_version: c.version, action, ...(requiresNote ? { note: normalizedNote! } : {}), ...(requiresReturn ? { return_instructions: normalizedInstructions! } : {}), ...(action === 'ship_return' ? { carrier: normalizedCarrier!, tracking_no: tracking } : {}), ...(action === 'accept_return' ? { restock: restock === 'yes' } : {}) }) }}>
    <h3>{merchant ? '人工处理' : '处理申请'}</h3><label>售后操作<select value={action} disabled={blocked} onChange={e => { setAction(e.target.value as AfterSaleAction); setConfirmed(false) }}>{available.map(a => <option value={a} key={a}>{actionLabels[a]}</option>)}</select></label>
    {requiresNote && <label>处理说明<textarea required maxLength={500} disabled={blocked} value={note} onChange={e => { setNote(e.target.value); setConfirmed(false) }} /></label>}
    {requiresReturn && <label>退货说明<textarea required maxLength={1000} disabled={blocked} value={instructions} onChange={e => { setInstructions(e.target.value); setConfirmed(false) }} placeholder="填写退货收件信息、寄回要求与沟通约定" /></label>}
    {action === 'ship_return' && <><label>退货承运商<input required maxLength={100} disabled={blocked} value={carrier} onChange={e => { setCarrier(e.target.value); setConfirmed(false) }} /></label><label>退货运单号<input required maxLength={100} pattern={"[A-Za-z0-9\\-]{1,100}"} disabled={blocked} value={tracking} onChange={e => { setTracking(e.target.value); setConfirmed(false) }} /></label></>}
    {action === 'accept_return' && <label>验收后的库存处理<select required disabled={blocked} value={restock} onChange={e => { setRestock(e.target.value); setConfirmed(false) }}><option value="">请选择库存处理方式</option><option value="yes">商品可再次销售，恢复可售库存</option><option value="no">不恢复可售库存（例如损坏商品）</option></select></label>}
    <p className="catalog-notice">整单金额 {money(c.amount_minor, c.currency)}。{impact}</p><label className="purchase-confirm"><input type="checkbox" disabled={blocked} checked={confirmed} onChange={e => setConfirmed(e.target.checked)} />我已核对金额、操作说明及库存影响</label><button className="primary" disabled={blocked || !confirmed || !valid}>确认{actionLabels[action]}</button>
  </form>
}
