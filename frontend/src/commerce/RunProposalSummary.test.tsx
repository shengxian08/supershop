import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it, vi } from 'vitest'
import { RunProposalSummary } from './RunProposalSummary'
import type { RunProposalApi, RunProposal } from './runProposalApi'
import type { CommerceApi, Proposal } from './api'
import { catalogApplied, catalogPending, catalogPublishEvent, catalogProductId, catalogProposalId } from './catalogProposalFixtures'
import { appliedDispatchFixture as dispatchApplied, dispatchProposalFixture as dispatchPending } from './dispatchProposalFixtures'
import type { DispatchProposalApi } from './dispatchProposalApi'

const item: RunProposal = { kind: 'catalog', proposal_id: '10000000-0000-4000-8000-000000000001', status: 'pending', created_at: '2026-09-28T00:00:00Z', expires_at: '2099-09-28T00:15:00Z' }
const proposal = { proposal_id: item.proposal_id, status: 'pending', expires_at: item.expires_at, input: { operation: 'update', content: { name: '青岚耳机', price_minor: 32900, currency: 'CNY' } }, before: { name: '青岚耳机', price_minor: 12900, currency: 'CNY' } } as Proposal

it.each(['applied', 'pending-proof', 'wrong-id', 'unknown', 'mixed', 'has-more'])('restores dispatch completion through exact original proposal GET only: %s', async mode => {
  const dispatchItem: RunProposal = { ...item, kind: 'dispatch', proposal_id: dispatchApplied.proposal_id, status: 'applied' }
  const read = vi.fn().mockResolvedValue({ run_id: 'run', access_role: 'catalog_manager', items: mode === 'mixed' ? [dispatchItem, item] : [dispatchItem], has_more: mode === 'has-more', next_cursor: null })
  const get = mode === 'unknown' ? vi.fn().mockRejectedValue(new Error('unavailable')) : vi.fn().mockResolvedValue(mode === 'pending-proof' ? dispatchPending : mode === 'wrong-id' ? { ...dispatchApplied, proposal_id: item.proposal_id } : dispatchApplied)
  const completed = vi.fn(), confirm = vi.fn(), confirmBatch = vi.fn()
  render(<RunProposalSummary runId="run" api={{ read } as unknown as RunProposalApi} commerce={{ proposal: vi.fn().mockResolvedValue(proposal) } as unknown as CommerceApi} role="catalog_manager" source={{ fresh: false, requestId: '', sessionId: 'session', selectionVersion: 0 }} open={vi.fn()} onForbidden={vi.fn()} restoreDispatch dispatchApi={{ get, confirm, confirmBatch } as unknown as DispatchProposalApi} onDispatchCompletion={completed} />)
  await screen.findByRole('heading', { name: '订单发货方案' })
  if (mode === 'applied') await waitFor(() => expect(completed).toHaveBeenCalledWith(expect.objectContaining({ runId: 'run', receipts: [dispatchApplied], source: expect.objectContaining({ sessionId: 'session' }) })))
  else { await waitFor(() => expect(read).toHaveBeenCalledOnce()); expect(completed).not.toHaveBeenCalled() }
  expect(get).toHaveBeenCalledTimes(mode === 'mixed' || mode === 'has-more' ? 0 : 1)
  if (get.mock.calls.length) expect(get).toHaveBeenCalledWith(dispatchApplied.proposal_id, expect.any(AbortSignal))
  expect(confirm).not.toHaveBeenCalled(); expect(confirmBatch).not.toHaveBeenCalled()
  expect(screen.queryByText('发货成功')).not.toBeInTheDocument()
})

