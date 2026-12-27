import { SuccessNotice } from './SuccessNotice'
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { money } from '../components/ResultCards'
import { CommerceError, confirmedAccessDenied } from './api'
import { normalizeAfterSaleText } from './aftersalesApi'
import { definiteAdmissionFailure, missingRecovery } from './recoveryErrors'
import { billReviewKey } from './reconciliationReviewApi'
import type { BillReviewAction, BillReviewDetail, BillReviewFilter, BillReviewPending, BillReviewQueue, BillReviewTarget, ReconciliationReviewApi } from './reconciliationReviewApi'
import './reconciliations.css'
import { usePageContext } from '../context/UiContext'

const states = { unreviewed: '未处理', in_progress: '核对中', recorded: '已记录结论' }
const actions = { begin: '开始核对', record: '记录结论', reopen: '重新核对', note: '补充说明' }
const issues = { matched: '记录匹配', missing_local: '本地未登记', missing_channel: '渠道账单缺失', amount_mismatch: '金额不一致', identity_mismatch: '交易归属或编号不一致', state_mismatch: '状态不一致', date_mismatch: '交易日期不一致', undated_local: '缺少渠道时间', unsupported_trade: '暂不支持的交易类型' }
const empty: BillReviewQueue = { items: [], has_more: false, next_cursor: null }
const amount = (v: number | null) => v === null ? '暂无记录' : money(v, 'CNY')
const time = (v: string | null) => v ? new Date(v).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai' }) : '暂无记录'

