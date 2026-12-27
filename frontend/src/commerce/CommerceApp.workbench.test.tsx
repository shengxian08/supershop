import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeAll, expect, it, vi } from 'vitest'
import { cartFixture } from './purchasingFixtures'
import { aftersaleDetail, aftersaleSummary } from './aftersalesFixtures'
import { attentionKinds } from './merchantOverviewApi'

const id = cartFixture.items[0].product_id
const sessionId = '20000000-0000-4000-8000-000000000001'
const runId = '30000000-0000-4000-8000-000000000001'
const date = '2026-09-28T00:00:00Z'
const product = { product_id: id, sku: 'QH-HOME-01', name: '青禾日常好物', price_minor: 9900, currency: 'CNY', category: 'home', images: [] }

beforeAll(() => {
  HTMLDialogElement.prototype.showModal = function () { this.open = true }
  HTMLDialogElement.prototype.close = function () { this.open = false; this.dispatchEvent(new Event('close')) }
})
afterEach(() => { window.history.replaceState(null, '', '/app'); window.localStorage.clear(); vi.unstubAllGlobals() })

function mockCommerce(merchant = false, withAftersale = false, access?: Promise<{ role: 'catalog_manager' | null }>) {
  window.innerWidth = 1440
  const reads: URL[] = [], writes: { path: string; body: Record<string, unknown> }[] = []
  const json = (value: unknown) => new Response(JSON.stringify(value), { headers: { 'Content-Type': 'application/json' } })
  const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), window.location.origin), path = url.pathname
    if (init?.method && init.method !== 'GET') writes.push({ path, body: JSON.parse(String(init.body || '{}')) as Record<string, unknown> })
    else reads.push(url)
    if (path === '/auth/session') return json({ authenticated: true, login_available: true, tenant_id: id, customer_id: id, subject: merchant ? 'portfolio:synthetic-merchant' : 'portfolio:synthetic-customer', csrf_token: 'c'.repeat(43), expires_at: new Date(Date.now() + 3600000).toISOString() })
    if (path === '/demo/meta') return json({ model_provider: 'deterministic' })
    if (path === '/commerce/access') return json(access ? await access : { role: merchant ? 'catalog_manager' : null })
    if (merchant && path === '/commerce/merchant/overview') return json({ version: 1, snapshot_at: date, buckets: attentionKinds.map(kind => ({ kind, count: 0, capped: false })) })
    if (withAftersale && path === '/commerce/aftersales') return json({ items: [aftersaleSummary()], has_more: false, next_cursor: null })
    if (withAftersale && path === `/commerce/aftersales/${aftersaleDetail.case.case_id}`) return json(aftersaleDetail)
    if (path === '/storefront/products') return json({ items: [product], has_more: false, next_cursor: null })
    if (path === `/storefront/products/${id}`) return json({ ...product, description: '适合日常使用的家居好物。' })
    if (path === '/commerce/cart') return json(cartFixture)
    if (path === '/commerce/cart/items') return json({ ...cartFixture, version: 2, items: [{ ...cartFixture.items[0], quantity: 3, line_total_minor: 29700 }], total_amount_minor: 29700 })
    if (path === '/agent/sessions') return json({ sessions: [{ session_id: sessionId, title: '之前挑选的商品', status: 'active', created_at: date, updated_at: date, last_activity_at: date, version: 1 }], has_more: false, next_cursor: null })
    if (path === `/agent/sessions/${sessionId}/turns`) return json({ turns: [{ run_id: runId, completed_at: date, messages: [{ role: 'user', content: '之前的问题' }, { role: 'assistant', content: '之前的商品回答' }] }], has_more: false, next_cursor: null })
    if (path === `/agent/sessions/${sessionId}/runs`) return json({ runs: [], has_more: false, next_offset: null })
    return json({ items: [], has_more: false, next_cursor: null })
  })
  vi.stubGlobal('fetch', fetcher)
  return { reads, writes }
}

