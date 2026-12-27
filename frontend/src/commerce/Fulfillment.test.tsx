import { StrictMode } from 'react'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, it, vi } from 'vitest'
import { CommerceError } from './api'
import { CustomerFulfillment, MerchantFulfillment } from './Fulfillment'
import { AftersaleDialog } from './AftersaleDialog'
import type { FulfillmentApi, FulfillmentView } from './fulfillmentApi'
import { detailFixture, fulfillmentFixture, merchantSummary, receivedFixture } from './fulfillmentFixtures'

function api(): FulfillmentApi { return { orders: vi.fn().mockResolvedValue({ items: [merchantSummary], has_more: false, next_cursor: null }), detail: vi.fn().mockResolvedValue(detailFixture), dispatch: vi.fn().mockResolvedValue(fulfillmentFixture), get: vi.fn().mockResolvedValue(fulfillmentFixture), receive: vi.fn().mockResolvedValue(receivedFixture) } }
async function merchant(a: FulfillmentApi) {
  const user = userEvent.setup(), onForbidden = vi.fn()
  const view = render(<StrictMode><MerchantFulfillment api={a} active onForbidden={onForbidden} /></StrictMode>)
  await user.click(await screen.findByRole('button', { name: `查看履约详情 · ${merchantSummary.order_no}` }))
  await screen.findByLabelText('承运商')
  return { user, onForbidden, view }
}
async function fill(user: ReturnType<typeof userEvent.setup>) { await user.type(screen.getByLabelText('承运商'), '测试快递'); await user.type(screen.getByLabelText('运单号'), 'TEST-001') }
afterEach(()=>vi.useRealTimers())

async function advanceDispatchSuccess() {
  await act(async()=>vi.advanceTimersByTimeAsync(1500))
  await act(async()=>vi.advanceTimersByTimeAsync(50))
}

it.each([false,true])('shows success briefly then closes and focuses the next pending order without opening it (refresh failed=%s)',async failed=>{
 const a=api(),user=userEvent.setup(),next={...merchantSummary,order_id:'10000000-0000-4000-8000-000000000002',order_no:'EC-NEXT-PENDING'}
 vi.mocked(a.detail).mockImplementation(async id=>({...detailFixture,order:{...detailFixture.order,order_id:id,order_no:id===next.order_id?next.order_no:merchantSummary.order_no},fulfillment:{...detailFixture.fulfillment,order_id:id}}))
 vi.mocked(a.orders).mockResolvedValueOnce({items:[merchantSummary,next],has_more:false,next_cursor:null})
 if(failed)vi.mocked(a.orders).mockRejectedValue(new CommerceError(503))
 else vi.mocked(a.orders).mockResolvedValue({items:[next,{...merchantSummary,status:'shipped'}],has_more:false,next_cursor:null})
 render(<MerchantFulfillment api={a} active onForbidden={vi.fn()} />)
 await user.click(await screen.findByRole('button',{name:`查看履约详情 · ${merchantSummary.order_no}`}));await screen.findByLabelText('承运商');await fill(user)
 vi.useFakeTimers();fireEvent.click(screen.getByRole('button',{name:'确认登记整单发货'}));await act(async()=>{})
 expect(screen.getByText('发货成功',{exact:true})).toBeVisible()
 await act(async()=>vi.advanceTimersByTimeAsync(1499));expect(screen.getByRole('dialog',{name:'履约详情'})).toBeVisible()
 await act(async()=>vi.advanceTimersByTimeAsync(1));await act(async()=>vi.advanceTimersByTimeAsync(50))
 expect(screen.queryByRole('dialog',{name:'履约详情'})).not.toBeInTheDocument()
 expect(screen.getByRole('button',{name:`查看履约详情 · ${next.order_no}`})).toHaveFocus()
 expect(a.detail).toHaveBeenCalledTimes(1);expect(a.dispatch).toHaveBeenCalledTimes(1)
 fireEvent.click(screen.getByRole('button',{name:`查看履约详情 · ${next.order_no}`}));await act(async()=>{})
 expect(screen.getByLabelText('承运商')).toHaveValue('');expect(screen.getByLabelText('运单号')).toHaveValue('')
 expect(a.detail).toHaveBeenCalledTimes(2)
 await act(async()=>vi.advanceTimersByTimeAsync(3000));expect(a.dispatch).toHaveBeenCalledTimes(1)
})

it('returns to the list heading when the last pending order was dispatched',async()=>{
 const a=api(),user=userEvent.setup()
 vi.mocked(a.orders).mockResolvedValueOnce({items:[merchantSummary],has_more:false,next_cursor:null}).mockResolvedValue({items:[{...merchantSummary,status:'shipped'}],has_more:false,next_cursor:null})
 render(<MerchantFulfillment api={a} active onForbidden={vi.fn()} initialOrderId={merchantSummary.order_id} initialOrderRequest={1} />)
 await screen.findByLabelText('承运商');await fill(user)
 vi.useFakeTimers();fireEvent.click(screen.getByRole('button',{name:'确认登记整单发货'}));await act(async()=>{})
 expect(screen.getByText('发货成功',{exact:true})).toBeVisible();await advanceDispatchSuccess()
 expect(screen.queryByRole('dialog',{name:'履约详情'})).not.toBeInTheDocument()
 expect(screen.getByRole('heading',{name:'已付款与履约订单'})).toHaveFocus()
 expect(a.detail).toHaveBeenCalledTimes(1)
})

