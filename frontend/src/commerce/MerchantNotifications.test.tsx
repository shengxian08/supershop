import { act, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, it, vi } from 'vitest'
import { CommerceError } from './api'
import { MerchantNotifications } from './MerchantNotifications'
import type { MerchantNotificationApi } from './merchantNotificationApi'
import { merchantSummary } from './fulfillmentFixtures'
import { orderFixture } from './purchasingFixtures'

const notice={notification_id:merchantSummary.order_id,kind:'order_paid' as const,occurred_at:merchantSummary.created_at,read_at:merchantSummary.created_at,order:{...merchantSummary,items:orderFixture.items.map(line=>({...line,images:[]}))}}
const page={items:[notice],unread_count:0,pending_dispatch_count:1,has_more:false,next_cursor:null}
function setup(){const api:MerchantNotificationApi={list:vi.fn().mockResolvedValue(page),read:vi.fn().mockResolvedValue(notice)};return{api,onOrdersChanged:vi.fn(),onOpenOrder:vi.fn(),onForbidden:vi.fn()}}
afterEach(()=>vi.useRealTimers())

it('refreshes from an accessible icon beside the pending summary and blocks duplicate clicks while loading',async()=>{
 const props=setup(),user=userEvent.setup();render(<MerchantNotifications {...props} active />)
 await user.click(await screen.findByRole('button',{name:'商家消息，1 笔待发货'}))
 const panel=screen.getByRole('dialog',{name:'商家消息'}),refresh=within(panel).getByRole('button',{name:'刷新消息'})
 expect(refresh.textContent).toBe('')
 expect(refresh).toHaveAttribute('title','刷新消息')
 expect(refresh.querySelector('svg')).not.toBeNull()
 expect(within(panel).getByText('1 笔待发货 · 订单发货提醒').parentElement).toContainElement(refresh)
 let finish!:(value:typeof page)=>void
 vi.mocked(props.api.list).mockImplementationOnce(()=>new Promise(resolve=>{finish=resolve}))
 const before=vi.mocked(props.api.list).mock.calls.length
 await user.click(refresh)
 expect(refresh).toBeDisabled();expect(refresh).toHaveAttribute('aria-busy','true')
 await user.click(refresh)
 expect(props.api.list).toHaveBeenCalledTimes(before+1)
 await act(async()=>finish({...page,pending_dispatch_count:2}))
 await screen.findByRole('button',{name:'商家消息，2 笔待发货'})
 expect(refresh).toBeEnabled();expect(refresh).toHaveAttribute('aria-busy','false')
 expect(props.api.read).not.toHaveBeenCalled()
})

