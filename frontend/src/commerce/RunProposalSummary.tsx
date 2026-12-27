import { useEffect, useState } from 'react'
import { CommerceError, confirmedAccessDenied } from './api'
import type { CommerceApi, Proposal, Role } from './api'
import type { RunProposal, RunProposalApi } from './runProposalApi'
import { Icon } from '../components/Icon'
import { money } from '../components/ResultCards'
import type { BusinessTaskState, TaskStateReporter } from '../components/AssistantWorkbench'
import type { RunSummaryContext } from '../App'
import { ProductPhoto } from './ProductPhoto'
import { readCatalogPublication } from './catalogPublication'
import type { CatalogPublicationFact } from './catalogPublication'
import { readCatalogConfirmation } from './catalogCompletion'
import type { CatalogRunCompletion } from './catalogCompletion'
import type { DispatchProposal, DispatchProposalApi } from './dispatchProposalApi'
import { readDispatchReceipts } from './dispatchPresentation'

export interface CatalogReadyEvent { runId: string; item: RunProposal; proposal: Proposal; source: RunSummaryContext }
export interface CatalogSourceEvent extends CatalogReadyEvent { completeSet: boolean; role: Role }
export interface CatalogCompletionEvent { runId: string; source: RunSummaryContext; completion: CatalogRunCompletion | null; role: Role }
export interface DispatchSourceEvent { runId: string; source: RunSummaryContext; items: RunProposal[]; role: Role; complete: boolean }
export interface DispatchCompletionEvent { runId: string; source: RunSummaryContext; receipts: DispatchProposal[]; role: Role }

const labels = { aftersale: '售后申请方案', catalog: '商品调整方案', cart: '购物车调整方案', dispatch: '订单发货方案', image: '商品图片方案' }
const statuses = { confirmed: '申请已提交', pending: '等待你审批', applied: '已执行', accepted: '已提交任务', rejected: '已拒绝', expired: '已过期', stale: '内容已变化' }
const operations = { create: '新建商品草稿', update: '保存商品草稿', publish: '发布商品', unpublish: '下架商品', archive: '归档商品' }
const amount = (value: number | null, currency: string | null) => money(value, currency).replace(/^CNY\s*/, '¥')
function currentStatus(item: RunProposal, proposal?: Proposal): BusinessTaskState {
  const status = proposal?.status ?? item.status
  return status === 'pending' && Date.parse(proposal?.expires_at ?? item.expires_at) <= Date.now() ? 'expired' : status
}

