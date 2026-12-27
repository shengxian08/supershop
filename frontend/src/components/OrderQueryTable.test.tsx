import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Presentation } from '../api/presentation'
import type { VerifiedOrders } from '../commerce/purchaseState'
import { cupOrder, headphoneOrders, orderQueryFacts, orderQueryPresentation, orderQueryTask, queryAt } from '../test/orderQueryFixtures'
import { ResultCards } from './ResultCards'

beforeEach(() => { vi.spyOn(globalThis, 'fetch').mockRejectedValue(new Error('Offline image')) })
afterEach(() => vi.restoreAllMocks())
const show = (presentation = orderQueryPresentation(), props: Partial<Parameters<typeof ResultCards>[0]> = {}) =>
  render(<ResultCards presentation={presentation} fill={vi.fn()} disabled={false} {...props} />)

describe('compact order and logistics query table', () => {
  it('renders just the semantically selected orders once, preserving backend order and merging matching details and tracking', () => {
    const presentation = orderQueryPresentation(), saved = structuredClone(presentation)
    show(presentation)
    const table = screen.getByRole('table', { name: '订单与物流查询结果' })
    expect(screen.getAllByRole('table')).toHaveLength(1)
    const rows = within(table).getAllByRole('row')
    expect(rows).toHaveLength(3)
    expect(rows[1]).toHaveTextContent('EC-HEAD-81')
    expect(rows[2]).toHaveTextContent('EC-HEAD-82')
    expect(screen.queryByText('保温杯')).not.toBeInTheDocument()
    expect(screen.queryByText('EC-CUP-83')).not.toBeInTheDocument()
    expect(screen.getAllByText('EC-HEAD-81')).toHaveLength(1)
    expect(screen.getAllByText('EC-HEAD-82')).toHaveLength(1)
    expect(rows[1]).toHaveTextContent('待发货')
    expect(rows[2]).toHaveTextContent('已到达分拨中心')
    expect(rows[2]).toHaveTextContent('SYNTH-82')
    expect(screen.queryByRole('region', { name: '任务核查结果' })).not.toBeInTheDocument()
    expect(presentation).toEqual(saved)
    expect(screen.getByRole('region', { name: '订单与物流表格，可横向滚动' })).toHaveAttribute('tabindex', '0')
  })

  it('uses scalar order references and exact subjects without treating original fact indexes as filtered projection indexes', () => {
    const data = orderQueryPresentation()
    data.blocks = [data.blocks[0], { kind: 'agent_task', data: { ...orderQueryTask, facts: [
      { ...orderQueryFacts[0], subject: null, path: 'items.7.order_id', value: headphoneOrders[1].order_id },
    ] } }]
    show(data)
    const rows = within(screen.getByRole('table')).getAllByRole('row')
    expect(rows).toHaveLength(2)
    expect(rows[1]).toHaveTextContent('EC-HEAD-82')
    expect(screen.queryByText('EC-HEAD-81')).not.toBeInTheDocument()
    expect(screen.queryByText('EC-CUP-83')).not.toBeInTheDocument()
  })

  it('merges selected orders across list pages without losing the first page or duplicating an order', () => {
    const data = orderQueryPresentation(), first = data.blocks[0]
    if (first.kind !== 'customer_orders') throw new Error('Fixture')
    first.data.items = [headphoneOrders[0], cupOrder]
    data.blocks.push({ kind: 'customer_orders', data: { ...first.data, items: [headphoneOrders[1], headphoneOrders[0]] } })
    show(data)
    const rows = within(screen.getByRole('table')).getAllByRole('row')
    expect(rows).toHaveLength(3)
    expect(rows[1]).toHaveTextContent(headphoneOrders[0].order_no)
    expect(rows[2]).toHaveTextContent(headphoneOrders[1].order_no)
  })

  it.each([
    { status: 'cancelled', label: '已取消' },
    { status: 'paid', label: '待发货' },
  ] as const)('uses the latest matching summary status $status without moving its first row', latest => {
    const data = orderQueryPresentation(), first = data.blocks[0]
    if (first.kind !== 'customer_orders') throw new Error('Fixture')
    first.data.items = [{ ...headphoneOrders[0], status: 'pending_payment' }, headphoneOrders[1]]
    data.blocks = [first, { kind: 'customer_orders', data: { ...first.data, items: [{ ...headphoneOrders[0], status: latest.status, total_amount_minor: 27900 }] } }]
    const saved = structuredClone(data)
    show(data)
    const rows = within(screen.getByRole('table')).getAllByRole('row')
    expect(rows).toHaveLength(3)
    expect(rows[1]).toHaveTextContent(headphoneOrders[0].order_no)
    expect(rows[2]).toHaveTextContent(headphoneOrders[1].order_no)
    expect(rows[1]).toHaveTextContent(latest.label)
    expect(rows[1]).toHaveTextContent(/CNY\s*279.00/)
    expect(rows[1]).not.toHaveTextContent('待付款')
    expect(data).toEqual(saved)
  })

  it('uses a later matching order-list state instead of an earlier logistics state', () => {
    const data = orderQueryPresentation(), list = data.blocks[0]
    if (list.kind !== 'customer_orders') throw new Error('Fixture')
    list.data.items = [{ ...headphoneOrders[0], status: 'cancelled' }]
    data.blocks = [
      { kind: 'order_status', data: { order_no: headphoneOrders[0].order_no, status: 'pending_payment', shipment: null } },
      list,
      { kind: 'agent_task', data: { ...orderQueryTask, facts: [{ ...orderQueryFacts[0], value: 'cancelled' }] } },
    ]
    show(data)
    const row = within(screen.getByRole('table')).getAllByRole('row')[1]
    expect(row).toHaveTextContent('已取消')
    expect(row).not.toHaveTextContent('待付款')
  })

  it.each([
    { status: 'paid', label: '待发货' },
    { status: 'shipped', label: '已发货' },
  ] as const)('uses a later logistics state $status instead of an earlier order-list state', latest => {
    const data = orderQueryPresentation(), list = data.blocks[0]
    if (list.kind !== 'customer_orders') throw new Error('Fixture')
    list.data.items = [{ ...headphoneOrders[0], status: 'pending_payment' }]
    data.blocks = [list, { kind: 'order_status', data: { order_no: headphoneOrders[0].order_no, status: latest.status, shipment: null } }]
    show(data)
    const row = within(screen.getByRole('table')).getAllByRole('row')[1]
    expect(row).toHaveTextContent(latest.label)
    expect(row).not.toHaveTextContent('待付款')
    expect(row).toHaveTextContent('轻盈耳机')
  })

  it('uses a later detail state while retaining the already observed shipment fields', () => {
    const data = orderQueryPresentation(), detail = data.blocks[2], tracking = data.blocks[4]
    if (detail.kind !== 'order_detail' || tracking.kind !== 'order_status') throw new Error('Fixture')
    data.blocks = [tracking, { ...detail, data: { ...detail.data, status: 'delivered' } }]
    show(data)
    const row = within(screen.getByRole('table')).getAllByRole('row')[1]
    expect(row).toHaveTextContent('已送达')
    expect(row).toHaveTextContent('SYNTH-82')
    expect(row).toHaveTextContent('降噪耳机')
  })

  it('retains legacy unknown scope and explicitly unknown logistics without guessing from item names', () => {
    const data = orderQueryPresentation()
    data.blocks = [data.blocks[0]]
    show(data)
    const rows = within(screen.getByRole('table')).getAllByRole('row')
    expect(rows).toHaveLength(4)
    expect(rows[1]).toHaveTextContent('物流尚未查询')
    expect(rows[3]).toHaveTextContent('物流尚未查询')
    expect(screen.getByText('保温杯')).toBeVisible()
    expect(screen.queryByText(/示例快递|预计送达/)).not.toBeInTheDocument()
  })

  it('deduplicates only the same order identity and uses current state only after both ID and public order number match', () => {
    const data = orderQueryPresentation(), list = data.blocks[0]
    if (list.kind !== 'customer_orders') throw new Error('Fixture')
    list.data.items.push({ ...headphoneOrders[0] })
    const verifiedOrders: VerifiedOrders = {
      [headphoneOrders[0].order_id]: { ...headphoneOrders[0], status: 'refunded', product_ids: [], order_no: 'OTHER-NUMBER' },
      [headphoneOrders[1].order_id]: { ...headphoneOrders[1], status: 'delivered', product_ids: [] },
    }
    show(data, { verifiedOrders })
    const rows = within(screen.getByRole('table')).getAllByRole('row')
    expect(rows).toHaveLength(3)
    expect(rows[1]).toHaveTextContent('待发货')
    expect(rows[1]).not.toHaveTextContent('已退款')
    expect(rows[2]).toHaveTextContent('已送达')
  })

  it('keeps detail-only and status-only queries in one table while leaving unobserved cells unknown', () => {
    const data = orderQueryPresentation()
    data.blocks = data.blocks.filter(block => block.kind === 'order_detail' || block.kind === 'order_status')
    show(data)
    const table = screen.getByRole('table')
    expect(within(table).getAllByRole('row')).toHaveLength(3)
    expect(table).toHaveTextContent('商品明细待查询')
    expect(table).toHaveTextContent('暂无记录')
    expect(table).toHaveTextContent('降噪耳机')
  })

  it('does not convert a nested shipment status into an order status in a facts-only legacy result', () => {
    show({ version: 1, truncated: false, blocks: [{ kind: 'agent_task', data: { ...orderQueryTask, facts: [
      { ...orderQueryFacts[0], tool_name: 'get_order_status', path: 'order_no', value: headphoneOrders[0].order_no },
      { ...orderQueryFacts[0], tool_name: 'get_order_status', path: 'shipment.status', value: 'delivered' },
    ] } }] })
    const row = within(screen.getByRole('table')).getAllByRole('row')[1]
    const cells = within(row).getAllByRole('cell')
    expect(cells[2]).toHaveTextContent('状态待查询')
  })

  it('merges explicitly bound legacy item and shipment facts without inventing a carrier, tracking number or arrival date', () => {
    show({ version: 1, truncated: false, blocks: [{ kind: 'agent_task', data: { ...orderQueryTask, facts: [
      { ...orderQueryFacts[0], tool_name: 'get_order', path: 'order_no', value: headphoneOrders[0].order_no },
      { ...orderQueryFacts[0], tool_name: 'get_order', path: 'items.0.product_name_snapshot', value: '轻盈耳机' },
      { ...orderQueryFacts[0], tool_name: 'get_order_status', path: 'shipment.status', value: 'in_transit' },
      { ...orderQueryFacts[0], tool_name: 'get_order_status', path: 'shipment.latest_event.description', value: '已离开发货仓' },
    ] } }] })
    const table = screen.getByRole('table')
    expect(table).toHaveTextContent('轻盈耳机')
    expect(table).toHaveTextContent('运输中')
    expect(table).toHaveTextContent('已离开发货仓')
    expect(table).not.toHaveTextContent('物流尚未查询')
    expect(table).not.toHaveTextContent(/示例快递|SYNTH|预计送达/)
  })

  it('treats malformed legacy fact currency and dates as unknown without crashing the query table', () => {
    show({ version: 1, truncated: false, blocks: [{ kind: 'agent_task', data: { ...orderQueryTask, facts: [
      { ...orderQueryFacts[0], tool_name: 'get_order', path: 'order_no', value: headphoneOrders[0].order_no },
      { ...orderQueryFacts[0], tool_name: 'get_order', path: 'total_amount_minor', value: 29900 },
      { ...orderQueryFacts[0], tool_name: 'get_order', path: 'currency', value: 'unrecognized' },
      { ...orderQueryFacts[0], tool_name: 'get_order', path: 'created_at', value: 'not-a-date' },
    ] } }] })
    expect(screen.getByRole('table')).toHaveTextContent('暂无记录')
    expect(screen.queryByText('Invalid Date')).not.toBeInTheDocument()
  })

  it('keeps unresolved order-ID evidence from filtering the list to an invented empty success', () => {
    const data = orderQueryPresentation()
    data.blocks[1] = { kind: 'agent_task', data: { ...orderQueryTask, facts: [
      { ...orderQueryFacts[0], subject: null, path: 'order_id', value: 'e4000000-0000-4000-8000-000000000099' },
    ] } }
    show(data)
    expect(screen.queryByRole('table')).not.toBeInTheDocument()
    expect(screen.getByRole('region', { name: '任务核查结果' })).toBeVisible()
  })

  it('uses current fulfillment for the exact order and does not inject unrelated current shipments', () => {
    const first = headphoneOrders[0], second = headphoneOrders[1]
    const verifiedOrders: VerifiedOrders = { [first.order_id]: { order_id: first.order_id, order_no: first.order_no,
      status: 'shipped', product_ids: [], fulfillment: { order_id: first.order_id,
        shipment: { shipment_id: 'a4000000-0000-4000-8000-000000000081', carrier: '当前承运商', tracking_number: 'SYNTH-CURRENT', status: 'label_created', source: 'merchant_recorded', created_at: queryAt, updated_at: queryAt }, events: [{ operation: 'dispatch', occurred_at: queryAt }] } },
      [second.order_id]: { order_id: 'e4000000-0000-4000-8000-000000000099', order_no: second.order_no, status: 'refunded', product_ids: [] },
    }
    show(orderQueryPresentation(), { verifiedOrders })
    const rows = within(screen.getByRole('table')).getAllByRole('row')
    expect(rows[1]).toHaveTextContent('SYNTH-CURRENT')
    expect(rows[1]).toHaveTextContent('已创建运单')
    expect(rows[2]).toHaveTextContent('SYNTH-82')
    expect(rows[2]).not.toHaveTextContent('已退款')
  })

  it('keeps read-only row actions bound to the exact order ID and preserves the composer', async () => {
    const onBusinessAction = vi.fn(), fill = vi.fn(), user = userEvent.setup()
    show(orderQueryPresentation(), { onBusinessAction, fill })
    const rows = within(screen.getByRole('table')).getAllByRole('row')
    await user.click(within(rows[2]).getByRole('button', { name: '查看物流' }))
    expect(onBusinessAction).toHaveBeenLastCalledWith({ kind: 'navigate', target: 'purchases', entity_id: headphoneOrders[1].order_id })
    expect(fill).not.toHaveBeenCalled()
  })

  it.each(['order_detail', 'order_status'] as const)('fills the exact public number for %s without a verified ID even when a business handler exists', async kind => {
    const data = orderQueryPresentation()
    const block = data.blocks.find(block => block.kind === kind)
    if (!block || block.kind !== 'order_detail' && block.kind !== 'order_status') throw new Error('Fixture')
    data.blocks = [block]
    const onBusinessAction = vi.fn(), fill = vi.fn(), user = userEvent.setup()
    show(data, { onBusinessAction, fill })
    await user.click(within(screen.getByRole('table')).getByRole('button'))
    expect(fill).toHaveBeenCalledExactlyOnceWith(kind === 'order_status'
      ? `查看订单 ${block.data.order_no} 的物流与当前状态。` : `查看订单 ${block.data.order_no} 的详情。`)
    expect(onBusinessAction).not.toHaveBeenCalled()
  })

  it('preserves small product thumbnails beside their product names and historical prices', async () => {
    const product = { product_id: 'd3000000-0000-4000-8000-000000000081', name: '轻盈耳机' }
    vi.mocked(fetch).mockResolvedValue(new Response(JSON.stringify({ ...product, sku: 'CURRENT', description: '公开商品', category: 'digital', price_minor: 99999, currency: 'JPY', images: [{ asset_id: 'a3000000-0000-4000-8000-000000000081', alt: '轻盈耳机' }] }), { headers: { 'Content-Type': 'application/json' } }))
    const data: Presentation = { version: 1, truncated: false, blocks: [{ kind: 'customer_orders', data: {
      intent: 'order_lookup', items: [{ ...headphoneOrders[0], item_products: [product] }], has_more: false, next_cursor: null, observed_at: queryAt,
    } }] }
    show(data)
    const image = await screen.findByRole('img', { name: '轻盈耳机' })
    expect(image.closest('td')).toHaveTextContent('轻盈耳机')
    expect(image.closest('.product-thumbnail')).toHaveClass('order-query-thumbnail')
    expect(screen.getByRole('table')).toHaveTextContent(/CNY\s*299.00/)
    expect(screen.queryByText(/JPY/)).not.toBeInTheDocument()
  })

  it.each(['unknown', 'failed', 'needs_confirmation'] as const)('retains original outcome details for %s', outcome => {
    const data = orderQueryPresentation()
    data.blocks[1] = { kind: 'agent_task', data: { ...orderQueryTask, outcome, issues: ['STATUS_READ_FAILED'] } }
    show(data)
    expect(screen.queryByRole('table')).not.toBeInTheDocument()
    expect(screen.getByRole('region', { name: '任务核查结果' })).toBeVisible()
  })

  it('preserves aftersales selection and mixed product/write content', () => {
    const data: Presentation = { version: 1, truncated: false, blocks: [{ kind: 'customer_orders', data: {
      intent: 'aftersale_request', items: [cupOrder], has_more: false, next_cursor: null, observed_at: queryAt,
    } }] }
    show(data)
    expect(screen.queryByRole('table')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: '选择订单' })).toBeVisible()
  })
})