it('opens the exact product after the original update publication is verified', async () => {
  const publishedItem={...item,proposal_id:catalogProposalId,status:'applied' as const}
  const api={read:vi.fn().mockResolvedValue({run_id:'run',has_more:false,next_cursor:null,access_role:'catalog_manager',items:[publishedItem]})} as unknown as RunProposalApi
  const commerce={proposal:vi.fn().mockResolvedValue(catalogApplied),audit:vi.fn().mockResolvedValue({items:[catalogPublishEvent],has_more:false,next_cursor:null})} as unknown as CommerceApi
  const open=vi.fn(),viewProduct=vi.fn(),user=userEvent.setup()
  render(<RunProposalSummary runId="run" api={api} commerce={commerce} role="catalog_manager" open={open} onViewProduct={viewProduct} onForbidden={vi.fn()} />)
  await user.click(await screen.findByRole('button',{name:'查看商品'}))
  expect(viewProduct).toHaveBeenCalledWith(catalogProductId)
  expect(open).not.toHaveBeenCalled()
  expect(screen.queryByRole('button',{name:'查看详情'})).not.toBeInTheDocument()
})

it.each(['draft','different-revision','unknown'])('retains the proposal action for an unverified %s publication', async mode => {
  const publishedItem={...item,proposal_id:catalogProposalId,status:'applied' as const},open=vi.fn(),viewProduct=vi.fn(),user=userEvent.setup()
  const audit=mode==='unknown'?vi.fn().mockRejectedValue(new Error('unavailable')):vi.fn().mockResolvedValue({items:mode==='draft'?[]:[{...catalogPublishEvent,after:{...catalogPublishEvent.after,draft_revision:6,published_revision:6}}],has_more:false,next_cursor:null})
  render(<RunProposalSummary runId="run" api={{read:vi.fn().mockResolvedValue({run_id:'run',has_more:false,next_cursor:null,access_role:'catalog_manager',items:[publishedItem]})} as unknown as RunProposalApi} commerce={{proposal:vi.fn().mockResolvedValue(catalogApplied),audit} as unknown as CommerceApi} role="catalog_manager" open={open} onViewProduct={viewProduct} onForbidden={vi.fn()} />)
  await screen.findByText(mode==='unknown'?'发布结果暂时无法核对，可稍后刷新提案。':'商城内容在发布修改后更新。')
  await user.click(screen.getByRole('button',{name:'查看详情'}))
  expect(open).toHaveBeenCalledWith(publishedItem);expect(viewProduct).not.toHaveBeenCalled()
  expect(screen.queryByRole('button',{name:'查看商品'})).not.toBeInTheDocument()
})

it('summarizes server prices and the draft-only execution boundary and opens the actual proposal', async () => {
  const read = vi.fn().mockResolvedValue({ run_id:'run',has_more:false,next_cursor:null,access_role: 'catalog_manager', items: [item] }), detail = vi.fn().mockResolvedValue(proposal), open = vi.fn(), user = userEvent.setup()
  render(<RunProposalSummary runId="run" api={{ read } as unknown as RunProposalApi} commerce={{ proposal: detail } as unknown as CommerceApi} role="catalog_manager" open={open} onForbidden={vi.fn()} />)
  await screen.findByRole('heading', { name: '商品价格调整方案' })
  expect(screen.getByText('¥329.00')).toBeVisible()
  expect(screen.getByText('+155%')).toBeVisible()
  expect(screen.getByText('草稿价格调整幅度')).toBeVisible()
  expect(screen.getByText('确认后保存草稿')).toBeVisible()
  expect(screen.getByText('商城内容在发布修改后更新。')).toBeVisible()
  await user.click(screen.getByRole('button', { name: '查看详情' }))
  expect(open).toHaveBeenCalledWith(item)
  expect(detail).toHaveBeenCalledWith(item.proposal_id, expect.any(AbortSignal))
})

it('does not read or show a catalog detail after the server reports a different role', async () => {
  const read = vi.fn().mockResolvedValue({ run_id:'run',has_more:false,next_cursor:null,access_role: null, items: [item] }), detail = vi.fn(), denied = vi.fn()
  render(<RunProposalSummary runId="run" api={{ read } as unknown as RunProposalApi} commerce={{ proposal: detail } as unknown as CommerceApi} role="catalog_manager" open={vi.fn()} onForbidden={denied} />)
  await waitFor(() => expect(denied).toHaveBeenCalledOnce())
  expect(detail).not.toHaveBeenCalled()
  expect(screen.queryByRole('heading')).not.toBeInTheDocument()
})

