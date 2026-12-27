import { useSuccessFeedback } from './SuccessNotice'
import { useCallback, useEffect, useRef, useState } from 'react'
import { usePageContext } from '../context/UiContext'
import { money } from '../components/ResultCards'
import { CommerceError, confirmedAccessDenied } from './api'
import type { Page } from './api'
import { definiteAdmissionFailure, missingRecovery } from './recoveryErrors'
import { normalizeRecheckReason } from './refundReviewApi'
import type { BillFailure, EntryFilter, EntryPage, ReconciliationApi, ReconciliationConfig, ReconciliationDetail, ReconciliationEntry, ReconciliationInput, ReconciliationSummary } from './reconciliationApi'
import type { BillReviewTarget } from './reconciliationReviewApi'
import './reconciliations.css'

export const billMessages: Record<BillFailure, string> = {
  BILL_UNAVAILABLE: '交易账单渠道暂不可用，请稍后恢复原请求。', BILL_NOT_READY: '渠道账单尚未生成，请稍后创建新的对账快照。',
  BILL_VERIFICATION_FAILED: '交易账单认证或完整性校验未通过，本次未保存对账结果。', BILL_FORMAT_UNSUPPORTED: '渠道账单格式暂不支持，本次未保存对账结果。',
  BILL_TOO_LARGE: '账单或本地记录超过单次处理上限，本次未截断保存。', BILL_SCOPE_CONFLICT: '账单账户归属存在冲突，本次未保存任何交易明细，请由管理员核实配置。',
  BILL_STORAGE_UNAVAILABLE: '对账存储暂不可用，请保留并恢复原请求。', BILL_CONFLICT: '存在进行中的对账或原请求内容冲突，请刷新历史记录并核对。',
  BILL_CAPACITY: '对账频率或记录数量已达到限额，请稍后重试。', BILL_INVALID: '对账日期或原因不符合规则，请刷新可用日期后核对。',
}
const outcomes = { balanced: '记录一致', differences: '存在差异', incomplete: '覆盖不完整', no_statement: '渠道无账单' }
const states = { queued: '已排队', running: '正在核对', succeeded: '已完成', failed: '对账失败', cancelled: '已取消' }
const issueLabels = { matched: '记录匹配', missing_local: '本地未登记', missing_channel: '渠道账单缺失', amount_mismatch: '金额不一致', identity_mismatch: '交易归属或编号不一致', state_mismatch: '状态不一致', date_mismatch: '交易日期不一致', undated_local: '缺少渠道时间', unsupported_trade: '暂不支持的交易类型' }
const emptyReports: Page<ReconciliationSummary> = { items: [], has_more: false, next_cursor: null }, emptyEntries: EntryPage = { items: [], has_more: false, next_cursor: null }
const active = (report: ReconciliationSummary) => report.state === 'queued' || report.state === 'running'
const time = (value: string | null) => value ? new Date(value).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai' }) : '暂无'
const amount = (value: number | null) => value === null ? '暂无' : money(value, 'CNY')
const message = (cause: unknown) => cause instanceof CommerceError ? billMessages[cause.code as BillFailure] ?? cause.message : '暂时无法确认对账结果，请恢复原请求或刷新记录。'