it('manual close and another selection cancel the previous success timer and preserve the new draft',async()=>{
 const a=api(),user=userEvent.setup(),next={...merchantSummary,order_id:'10000000-0000-4000-8000-000000000002',order_no:'EC-MANUAL-NEXT'}
 vi.mocked(a.orders).mockResolvedValue({items:[merchantSummary,next],has_more:false,next_cursor:null})
 vi.mocked(a.detail).mockImplementation(async id=>({...detailFixture,order:{...detailFixture.order,order_id:id,order_no:id===next.order_id?next.order_no:merchantSummary.order_no},fulfillment:{...detailFixture.fulfillment,order_id:id}}))
 render(<MerchantFulfillment api={a} active onForbidden={vi.fn()} />)
 await user.click(await screen.findByRole('button',{name:`查看履约详情 · ${merchantSummary.order_no}`}));await screen.findByLabelText('承运商');await fill(user)
 vi.useFakeTimers();fireEvent.click(screen.getByRole('button',{name:'确认登记整单发货'}));await act(async()=>{})
 fireEvent.click(screen.getByRole('button',{name:'关闭履约详情'}));await act(async()=>{})
 fireEvent.click(screen.getByRole('button',{name:`查看履约详情 · ${next.order_no}`}));await act(async()=>{})
 const carrier=screen.getByLabelText('承运商');fireEvent.change(carrier,{target:{value:'下一单草稿'}});carrier.focus()
 await advanceDispatchSuccess()
 expect(screen.getByRole('dialog',{name:'履约详情'})).toHaveTextContent(next.order_no)
 expect(carrier).toHaveValue('下一单草稿');expect(carrier).toHaveFocus()
 expect(a.dispatch).toHaveBeenCalledTimes(1)
})

it('leaving and returning cancels pending success navigation',async()=>{
 const a=api(),user=userEvent.setup(),onForbidden=vi.fn(),next={...merchantSummary,order_id:'10000000-0000-4000-8000-000000000002',order_no:'EC-RETURN-PENDING'}
 vi.mocked(a.orders).mockResolvedValue({items:[merchantSummary,next],has_more:false,next_cursor:null})
 const view=render(<MerchantFulfillment api={a} active onForbidden={onForbidden} />)
 await user.click(await screen.findByRole('button',{name:`查看履约详情 · ${merchantSummary.order_no}`}));await screen.findByLabelText('承运商');await fill(user)
 vi.useFakeTimers();fireEvent.click(screen.getByRole('button',{name:'确认登记整单发货'}));await act(async()=>{})
 view.rerender(<MerchantFulfillment api={a} active={false} onForbidden={onForbidden} />);await advanceDispatchSuccess()
 view.rerender(<MerchantFulfillment api={a} active onForbidden={onForbidden} />);await act(async()=>{});await advanceDispatchSuccess()
 expect(screen.queryByRole('dialog',{name:'履约详情'})).not.toBeInTheDocument()
 expect(screen.getByRole('button',{name:`查看履约详情 · ${next.order_no}`})).not.toHaveFocus()
 expect(a.detail).toHaveBeenCalledTimes(1)
})

it('keeps pending orders first and moves a validated dispatch behind them even when head refresh fails',async()=>{
  const a=api(),user=userEvent.setup(),other={...merchantSummary,order_id:'10000000-0000-4000-8000-000000000002',order_no:'EC-STILL-PENDING',created_at:'2020-01-01T00:00:00Z'},history={...merchantSummary,order_id:'10000000-0000-4000-8000-000000000003',order_no:'EC-OLD-SHIPPED',status:'shipped' as const,created_at:'2000-01-01T00:00:00Z'}
  vi.mocked(a.orders).mockResolvedValueOnce({items:[history,merchantSummary,other],has_more:false,next_cursor:null}).mockRejectedValue(new CommerceError(503))
  let finish!:(value:FulfillmentView)=>void
  vi.mocked(a.dispatch).mockImplementationOnce(()=>new Promise(resolve=>{finish=resolve}))
  render(<MerchantFulfillment api={a} active onForbidden={vi.fn()} />)
  const list=screen.getByRole('region',{name:'履约订单列表'}),names=()=>within(list).getAllByRole('heading',{level:3}).map(n=>n.textContent)
  await screen.findByText(other.order_no)
  expect(names()).toEqual([merchantSummary.order_no,other.order_no,history.order_no])
  await user.click(within(list).getByRole('button',{name:`查看履约详情 · ${merchantSummary.order_no}`}));await screen.findByLabelText('承运商');await fill(user)
  await user.click(screen.getByRole('button',{name:'确认登记整单发货'}))
  expect(names()).toEqual([merchantSummary.order_no,other.order_no,history.order_no])
  await act(async()=>finish(fulfillmentFixture))
  await screen.findByRole('alert')
  expect(names()).toEqual([other.order_no,merchantSummary.order_no,history.order_no])
  expect(within(list).getAllByText('已登记发货',{exact:true})).toHaveLength(2)
  expect(a.dispatch).toHaveBeenCalledTimes(1)
})

