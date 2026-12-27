import { test, expect } from '@playwright/test'
import { spawn, type ChildProcess } from 'node:child_process'
import { mkdir } from 'node:fs/promises'
import { resolve } from 'node:path'
import type { ChatRequest } from '../src/api/contracts'
import type { WorkflowPlan } from '../src/api/interaction'
import { cartProposalFixture } from '../src/commerce/cartProposalFixtures'
import { aftersaleDetail, aftersaleSummary } from '../src/commerce/aftersalesFixtures'

// Browser plugin not available. These synthetic HTTP fixtures exercise the
// rendered React contracts; real backend/model acceptance is a separate check.
const origin = 'http://127.0.0.1:5208'
let server: ChildProcess
test.beforeAll(async () => {
  server = spawn(process.execPath, [resolve('node_modules/vite/bin/vite.js'), '--host', '127.0.0.1', '--port', '5208', '--strictPort'], { windowsHide: true, stdio: 'ignore' })
  for (let attempt = 0; attempt < 100; attempt++) {
    if (server.exitCode !== null) throw new Error('Context workflow preview exited')
    try { if ((await fetch(origin)).ok) return } catch { /* starting owned preview */ }
    await new Promise(resolve => setTimeout(resolve, 100))
  }
  throw new Error('Context workflow preview did not start')
})
test.afterAll(() => server?.kill())