it('retains the authenticated selected aftersale and its real related order in the sent snapshot', async () => {
  const data = mockCommerce(false, true), user = userEvent.setup()
  window.history.replaceState(null, '', '/demo/app#aftersales')
  const { CommerceApp } = await import('./CommerceApp')
  render(<CommerceApp />)
  await user.click(await screen.findByRole('button', { name: '查看售后详情' }))
  await screen.findByText(aftersaleDetail.case.reason)
  await user.click(screen.getByRole('button', { name: '关闭售后详情' }))
  await user.click(screen.getByRole('button', { name: 'Agent' }))
  await user.type(screen.getByRole('textbox', { name: '消息' }), '这个申请现在什么进度？只查，不重新退款。')
  await user.click(screen.getByRole('button', { name: '发送消息' }))
  await waitFor(() => expect(data.writes.some(write => write.path === '/agent/requests')).toBe(true))
  expect(data.writes.find(write => write.path === '/agent/requests')?.body.ui_context).toMatchObject({
    page: 'aftersales', selection: [
      { kind: 'aftersale', id: aftersaleDetail.case.case_id },
      { kind: 'order', id: aftersaleDetail.case.order_id, label: aftersaleDetail.case.order_no },
    ],
  })
})

it('consumes a selected product on send while retaining it in the request snapshot', async () => {
  const data = mockCommerce(), user = userEvent.setup()
  window.history.replaceState(null, '', '/demo/app#shop')
  const { CommerceApp } = await import('./CommerceApp')
  render(<CommerceApp />)
  const products = await screen.findByRole('region', { name: '商品列表' })
  await within(products).findByText(product.name)
  await user.click(within(products).getByRole('button', { name: `讨论${product.name}` }))
  await user.click(screen.getByRole('button', { name: 'Agent' }))
  const discussion = screen.getByRole('region', { name: '当前讨论对象' })
  expect(within(discussion).getByText(product.name)).toBeVisible()
  expect(screen.queryByRole('menu', { name: '任务方向' })).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: /^任务方向：/ })).not.toBeInTheDocument()
  await user.type(screen.getByRole('textbox', { name: '消息' }), '这个多少钱')
  await user.click(screen.getByRole('button', { name: '发送消息' }))
  await waitFor(() => expect(data.writes.some(write => write.path === '/agent/requests')).toBe(true))
  expect(data.writes.find(write => write.path === '/agent/requests')?.body.ui_context).toMatchObject({ page: 'shop', selection: [{ kind: 'product', id, label: product.name }], candidates: [] })
  expect(data.writes.find(write => write.path === '/agent/requests')?.body).not.toHaveProperty('task_mode')
  expect(screen.queryByRole('region', { name: '当前讨论对象' })).not.toBeInTheDocument()
  await user.click(screen.getByRole('button', { name: '商品浏览' }))
  await within(await screen.findByRole('region', { name: '商品列表' })).findByText(product.name)
  await user.click(screen.getByRole('button', { name: 'Agent' }))
  expect(screen.queryByRole('region', { name: '当前讨论对象' })).not.toBeInTheDocument()
})