it('resorts and deduplicates merged pages when an earlier loaded pending order ships between requests',async()=>{
 const a=api(),user=userEvent.setup(),second={...merchantSummary,order_id:'10000000-0000-4000-8000-000000000002',order_no:'EC-SECOND-PENDING'},history={...merchantSummary,order_id:'10000000-0000-4000-8000-000000000003',order_no:'EC-SHIPPED-HISTORY',status:'shipped' as const}
 vi.mocked(a.orders).mockResolvedValueOnce({items:[merchantSummary,second],has_more:true,next_cursor:`0:${second.order_id}`}).mockResolvedValue({items:[{...merchantSummary,status:'shipped'},history],has_more:false,next_cursor:null})
 render(<MerchantFulfillment api={a} active onForbidden={vi.fn()} />)
 await user.click(await screen.findByRole('button',{name:'加载更多履约订单'}))
 await screen.findByText(history.order_no)
 const list=screen.getByRole('region',{name:'履约订单列表'}),names=within(list).getAllByRole('heading',{level:3}).map(n=>n.textContent)
 expect(names[0]).toBe(second.order_no);expect(names.filter(n=>n===merchantSummary.order_no)).toHaveLength(1)
 expect(a.orders).toHaveBeenLastCalledWith(`0:${second.order_id}`,expect.any(AbortSignal))
})

it('opens explicit fulfillment details in a modal without changing the order list',async()=>{
  const a=api(),user=userEvent.setup()
  render(<MerchantFulfillment api={a} active onForbidden={vi.fn()} />)
  const list=await screen.findByRole('region',{name:'履约订单列表'})
  await within(list).findByText(merchantSummary.order_no)
  expect(screen.queryByRole('region',{name:'履约详情'})).not.toBeInTheDocument()
  expect(a.detail).not.toHaveBeenCalled()
  const opener=within(list).getByRole('button',{name:`查看履约详情 · ${merchantSummary.order_no}`})
  expect(opener).toHaveAttribute('aria-expanded','false')
  await user.click(opener)
  const panel=await screen.findByRole('region',{name:'履约详情'})
  await within(panel).findByText(/13800000000/)
  const dialog=screen.getByRole('dialog',{name:'履约详情'})
  expect(dialog).toContainElement(panel)
  expect(list).not.toContainElement(panel)
  expect(document.body.style.overflow).toBe('hidden')
  expect(opener).toHaveAttribute('aria-expanded','true')
  expect(opener.getAttribute('aria-controls')).toBe(panel.id)
  await user.click(screen.getByRole('button',{name:'关闭履约详情'}))
  expect(screen.queryByRole('region',{name:'履约详情'})).not.toBeInTheDocument()
  expect(opener).toHaveAttribute('aria-expanded','false');expect(opener).toHaveFocus()
  expect(a.dispatch).not.toHaveBeenCalled()
})

it('shows the correct order in the overlay after closing and choosing another order',async()=>{
  const a=api(),user=userEvent.setup(),second={...merchantSummary,order_id:'10000000-0000-4000-8000-000000000002',order_no:'EC-INLINE-SECOND'}
  vi.mocked(a.orders).mockResolvedValue({items:[merchantSummary,second],has_more:false,next_cursor:null})
  vi.mocked(a.detail).mockImplementation(async id=>({...detailFixture,order:{...detailFixture.order,order_id:id,order_no:id===second.order_id?second.order_no:merchantSummary.order_no},fulfillment:{...detailFixture.fulfillment,order_id:id}}))
  render(<MerchantFulfillment api={a} active onForbidden={vi.fn()} />)
  const first=await screen.findByRole('button',{name:`查看履约详情 · ${merchantSummary.order_no}`})
  await user.click(first);await screen.findByLabelText('承运商')
  await user.click(screen.getByRole('button',{name:'关闭履约详情'}))
  const other=screen.getByRole('button',{name:`查看履约详情 · ${second.order_no}`})
  await user.click(other);await screen.findByLabelText('承运商')
  const panel=screen.getByRole('region',{name:'履约详情'})
  expect(screen.getByRole('dialog',{name:'履约详情'})).toContainElement(panel)
  expect(first.closest('article')).not.toContainElement(panel)
  expect(first).toHaveAttribute('aria-expanded','false')
  expect(a.dispatch).not.toHaveBeenCalled()
})