for (const merchant of [false, true]) for (const width of [1440, 390]) {
  test(`context snapshot retry and workflow actions ${merchant ? 'merchant' : 'customer'} ${width}`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 })
    const id = '10000000-0000-4000-8000-000000000001', other = '10000000-0000-4000-8000-000000000002'
    const sessionId = '20000000-0000-4000-8000-000000000001', workflowId = '30000000-0000-4000-8000-000000000001', stamp = new Date().toISOString()
    const products = [
      { product_id: id, sku: 'CONTEXT-01', name: '青禾测试耳机', price_minor: 9900, currency: 'CNY', category: 'digital', images: [] },
      { product_id: other, sku: 'CONTEXT-02', name: '青禾测试台灯', price_minor: 12900, currency: 'CNY', category: 'home', images: [] },
    ]
    const plan: WorkflowPlan = { version: 1, id: workflowId, title: '比较候选商品并准备购物车', status: 'needs_input', choices: products.map(item => ({ kind: 'product', id: item.product_id, label: item.name })), clarification: '请选择本次要讨论的候选', steps: [
      { id: 'search', kind: 'search', title: '查找候选', status: 'completed', missing_fields: [] },
      { id: 'compare', kind: 'compare', title: '比较候选', status: 'needs_input', missing_fields: ['候选选择'], action: { kind: 'resume', target: 'workflow' } },
    ] }
    const proposal: WorkflowPlan = { version: 1, id: '30000000-0000-4000-8000-000000000002', title: '核对原购物车提案', status: 'needs_confirmation', choices: [], steps: [
      { id: 'cart', kind: 'cart_change', title: '准备购物车修改', status: 'needs_confirmation', missing_fields: [], proposal: { kind: 'cart', proposal_id: cartProposalFixture.proposal_id } },
    ] }
    const refund: WorkflowPlan = { version: 1, id: '30000000-0000-4000-8000-000000000003', title: '继续原售后处理', status: 'needs_input', choices: [], steps: [
      { id: 'refund', kind: 'refund_recovery', title: '核对售后当前状态', status: 'needs_input', missing_fields: [], action: { kind: 'aftersale', target: merchant ? 'merchant-aftersales' : 'aftersales', entity_id: aftersaleDetail.case.case_id } },
    ] }
    const requests: ChatRequest[] = [], writes: string[] = [], errors: string[] = []
    page.on('pageerror', error => errors.push(error.message))
    page.on('console', message => { if (['error', 'warning'].includes(message.type()) && !message.text().includes('503')) errors.push(message.text()) })
    const run = () => ({ session_id: sessionId, run_id: `40000000-0000-4000-8000-${String(requests.length).padStart(12, '0')}`, trace_id: id, client_request_id: requests.at(-1)?.client_request_id ?? id,
      status: requests.length === 1 ? 'failed' : 'succeeded', stage: requests.length === 1 ? 'failed' : 'succeeded', started_at: stamp, completed_at: stamp, model_step_count: 1, tool_call_count: 1,
      failure_category: requests.length === 1 ? 'MODEL_PROVIDER_FAILED' : null, progress_sequence: 2, tool_name: null, cancel_requested: false, usage: null })
    await page.route(/^https?:\/\/[^/]+\/(auth|commerce|storefront|agent|health)\//, async route => {
      const request = route.request(), path = new URL(request.url()).pathname
      const json = (value: unknown, status = 200) => route.fulfill({ status, contentType: 'application/json', headers: { 'Cache-Control': 'no-store' }, body: JSON.stringify(value) })
      if (request.method() === 'POST') writes.push(path)
      if (path === '/auth/session') return json({ authenticated: true, login_available: true, tenant_id: id, customer_id: id, subject: merchant ? 'context-merchant' : 'context-customer', csrf_token: 'c'.repeat(43), expires_at: new Date(Date.now() + 3600000).toISOString() })
      if (path === '/commerce/access') return json({ role: merchant ? 'catalog_manager' : null })
      if (path === '/storefront/products') return json({ items: products, has_more: false, next_cursor: null })
      if (path.startsWith('/storefront/products/')) return json({ ...products.find(item => path.endsWith(item.product_id)), description: '用于测试上下文的合成商品。' })
      if (path === '/commerce/merchant/notifications') return json({ items: [], unread_count: 0, has_more: false, next_cursor: null })
      if (path === '/commerce/merchant/overview') return json({ version: 1, snapshot_at: stamp, buckets: ['payment_review', 'aftersale_requested', 'return_in_transit', 'refund_review', 'bill_attention'].map(kind => ({ kind, count: 0, capped: false })) })
      if (path === '/agent/workflows') return json({ items: [plan, proposal, refund], has_more: false, next_cursor: null })
      if (path.startsWith('/agent/workflows/')) return json([plan, proposal, refund].find(item => path.endsWith(item.id)))
      if (path === '/agent/requests' && request.method() === 'POST') { requests.push(request.postDataJSON() as ChatRequest); return json(run(), 202) }
      if (path.endsWith('/result')) return requests.length === 1 ? json({ error: { code: 'MODEL_PROVIDER_FAILED' } }, 503) : json({ status: 'success', session_id: sessionId, run_id: run().run_id, trace_id: id, answer: '已查询当前商品。', model_steps: 1, tool_calls: 1, replayed: false })
      if (path.endsWith('/input')) return json({ ...requests.at(-1), session_id: sessionId })
      if (path.startsWith('/agent/requests/')) return json(run())
      if (path === '/agent/sessions') return json({ sessions: requests.length ? [{ session_id: sessionId, title: '上下文测试', status: 'active', created_at: stamp, updated_at: stamp, last_activity_at: stamp, version: requests.length }] : [], has_more: false, next_cursor: null })
      if (path.endsWith('/turns')) return json({ turns: requests.length > 1 ? [{ run_id: run().run_id, completed_at: stamp, messages: [{ role: 'user', content: requests.at(-1)!.message }, { role: 'assistant', content: '已查询当前商品。' }] }] : [], has_more: false, next_cursor: null })
      if (path.endsWith('/runs')) return json({ runs: requests.length ? [run()] : [], has_more: false, next_offset: null })
      if (path.startsWith('/commerce/agent-runs/') && path.endsWith('/proposals')) return json({ version: 1, run_id: path.split('/')[3], access_role: merchant ? 'catalog_manager' : null, items: [], has_more: false, next_cursor: null })
      if (path === `/commerce/cart-proposals/${cartProposalFixture.proposal_id}`) return json(cartProposalFixture)
      if (path === '/commerce/cart-proposals') return json({ items: [cartProposalFixture] })
      if (path === `/commerce/${merchant ? 'merchant/' : ''}aftersales/${aftersaleDetail.case.case_id}`) return json(aftersaleDetail)
      if (path === `/commerce/${merchant ? 'merchant/' : ''}aftersales`) return json({ items: [aftersaleSummary()], has_more: false, next_cursor: null })
      if (path.startsWith('/health/')) return json({ status: 'ok' })
      return json({ items: [], has_more: false, next_cursor: null })
    })
    await page.goto(`${origin}/app#shop`)
    await expect(page).toHaveTitle(/电商/)
    await expect(page.getByRole('heading', { name: '好物挑选' })).toBeVisible()
    await page.getByRole('button', { name: `讨论${products[0].name}` }).click()
    await page.getByRole('button', { name: 'Agent', exact: true }).click()
    await expect(page.getByRole('region', { name: '当前讨论对象' })).toContainText(products[0].name)
    await page.getByRole('textbox', { name: '消息', exact: true }).fill('这个多少钱')
    await page.getByRole('button', { name: '发送消息', exact: true }).click()
    await expect(page.getByRole('button', { name: '重试原请求', exact: true })).toBeVisible()
    expect(requests[0].ui_context?.selection.map(item => item.id)).toEqual([id])
    await page.getByRole('button', { name: merchant ? '商品浏览' : '商品目录', exact: true }).click()
    await page.getByRole('button', { name: `讨论${products[1].name}` }).click()
    await page.getByRole('button', { name: 'Agent', exact: true }).click()
    await page.getByRole('button', { name: '重试原请求', exact: true }).click()
    await expect(page.getByRole('textbox', { name: '消息', exact: true })).toBeEnabled()
    await expect.poll(() => requests.length).toBe(2)
    expect(requests[1].ui_context).toEqual(requests[0].ui_context)
    await expect(page.getByText('已查询当前商品。', { exact: true })).toBeVisible()
    const openTasks = async () => {
      if (width < 768) await page.getByRole('button', { name: '会话列表', exact: true }).click()
      await page.getByRole('button', { name: '我的任务', exact: true }).click()
      await expect(page.getByRole('heading', { name: '我的任务', exact: true })).toBeVisible()
    }
    await openTasks()
    const task = page.getByRole('article', { name: plan.title, exact: true })
    await expect(task).toContainText('已完成')
    await task.getByRole('checkbox', { name: products[0].name }).check()
    await task.getByRole('button', { name: '继续处理', exact: true }).click()
    await expect.poll(() => requests.length).toBe(3)
    expect(requests[2].ui_context).toMatchObject({ page: 'agent', workflow_id: workflowId, selection: [{ kind: 'product', id, label: products[0].name }] })
    await expect(page.getByRole('heading', { name: '我的任务', exact: true })).not.toBeVisible()
    await expect(page.getByRole('textbox', { name: '消息', exact: true })).toBeEnabled()
    await openTasks()
    const evidence = process.env.UI_CONTEXT_EVIDENCE_DIR ?? resolve(process.env.TEMP ?? '/tmp', 'ecommerce-context-workflow')
    await mkdir(evidence, { recursive: true })
    await page.screenshot({ path: resolve(evidence, `workflow-${merchant ? 'merchant' : 'customer'}-${width}.png`), fullPage: false })
    await page.getByRole('article', { name: proposal.title, exact: true }).getByRole('button', { name: '查看原提案' }).click()
    await expect(page.getByRole('button', { name: '核对购物车修改' })).toBeVisible()
    expect(writes.filter(path => path.includes('/confirm'))).toEqual([])
    await page.getByRole('button', { name: '关闭待确认操作' }).click()
    await openTasks()
    await page.getByRole('article', { name: refund.title, exact: true }).getByRole('button', { name: '查看售后详情' }).click()
    await expect(page.getByRole('region', { name: '售后详情', exact: true })).toContainText(aftersaleDetail.case.reason)
    expect(writes.filter(path => path.endsWith('/actions'))).toEqual([])
    await page.getByRole('button', { name: 'Agent', exact: true }).click()
    await expect(page.getByRole('region', { name: '当前讨论对象' })).toContainText(aftersaleDetail.case.order_no)
    await page.screenshot({ path: resolve(evidence, `aftersale-context-${merchant ? 'merchant' : 'customer'}-${width}.png`), fullPage: false })
    await page.getByRole('textbox', { name: '消息', exact: true }).fill('这个申请现在什么进度？只查，不重新退款。')
    await page.getByRole('button', { name: '发送消息', exact: true }).click()
    await expect.poll(() => requests.length).toBe(4)
    expect(requests[3].ui_context).toMatchObject({ candidates_prefix: true, selection: [
      { kind: 'aftersale', id: aftersaleDetail.case.case_id },
      { kind: 'order', id: aftersaleDetail.case.order_id, label: aftersaleDetail.case.order_no },
    ] })
    await expect(page.locator('vite-error-overlay')).toHaveCount(0)
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
    expect(errors).toEqual([])
  })
}