it('shows the real proposal photo and announces a fresh pending catalog proposal once read', async () => {
  const image={asset_id:'30000000-0000-4000-8000-000000000001',alt:'青岚降噪耳机真实图片'}
  const detail={...proposal,input:{...proposal.input,content:{...proposal.input.content,images:[image]}}}
  const ready=vi.fn()
  render(<RunProposalSummary runId="run" api={{read:vi.fn().mockResolvedValue({run_id:'run',has_more:false,next_cursor:null,access_role:'catalog_manager',items:[item]})} as unknown as RunProposalApi} commerce={{proposal:vi.fn().mockResolvedValue(detail)} as unknown as CommerceApi} role="catalog_manager" open={vi.fn()} onForbidden={vi.fn()} source={{fresh:true,requestId:'request',sessionId:'session',selectionVersion:0}} onCatalogReady={ready} />)
  expect(await screen.findByRole('img',{name:image.alt})).toHaveAttribute('src',expect.stringContaining(image.asset_id))
  await waitFor(()=>expect(ready).toHaveBeenCalledWith(expect.objectContaining({runId:'run',item,source:expect.objectContaining({requestId:'request'})})))
})

it.each(['unread-page','failed-detail'])('keeps an incomplete %s proposal set available for manual review without choosing a target', async mode => {
  const second={...item,proposal_id:'20000000-0000-4000-8000-000000000002'}
  const rows=mode==='failed-detail'?[item,second]:[item,...Array.from({length:19},(_,index)=>({...item,kind:'cart' as const,proposal_id:`30000000-0000-4000-8000-${String(index+1).padStart(12,'0')}`}))]
  const read=vi.fn().mockResolvedValue({run_id:'run',access_role:'catalog_manager',items:rows,has_more:mode==='unread-page',next_cursor:mode==='unread-page'?`cart:${rows.at(-1)!.proposal_id}`:null})
  const detail=vi.fn().mockImplementation((id:string)=>id===item.proposal_id?Promise.resolve(proposal):Promise.reject(new Error('unread detail')))
  const ready=vi.fn()
  render(<RunProposalSummary runId="run" api={{read} as unknown as RunProposalApi} commerce={{proposal:detail} as unknown as CommerceApi} role="catalog_manager" open={vi.fn()} onForbidden={vi.fn()} source={{fresh:true,requestId:'request',sessionId:'session',selectionVersion:0}} onCatalogReady={ready} />)
  await screen.findByRole('heading',{name:'商品价格调整方案'})
  expect(ready).not.toHaveBeenCalled()
  expect(screen.getAllByRole('button',{name:'查看详情'}).length).toBe(rows.length)
})

it.each(['applied', 'rejected'] as const)('refreshes a completed %s decision and reports the current business state', async status => {
  const read = vi.fn().mockResolvedValue({ run_id:'run',has_more:false,next_cursor:null,access_role: 'catalog_manager', items: [item] }), detail = vi.fn().mockResolvedValue(proposal)
  const api = { read } as unknown as RunProposalApi, commerce = { proposal: detail } as unknown as CommerceApi, open = vi.fn(), denied = vi.fn(), onState = vi.fn()
  const view = render(<RunProposalSummary runId="run" api={api} commerce={commerce} role="catalog_manager" refresh={0} onState={onState} open={open} onForbidden={denied} />)
  await screen.findByText('等待你审批')
  read.mockResolvedValue({ run_id:'run',has_more:false,next_cursor:null,access_role: 'catalog_manager', items: [{ ...item, status }] })
  detail.mockResolvedValue({ ...proposal, status })
  view.rerender(<RunProposalSummary runId="run" api={api} commerce={commerce} role="catalog_manager" refresh={1} onState={onState} open={open} onForbidden={denied} />)
  await waitFor(() => expect(read).toHaveBeenCalledTimes(2))
  await waitFor(() => expect(onState).toHaveBeenLastCalledWith('run', status))
  expect(screen.queryByText('等待你审批')).not.toBeInTheDocument()
  expect(screen.queryByText('确认后保存草稿')).not.toBeInTheDocument()
  expect(screen.getAllByText(status === 'applied' ? '已执行' : '已拒绝')).toHaveLength(2)
})

