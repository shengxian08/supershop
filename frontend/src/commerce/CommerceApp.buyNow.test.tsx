import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it, vi } from 'vitest'
import { cartFixture, orderFixture } from './purchasingFixtures'
import { taskSnapshot } from '../test/customerTaskFixtures'

it.each(['card', 'typed'] as const)('keeps a %s purchase and verified payment in the conversation until the customer explicitly opens an order', async source => {
  const sessionId = '80000000-0000-4000-8000-000000000001'
  const runId = '80000000-0000-4000-8000-000000000002'
  const date = new Date().toISOString()
  let paid = false
  let previousReadFails = false, currentReadFails = false
  const previousOrder = { ...orderFixture, order_id: '10000000-0000-4000-8000-000000000009', order_no: 'PREVIOUS-ORDER', status: 'paid', items: [{ ...orderFixture.items[0], product_id: '10000000-0000-4000-8000-000000000008' }] }
  let finishAdmission!: () => void
  const writes: string[] = []
  const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status, headers: { 'Content-Type': 'application/json' } })
  const run = (requestId: string) => ({ client_request_id: requestId, session_id: sessionId, run_id: runId,
    trace_id: runId, status: 'succeeded', started_at: date, completed_at: date,
    failure_category: null, model_step_count: 2, tool_call_count: 2,
    stage: 'succeeded', progress_sequence: 1, tool_name: null, cancel_requested: false, usage: null })
  const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = new URL(String(input), window.location.origin).pathname
    if (init?.method === 'POST') writes.push(path)
    if (path === '/auth/session') return json({ authenticated: true, login_available: true,
      tenant_id: cartFixture.items[0].product_id, customer_id: cartFixture.items[0].product_id, subject: 'buy-now-customer',
      csrf_token: 'c'.repeat(43), expires_at: new Date(Date.now() + 3600000).toISOString() })
    if (path === '/demo/meta') return json({ model_provider: 'deterministic' })
    if (path === '/commerce/access') return json({ role: null })
    if (path === '/commerce/cart') return json(cartFixture)
    if (path === '/commerce/orders') return json({ items: [previousOrder, ...(writes.length ? [{ ...orderFixture, status: paid ? 'paid' : 'pending_payment' }] : [])], has_more: false, next_cursor: null })
    if (path === `/commerce/orders/${orderFixture.order_id}`) return currentReadFails ? json({}, 503) : json({ ...orderFixture, status: paid ? 'paid' : 'pending_payment' })
    if (path === `/commerce/orders/${previousOrder.order_id}`) return previousReadFails ? json({}, 503) : json(previousOrder)
    if (path === '/agent/requests' && init?.method === 'POST') {
      const body = JSON.parse(String(init.body)) as { client_request_id: string }
      await new Promise<void>(resolve => { finishAdmission = resolve })
      return json(run(body.client_request_id))
    }
    if (path.endsWith('/result')) return json({ status: 'success', session_id: sessionId, run_id: runId,
      trace_id: runId, answer: '订单已创建，模拟付款处理中。', model_steps: 2, tool_calls: 2, replayed: false,
      presentation: taskSnapshot('portfolio_purchase', { order_id: orderFixture.order_id, order_no: orderFixture.order_no,
        status: 'pending_payment', product_id: orderFixture.items[0].product_id, quantity: 2,
        total_amount_minor: orderFixture.total_amount_minor, currency: 'CNY' }) })
    if (path === '/agent/sessions') return json({ sessions: [], has_more: false, next_cursor: null })
    if (path.endsWith('/turns')) return json({ turns: [{ run_id: '80000000-0000-4000-8000-000000000003', completed_at: date, messages: [{ role: 'user', content: '之前的订单' }, { role: 'assistant', content: '可以查看订单。' }], presentation: { version: 1, truncated: false, blocks: [{ kind: 'product_detail', data: { product_id: orderFixture.items[0].product_id, sku: 'SKU', name: '耳机', description: '商品详情', price_minor: 9900, currency: 'CNY', available: 10, images: [] } }, { kind: 'order_status', data: { order_no: orderFixture.order_no, status: 'pending_payment', shipment: null } }, { kind: 'customer_orders', data: { items: [{ order_id: previousOrder.order_id, order_no: previousOrder.order_no, status: 'paid', currency: 'CNY', total_amount_minor: 19800, created_at: date, item_names: ['之前的耳机'] }], has_more: false, next_cursor: null, observed_at: date } }] } }], has_more: false, next_cursor: null })
    if (path.endsWith('/runs')) return json({ runs: [], has_more: false, next_offset: null })
    return json({ items: [], has_more: false, next_cursor: null })
  })
  vi.stubGlobal('fetch', fetcher)
  window.history.replaceState(null, '', `/demo/app?session=${sessionId}#agent`)
  try {
    const { CommerceApp } = await import('./CommerceApp')
    render(<CommerceApp />)
    const user = userEvent.setup()
    const ordersCard = await screen.findByRole('region', { name: '我的订单选择' })
    await user.click(within(ordersCard).getByRole('button', { name: '查看订单详情' }))
    const previous = await screen.findByRole('dialog', { name: '订单详情' })
    await within(previous).findByText(previousOrder.order_no)
    expect(window.location.hash).toBe('#agent')
    await user.click(within(previous).getByRole('button', { name: '关闭订单详情' }))
    if (source === 'card') {
      const buy = await screen.findByRole('button', { name: '一键购买' })
      fireEvent.click(buy); fireEvent.click(buy)
    } else fireEvent.change(screen.getByRole('textbox', { name: '消息' }), { target: { value: '我想买一件青岚降噪耳机。' } })
    expect(writes).toEqual([])
    expect(screen.getByRole('textbox', { name: '消息' })).toHaveValue(source === 'card' ? '购买 SKU 1 件' : '我想买一件青岚降噪耳机。')
    fireEvent.submit(screen.getByRole('form', { name: '发送消息' }))
    await waitFor(() => expect(writes).toEqual(['/agent/requests']))
    expect(window.location.hash).toBe('#agent')
    const progress = await screen.findByRole('dialog', { name: '本次付款' })
    expect(screen.getByRole('textbox', { name: '消息' })).toBeVisible()
    expect(window.location.hash).toBe('#agent')
    expect(within(progress).getByRole('heading', { name: '正在创建订单' })).toBeVisible()
    expect(screen.queryByRole('region', { name: '本次购买进度' })).not.toBeInTheDocument()
    expect(writes).toEqual(['/agent/requests'])
    await act(async () => finishAdmission())
    await within(progress).findByRole('heading', { name: '正在付款' })
    expect(window.location.hash).toBe('#agent')
    expect(within(progress).queryByLabelText('付款成功')).not.toBeInTheDocument()
    paid = true
    await within(progress).findByRole('heading', { name: '付款成功' }, { timeout: 3500 })
    expect(within(progress).getByRole('img', { name: '付款成功' })).toBeVisible()
    expect(within(progress).getByRole('button', { name: '查看本次订单' })).toBeVisible()
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 1800)) })
    expect(progress).toBeVisible()
    expect(window.location.hash).toBe('#agent')
    await user.click(within(progress).getByRole('button', { name: '查看本次订单' }))
    const boughtOrder = screen.getByRole('region', { name: '本次订单' })
    await waitFor(() => expect(boughtOrder).toHaveFocus())
    expect(within(boughtOrder).getByRole('heading', { name: orderFixture.order_no })).toBeVisible()
    expect(window.location.hash).toBe('#purchases')
    expect(screen.queryByRole('dialog', { name: '本次付款' })).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Agent' }))
    expect(window.location.hash).toBe('#agent')
    await user.click(screen.getByRole('button', { name: '购物车与订单' }))
    const purchasesStart = screen.getByRole('heading', { name: '购物车与订单' }).closest('main')!
    await waitFor(() => expect(purchasesStart).toHaveFocus())
    expect(boughtOrder).not.toHaveFocus()
    await user.click(screen.getByRole('button', { name: '购物车与订单' }))
    await waitFor(() => expect(purchasesStart).toHaveFocus())
    await user.click(screen.getByRole('button', { name: 'Agent' }))
    const product = screen.getByRole('region', { name: '商品详情结果' })
    expect(screen.queryByRole('region', { name: '当前讨论对象' })).not.toBeInTheDocument()
    expect(within(product).getByText('购买成功')).toBeVisible()
    expect(within(product).queryByRole('button', { name: '一键购买' })).not.toBeInTheDocument()
    expect(within(screen.getByRole('region', { name: '物流查询结果' })).getByText('待发货')).toBeVisible()
    expect(screen.queryByRole('region', { name: '本次购买进度' })).not.toBeInTheDocument()
    expect(within(screen.getByRole('region', { name: '模拟购买结果' })).getByText('待发货')).toBeVisible()
    expect(screen.queryByRole('button', { name: '查看本次购买进度' })).not.toBeInTheDocument()
    await user.click(within(product).getByRole('button', { name: '查看本次订单' }))
    expect(window.location.hash).toBe('#purchases')
    await waitFor(() => expect(boughtOrder).toHaveFocus())
    expect(within(boughtOrder).getByRole('heading', { name: orderFixture.order_no })).toBeVisible()
    await user.click(screen.getByRole('button', { name: 'Agent' }))
    previousReadFails = true
    await user.click(within(screen.getByRole('region', { name: '我的订单选择' })).getByRole('button', { name: '查看订单详情' }))
    const previousFailure = await screen.findByRole('dialog', { name: '订单详情' })
    await within(previousFailure).findByRole('alert')
    await user.click(within(previousFailure).getByRole('button', { name: '关闭订单详情' }))
    expect(within(product).getByText('购买成功')).toBeVisible()
    currentReadFails = true
    await user.click(within(screen.getByRole('region', { name: '模拟购买结果' })).getByRole('button', { name: '查看订单详情' }))
    const currentFailure = await screen.findByRole('dialog', { name: '订单详情' })
    await within(currentFailure).findByRole('alert')
    expect(within(currentFailure).queryByText(previousOrder.order_no)).not.toBeInTheDocument()
    currentReadFails = false
    await user.click(within(currentFailure).getByRole('button', { name: '重新读取订单' }))
    await within(currentFailure).findByText(orderFixture.order_no)
    expect(within(currentFailure).getByText(orderFixture.shipping.recipient)).toBeVisible()
    await user.click(within(currentFailure).getByRole('button', { name: '返回对话' }))
    expect(screen.queryByRole('dialog', { name: '订单详情' })).not.toBeInTheDocument()
    expect(window.location.hash).toBe('#agent')
    await waitFor(() => expect(writes).toEqual(['/agent/requests']))
  } finally { window.history.replaceState(null, '', '/app'); vi.unstubAllGlobals() }
}, 15000)