it('collapsing an unfinished detail aborts the read and ignores its late private response',async()=>{
  const a=api(),user=userEvent.setup();let finish!:(value:typeof detailFixture)=>void
  vi.mocked(a.detail).mockImplementationOnce(()=>new Promise(resolve=>{finish=resolve}))
  render(<MerchantFulfillment api={a} active onForbidden={vi.fn()} />)
  const opener=await screen.findByRole('button',{name:/查看履约详情/})
  await user.click(opener)
  const signal=vi.mocked(a.detail).mock.calls[0][1]!
  await user.click(screen.getByRole('button',{name:'关闭履约详情'}))
  expect(signal.aborted).toBe(true)
  await act(async()=>finish(detailFixture))
  expect(screen.queryByText(/13800000000/)).not.toBeInTheDocument()
  expect(screen.queryByRole('region',{name:'履约详情'})).not.toBeInTheDocument()
  await user.click(opener);await screen.findByLabelText('承运商')
  expect(a.detail).toHaveBeenCalledTimes(2)
})

it('keeps uncertain dispatch details expanded and their exact recovery action available',async()=>{
  const a=api();vi.mocked(a.dispatch).mockRejectedValue(new CommerceError())
  const {user}=await merchant(a);await fill(user)
  await user.click(screen.getByRole('button',{name:'确认登记整单发货'}))
  await screen.findByRole('button',{name:'恢复并重试原发货请求'})
  expect(screen.getByRole('button',{name:'关闭履约详情'})).toBeDisabled()
  expect(screen.getByRole('dialog',{name:'履约详情'})).toContainElement(screen.getByRole('button',{name:'恢复并重试原发货请求'}))
  expect(screen.getByRole('region',{name:'履约详情'})).toBeVisible()
  expect(a.dispatch).toHaveBeenCalledTimes(1)
  vi.useFakeTimers();await advanceDispatchSuccess()
  expect(screen.getByRole('dialog',{name:'履约详情'})).toBeVisible()
})

it('opens a message target outside the current order page in the overlay',async()=>{
  const a=api(),outside='10000000-0000-4000-8000-000000000003'
  vi.mocked(a.detail).mockResolvedValue({...detailFixture,order:{...detailFixture.order,order_id:outside,order_no:'EC-OUTSIDE-PAGE'},fulfillment:{...detailFixture.fulfillment,order_id:outside}})
  render(<MerchantFulfillment api={a} active onForbidden={vi.fn()} initialOrderId={outside} initialOrderRequest={1} />)
  const panel=await screen.findByRole('region',{name:'履约详情'})
  await within(panel).findByText('EC-OUTSIDE-PAGE')
  expect(screen.getByRole('dialog',{name:'履约详情'})).toContainElement(panel)
  expect(screen.getByRole('region',{name:'履约订单列表'})).not.toContainElement(panel)
  expect(a.detail).toHaveBeenCalledWith(outside,expect.any(AbortSignal))
  expect(a.dispatch).not.toHaveBeenCalled()
})

it('does not steal focus from a dispatch field when the expanded detail finishes loading',async()=>{
  const frames:FrameRequestCallback[]=[],raf=vi.spyOn(globalThis,'requestAnimationFrame').mockImplementation(callback=>{frames.push(callback);return frames.length})
  const cancel=vi.spyOn(globalThis,'cancelAnimationFrame').mockImplementation(()=>{})
  try {
    const a=api(),{user}=await merchant(a),carrier=screen.getByLabelText('承运商')
    await user.type(carrier,'测试快递')
    act(()=>{for(const callback of frames)callback(0)})
    expect(carrier).toHaveFocus();expect(carrier).toHaveValue('测试快递')
  } finally {raf.mockRestore();cancel.mockRestore()}
})

it('keeps an unsubmitted dispatch draft when collapsed and rereads the same order before reopening',async()=>{
  const a=api(),{user}=await merchant(a)
  await fill(user)
  await user.click(screen.getByRole('button',{name:'关闭履约详情'}))
  expect(screen.queryByLabelText('承运商')).not.toBeInTheDocument()
  await user.click(screen.getByRole('button',{name:/查看履约详情/}))
  await waitFor(()=>expect(a.detail).toHaveBeenCalledTimes(2))
  expect(await screen.findByLabelText('承运商')).toHaveValue('测试快递')
  expect(screen.getByLabelText('运单号')).toHaveValue('TEST-001')
  expect(a.dispatch).not.toHaveBeenCalled()
})

it('consumes a message target once and preserves a different order after dispatch', async () => {
  const a = api(), user = userEvent.setup(), secondId = '10000000-0000-4000-8000-000000000002'
  const second = { ...merchantSummary, order_id: secondId, order_no: 'EC-SECOND' }
  vi.mocked(a.orders).mockResolvedValue({ items: [merchantSummary, second], has_more: false, next_cursor: null })
  vi.mocked(a.detail).mockImplementation(async id => ({ ...detailFixture, order: { ...detailFixture.order, order_id: id, order_no: id === secondId ? second.order_no : merchantSummary.order_no }, fulfillment: { ...detailFixture.fulfillment, order_id: id } }))
  vi.mocked(a.dispatch).mockResolvedValue({ ...fulfillmentFixture, order_id: secondId })
  render(<MerchantFulfillment api={a} active onForbidden={vi.fn()} initialOrderId={merchantSummary.order_id} initialOrderRequest={1} />)
  await screen.findByLabelText('承运商')
  await user.click(await screen.findByRole('button', { name: `查看履约详情 · ${second.order_no}` }))
  await screen.findByLabelText('承运商'); await fill(user)
  await user.click(screen.getByRole('button', { name: '确认登记整单发货' }))
  await screen.findByText('发货登记已确认。物流信息来源为商家录入。')
  expect(vi.mocked(a.detail).mock.calls.map(call => call[0])).toEqual([merchantSummary.order_id, secondId])
  expect(screen.getByRole('region', { name: '履约详情' })).toHaveTextContent(second.order_no)
})