export function Reconciliations({ api, recovery, onForbidden, onPayment, onRefund, onReview }: { api: ReconciliationApi; onReview?: (target: BillReviewTarget) => void; recovery: Map<string, ReconciliationInput>; onForbidden: () => void; onPayment: (id: string) => void; onRefund: (id: string) => void }) {
  const success = useSuccessFeedback()
  const [config, setConfig] = useState<ReconciliationConfig | null>(null), [billDate, setBillDate] = useState(''), [reason, setReason] = useState('')
  const [reports, setReports] = useState(emptyReports), [cursors, setCursors] = useState<(string | null)[]>([null]), [refresh, setRefresh] = useState(0), [loading, setLoading] = useState(true)
  const [selected, setSelected] = useState<string | null>(null), [detail, setDetail] = useState<ReconciliationDetail | null>(null), [detailRefresh, setDetailRefresh] = useState(0), [detailLoading, setDetailLoading] = useState(false)
  const [filter, setFilter] = useState<EntryFilter>('differences'), [entryCursors, setEntryCursors] = useState<(number | null)[]>([null]), [entries, setEntries] = useState(emptyEntries), [entriesLoading, setEntriesLoading] = useState(false)
  usePageContext('reconciliations', { filters: { status: filter } })
  const [pending, setPending] = useState(() => [...recovery.values()]), [busy, setBusy] = useState(false), [error, setError] = useState(''), [visible, setVisible] = useState(() => document.visibilityState !== 'hidden')
  const denied = useRef(false), writes = useRef<AbortController | null>(null), reads = useRef(new Set<AbortController>())
  const fail = useCallback((cause: unknown) => {
    setError(message(cause))
    if (confirmedAccessDenied(cause)) {
      denied.current = true; writes.current?.abort(); reads.current.forEach(c => c.abort()); recovery.clear(); setPending([]); setReports(emptyReports); setDetail(null); setEntries(emptyEntries); setReason(''); setBillDate(''); setConfig(null); onForbidden()
    }
  }, [onForbidden, recovery])
  useEffect(() => {
    const controllers = reads.current
    const change = () => setVisible(document.visibilityState !== 'hidden')
    const protect = (e: BeforeUnloadEvent) => { if (recovery.size) { e.preventDefault(); e.returnValue = '' } }
    document.addEventListener('visibilitychange', change); window.addEventListener('beforeunload', protect)
    return () => { writes.current?.abort(); controllers.forEach(c => c.abort()); document.removeEventListener('visibilitychange', change); window.removeEventListener('beforeunload', protect) }
  }, [recovery])
  const cursor = cursors.at(-1)
  useEffect(() => {
    if (!visible || denied.current) return
    const controller = new AbortController(), controllers = reads.current; controllers.add(controller)
    setLoading(true)
    void api.config(controller.signal).then(value => { if (!controller.signal.aborted) { setConfig(value); setBillDate(old => old || value.max_bill_date) } }).catch(cause => { if (!controller.signal.aborted) { setConfig(null); fail(cause) } })
    void api.list(cursor, controller.signal).then(value => { if (!controller.signal.aborted) setReports(value) }).catch(cause => { if (!controller.signal.aborted) { setReports(emptyReports); fail(cause) } }).finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => { controller.abort(); controllers.delete(controller) }
  }, [api, cursor, refresh, visible, fail])
  useEffect(() => {
    if (!selected || !visible || denied.current || busy) return
    const controller = new AbortController(), controllers = reads.current; controllers.add(controller)
    let timer: ReturnType<typeof setTimeout> | undefined
    async function poll(initial = false) {
      if (initial) setDetailLoading(true)
      try {
        const value = await api.detail(selected!, controller.signal)
        if (controller.signal.aborted) return
        setDetail(value)
        setReports(old => ({ ...old, items: old.items.map(r => r.reconciliation_id === value.report.reconciliation_id ? value.report : r) }))
        if (active(value.report)) timer = setTimeout(() => void poll(), 2000)
      } catch (cause) { if (!controller.signal.aborted) fail(cause) }
      finally { if (!controller.signal.aborted) setDetailLoading(false) }
    }
    void poll(true)
    return () => { controller.abort(); controllers.delete(controller); clearTimeout(timer) }
  }, [api, selected, detailRefresh, visible, busy, fail])
  const completedId = detail?.report.state === 'succeeded' ? detail.report.reconciliation_id : null, entryCursor = entryCursors.at(-1)
  useEffect(() => {
    if (!completedId || !visible || denied.current) return
    const controller = new AbortController(), controllers = reads.current; controllers.add(controller); setEntriesLoading(true)
    void api.entries(completedId, filter, entryCursor, controller.signal).then(value => { if (!controller.signal.aborted) setEntries(value) }).catch(cause => { if (!controller.signal.aborted) { setEntries(emptyEntries); fail(cause) } }).finally(() => { if (!controller.signal.aborted) setEntriesLoading(false) })
    return () => { controller.abort(); controllers.delete(controller) }
  }, [api, completedId, filter, entryCursor, detailRefresh, visible, fail])
  function select(id: string) { setSelected(id); setDetail(null); setEntries(emptyEntries); setEntryCursors([null]); setFilter('differences'); setDetailRefresh(v => v + 1); setError('') }
  async function execute(input: ReconciliationInput, recover = false) {
    if (denied.current || writes.current || !visible || !recover && recovery.size) return
    const controller = new AbortController(); writes.current = controller; recovery.set(input.client_request_id, input); setPending([...recovery.values()]); setBusy(true); setError('')
    let stage = recover ? 'read' : 'submit'
    try {
      let result: ReconciliationDetail | null = null
      if (recover) { try { result = await api.recover(input.client_request_id, controller.signal) } catch (cause) { if (!missingRecovery(cause, 'PURCHASE_NOT_FOUND')) throw cause } }
      if (controller.signal.aborted) return
      if (!result) { stage = 'submit'; result = await api.submit(input, controller.signal) }
      if (controller.signal.aborted) return
      if (result.client_request_id !== input.client_request_id || result.reason !== input.reason || result.report.bill_date !== input.bill_date) throw new CommerceError(0, 'invalid')
      success({ eventKey: `reconciliation:${input.client_request_id}`, title: recover ? '原对账请求已确认' : '对账请求提交成功', detail: '请求已记录，处理结果及差异请以最新对账记录为准。' })
      recovery.delete(input.client_request_id); setPending([...recovery.values()]); select(result.report.reconciliation_id); setDetail(result); setRefresh(v => v + 1); if (!recover) setReason('')
    } catch (cause) {
      if (!controller.signal.aborted) {
        if (stage === 'submit' && definiteAdmissionFailure(cause)) { recovery.delete(input.client_request_id); setPending([...recovery.values()]); setRefresh(v => v + 1) }
        fail(cause)
      }
    } finally { if (!controller.signal.aborted) setBusy(false); if (writes.current === controller) writes.current = null }
  }
  const normalized = normalizeRecheckReason(reason), canSubmit = config?.enabled && billDate >= config.min_bill_date && billDate <= config.max_bill_date && normalized && !pending.length && !busy
  return <main className="commerce-main reconciliation-workspace payment-review-workspace">
    <div className="commerce-heading"><div><p className="eyebrow">商家对账</p><h1>交易账单</h1><p>按交易日核对微信支付与退款，保留每次不可变的对账快照。</p></div><button onClick={() => { setError(''); setRefresh(v => v + 1); setDetailRefresh(v => v + 1) }} disabled={busy}>刷新账单记录</button></div>
    <p className="muted reconciliation-boundary">“记录一致”仅指本次交易账单快照，不代表银行余额或退款实际到账。创建新报告不会覆盖历史快照，也不会执行资金操作。</p>
    {error && <p role="alert" className="safe-error">{error}</p>}
    {pending.length > 0 && <section className="commerce-card payment-recovery" aria-label="待恢复对账请求"><h2>原请求结果待确认</h2><p>请先查询原请求；仅在确认原请求不存在时，才使用原日期、原因和标识重新提交。</p>{pending.map(input => <div key={input.client_request_id}><p>原账单日：{input.bill_date} · 原对账原因：{input.reason}</p><button disabled={busy || !visible} onClick={() => void execute(input, true)}>查询并恢复原对账请求</button></div>)}</section>}
    <div className="reconciliation-grid"><div>
      <section className="commerce-card purchase-panel" aria-label="创建对账快照"><h2>创建对账快照</h2><p className="muted">交易日按北京时间（Asia/Shanghai）支付成功或退款受理时间计算。</p>
        {!config ? <p>正在读取可用账单日期；可刷新重试。</p> : !config.enabled ? <p>当前未启用此账户的账单获取，可继续查看已保存历史。</p> : <form className="reconciliation-form" onSubmit={e => { e.preventDefault(); if (canSubmit) void execute({ client_request_id: crypto.randomUUID(), bill_date: billDate, reason: normalized! }) }}>
          <label>账单日期<input type="date" value={billDate} min={config.min_bill_date} max={config.max_bill_date} disabled={busy || pending.length > 0} onChange={e => setBillDate(e.target.value)} required /></label>
          <p className="muted">可用范围 {config.min_bill_date} 至 {config.max_bill_date}，以服务器时间为准。</p>
          <label>对账原因<textarea value={reason} maxLength={200} disabled={busy || pending.length > 0} onChange={e => setReason(e.target.value)} placeholder="例如：核对每日交易记录" required /></label>
          <button className="primary" type="submit" disabled={!canSubmit}>创建交易账单快照</button>
        </form>}
      </section>
      <section className="commerce-card purchase-panel" aria-label="对账历史"><h2>对账历史</h2>{loading ? <p role="status">正在读取对账记录…</p> : !reports.items.length ? <p className="muted">暂无已保存的对账记录。</p> : reports.items.map(report => <article className="payment-review-operation" key={report.reconciliation_id}><h3>{report.bill_date} · {report.outcome ? outcomes[report.outcome] : states[report.state]}</h3><p>{report.total_count} 条记录 · {report.difference_count} 条差异 · {report.undated_local_count} 条缺少渠道时间</p><p className="muted">创建 {time(report.created_at)}</p><button aria-pressed={selected === report.reconciliation_id} onClick={() => select(report.reconciliation_id)}>查看对账快照 · {report.bill_date}</button></article>)}
        <div className="payment-review-pagination"><button disabled={loading || cursors.length === 1} onClick={() => { setReports(emptyReports); setCursors(old => old.slice(0, -1)) }}>上一页报告</button><span>第 {cursors.length} 页</span><button disabled={loading || !reports.has_more} onClick={() => { setReports(emptyReports); setCursors(old => [...old, reports.next_cursor]) }}>下一页报告</button></div>
      </section>
    </div><section className="commerce-card purchase-panel" aria-label="对账快照详情"><h2>对账快照详情</h2>
      {detailLoading && <p role="status">正在读取对账快照…</p>}{!selected && <p className="muted">选择历史报告，或创建新的账单对账快照。</p>}
      {detail && <><h3 role="status">{detail.report.bill_date} · {detail.report.outcome ? outcomes[detail.report.outcome] : states[detail.report.state]}</h3><p>对账原因：{detail.reason}</p><p className="muted">创建 {time(detail.report.created_at)} · 快照 {time(detail.snapshot_at)}（北京时间）</p>
        {active(detail.report) && <p>正在取得渠道账单并核对本地记录，页面将自动刷新结果。</p>}
        {detail.report.failure_code && <p className="safe-error">{billMessages[detail.report.failure_code]}</p>}
        {detail.report.state === 'cancelled' && <p>当前权限或账户执行条件已改变，此次对账已取消。</p>}
        {detail.report.state === 'succeeded' && <><dl className="reconciliation-stats"><div><dt>记录总数</dt><dd>{detail.report.total_count}</dd></div><div><dt>记录匹配</dt><dd>{detail.report.matched_count}</dd></div><div><dt>交易差异</dt><dd>{detail.report.difference_count}</dd></div><div><dt>缺少渠道时间</dt><dd>{detail.report.undated_local_count}</dd></div><div><dt>渠道支付 / 本地支付</dt><dd>{amount(detail.report.bill_payment_minor)} / {amount(detail.report.local_payment_minor)}</dd></div><div><dt>渠道退款 / 本地退款</dt><dd>{amount(detail.report.bill_refund_minor)} / {amount(detail.report.local_refund_minor)}</dd></div></dl>
          {detail.report.undated_local_count > 0 && <p className="reconciliation-warning">部分本地记录缺少渠道时间，无法确定所属交易日；它们不计入本日金额，也不视作本日漏单。</p>}
          {detail.report.outcome === 'no_statement' && <p>渠道已认证确认当日无账单，本地也没有本日交易或缺少渠道时间的待核对记录。</p>}
          <p className="muted">退款状态是出账时的历史快照，后续进展不会改写此报告。</p>
          <label className="payment-review-filter">明细范围<select value={filter} onChange={e => { setEntries(emptyEntries); setEntryCursors([null]); setFilter(e.target.value as EntryFilter) }}><option value="differences">差异与缺少渠道时间</option><option value="all">全部记录</option></select></label>
          {entriesLoading ? <p role="status">正在读取账单明细…</p> : !entries.items.length ? <p className="muted">当前范围没有明细。</p> : entries.items.map(entry => <Entry key={entry.ordinal} onReview={onReview ? () => onReview({ reportId: detail.report.reconciliation_id, ordinal: entry.ordinal }) : undefined} entry={entry} onPayment={onPayment} onRefund={onRefund} />)}
          <div className="payment-review-pagination"><button disabled={entriesLoading || entryCursors.length === 1} onClick={() => { setEntries(emptyEntries); setEntryCursors(old => old.slice(0, -1)) }}>上一页明细</button><span>第 {entryCursors.length} 页</span><button disabled={entriesLoading || !entries.has_more} onClick={() => { setEntries(emptyEntries); setEntryCursors(old => [...old, entries.next_cursor]) }}>下一页明细</button></div>
        </>}
        <details><summary>对账标识与完整性摘要</summary><p>报告：{detail.report.reconciliation_id}</p><p>请求：{detail.client_request_id}</p><p>SHA-256：{detail.sha256 ?? '暂无'}</p><p>渠道 SHA-1：{detail.channel_sha1 ?? '暂无'}</p></details>
      </>}
    </section></div>
  </main>
}
function Entry({ entry, onPayment, onRefund, onReview }: { onReview?: () => void; entry: ReconciliationEntry; onPayment: (id: string) => void; onRefund: (id: string) => void }) {
  return <article className="reconciliation-entry"><h3>#{entry.ordinal} · {{ payment: '支付', refund: '退款', reversal: '撤销' }[entry.kind]} · {issueLabels[entry.issue]}</h3><p>商户单号：{entry.trade_no}</p>{entry.refund_no && <p>商户退款号：{entry.refund_no}</p>}{entry.order_no && <p>本地订单：{entry.order_no}</p>}
    <dl className="reconciliation-facts"><div><dt>渠道金额</dt><dd>{amount(entry.channel_amount_minor)}</dd></div><div><dt>本地金额</dt><dd>{amount(entry.local_amount_minor)}</dd></div><div><dt>渠道状态</dt><dd>{entry.channel_state ?? '暂无'}</dd></div><div><dt>本地状态</dt><dd>{entry.local_state ?? '暂无'}</dd></div><div><dt>渠道时间</dt><dd>{time(entry.occurred_at)}</dd></div><div><dt>本地渠道时间</dt><dd>{time(entry.local_occurred_at)}</dd></div><div><dt>账单手续费</dt><dd>{amount(entry.fee_minor)}</dd></div></dl>
    <div className="editor-actions">{entry.issue !== 'matched' && onReview && <button onClick={onReview}>处理此差异</button>}{entry.payment_id && <button onClick={() => onPayment(entry.payment_id!)}>查看本地支付记录</button>}{entry.refund_id && <button onClick={() => onRefund(entry.refund_id!)}>查看本地退款记录</button>}</div>
  </article>
}