it.each(['paged', 'mixed', 'failed-detail', 'wrong-id', 'pending', 'rejected', 'expired'] as const)('does not project the whole turn completed from %s proposal evidence', async mode => {
  const ref = { ...item, proposal_id: catalogProposalId, status: 'applied' as const }
  const rows = mode === 'mixed' ? [ref, { ...item, kind: 'cart' as const }] : [ref]
  const read = vi.fn().mockResolvedValue({ run_id: 'run', access_role: 'catalog_manager', items: rows, has_more: mode === 'paged', next_cursor: mode === 'paged' ? 'more' : null })
  const detail = mode === 'failed-detail' ? vi.fn().mockRejectedValue(new Error('offline'))
    : vi.fn().mockResolvedValue(mode === 'wrong-id' ? { ...catalogApplied, proposal_id: catalogProductId }
      : mode === 'pending' ? catalogPending : mode === 'rejected' || mode === 'expired' ? { ...catalogPending, status: mode } : catalogApplied)
  const completed = vi.fn()
  render(<RunProposalSummary runId="run" api={{ read } as unknown as RunProposalApi} commerce={{ proposal: detail, audit: vi.fn().mockResolvedValue({ items: [], has_more: false, next_cursor: null }) } as unknown as CommerceApi}
    role="catalog_manager" open={vi.fn()} onForbidden={vi.fn()} source={{ fresh: false, requestId: '', sessionId: 'source', selectionVersion: 0 }} onCatalogCompletion={completed} />)
  await waitFor(() => expect(detail).toHaveBeenCalled())
  await waitFor(() => expect(screen.getAllByRole('button', { name: '查看详情' })).toHaveLength(rows.length))
  expect(completed.mock.calls.every(([event]) => event.completion === null)).toBe(true)
})

it('projects only the applied proposal read through its owned source run and returns its digest and revision', async () => {
  const completed = vi.fn(), source = vi.fn()
  render(<RunProposalSummary runId="run" api={{ read: vi.fn().mockResolvedValue({ run_id: 'run', access_role: 'catalog_manager', items: [{ ...item, proposal_id: catalogProposalId, status: 'applied' }], has_more: false, next_cursor: null }) } as unknown as RunProposalApi}
    commerce={{ proposal: vi.fn().mockResolvedValue(catalogApplied), audit: vi.fn().mockResolvedValue({ items: [], has_more: false, next_cursor: null }) } as unknown as CommerceApi}
    role="catalog_manager" open={vi.fn()} onForbidden={vi.fn()} source={{ fresh: false, requestId: '', sessionId: 'source', selectionVersion: 0 }} onCatalogSource={source} onCatalogCompletion={completed} />)
  await waitFor(() => expect(completed).toHaveBeenLastCalledWith(expect.objectContaining({ runId: 'run', source: expect.objectContaining({ sessionId: 'source' }), completion: expect.objectContaining({ proposalId: catalogProposalId, digest: catalogApplied.digest, productId: catalogProductId, draftRevision: 5, publication: null }) })))
  expect(source).toHaveBeenCalledWith(expect.objectContaining({ completeSet: true, role: 'catalog_manager' }))
})