it.each([false, true])('recovers an interrupted message detail under active restart or StrictMode (%s)', async strict => {
  const a = api(), onForbidden = vi.fn()
  let finish!: (value: typeof detailFixture) => void
  vi.mocked(a.detail).mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
  const component = (active: boolean) => <MerchantFulfillment api={a} active={active} onForbidden={onForbidden} initialOrderId={merchantSummary.order_id} initialOrderRequest={1} />
  const view = render(strict ? <StrictMode>{component(true)}</StrictMode> : component(true))
  if (!strict) { view.rerender(component(false)); view.rerender(component(true)) }
  await screen.findByLabelText('承运商')
  expect(a.detail).toHaveBeenCalledTimes(2)
  expect(vi.mocked(a.detail).mock.calls[0][1]?.aborted).toBe(true)
  await act(async () => finish({ ...detailFixture, order: { ...detailFixture.order, order_no: 'OLD-ABORTED' } }))
  expect(screen.queryByText('OLD-ABORTED')).not.toBeInTheDocument()
})

it('defers a new message selection while a dispatch outcome is pending, then opens once', async () => {
  const a = api(), user = userEvent.setup(), onForbidden = vi.fn(), secondId = '10000000-0000-4000-8000-000000000002'
  let finish!: (value: FulfillmentView) => void
  vi.mocked(a.dispatch).mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
  vi.mocked(a.detail).mockImplementation(async id => ({ ...detailFixture, order: { ...detailFixture.order, order_id: id }, fulfillment: { ...detailFixture.fulfillment, order_id: id } }))
  const view = render(<MerchantFulfillment api={a} active onForbidden={onForbidden} initialOrderId={merchantSummary.order_id} initialOrderRequest={1} />)
  await screen.findByLabelText('承运商'); await fill(user)
  await user.click(screen.getByRole('button', { name: '确认登记整单发货' }))
  view.rerender(<MerchantFulfillment api={a} active onForbidden={onForbidden} initialOrderId={secondId} initialOrderRequest={2} />)
  expect(a.detail).toHaveBeenCalledTimes(1)
  await act(async () => finish(fulfillmentFixture))
  await waitFor(() => expect(a.detail).toHaveBeenCalledTimes(2))
  expect(vi.mocked(a.detail).mock.calls[1][0]).toBe(secondId)
})
it('merchant list does not fetch addresses until explicit selection; invalid dispatch never posts', async () => {
  const a = api(), user = userEvent.setup()
  render(<MerchantFulfillment api={a} active onForbidden={vi.fn()} />)
  await screen.findByText(merchantSummary.order_no)
  expect(a.detail).not.toHaveBeenCalled(); expect(screen.queryByText(/13800000000/)).not.toBeInTheDocument()
  await user.click(screen.getByRole('button', { name: /查看履约详情/ }))
  await screen.findByText(/13800000000/)
  fireEvent.change(screen.getByLabelText('承运商'), { target: { value: 'A\u202eB' } }); fireEvent.change(screen.getByLabelText('运单号'), { target: { value: 'TEST-001' } })
  expect(screen.getByRole('button', { name: '确认登记整单发货' })).toBeDisabled()
  fireEvent.submit(screen.getByLabelText('承运商').closest('form')!)
  expect(a.dispatch).not.toHaveBeenCalled()
})
it('unknown dispatch keeps exact body locked and retries it only after recovery GET', async () => {
  const a = api(); vi.mocked(a.dispatch).mockRejectedValueOnce(new CommerceError()).mockResolvedValue(fulfillmentFixture)
  const { user } = await merchant(a); await fill(user)
  await user.click(screen.getByRole('button', { name: '确认登记整单发货' }))
  await screen.findByRole('button', { name: '恢复并重试原发货请求' })
  expect(screen.getByRole('button', { name: /查看履约详情/ })).toBeDisabled()
  await user.click(screen.getByRole('button', { name: '恢复并重试原发货请求' }))
  await screen.findByText('发货登记已确认。物流信息来源为商家录入。')
  expect(a.detail).toHaveBeenCalledTimes(2)
  expect(vi.mocked(a.dispatch).mock.calls[0].slice(0, 2)).toEqual(vi.mocked(a.dispatch).mock.calls[1].slice(0, 2))
})
it('a committed dispatch is recovered without another write', async () => {
  const a = api(), user = userEvent.setup(), onChanged = vi.fn(); vi.mocked(a.dispatch).mockRejectedValue(new CommerceError())
  render(<MerchantFulfillment api={a} active onForbidden={vi.fn()} onChanged={onChanged} />)
  await user.click(await screen.findByRole('button',{name:/查看履约详情/})); await screen.findByLabelText('承运商'); await fill(user)
  await user.click(screen.getByRole('button', { name: '确认登记整单发货' }))
  await screen.findByRole('button', { name: '恢复并重试原发货请求' })
  expect(onChanged).not.toHaveBeenCalled()
  vi.mocked(a.detail).mockResolvedValue({ order: { ...detailFixture.order, status: 'shipped' }, fulfillment: fulfillmentFixture })
  await user.click(screen.getByRole('button', { name: '恢复并重试原发货请求' }))
  await screen.findByText('发货登记已确认。物流信息来源为商家录入。'); expect(a.dispatch).toHaveBeenCalledTimes(1)
  expect(onChanged).toHaveBeenCalledTimes(1)
})
it('permission failure clears an already visible address and disables writes', async () => {
  const a = api(), { user, onForbidden } = await merchant(a)
  expect(screen.getByText(/13800000000/)).toBeInTheDocument()
  vi.mocked(a.orders).mockRejectedValue(new CommerceError(403, 'PURCHASE_FORBIDDEN'))
  await user.click(screen.getByRole('button', { name: '刷新履约订单' }))
  await waitFor(() => expect(onForbidden).toHaveBeenCalled())
  expect(screen.queryByText(/13800000000/)).not.toBeInTheDocument(); expect(screen.queryByLabelText('承运商')).not.toBeInTheDocument()
})
it('a processing order has no dispatch control', async () => {
  const a = api(), user = userEvent.setup()
  vi.mocked(a.detail).mockResolvedValue({ ...detailFixture, order: { ...detailFixture.order, status: 'processing' } })
  render(<MerchantFulfillment api={a} active onForbidden={vi.fn()} />)
  await user.click(await screen.findByRole('button', { name: /查看履约详情/ })); await screen.findByText(/13800000000/)
  expect(screen.queryByRole('button', { name: '确认登记整单发货' })).not.toBeInTheDocument(); expect(a.dispatch).not.toHaveBeenCalled()
})
it('leaving during private detail retrieval aborts it and allows a new selection on return', async () => {
  const a = api(), user = userEvent.setup(), onForbidden = vi.fn(); let finish!: (v: typeof detailFixture) => void
  vi.mocked(a.detail).mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
  const view = render(<MerchantFulfillment api={a} active onForbidden={onForbidden} />)
  await user.click(await screen.findByRole('button', { name: /查看履约详情/ }))
  const signal = vi.mocked(a.detail).mock.calls[0][1]!
  view.rerender(<MerchantFulfillment api={a} active={false} onForbidden={onForbidden} />)
  expect(signal.aborted).toBe(true)
  await act(async () => finish(detailFixture)); expect(screen.queryByText(/13800000000/)).not.toBeInTheDocument()
  view.rerender(<MerchantFulfillment api={a} active onForbidden={onForbidden} />)
  await user.click(await screen.findByRole('button', { name: /查看履约详情/ })); await screen.findByText(/13800000000/)
})
it('opens customer logistics in a portal and cancels a closed read before reopening', async () => {
  const a = api(), user = userEvent.setup(), order = { ...detailFixture.order, status: 'shipped' as const }
  let finish!: (value: FulfillmentView) => void
  vi.mocked(a.get).mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
  render(<CustomerFulfillment api={a} active order={order} onReceived={vi.fn()} />)
  const panel = screen.getByRole('region', { name: `订单物流 ${order.order_no}` }), opener = within(panel).getByRole('button', { name: '物流与收货' })
  expect(a.get).not.toHaveBeenCalled()
  await user.click(opener)
  const dialog = screen.getByRole('dialog', { name: '物流与收货' }), signal = vi.mocked(a.get).mock.calls[0][1]!
  expect(panel).not.toContainElement(dialog)
  expect(dialog).toHaveTextContent(order.order_no)
  expect(within(dialog).getByRole('status')).toHaveTextContent('正在读取物流记录')
  await user.click(within(dialog).getByRole('button', { name: '关闭物流与收货' }))
  expect(signal.aborted).toBe(true)
  expect(screen.queryByRole('dialog', { name: '物流与收货' })).not.toBeInTheDocument()
  expect(opener).toHaveFocus()
  await act(async () => finish({ ...fulfillmentFixture, shipment: { ...fulfillmentFixture.shipment!, carrier: 'OLD-CLOSED-READ' } }))
  expect(screen.queryByText('OLD-CLOSED-READ')).not.toBeInTheDocument()
  await user.click(opener)
  expect(await within(screen.getByRole('dialog', { name: '物流与收货' })).findByText('商家录入')).toBeVisible()
  expect(a.get).toHaveBeenCalledTimes(2)
  expect(a.receive).not.toHaveBeenCalled()
})