export function ReconciliationReviews({ api, recovery, onForbidden, initialTarget }: {
  api: ReconciliationReviewApi; recovery: Map<string, BillReviewPending>; onForbidden: () => void; initialTarget?: BillReviewTarget | null
}) {
  const [queue, setQueue] = useState(empty), [filter, setFilter] = useState<BillReviewFilter>('attention'), [cursors, setCursors] = useState<(string | null)[]>([null]), [refresh, setRefresh] = useState(0), [loading, setLoading] = useState(true)
  usePageContext('reconciliation-reviews', { filters: { status: filter } })
  const [selected, setSelected] = useState<BillReviewTarget | null>(initialTarget ?? null), [detail, setDetail] = useState<BillReviewDetail | null>(null), [detailRefresh, setDetailRefresh] = useState(0), [detailLoading, setDetailLoading] = useState(false), [historyLoading, setHistoryLoading] = useState(false)
  const [drafts, setDrafts] = useState<Record<string, string>>({}), [pending, setPending] = useState(() => [...recovery.values()]), [busy, setBusy] = useState(false), [error, setError] = useState(''), [confirmation, setConfirmation] = useState('')
  const denied = useRef(false), detailRead = useRef<AbortController | null>(null), historyRead = useRef<AbortController | null>(null), queueRead = useRef<AbortController | null>(null), write = useRef<AbortController | null>(null)
  const detailTitle = useRef<HTMLHeadingElement | null>(null), focusDetail = useRef(!!initialTarget)
  useLayoutEffect(() => {
    if (detail && focusDetail.current) { focusDetail.current = false; detailTitle.current?.focus() }
  }, [detail])
  const abortDetails = () => { detailRead.current?.abort(); historyRead.current?.abort() }
  const fail = useCallback((cause: unknown) => {
    setError(cause instanceof CommerceError ? cause.message : '暂时无法确认处理结果，请查询并恢复原请求。')
    if (confirmedAccessDenied(cause)) {
      denied.current = true; detailRead.current?.abort(); historyRead.current?.abort(); queueRead.current?.abort(); write.current?.abort()
      recovery.clear(); setPending([]); setQueue(empty); setDetail(null); setSelected(null); setDrafts({}); setConfirmation(''); onForbidden()
    }
  }, [onForbidden, recovery])
  useEffect(() => {
    const protect = (e: BeforeUnloadEvent) => { if (recovery.size) { e.preventDefault(); e.returnValue = '' } }
    window.addEventListener('beforeunload', protect)
    return () => { detailRead.current?.abort(); historyRead.current?.abort(); queueRead.current?.abort(); write.current?.abort(); window.removeEventListener('beforeunload', protect) }
  }, [recovery])
  const cursor = cursors.at(-1)
  useEffect(() => {
    if (denied.current) return
    const controller = new AbortController(); queueRead.current = controller; setLoading(true)
    void api.queue(filter, cursor, controller.signal).then(value => { if (!controller.signal.aborted) setQueue(value) }).catch(cause => { if (!controller.signal.aborted) { setQueue(empty); fail(cause) } }).finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [api, filter, cursor, refresh, fail])
  useEffect(() => {
    if (!selected || denied.current || write.current) return
    const controller = new AbortController(); detailRead.current = controller; setDetailLoading(true)
    void api.detail(selected, controller.signal).then(value => { if (!controller.signal.aborted) setDetail(value) }).catch(cause => { if (!controller.signal.aborted) { setDetail(null); fail(cause) } }).finally(() => { if (!controller.signal.aborted) setDetailLoading(false) })
    return () => controller.abort()
  }, [api, selected, detailRefresh, fail])
  function select(target: BillReviewTarget) {
    if (write.current || denied.current) return
    abortDetails(); focusDetail.current = true; setSelected(target); setDetail(null); setDetailLoading(true); setHistoryLoading(false); setDetailRefresh(v => v + 1); setError(''); setConfirmation('')
  }
  async function moreHistory() {
    if (!selected || !detail || detail.next_cursor === null || historyLoading || write.current) return
    const controller = new AbortController(); historyRead.current?.abort(); historyRead.current = controller; setHistoryLoading(true)
    try {
      const page = await api.events(selected, detail.next_cursor, controller.signal)
      if (!controller.signal.aborted) setDetail({ ...detail, events: [...detail.events, ...page.items], has_more: page.has_more, next_cursor: page.next_cursor })
    } catch (cause) { if (!controller.signal.aborted) fail(cause) }
    finally { if (!controller.signal.aborted) setHistoryLoading(false) }
  }
  async function execute(command: BillReviewPending, recover = false) {
    if (denied.current || write.current || !recover && recovery.size) return
    abortDetails(); setDetailLoading(false); setHistoryLoading(false)
    const controller = new AbortController(); write.current = controller; setBusy(true); setError(''); setConfirmation('')
    recovery.set(command.input.client_request_id, command); setPending([...recovery.values()])
    let submitting = !recover
    try {
      let result = null
      if (recover) { try { result = await api.recover(command, controller.signal) } catch (cause) { if (!missingRecovery(cause, 'PURCHASE_NOT_FOUND')) throw cause } }
      if (controller.signal.aborted) return
      if (!result) { submitting = true; result = await api.submit(command, controller.signal) }
      if (controller.signal.aborted) return
      const e = result.event, item = result.current.item
      if (e.client_request_id !== command.input.client_request_id || e.version !== command.input.expected_version + 1 || e.action !== command.input.action || e.note !== command.input.note || item.reconciliation_id !== command.target.reportId || item.entry.ordinal !== command.target.ordinal) throw new CommerceError(0, 'invalid')
      recovery.delete(command.input.client_request_id); setPending([...recovery.values()]); focusDetail.current = recover; setSelected(command.target); setDetail(result.current); setRefresh(v => v + 1)
      setDrafts(old => ({ ...old, [billReviewKey(command.target)]: '' }))
      setConfirmation(`已确认原操作「${actions[e.action]}」为第 ${e.version} 次记录；当前为第 ${item.review.version} 次记录，${states[item.review.state]}。`)
    } catch (cause) {
      if (!controller.signal.aborted) {
        if (submitting && definiteAdmissionFailure(cause)) { recovery.delete(command.input.client_request_id); setPending([...recovery.values()]); setDetail(null); setDetailRefresh(v => v + 1); setRefresh(v => v + 1) }
        fail(cause)
      }
    } finally { if (!controller.signal.aborted) setBusy(false); if (write.current === controller) write.current = null }
  }
  const key = selected ? billReviewKey(selected) : '', note = drafts[key] ?? '', normalized = normalizeAfterSaleText(note)
  const canWrite = !!detail && !!selected && normalized !== null && !pending.length && !busy && !detailLoading && detail.item.review.version < 100
  const submit = (operation: BillReviewAction) => { if (canWrite) void execute({ target: selected!, input: { client_request_id: crypto.randomUUID(), expected_version: detail!.item.review.version, action: operation, note: normalized! } }) }
  return <main className="commerce-main reconciliation-workspace payment-review-workspace">
    <div className="commerce-heading"><div><p className="eyebrow">商家对账</p><h1>差异处理</h1><p>跟进账单差异，保留核对过程与处理结论。</p></div><button disabled={busy} onClick={() => { abortDetails(); setDetail(null); setError(''); setRefresh(v => v + 1); setDetailRefresh(v => v + 1) }}>刷新差异记录</button></div>
    <p className="muted reconciliation-boundary">人工记录用于说明核对进展。原交易快照保持不变；记录结论不代表资金已修复、退款已到账或银行结算完成。</p>
    {error && <p role="alert" className="safe-error">{error}</p>}
    {confirmation && <SuccessNotice eventKey={`bill-review:${selected?.reportId}:${selected?.ordinal}:${confirmation}`} title="处理记录已保存" detail={confirmation} />}
    {!!pending.length && <section className="commerce-card payment-recovery" aria-label="待恢复处理请求"><h2>原处理结果待确认</h2><p>先查询原请求，仅在确认未保存后才重新提交原操作。</p>{pending.map(p => <div key={p.input.client_request_id}><p>差异 #{p.target.ordinal} · {actions[p.input.action]} · 原说明：{p.input.note}</p><button disabled={busy} onClick={() => void execute(p, true)}>查询并恢复原处理请求</button></div>)}</section>}
    <div className="reconciliation-grid"><section className="commerce-card purchase-panel" aria-label="差异队列"><h2>待跟进差异</h2>
      <label className="payment-review-filter">处理范围<select value={filter} onChange={e => { queueRead.current?.abort(); setQueue(empty); setCursors([null]); setFilter(e.target.value as BillReviewFilter) }}><option value="attention">未处理与核对中</option><option value="recorded">已记录结论</option><option value="all">全部差异</option></select></label>
      {loading ? <p role="status">正在读取差异队列…</p> : !queue.items.length ? <p className="muted">当前范围没有待显示的差异。</p> : queue.items.map(item => <article className="payment-review-operation" key={`${item.reconciliation_id}:${item.entry.ordinal}`}><h3>{item.bill_date} · {issues[item.entry.issue]}</h3><p>{states[item.review.state]} · {item.entry.trade_no}</p><p>渠道 {amount(item.entry.channel_amount_minor)} / 本地 {amount(item.entry.local_amount_minor)}</p><button disabled={busy} aria-pressed={selected?.reportId === item.reconciliation_id && selected.ordinal === item.entry.ordinal} onClick={() => select({ reportId: item.reconciliation_id, ordinal: item.entry.ordinal })}>处理差异 · {item.bill_date} #{item.entry.ordinal}</button></article>)}
      <div className="payment-review-pagination"><button disabled={loading || cursors.length === 1} onClick={() => { queueRead.current?.abort(); setQueue(empty); setCursors(old => old.slice(0, -1)) }}>上一页差异</button><span>第 {cursors.length} 页</span><button disabled={loading || !queue.has_more} onClick={() => { queueRead.current?.abort(); setQueue(empty); setCursors(old => [...old, queue.next_cursor]) }}>下一页差异</button></div>
    </section><section className="commerce-card purchase-panel" aria-label="差异详情"><h2 ref={detailTitle} tabIndex={-1}>差异详情</h2>
      {detailLoading && <p role="status">正在读取差异详情…</p>}{!selected && <p className="muted">选择差异，查看原交易事实与人工处理记录。</p>}
      {detail && <><h3>{detail.item.bill_date} · #{detail.item.entry.ordinal} · {issues[detail.item.entry.issue]}</h3><h4>原交易快照</h4><p>{detail.item.entry.trade_no}</p>{detail.item.entry.refund_no && <p>退款单号：{detail.item.entry.refund_no}</p>}{detail.item.entry.order_no && <p>本地订单：{detail.item.entry.order_no}</p>}
        <dl className="reconciliation-facts"><div><dt>渠道金额</dt><dd>{amount(detail.item.entry.channel_amount_minor)}</dd></div><div><dt>本地金额</dt><dd>{amount(detail.item.entry.local_amount_minor)}</dd></div><div><dt>渠道状态</dt><dd>{detail.item.entry.channel_state ?? '暂无记录'}</dd></div><div><dt>本地状态</dt><dd>{detail.item.entry.local_state ?? '暂无记录'}</dd></div><div><dt>渠道时间</dt><dd>{time(detail.item.entry.occurred_at)}</dd></div><div><dt>本地渠道时间</dt><dd>{time(detail.item.entry.local_occurred_at)}</dd></div></dl>
        <h3>人工核对 · {states[detail.item.review.state]}</h3><p className="muted">当前第 {detail.item.review.version} 次记录 · 更新 {time(detail.item.review.updated_at)}</p>
        <div className="reconciliation-form"><label>核对说明<textarea value={note} disabled={busy || !!pending.length} onChange={e => setDrafts(old => ({ ...old, [key]: e.target.value }))} aria-describedby="bill-review-note-help" /></label><p id="bill-review-note-help" className="muted">填写 1–500 字说明，请使用单段文字。每次操作都会保留说明与操作人。</p>
          <div className="editor-actions">{detail.item.review.state === 'unreviewed' ? <button className="primary" disabled={!canWrite} onClick={() => submit('begin')}>开始核对</button> : <><button className="primary" disabled={!canWrite} onClick={() => submit(detail.item.review.state === 'recorded' ? 'reopen' : 'record')}>{detail.item.review.state === 'recorded' ? '重新核对' : '记录结论'}</button><button disabled={!canWrite} onClick={() => submit('note')}>补充说明</button></>}</div>
        </div>{busy && <p role="status">正在保存处理记录…</p>}{detail.item.review.version >= 100 && <p>此差异已达到 100 次记录上限，可继续查看完整历史。</p>}
        <h3>处理历史</h3>{!detail.events.length ? <p className="muted">尚无人工处理记录。</p> : detail.events.map(e => <article className="reconciliation-entry" key={e.version}><h4>第 {e.version} 次 · {actions[e.action]}</h4><p>{e.note}</p><p className="muted">{e.actor_subject} · {time(e.created_at)} · {states[e.before_state]} → {states[e.after_state]}</p></article>)}
        {detail.has_more && <button disabled={historyLoading || busy} onClick={() => void moreHistory()}>{historyLoading ? '正在读取历史…' : '加载更早处理记录'}</button>}
        <details><summary>报告与处理标识</summary><p>报告：{detail.item.reconciliation_id}</p><p>处理记录：{detail.item.review.case_id ?? '尚未开始'}</p></details>
      </>}
    </section></div>
  </main>
}
