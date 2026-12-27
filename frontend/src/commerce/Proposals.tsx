import { useSuccessFeedback } from './SuccessNotice'
import { useCallback, useEffect, useRef, useState } from 'react'
import { CommerceError, confirmedAccessDenied, type CommerceApi, type Proposal } from './api'
import { ProductPhoto } from './ProductImages'
import { money } from '../components/ResultCards'
import { CatalogProposalProgress } from './CatalogProposalProgress'
import { AftersaleDialog } from './AftersaleDialog'
import { readCatalogConfirmation } from './catalogCompletion'
import { useProposalAutoReveal } from './useProposalAutoReveal'

const actions = { create: '新建草稿', update: '保存草稿修改', publish: '发布商品', unpublish: '下架商品', archive: '归档商品' }
const statuses: Record<Proposal['status'], string> = { pending: '待确认', applied: '已执行', rejected: '已拒绝', expired: '已过期', stale: '商品已变化，请重新提案' }

export function Proposals({ api, onForbidden, proposalId, onChanged, onEditProduct, onApplied, onDeferPublication }: { api: CommerceApi; proposalId?: string; onForbidden?: () => void; onChanged?: () => void; onEditProduct?: (productId: string, proposal: Proposal) => void; onApplied?: (proposal: Proposal) => void; onDeferPublication?: (proposal: Proposal) => void }) {
  const success = useSuccessFeedback()
  const [items, setItems] = useState<Proposal[]>([]), [error, setError] = useState('')
  const [refresh, setRefresh] = useState(0), [loading, setLoading] = useState(true), [busy, setBusy] = useState(false)
  const action = useRef<AbortController | null>(null), locked = useRef(false), sequence = useRef(0)
  const [denied, setDenied] = useState(false)
  const [executing, setExecuting] = useState<Proposal | null>(null)
  const [publicationChoice, setPublicationChoice] = useState<Proposal | null>(null)
  const activeChoice = useRef<Proposal | null>(null)
  const [initialEntry, setInitialEntry] = useState(true)
  const selected = proposalId && items.length === 1 && items[0].proposal_id === proposalId ? items[0] : null
  const { panelRef, actionsRef, revealSpaceRef } = useProposalAutoReveal({ proposalId, enabled: !!proposalId && initialEntry && !error && !denied && !busy,
    ready: !loading && !!selected && selected.status === 'pending' && Date.parse(selected.expires_at) > Date.now() })
  const revoked = useRef(false), listRead = useRef<AbortController | null>(null)
  const revoke = useCallback(() => {
    if (revoked.current) return
    revoked.current = true; locked.current = true; ++sequence.current
    listRead.current?.abort(); action.current?.abort()
    activeChoice.current = null; setPublicationChoice(null); setItems([]); setDenied(true); setLoading(false); setBusy(false)
    setError('当前权限已失效，已清除提案内容。请重新检查权限。')
    onForbidden?.()
  }, [onForbidden])
  useEffect(() => () => { action.current?.abort(); activeChoice.current = null }, [api, proposalId])
  useEffect(() => {
    if (revoked.current) return
    const controller = new AbortController(), version = ++sequence.current; listRead.current = controller
    void (proposalId ? api.proposal(proposalId, controller.signal).then(item => {
      if (item.proposal_id !== proposalId) throw new CommerceError(0, 'invalid')
      return [item]
    }) : api.proposals(controller.signal)).then(result => {
      if (!controller.signal.aborted && version === sequence.current) setItems(result)
    }).catch(cause => {
      if (!controller.signal.aborted && version === sequence.current) {
        if (confirmedAccessDenied(cause)) revoke()
        else setError(cause instanceof CommerceError ? cause.message : '暂时无法读取提案。')
      }
    }).finally(() => { if (!controller.signal.aborted && version === sequence.current) setLoading(false) })
    return () => controller.abort()
  }, [api, refresh, revoke, proposalId])
  async function decide(proposal: Proposal, confirm: boolean) {
    if (locked.current || revoked.current) return
    locked.current = true; const version = ++sequence.current; setBusy(true); setError('')
    const controller = new AbortController(); action.current = controller
    if (confirm) setExecuting(proposal)
    try {
      const result = confirm ? await api.confirmProposal(proposal.proposal_id, proposal.digest, controller.signal)
        : await api.rejectProposal(proposal.proposal_id, controller.signal)
      if (!controller.signal.aborted && version === sequence.current) {
        if (result.proposal_id !== proposal.proposal_id || result.digest !== proposal.digest || result.input.operation !== proposal.input.operation
          || result.input.product_id !== proposal.input.product_id || result.status !== (confirm ? 'applied' : 'rejected')
          || confirm && result.input.operation === 'update' && !readCatalogConfirmation(result)) throw new CommerceError(0, 'invalid')
        if (confirm) onApplied?.(result)
        if (confirm && result.input.operation === 'update' && result.result?.has_unpublished_changes) {
          activeChoice.current = result; setPublicationChoice(result)
        } else success({ eventKey: `catalog-proposal:${proposal.proposal_id}:${result.status}`, title: confirm ? '商品提案执行成功' : '商品提案已拒绝', detail: confirm ? '原提案操作已确认，请以最新商品详情为准；工作草稿需发布后才向顾客展示。' : '未执行这份商品提案。' })
        setItems(current => current.map(item => item.proposal_id === result.proposal_id ? result : item)); onChanged?.()
      }
    } catch (cause) {
      if (!controller.signal.aborted && version === sequence.current) {
        if (confirmedAccessDenied(cause)) revoke()
        else setError(cause instanceof CommerceError ? cause.message : '结果暂时无法确认，请刷新记录或重试相同操作。')
      }
    } finally { locked.current = false; if (!controller.signal.aborted) { setBusy(false); setExecuting(null) } }
  }
  function choosePublication(proceed: boolean) {
    const proposal = activeChoice.current
    if (!proposal || revoked.current) return
    activeChoice.current = null; setPublicationChoice(null)
    if (proceed && proposal.result) onEditProduct?.(proposal.result.product_id, proposal)
    else onDeferPublication?.(proposal)
  }
  return <section ref={panelRef} className="proposal-panel" aria-label="Agent 操作提案">
    <div className="card-title"><div><h2>核对 Agent 操作提案</h2><p className="muted">确认会执行下方具体操作。提案有效期 15 分钟，商品或权限变化时需要重新核对。</p></div>
      <button type="button" disabled={busy || denied} onClick={() => { setInitialEntry(false); setError(''); setLoading(true); setRefresh(value => value + 1); onChanged?.() }}>刷新提案</button></div>
    {error && <p role="alert" className="safe-error">{error}</p>}
    {loading && <p role="status">正在读取提案…</p>}
    {!loading && items.length === 0 && !error && <p>还没有操作提案。在对话中描述需要创建或修改的商品，然后在这里核对。</p>}
    <p className="muted">{proposalId ? '本次运行选中的提案 · 已读取当前记录' : '当前身份最近 20 条提案'}</p>
    <div className="proposal-list">{items.map(proposal => {
      const content = proposal.input.content ?? proposal.before, before = proposal.before
      const state = proposal.input.operation
      const comparison = state === 'publish' ? proposal.published_before : before
      return <article key={proposal.proposal_id} className="proposal-card">
        <div className="card-title"><h3>{actions[state]}</h3><strong role="status">{statuses[proposal.status]}</strong></div>
        <p>商品：{content?.name} · SKU：{proposal.input.sku ?? before?.sku}</p>
        <p className="muted">{before ? `基于商品版本 ${before.version}` : '创建后保存为未上架草稿'} · 确认截止 {new Date(proposal.expires_at).toLocaleString('zh-CN')}</p>
        {state === 'publish' && <p className="catalog-notice">将下面的工作草稿发布给顾客，包括售价、描述和图片。</p>}
        {state === 'unpublish' && <p className="catalog-notice">下架后顾客不能继续浏览这件商品。</p>}
        {state === 'archive' && <p className="catalog-notice">归档后不能再编辑或上架这件商品。</p>}
        <div className="proposal-comparison"><div><h4>{state === 'publish' ? '顾客当前内容（提案时）' : '提案时的工作草稿'}</h4>{comparison ? <>
          <p>{comparison.name}</p><p className="proposal-price">{money(comparison.price_minor, comparison.currency)}</p><p className="proposal-description">{comparison.description}</p>
          <div className="proposal-images">{comparison.images.map(image => <figure key={image.asset_id}><ProductPhoto image={image} /><figcaption>{image.alt}</figcaption></figure>)}</div>
        </> : <p className="muted">{state === 'publish' ? '商品尚未上架' : '尚未创建'}</p>}</div>
          <div><h4>{state === 'publish' ? '待发布内容' : state === 'update' || state === 'create' ? '确认后的草稿' : '目标商品内容'}</h4>{content && <>
            <p>{content.name}</p><p className="proposal-price">{money(content.price_minor, content.currency)}</p><p className="proposal-description">{content.description}</p>
            <div className="proposal-images">{content.images.map(image => <figure key={image.asset_id}><ProductPhoto image={image} /><figcaption>{image.alt}</figcaption></figure>)}</div>
            {content.images.length === 0 && <small>无商品图片</small>}
          </>}</div></div>
        {proposal.result && <p role="status">执行结果：商品版本 {proposal.result.version} · {proposal.result.status === 'active' ? proposal.result.has_unpublished_changes ? '已上架，草稿待发布' : '已上架' : proposal.result.status === 'archived' ? '已归档' : '草稿'} · {state === 'update' && proposal.result.has_unpublished_changes ? '工作草稿售价' : '售价'} {money(proposal.result.price_minor, proposal.result.currency)}</p>}
        {state === 'update' && proposal.result?.has_unpublished_changes && <p className="catalog-notice">本次只保存工作草稿，商城售价尚未变化。{proposal.published_before && `执行时顾客售价 ${money(proposal.published_before.price_minor, proposal.published_before.currency)}。`}请到“商家工作台”选择该商品，再由商家管理员点击“发布修改”。</p>}
        {proposal.status === 'applied' && state === 'update' && proposal.result?.has_unpublished_changes && onEditProduct && <button type="button" onClick={() => onEditProduct(proposal.result!.product_id, proposal)}>前往发布修改</button>}
        {proposal.status === 'pending' && <div ref={proposalId === proposal.proposal_id ? actionsRef : undefined} className="proposal-actions">
          <button type="button" className="primary" disabled={busy || loading} onClick={() => void decide(proposal, true)}>确认执行：{actions[state]}</button>
          <button type="button" disabled={busy || loading} onClick={() => void decide(proposal, false)}>拒绝此提案</button>
        </div>}
        <details><summary>提案标识与时间</summary><p>{proposal.proposal_id}</p><p>创建于 {new Date(proposal.created_at).toLocaleString('zh-CN')}</p>
          {proposal.input.product_id && <p>商品标识：{proposal.input.product_id}</p>}
          {proposal.finished_at && <p>结束于 {new Date(proposal.finished_at).toLocaleString('zh-CN')}</p>}</details>
      </article>
    })}</div>
    <div ref={revealSpaceRef} aria-hidden="true" />
    {executing && <CatalogProposalProgress proposal={executing} mode="executing" onClose={() => {}} />}
    {publicationChoice && <AftersaleDialog open busy={false} heading="商品提案执行成功" onClose={() => choosePublication(false)}>
      <div className="catalog-publication-choice">
      <p>是否前往商品发布页发布修改？</p>
      <p>「{publicationChoice.result?.name}」的修改已保存为工作草稿，发布后才会更新商城内容。</p>
      <div className="proposal-actions"><button type="button" className="primary" disabled={!onEditProduct} onClick={() => choosePublication(true)}>是</button><button type="button" onClick={() => choosePublication(false)}>否</button></div>
      </div>
    </AftersaleDialog>}
  </section>
}