it('returns customer logistics focus to its opener inside an existing order modal', async () => {
  const a = api(), user = userEvent.setup()
  render(<AftersaleDialog open busy={false} heading="订单详情" onClose={vi.fn()}><CustomerFulfillment api={a} active order={detailFixture.order} onReceived={vi.fn()} /></AftersaleDialog>)
  const orderDialog = screen.getByRole('dialog', { name: '订单详情' }), opener = within(orderDialog).getByRole('button', { name: '物流与收货' })
  await user.click(opener)
  const logistics = screen.getByRole('dialog', { name: '物流与收货' })
  expect(orderDialog).not.toContainElement(logistics)
  await user.click(within(logistics).getByRole('button', { name: '关闭物流与收货' }))
  expect(orderDialog).toBeVisible()
  expect(opener).toHaveFocus()
})

it('inactive customer logistics aborts its read and ignores a late result', async () => {
  const a = api(), user = userEvent.setup(), props = { api: a, order: detailFixture.order, onReceived: vi.fn() }
  let finish!: (value: FulfillmentView) => void
  vi.mocked(a.get).mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
  const view = render(<CustomerFulfillment {...props} active />)
  await user.click(screen.getByRole('button', { name: '物流与收货' }))
  const signal = vi.mocked(a.get).mock.calls[0][1]!
  view.rerender(<CustomerFulfillment {...props} active={false} />)
  expect(signal.aborted).toBe(true)
  expect(screen.queryByRole('dialog', { name: '物流与收货' })).not.toBeInTheDocument()
  await act(async () => finish({ ...fulfillmentFixture, shipment: { ...fulfillmentFixture.shipment!, carrier: 'OLD-INACTIVE-READ' } }))
  view.rerender(<CustomerFulfillment {...props} active />)
  expect(screen.queryByRole('dialog', { name: '物流与收货' })).not.toBeInTheDocument()
  expect(a.get).toHaveBeenCalledTimes(1)
  await user.click(screen.getByRole('button', { name: '物流与收货' }))
  expect(await screen.findByText('商家录入')).toBeVisible()
  expect(screen.queryByText('OLD-INACTIVE-READ')).not.toBeInTheDocument()
  expect(a.receive).not.toHaveBeenCalled()
})