export function RunProposalSummary({ runId, api, commerce, role, open, onViewProduct, onForbidden, refresh = 0, onState, source, onCatalogReady, onCatalogSource, onCatalogCompletion, onPublication, onDispatchSource, dispatchApi, dispatchCompletion, onDispatchCompletion, restoreDispatch = false }: { runId: string; api: RunProposalApi; commerce: CommerceApi; role: Role; open: (item: RunProposal) => void; onViewProduct?: (productId: string) => void; onForbidden: () => void; refresh?: number; onState?: TaskStateReporter; source?: RunSummaryContext; onCatalogReady?: (event: CatalogReadyEvent) => void; onCatalogSource?: (event: CatalogSourceEvent) => void; onCatalogCompletion?: (event: CatalogCompletionEvent) => void; onPublication?: (runId: string, fact: CatalogPublicationFact, source?: RunSummaryContext) => void; onDispatchSource?: (event: DispatchSourceEvent) => void; dispatchApi?: DispatchProposalApi; restoreDispatch?: boolean; dispatchCompletion?: DispatchProposal[] | null; onDispatchCompletion?: (event: DispatchCompletionEvent) => void }) {
  const [items, setItems] = useState<RunProposal[]>([]), [catalog, setCatalog] = useState<Map<string, Proposal>>(new Map()), [error, setError] = useState('')
  const [publications, setPublications] = useState<Map<string, CatalogPublicationFact>>(new Map())
  const [completeSet, setCompleteSet] = useState(false)
  const { fresh, requestId, sessionId, selectionVersion } = source ?? {}
  const checkPublication = !!onPublication || !!onViewProduct || !!onCatalogCompletion
  useEffect(() => {
    const controller = new AbortController()
    const context = sessionId ? { fresh: !!fresh, requestId: requestId ?? '', sessionId, selectionVersion: selectionVersion ?? 0 } : null
    setItems([]); setCatalog(new Map()); setPublications(new Map()); setCompleteSet(false); setError('')
    if (context) onCatalogCompletion?.({ runId, source: context, completion: null, role })
    void api.read(runId, null, controller.signal).then(async result => {
      if (controller.signal.aborted) return
      if (result.run_id !== runId) throw new CommerceError(0, 'invalid')
      if (result.access_role !== role) { onForbidden(); return }
      setItems(result.items)
      if (context && result.items.some(item => item.kind === 'dispatch')) onDispatchSource?.({ runId, source: context, items: result.items.filter(item => item.kind === 'dispatch'), role, complete: !result.has_more && result.items.every(item => item.kind === 'dispatch') })
      if (restoreDispatch && context && role === 'catalog_manager' && dispatchApi && onDispatchCompletion && !result.has_more && result.items.length > 0 && result.items.length <= 8 && result.items.every(item => item.kind === 'dispatch' && item.status === 'applied')) {
        const originals = await Promise.allSettled(result.items.map(item => dispatchApi.get(item.proposal_id, controller.signal)))
        if (controller.signal.aborted) return
        const denied = originals.find(value => value.status === 'rejected' && confirmedAccessDenied(value.reason))
        if (denied?.status === 'rejected') { setItems([]); onForbidden(); return }
        const receipts = originals.every(value => value.status === 'fulfilled') ? readDispatchReceipts(originals.flatMap(value => value.status === 'fulfilled' ? [value.value] : []), result.items.map(item => item.proposal_id)) : null
        if (receipts) onDispatchCompletion({ runId, source: context, receipts, role })
      }
      const details = await Promise.allSettled(result.items.filter(item => item.kind === 'catalog').map(async item => {
        const proposal = await commerce.proposal(item.proposal_id, controller.signal)
        if (proposal.proposal_id !== item.proposal_id) throw new CommerceError(0, 'invalid')
        return [item.proposal_id, proposal] as const
      }))
      if (controller.signal.aborted) return
      if (details.some(result => result.status === 'rejected' && confirmedAccessDenied(result.reason))) { setItems([]); setCatalog(new Map()); onForbidden(); return }
      const proposals = new Map(details.flatMap(result => result.status === 'fulfilled' ? [result.value] : []))
      setCatalog(proposals)
      const complete = result.has_more === false && result.items.length === 1 && result.items[0].kind === 'catalog' && details.every(value => value.status === 'fulfilled')
      setCompleteSet(complete)
      if (context) for (const item of result.items) {
        const proposal = item.kind === 'catalog' ? proposals.get(item.proposal_id) : null
        if (proposal) onCatalogSource?.({ runId, item, proposal, source: context, completeSet: complete, role })
      }
      const ready = result.items.flatMap(item => {
        const proposal = proposals.get(item.proposal_id)
        return item.kind === 'catalog' && proposal?.status === 'pending' && Date.parse(proposal.expires_at) > Date.now() ? [{ item, proposal }] : []
      })
      if (fresh && requestId && sessionId && selectionVersion !== undefined && result.has_more === false && result.items.length === 1
        && details.every(value => value.status === 'fulfilled') && ready.length === 1) {
        onCatalogReady?.({ runId, ...ready[0], source: { fresh, requestId, sessionId, selectionVersion } })
      }
      let facts: CatalogPublicationFact[] = []
      if (checkPublication) {
        const checked = await Promise.allSettled([...proposals.values()].filter(p => p.status === 'applied' && p.input.operation === 'update').map(p => readCatalogPublication(p, commerce, controller.signal)))
        if (controller.signal.aborted) return
        if (checked.some(value => value.status === 'rejected' && confirmedAccessDenied(value.reason))) { setItems([]); setCatalog(new Map()); setPublications(new Map()); onForbidden(); return }
        facts = checked.flatMap(value => value.status === 'fulfilled' && value.value ? [value.value] : [])
        setPublications(new Map(facts.map(fact => [fact.proposalId, fact])))
        if (checked.some(value => value.status === 'rejected')) setError('发布结果暂时无法核对，可稍后刷新提案。')
      }
      const confirmation = complete ? readCatalogConfirmation(proposals.get(result.items[0].proposal_id)!) : null
      if (context && confirmation) onCatalogCompletion?.({ runId, source: context, completion: { ...confirmation, publication: facts.find(fact => fact.proposalId === confirmation.proposalId) ?? null }, role })
      for (const fact of facts) onPublication?.(runId, fact, context ?? undefined)
    }).catch(cause => {
      if (controller.signal.aborted) return
      if (confirmedAccessDenied(cause)) { setItems([]); onForbidden(); return }
      if (cause instanceof CommerceError && cause.status === 404) { setItems([]); return }
      setError('关联方案暂时无法读取，可从待确认操作中核对。')
    })
    return () => controller.abort()
  }, [api, commerce, runId, role, onForbidden, refresh, fresh, requestId, sessionId, selectionVersion, onCatalogReady, onCatalogSource, onCatalogCompletion, onPublication, checkPublication, onDispatchSource, dispatchApi, onDispatchCompletion, restoreDispatch])
  useEffect(() => {
    const states = items.map(item => currentStatus(item, catalog.get(item.proposal_id)))
    const priority: BusinessTaskState[] = ['pending', 'stale', 'expired', 'rejected', 'accepted', 'applied']
    onState?.(runId, priority.find(state => states.includes(state) && (state !== 'applied' || completeSet)) ?? null)
  }, [items, catalog, runId, onState, completeSet])
  if (!items.length) return error ? <p className="summary-read-error">{error}</p> : null
  return <div className="inline-proposal-summaries">{items.map(item => {
    const proposal = catalog.get(item.proposal_id), content = proposal?.input.content ?? proposal?.before
    const changedPrice = proposal?.input.operation === 'update' && !!proposal.before && !!content && content.price_minor !== proposal.before.price_minor
    const status = currentStatus(item, proposal)
    const dispatchConfirmed = item.kind === 'dispatch' && !!dispatchCompletion && !!readDispatchReceipts(dispatchCompletion, items.every(row => row.kind === 'dispatch') ? items.map(row => row.proposal_id) : [])
    const publication = publications.get(item.proposal_id)
    const prior = publication?.priorPublished
    const percentage = publication
      ? prior && prior.priceMinor > 0 && prior.currency === publication.currency ? (publication.priceMinor - prior.priceMinor) / prior.priceMinor * 100 : null
      : changedPrice && proposal.before!.price_minor > 0 && content!.currency === proposal.before!.currency ? (content!.price_minor - proposal.before!.price_minor) / proposal.before!.price_minor * 100 : null
    const image = content?.images?.[0] ?? proposal?.before?.images?.[0]
    return <section className="inline-proposal-summary" aria-label={changedPrice ? '商品价格调整方案' : labels[item.kind]} key={`${item.kind}:${item.proposal_id}`}>
      <div className="summary-heading"><h3>{changedPrice ? '商品价格调整方案' : labels[item.kind]}</h3><span className={`summary-status summary-${publication || dispatchConfirmed ? 'applied' : status}`}><Icon name={status === 'pending' && !dispatchConfirmed ? 'clock' : 'shield'} />{publication ? '修改已发布' : dispatchConfirmed ? '提案确认成功' : statuses[status]}</span><button onClick={() => publication && onViewProduct ? onViewProduct(publication.productId) : open(item)}>{publication && onViewProduct ? '查看商品' : '查看详情'}<Icon name="arrow" /></button></div>
      <div className="summary-product">{image && <ProductPhoto image={image} />}<p>{dispatchConfirmed ? '已发货，已核对本笔发货回执。' : proposal ? `${content?.name ?? proposal.before?.name ?? '商品'} · ${operations[proposal.input.operation]}` : status === 'pending' ? '已生成可核对的操作方案，确认后执行。' : `操作方案${statuses[status]}，可查看明细核对记录。`}</p></div>
      <dl className="summary-metrics"><div><dt>涉及商品</dt><dd>{item.kind === 'catalog' ? '1 个' : '查看方案明细'}</dd></div>
        {content && <div><dt>方案售价</dt><dd>{amount(content.price_minor, content.currency)}</dd></div>}
        {(publication || percentage !== null) && <div><dt>{publication ? '商城价格涨跌幅' : '草稿价格调整幅度'}</dt><dd>{percentage !== null
          ? `${percentage > 0 ? '+' : percentage < 0 ? '−' : ''}${Math.abs(percentage).toLocaleString('zh-CN', { maximumFractionDigits: publication ? 2 : 1 })}%`
          : !prior ? '原商城售价暂无法核对' : prior.currency !== publication!.currency ? '币种不同，不计算涨跌幅' : '原售价为零，不计算涨跌幅'}</dd></div>}
        <div><dt>执行方式</dt><dd>{publication ? '修改已发布' : dispatchConfirmed ? '已登记发货' : status !== 'pending' ? statuses[status] : proposal?.input.operation === 'update' ? '确认后保存草稿' : '核对后确认执行'}</dd></div></dl>
      {!publication && proposal?.input.operation === 'update' && (status === 'pending' || status === 'applied') && <p className="summary-footnote">商城内容在发布修改后更新。</p>}
      {error && <p className="summary-read-error">{error}</p>}
    </section>
  })}</div>
}