it('keeps a read paid order red until dispatched, and viewing never marks read',async()=>{
 const props=setup(),user=userEvent.setup();render(<MerchantNotifications {...props} active />)
 await user.click(await screen.findByRole('button',{name:'商家消息，1 笔待发货'}))
 const panel=screen.getByRole('dialog',{name:'商家消息'})
 expect(within(panel).getByText('待发货',{exact:true})).toBeVisible();expect(within(panel).getByLabelText('1 笔待发货订单')).toHaveTextContent('1')
 await user.click(within(panel).getByRole('button',{name:/查看订单 ·/}))
 expect(props.onOpenOrder).toHaveBeenCalledWith(notice.order.order_id);expect(props.api.read).not.toHaveBeenCalled()
 await user.click(screen.getByRole('button',{name:'商家消息，1 笔待发货'}));expect(screen.getByLabelText('1 笔待发货订单')).toBeVisible()
 vi.mocked(props.api.list).mockResolvedValue({...page,pending_dispatch_count:0,items:[{...notice,order:{...notice.order,status:'shipped'}}]})
 await user.click(screen.getByRole('button',{name:'刷新消息'}));await screen.findByRole('button',{name:'商家消息，无待发货'})
 expect(screen.getByText('已发货',{exact:true})).toBeVisible();expect(screen.queryByLabelText('1 笔待发货订单')).not.toBeInTheDocument()
})
it('uses the server total across pages and puts pending orders before shipped history',async()=>{
 const props=setup(),user=userEvent.setup(),shipped={...notice,notification_id:'10000000-0000-4000-8000-000000000002',read_at:null,order:{...notice.order,order_id:'10000000-0000-4000-8000-000000000002',order_no:'EC-SHIPPED',status:'shipped' as const}}
 vi.mocked(props.api.list).mockResolvedValue({...page,items:[shipped,notice],unread_count:99,pending_dispatch_count:25})
 render(<MerchantNotifications {...props} active />);await user.click(await screen.findByRole('button',{name:'商家消息，25 笔待发货'}))
 const rows=screen.getByRole('dialog',{name:'商家消息'}).querySelectorAll('.merchant-message')
 expect(rows[0]).toHaveTextContent(notice.order.order_no);expect(rows[1]).toHaveTextContent('EC-SHIPPED')
 expect(screen.getAllByLabelText('1 笔待发货订单')).toHaveLength(1);expect(screen.queryByText('未读',{exact:true})).not.toBeInTheDocument()
})
it('refreshes immediately after validated dispatch and ignores an interrupted stale read',async()=>{
 const props=setup();let finish!:(value:typeof page)=>void
 vi.mocked(props.api.list).mockImplementationOnce(()=>new Promise(resolve=>{finish=resolve})).mockResolvedValue({...page,pending_dispatch_count:0,items:[{...notice,order:{...notice.order,status:'shipped'}}]})
 const view=render(<MerchantNotifications {...props} active refresh={0} />),signal=vi.mocked(props.api.list).mock.calls[0][1]!
 view.rerender(<MerchantNotifications {...props} active refresh={1} />);expect(signal.aborted).toBe(true)
 await screen.findByRole('button',{name:'商家消息，无待发货'});await act(async()=>finish(page))
 expect(screen.getByRole('button',{name:'商家消息，无待发货'})).toBeVisible()
})
it('drops stale expanded history when shipping changes the authoritative queue',async()=>{
 const props=setup(),user=userEvent.setup(),rows=Array.from({length:21},(_,n)=>({...notice,notification_id:`10000000-0000-4000-8000-${String(n+1).padStart(12,'0')}`,order:{...notice.order,order_id:`10000000-0000-4000-8000-${String(n+1).padStart(12,'0')}`,order_no:`EC-QUEUE-${n}`}}))
 const first={...page,items:rows.slice(0,20),pending_dispatch_count:21,has_more:true,next_cursor:`0:${rows[19].notification_id}`};let shipped=false
 vi.mocked(props.api.list).mockImplementation(async cursor=>cursor?{...page,items:[rows[20]],pending_dispatch_count:21}:shipped?{...first,pending_dispatch_count:20}:first)
 render(<MerchantNotifications {...props} active />);await user.click(await screen.findByRole('button',{name:'商家消息，21 笔待发货'}))
 await user.click(screen.getByRole('button',{name:'加载更多订单消息'}));expect(await screen.findByText('EC-QUEUE-20',{exact:true})).toBeVisible()
 shipped=true;await user.click(screen.getByRole('button',{name:'刷新消息'}));await screen.findByRole('button',{name:'商家消息，20 笔待发货'})
 expect(screen.queryByText('EC-QUEUE-20',{exact:true})).not.toBeInTheDocument()
})
it('polls newly committed orders once and avoids a historical toast',async()=>{
 vi.useFakeTimers();const props=setup();vi.mocked(props.api.list).mockResolvedValueOnce({...page,items:[],pending_dispatch_count:0})
 render(<MerchantNotifications {...props} active />);await act(async()=>{});expect(screen.queryByRole('status')).not.toBeInTheDocument()
 await act(async()=>vi.advanceTimersByTimeAsync(5000));expect(screen.getByRole('status')).toHaveTextContent('收到 1 笔已付款订单');expect(props.onOrdersChanged).toHaveBeenCalledTimes(1)
 await act(async()=>vi.advanceTimersByTimeAsync(10000));expect(props.onOrdersChanged).toHaveBeenCalledTimes(1)
})
it('a failed refresh retains reminders without marking orders dispatched',async()=>{
 const props=setup(),user=userEvent.setup();render(<MerchantNotifications {...props} active />)
 await user.click(await screen.findByRole('button',{name:'商家消息，1 笔待发货'}));vi.mocked(props.api.list).mockRejectedValue(new CommerceError(503))
 await user.click(screen.getByRole('button',{name:'刷新消息'}));await screen.findByRole('alert')
 expect(screen.getByRole('button',{name:'商家消息，1 笔待发货'})).toBeVisible();expect(screen.getByLabelText('1 笔待发货订单')).toBeVisible();expect(props.api.read).not.toHaveBeenCalled()
})
it('refreshes fulfillment on cancellation status changes without a new-payment toast',async()=>{
 const props=setup(),user=userEvent.setup();render(<MerchantNotifications {...props} active />)
 await user.click(await screen.findByRole('button',{name:'商家消息，1 笔待发货'}))
 expect(props.onOrdersChanged).not.toHaveBeenCalled()
 vi.mocked(props.api.list).mockResolvedValue({...page,pending_dispatch_count:0,items:[{...notice,order:{...notice.order,status:'refund_pending'}}]})
 await user.click(screen.getByRole('button',{name:'刷新消息'}));await screen.findByRole('button',{name:'商家消息，无待发货'})
 expect(props.onOrdersChanged).toHaveBeenCalledOnce()
 expect(screen.getByText('退款处理中',{exact:true})).toBeVisible()
 expect(screen.queryByLabelText('1 笔待发货订单')).not.toBeInTheDocument()
 expect(screen.queryByText(/收到 .* 笔已付款订单/)).not.toBeInTheDocument()
 await user.click(screen.getByRole('button',{name:'刷新消息'}));expect(props.onOrdersChanged).toHaveBeenCalledOnce()
})
it('refreshes fulfillment when only the global pending total changes outside the loaded page',async()=>{
 const props=setup(),user=userEvent.setup();vi.mocked(props.api.list).mockResolvedValue({...page,pending_dispatch_count:21})
 render(<MerchantNotifications {...props} active />);await user.click(await screen.findByRole('button',{name:'商家消息，21 笔待发货'}))
 vi.mocked(props.api.list).mockResolvedValue({...page,pending_dispatch_count:20})
 await user.click(screen.getByRole('button',{name:'刷新消息'}));await screen.findByRole('button',{name:'商家消息，20 笔待发货'})
 expect(props.onOrdersChanged).toHaveBeenCalledOnce()
 expect(screen.queryByText(/收到 .* 笔已付款订单/)).not.toBeInTheDocument()
})
it('permission revocation clears messages and stops background reads',async()=>{
 vi.useFakeTimers();const props=setup();render(<MerchantNotifications {...props} active />);await act(async()=>{})
 vi.mocked(props.api.list).mockRejectedValue(new CommerceError(403,'PURCHASE_FORBIDDEN'));await act(async()=>vi.advanceTimersByTimeAsync(5000));expect(props.onForbidden).toHaveBeenCalledTimes(1)
 const calls=vi.mocked(props.api.list).mock.calls.length;await act(async()=>vi.advanceTimersByTimeAsync(15000));expect(props.api.list).toHaveBeenCalledTimes(calls);expect(screen.queryByText(notice.order.order_no)).not.toBeInTheDocument()
})