it.each([false, true])('opens the role-appropriate homepage after login (merchant: %s)', async merchant => {
  const data = mockCommerce(merchant)
  window.history.replaceState(null, '', '/demo/app')
  const { CommerceApp } = await import('./CommerceApp')
  const { container } = render(<CommerceApp />)
  expect(await screen.findByRole('heading', { name: merchant ? '需要关注' : '购物助手' })).toBeVisible()
  expect(screen.queryByRole('heading', { name: merchant ? '店铺身份' : '当前身份' })).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '展开信息栏' })).not.toBeInTheDocument()
  expect(container.querySelector('.workbench-side-panel')).not.toBeInTheDocument()
  if (merchant) {
    expect(screen.getByRole('heading', { name: '商品管理' })).toBeVisible()
    for (const title of ['支付待核查', '售后待审核', '退货待跟进与验收', '退款待核查', '账单待处理']) expect(await screen.findByRole('heading', { name: title })).toBeVisible()
    expect(screen.getByRole('button', { name: '商家工作台' })).toHaveAttribute('aria-current', 'page')
    expect(screen.queryByRole('textbox', { name: '消息' })).not.toBeInTheDocument()
  } else {
    expect(await screen.findByRole('region', { name: '待处理任务概览' })).toBeVisible()
    expect(screen.getByRole('button', { name: 'Agent' })).toHaveAttribute('aria-current', 'page')
  }
  expect(container.querySelectorAll('.agent-workspace-header')).toHaveLength(1)
  expect(screen.queryByRole('heading', { name: '为日常挑一件真正喜欢的' })).not.toBeInTheDocument()
  expect(container.querySelector('.portfolio-banner')).not.toBeInTheDocument()
  expect(data.writes).toEqual([])
})

it.each(['#agent', `?session=${sessionId}`, `?request=${runId}`])('keeps merchant assistant and recovery deep links on the assistant: %s', async location => {
  mockCommerce(true)
  window.history.replaceState(null, '', `/demo/app${location}`)
  const { CommerceApp } = await import('./CommerceApp')
  render(<CommerceApp />)
  expect(await screen.findByText('商枢旗舰店')).toBeVisible()
  expect(screen.getByRole('button', { name: 'Agent' })).toHaveAttribute('aria-current', 'page')
  expect(screen.queryByRole('heading', { name: '需要关注' })).not.toBeInTheDocument()
  if (location.startsWith('?session')) expect(await screen.findByText('之前的商品回答')).toBeVisible()
})

it('preserves an explicit assistant navigation made before merchant permissions resolve', async () => {
  let resolveAccess!: (value: { role: 'catalog_manager' | null }) => void
  const access = new Promise<{ role: 'catalog_manager' | null }>(resolve => { resolveAccess = resolve })
  mockCommerce(true, false, access)
  window.history.replaceState(null, '', '/demo/app')
  const user = userEvent.setup(), { CommerceApp } = await import('./CommerceApp')
  render(<CommerceApp />)
  await user.click(await screen.findByRole('button', { name: 'Agent' }))
  await act(async () => { resolveAccess({ role: 'catalog_manager' }) })
  expect(await screen.findByRole('heading', { name: '店铺助手' })).toBeVisible()
  expect(screen.getByRole('button', { name: 'Agent' })).toHaveAttribute('aria-current', 'page')
  expect(screen.queryByRole('heading', { name: '需要关注' })).not.toBeInTheDocument()
})