function scopedPriceFixture({ published = true, pending = false, prior = 10000 as number | null, priorCurrency = 'CNY', next = 25000 } = {}) {
  const detail: Proposal = { ...catalogApplied,
    status: pending ? 'pending' : 'applied', finished_at: pending ? null : catalogApplied.finished_at,
    before: { ...catalogApplied.before!, price_minor: 17500, has_unpublished_changes: true },
    published_before: prior === null ? null : { ...catalogApplied.published_before!, price_minor: prior, currency: priorCurrency },
    input: { ...catalogApplied.input, content: { ...catalogApplied.input.content!, price_minor: next } },
    result: pending ? null : { ...catalogApplied.result!, price_minor: next } }
  const event = { ...catalogPublishEvent, before: detail.result, after: { ...catalogPublishEvent.after, price_minor: next } }
  render(<RunProposalSummary runId="run" api={{ read: vi.fn().mockResolvedValue({ run_id: 'run', has_more: false, next_cursor: null, access_role: 'catalog_manager', items: [{ ...item, proposal_id: catalogProposalId, status: detail.status }] }) } as unknown as RunProposalApi}
    commerce={{ proposal: vi.fn().mockResolvedValue(detail), audit: vi.fn().mockResolvedValue({ items: published ? [event] : [], has_more: false, next_cursor: null }) } as unknown as CommerceApi}
    role="catalog_manager" open={vi.fn()} onViewProduct={vi.fn()} onForbidden={vi.fn()} />)
}

it('uses the verified prior storefront price for the published summary even when its working draft had another price', async () => {
  scopedPriceFixture()
  await screen.findByRole('button', { name: '查看商品' })
  expect(screen.getByText('+150%')).toBeVisible()
  expect(screen.getByText('商城价格涨跌幅')).toBeVisible()
  expect(screen.queryByText('+42.9%')).not.toBeInTheDocument()
  expect(screen.queryByText('草稿价格调整幅度')).not.toBeInTheDocument()
})

it.each([true, false])('labels the unpublished working-price comparison as a draft change (pending=%s)', async pending => {
  scopedPriceFixture({ published: false, pending })
  await screen.findByText('+42.9%')
  expect(screen.getByText('草稿价格调整幅度')).toBeVisible()
  expect(screen.queryByText('商城价格涨跌幅')).not.toBeInTheDocument()
})

it.each(['missing', 'zero', 'currency'] as const)('does not fall back to working prices when a %s prior published price prevents a percentage comparison', async mode => {
  scopedPriceFixture({ prior: mode === 'missing' ? null : mode === 'zero' ? 0 : 10000, priorCurrency: mode === 'currency' ? 'USD' : 'CNY' })
  await screen.findByRole('button', { name: '查看商品' })
  expect(screen.getByText('商城价格涨跌幅')).toBeVisible()
  expect(screen.queryByText('+42.9%')).not.toBeInTheDocument()
  expect(screen.queryByText('+150%')).not.toBeInTheDocument()
  expect(screen.queryByText('草稿价格调整幅度')).not.toBeInTheDocument()
  expect(screen.getByText(mode === 'missing' ? '原商城售价暂无法核对' : mode === 'zero' ? '原售价为零，不计算涨跌幅' : '币种不同，不计算涨跌幅')).toBeVisible()
})

it('uses two decimal places for a verified published percentage', async () => {
  scopedPriceFixture({ prior: 12900, next: 32900 })
  await screen.findByRole('button', { name: '查看商品' })
  expect(screen.getByText('+155.04%')).toBeVisible()
})

it('shows a published price fall even when the saved working-price comparison would be an increase', async () => {
  scopedPriceFixture({ prior: 49900, next: 32900 })
  await screen.findByRole('button', { name: '查看商品' })
  expect(screen.getByText('−34.07%')).toBeVisible()
  expect(screen.queryByText('+88%')).not.toBeInTheDocument()
})

it('shows a zero percentage without a negative sign when the published price did not change', async () => {
  scopedPriceFixture({ prior: 25000 })
  await screen.findByRole('button', { name: '查看商品' })
  expect(screen.getByText('0%')).toBeVisible()
  expect(screen.queryByText('−0%')).not.toBeInTheDocument()
})