it('customer confirms receipt in one logistics modal showing the real items and only accepts shipped/label_created', async () => {
  const a = api(), user = userEvent.setup(), onReceived = vi.fn(), order = { ...detailFixture.order, status: 'shipped' as const }
  render(<CustomerFulfillment api={a} active order={order} onReceived={onReceived} />)
  await user.click(screen.getByRole('button', { name: '物流与收货' }))
  const logistics = screen.getByRole('dialog', { name: '物流与收货' })
  const opener = await screen.findByRole('button', { name: '确认收货' })
  await user.click(opener)
  const dialog = screen.getByRole('dialog', { name: '确认收货' })
  expect(opener.isConnected).toBe(true)
  expect(dialog).toBeVisible()
  expect(dialog).toBe(logistics)
  expect(document.querySelectorAll('dialog[open]')).toHaveLength(1)
  expect(dialog).toHaveTextContent(order.items[0].name)
  expect(dialog).toHaveTextContent(order.order_no)
  expect(a.receive).not.toHaveBeenCalled()
  await user.click(screen.getByRole('button', { name: '暂不确认' })); expect(a.receive).not.toHaveBeenCalled()
  expect(screen.getByRole('button', { name: '确认收货' })).toBe(opener)
  expect(opener).toHaveFocus()
  await user.click(screen.getByRole('button', { name: '确认收货' }))
  await user.click(screen.getByRole('button', { name: '我已收到全部商品，确认收货' }))
  await screen.findByText('顾客已确认收货'); expect(onReceived).toHaveBeenCalledTimes(1)
  expect(within(logistics).getByRole('status')).toHaveTextContent('确认收货成功')
  expect(screen.queryByRole('button', { name: '确认收货' })).not.toBeInTheDocument()
})
it('acknowledges receipt only after the confirmed write and preserves success through parent order refresh', async () => {
  const a = api(), user = userEvent.setup(), onReceived = vi.fn(), order = { ...detailFixture.order, status: 'shipped' as const }
  let finish!: (view: FulfillmentView) => void
  vi.mocked(a.receive).mockImplementation(() => new Promise(resolve => { finish = resolve }))
  const view = render(<CustomerFulfillment api={a} active order={order} onReceived={onReceived} />)
  await user.click(screen.getByRole('button', { name: '物流与收货' }))
  await user.click(await screen.findByRole('button', { name: '确认收货' }))
  await user.click(screen.getByRole('button', { name: '我已收到全部商品，确认收货' }))
  expect(screen.queryByText('确认收货成功')).not.toBeInTheDocument()
  await act(async () => finish(receivedFixture))
  expect(screen.getByRole('status')).toHaveTextContent('确认收货成功')
  vi.mocked(a.get).mockResolvedValue(receivedFixture)
  view.rerender(<CustomerFulfillment api={a} active order={{ ...order, status: 'delivered' }} onReceived={onReceived} />)
  await screen.findByText('顾客已确认收货')
  expect(screen.getByRole('status')).toHaveTextContent('确认收货成功')
  await user.click(screen.getByRole('button', { name: '关闭物流与收货' }))
  await user.click(screen.getByRole('button', { name: '物流与收货' }))
  await screen.findByText('顾客已确认收货')
  expect(screen.queryByText('确认收货成功')).not.toBeInTheDocument()
})
it('does not announce receipt success merely from reading an already delivered shipment', async () => {
  const a = api(), user = userEvent.setup()
  vi.mocked(a.get).mockResolvedValue(receivedFixture)
  render(<CustomerFulfillment api={a} active order={{ ...detailFixture.order, status: 'delivered' }} onReceived={vi.fn()} />)
  await user.click(screen.getByRole('button', { name: '物流与收货' }))
  await screen.findByText('顾客已确认收货')
  expect(screen.queryByText('确认收货成功')).not.toBeInTheDocument()
  expect(a.receive).not.toHaveBeenCalled()
})
it.each(['paid', 'processing', 'delivered'] as const)('never offers receipt for order state %s even with a label', async status => {
  const a = api(), user = userEvent.setup()
  render(<CustomerFulfillment api={a} active order={{ ...detailFixture.order, status }} onReceived={vi.fn()} />)
  await user.click(screen.getByRole('button', { name: '物流与收货' })); await screen.findByText('商家录入')
  expect(screen.queryByRole('button', { name: '确认收货' })).not.toBeInTheDocument(); expect(a.receive).not.toHaveBeenCalled()
})
it('unknown receipt recovers with the same shipment and request ID; prevents double submission', async () => {
  const a = api(), user = userEvent.setup(); vi.mocked(a.receive).mockRejectedValueOnce(new CommerceError()).mockResolvedValue(receivedFixture)
  render(<CustomerFulfillment api={a} active order={{ ...detailFixture.order, status: 'shipped' }} onReceived={vi.fn()} />)
  await user.click(screen.getByRole('button', { name: '物流与收货' })); await user.click(await screen.findByRole('button', { name: '确认收货' }))
  await user.dblClick(screen.getByRole('button', { name: '我已收到全部商品，确认收货' }))
  await screen.findByRole('button', { name: '恢复并重试原收货请求' }); expect(a.receive).toHaveBeenCalledTimes(1)
  expect(screen.queryByText('确认收货成功')).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: '关闭确认收货' })).toBeDisabled()
  await user.click(screen.getByRole('button', { name: '暂不确认' }))
  const logistics = screen.getByRole('dialog', { name: '物流与收货' })
  expect(within(logistics).getByRole('button', { name: '关闭物流与收货' })).toBeDisabled()
  expect(within(logistics).getByRole('button', { name: '恢复并重试原收货请求' })).toBeVisible()
  await user.click(screen.getByRole('button', { name: '恢复并重试原收货请求' }))
  await screen.findByText('顾客已确认收货')
  expect(screen.getByRole('status')).toHaveTextContent('确认收货成功')
  expect(vi.mocked(a.receive).mock.calls[0].slice(0, 2)).toEqual(vi.mocked(a.receive).mock.calls[1].slice(0, 2))
})
it('inactive navigation aborts a write and preserves recovery; late responses never mark receipt', async () => {
  const a = api(), user = userEvent.setup(), onReceived = vi.fn(); let finish!: (v: FulfillmentView) => void
  vi.mocked(a.receive).mockImplementation(() => new Promise(resolve => { finish = resolve }))
  const props = { api: a, order: { ...detailFixture.order, status: 'shipped' as const }, onReceived }
  const view = render(<CustomerFulfillment {...props} active />)
  await user.click(screen.getByRole('button', { name: '物流与收货' })); await user.click(await screen.findByRole('button', { name: '确认收货' })); await user.click(screen.getByRole('button', { name: '我已收到全部商品，确认收货' }))
  const signal = vi.mocked(a.receive).mock.calls[0][2]!
  view.rerender(<CustomerFulfillment {...props} active={false} />); expect(signal.aborted).toBe(true)
  await act(async () => finish(receivedFixture)); expect(onReceived).not.toHaveBeenCalled()
  expect(screen.queryByText('确认收货成功')).not.toBeInTheDocument()
  vi.mocked(a.get).mockResolvedValue(receivedFixture)
  const reads = vi.mocked(a.get).mock.calls.length
  view.rerender(<CustomerFulfillment {...props} active />)
  expect(screen.queryByRole('dialog', { name: '物流与收货' })).not.toBeInTheDocument()
  expect(a.get).toHaveBeenCalledTimes(reads)
  await user.click(screen.getByRole('button', { name: '物流与收货' }))
  await user.click(await screen.findByRole('button', { name: '恢复并重试原收货请求' }))
  await waitFor(() => expect(onReceived).toHaveBeenCalledTimes(1)); expect(a.receive).toHaveBeenCalledTimes(1)
})