it('keeps the workbench and draft while showing assistant UI only in its own section', async () => {
  const data = mockCommerce(), user = userEvent.setup()
  window.history.replaceState(null, '', '/demo/app#agent')
  const { CommerceApp } = await import('./CommerceApp')
  const { container } = render(<CommerceApp />)
  await user.click(await screen.findByRole('button', { name: `打开会话 ${sessionId}` }))
  await screen.findByText('之前的商品回答')
  const input = screen.getByRole('textbox', { name: '消息' }), sidebar = screen.getByRole('complementary', { name: '会话' })
  await user.type(input, '我想比较这几件商品')
  await user.click(screen.getByRole('button', { name: '商品目录' }))
  const catalog = await screen.findByRole('region', { name: '商品列表' })
  await within(catalog).findByText(product.name)
  expect(screen.queryByRole('complementary', { name: '会话' })).not.toBeInTheDocument()
  expect(input).not.toBeVisible()
  expect(screen.queryByRole('textbox', { name: '消息' })).not.toBeInTheDocument()
  expect(screen.queryByRole('heading', { name: '历史对话' })).not.toBeInTheDocument()
  expect(screen.queryByRole('heading', { name: '最近的执行任务' })).not.toBeInTheDocument()
  expect(screen.getByRole('complementary', { name: '工作台导航' })).toBeVisible()
  expect(input).toHaveValue('我想比较这几件商品')
  expect(screen.queryByRole('heading', { name: '当前身份' })).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: '商品目录' })).toHaveAttribute('aria-current', 'page')
  expect(container.querySelector('.shop-hero')).not.toBeInTheDocument()

  await user.click(screen.getByRole('button', { name: '家居' }))
  await user.type(screen.getByRole('searchbox', { name: '搜索商品' }), 'QH-HOME-01')
  await user.click(within(catalog).getByRole('button', { name: '搜索' }))
  await waitFor(() => expect(data.reads.some(url => url.pathname === '/storefront/products' && url.searchParams.get('category') === 'home' && url.searchParams.get('query') === 'QH-HOME-01')).toBe(true))
  await within(catalog).findByText(product.name)
  await user.click(within(catalog).getByRole('button', { name: '加入购物车' }))
  await waitFor(() => expect(data.writes).toHaveLength(1))
  expect(data.writes[0]).toMatchObject({ path: '/commerce/cart/items', body: { product_id: id, quantity: 3, expected_version: 1 } })
  await user.click(screen.getByRole('button', { name: '购物车与订单' }))
  const cart = await screen.findByRole('region', { name: '购物车' })
  await waitFor(() => expect(within(cart).getByRole('spinbutton', { name: '数量 · 耳机' })).toBeEnabled())
  expect(screen.queryByRole('textbox', { name: '消息' })).not.toBeInTheDocument()
  await user.click(screen.getByRole('button', { name: '我的售后' }))
  expect(await screen.findByRole('heading', { name: '售后与退款' })).toBeVisible()
  expect(input).not.toBeVisible()
  expect(input).toHaveValue('我想比较这几件商品')
  await user.click(screen.getByRole('button', { name: 'Agent' }))
  expect(await screen.findByText('之前的商品回答')).toBeVisible()
  expect(screen.getByRole('textbox', { name: '消息' })).toBe(input)
  expect(screen.getByRole('complementary', { name: '会话' })).toBe(sidebar)
  expect(screen.getByRole('button', { name: `打开会话 ${sessionId}` })).toHaveAttribute('aria-pressed', 'true')
  expect(input).toHaveValue('我想比较这几件商品')
  expect(container.querySelectorAll('.agent-workspace-header')).toHaveLength(1)
  expect(container.querySelectorAll('#message-input')).toHaveLength(1)
})

it('opens catalog deep links in the workbench and routes product-detail questions to the same assistant', async () => {
  const data = mockCommerce(), user = userEvent.setup()
  window.history.replaceState(null, '', '/demo/app#shop')
  const { CommerceApp } = await import('./CommerceApp')
  render(<CommerceApp />)
  await screen.findByRole('heading', { name: '好物挑选' })
  expect(screen.queryByRole('complementary', { name: '会话' })).not.toBeInTheDocument()
  expect(screen.queryByRole('textbox', { name: '消息' })).not.toBeInTheDocument()
  await user.click(await screen.findByRole('button', { name: `查看${product.name}详情` }))
  const detail = await screen.findByRole('dialog', { name: product.name })
  expect(within(detail).getByText('适合日常使用的家居好物。')).toBeVisible()
  await user.click(within(detail).getByRole('button', { name: '向 Agent 提问' }))
  await waitFor(() => expect(screen.getByRole('textbox', { name: '消息' })).toHaveValue(`查看商品「${product.name}」的详情。`))
  expect(within(screen.getByRole('region', { name: '当前讨论对象' })).getByText(product.name)).toHaveAttribute('title', product.name)
  expect(screen.getByRole('heading', { name: '购物助手' })).toBeVisible()
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  expect(screen.getByRole('complementary', { name: '会话' })).toBeVisible()
  expect(data.writes).toEqual([])
  fireEvent.click(screen.getByRole('button', { name: '查看待审批任务' }))
  expect(await screen.findByRole('heading', { name: '待确认操作' })).toBeVisible()
})

it.each([false, true])('keeps every business navigation destination outside the conversation (merchant: %s)', async merchant => {
  const data = mockCommerce(merchant), user = userEvent.setup()
  window.history.replaceState(null, '', '/demo/app#agent')
  const { CommerceApp } = await import('./CommerceApp')
  render(<CommerceApp />)
  await screen.findByRole('heading', { name: merchant ? '店铺助手' : '购物助手' })
  const navigation = screen.getByRole('navigation', { name: '商城导航' })
  expect(await screen.findByRole('region', { name: '待处理任务概览' })).toBeVisible()
  const destinations = merchant ? ['商家工作台', '商品浏览', '发货与履约', '支付核查', '营销', '售后审核'] : ['商品浏览', '商品目录', '购物车与订单', '我的售后']
  for (const name of destinations) {
    await user.click(await within(navigation).findByRole('button', { name }))
    expect(screen.getByRole('region', { name: '商城业务工作区' })).toBeVisible()
    expect(screen.queryByRole('textbox', { name: '消息' })).not.toBeInTheDocument()
    expect(screen.queryByRole('complementary', { name: '会话' })).not.toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: '最近的执行任务' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '新建会话' })).not.toBeInTheDocument()
    expect(screen.queryByRole('region', { name: '待处理任务概览' })).not.toBeInTheDocument()
    expect(document.querySelector('.workbench-approval-bar')).not.toBeInTheDocument()
  }
  await user.click(within(navigation).getByRole('button', { name: 'Agent' }))
  expect(await screen.findByRole('region', { name: '待处理任务概览' })).toBeVisible()
  expect(data.writes).toEqual([])
})

it('opens a marketing brief and enters the assistant only after explicitly requesting a draft', async () => {
  const data = mockCommerce(true), user = userEvent.setup()
  window.history.replaceState(null, '', '/demo/app#agent')
  const { CommerceApp } = await import('./CommerceApp')
  render(<CommerceApp />)
  const navigation = await screen.findByRole('navigation', { name: '商城导航' })
  await user.click(await within(navigation).findByRole('button', { name: '营销' }))
  expect(await screen.findByRole('heading', { name: '营销工作台' })).toBeVisible()
  expect(window.location.hash).toBe('#marketing')
  expect(screen.queryByRole('textbox', { name: '消息' })).not.toBeInTheDocument()
  await user.type(screen.getByRole('textbox', { name: '商品名称' }), '青禾台灯')
  await user.type(screen.getByRole('textbox', { name: '商品卖点' }), '暖光，可调节亮度')
  await user.click(screen.getByRole('button', { name: '使用店铺助手起草' }))
  expect(screen.getByRole('heading', { name: '店铺助手' })).toBeVisible()
  const draft = screen.getByRole('textbox', { name: '消息' }) as HTMLTextAreaElement
  await waitFor(() => expect(draft.value).toContain('青禾台灯'))
  expect(draft.value).toContain('暖光，可调节亮度')
  await user.click(within(navigation).getByRole('button', { name: '营销' }))
  expect(screen.getByRole('textbox', { name: '商品名称' })).toHaveValue('青禾台灯')
  expect(screen.getByRole('textbox', { name: '商品卖点' })).toHaveValue('暖光，可调节亮度')
  expect(data.writes).toEqual([])
})

it('shows a permission explanation for a customer opening a merchant marketing link', async () => {
  mockCommerce()
  window.history.replaceState(null, '', '/demo/app#marketing')
  const { CommerceApp } = await import('./CommerceApp')
  render(<CommerceApp />)
  expect(await screen.findByText('当前账号没有营销文案权限。')).toBeVisible()
  expect(screen.queryByRole('heading', { name: '营销工作台' })).not.toBeInTheDocument()
  expect(screen.queryByRole('textbox', { name: '消息' })).not.toBeInTheDocument()
})
