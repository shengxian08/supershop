import { expect, test, type Page } from '@playwright/test'
import { mkdirSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

// Real HTTP and PostgreSQL acceptance; only the documented Demo providers are simulated.
// Browser plugin not available: use the repository Playwright workflow.
// The merchant scenario requires the fresh seeded order supplied by start_portfolio_demo.ps1.
const evidence = process.env.PORTFOLIO_AUDIT_EVIDENCE_DIR ?? join(tmpdir(), 'supershop-audit-20261105', 'browser')

async function settlePhotos(page: Page) {
  await expect.poll(() => page.locator('img').evaluateAll(nodes => nodes.filter(node => {
    const bounds = node.getBoundingClientRect()
    return bounds.width > 0 && bounds.height > 0 && bounds.top < innerHeight && bounds.bottom > 0
  }).every(node => node.complete && node.naturalWidth > 0))).toBe(true)
  await page.evaluate(async () => {
    await Promise.all(document.getAnimations().filter(animation => animation.effect?.getComputedTiming().iterations !== Infinity).map(animation => animation.finished.catch(() => {})))
  })
}

async function login(page: Page, merchant = false) {
  const meta = await page.request.get('/demo/meta')
  expect(meta.ok()).toBe(true)
  expect((await meta.json()).external_calls).toBe('disabled-or-simulated')
  await page.goto(merchant ? '/demo?role=merchant' : '/demo')
  await page.getByRole('textbox', { name: '账号' }).fill(merchant ? 'zhouning' : 'linxiao')
  await page.getByLabel('密码').fill('demo2026')
  await page.getByRole('button', { name: merchant ? /登录商家工作台/ : /登录顾客空间/ }).click()
  await expect(page).toHaveURL(/\/demo\/app/)
  await page.getByRole('navigation', { name: '商城导航', exact: true }).getByRole('button', { name: 'Agent', exact: true }).click()
  await expect(page.getByRole('heading', { name: merchant ? '店铺助手' : '购物助手', exact: true })).toBeVisible()
  await expect(page).toHaveTitle('商枢')
  await expect(page.locator('vite-error-overlay, nextjs-portal')).toHaveCount(0)
}

async function ask(page: Page, message: string) {
  const closeProposals = page.getByRole('button', { name: '关闭待确认操作', exact: true })
  if (await closeProposals.isVisible()) await closeProposals.click()
  await page.getByRole('textbox', { name: '消息', exact: true }).fill(message)
  const [response] = await Promise.all([
    page.waitForResponse(response => new URL(response.url()).pathname === '/agent/requests' && response.request().method() === 'POST'),
    page.getByRole('button', { name: '发送消息', exact: true }).click(),
  ])
  expect(response.status()).toBe(202)
  const body = response.request().postDataJSON() as { client_request_id: string }
  await expect.poll(async () => {
    const status = await page.request.get(`/agent/requests/${body.client_request_id}`)
    expect(status.ok()).toBe(true)
    return (await status.json()).status as string
  }, { timeout: 60_000 }).toBe('succeeded')
  await expect(page.getByRole('textbox', { name: '消息', exact: true })).toBeEnabled()
  return body
}

test('customer browses, confirms cart proposal, buys once and restores the paid order', async ({ page }) => {
  mkdirSync(evidence, { recursive: true })
  const errors: string[] = []
  page.on('pageerror', error => errors.push(error.message))
  page.on('console', message => { if (message.type() === 'error') errors.push(message.text()) })
  await login(page)
  const startingCart = await (await page.request.get('/commerce/cart')).json() as { items: { sku: string }[] }
  if (startingCart.items.some(item => item.sku === 'QL-ANC-01')) {
    await page.getByRole('button', { name: '购物车与订单', exact: true }).click()
    await page.getByRole('button', { name: '移除 青岚降噪耳机', exact: true }).click()
    await expect(page.getByRole('spinbutton', { name: '数量 · 青岚降噪耳机', exact: true })).toHaveCount(0)
  }
  await page.getByRole('button', { name: '商品浏览', exact: true }).click()
  await expect(page.getByRole('button', { name: '查看青岚降噪耳机详情', exact: true })).toBeVisible()
  await settlePhotos(page)
  await page.screenshot({ path: join(evidence, 'shop-desktop.png'), fullPage: false })
  await page.setViewportSize({ width: 390, height: 844 })
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  await settlePhotos(page)
  await page.screenshot({ path: join(evidence, 'shop-mobile.png'), fullPage: false })
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.getByRole('navigation', { name: '商城导航', exact: true }).getByRole('button', { name: 'Agent', exact: true }).click()
  const proposalRequest = await ask(page, '把青岚降噪耳机的购物车数量改为 2。')
  const run = await (await page.request.get(`/agent/requests/${proposalRequest.client_request_id}/result`)).json() as { run_id: string }
  const related = await (await page.request.get(`/commerce/agent-runs/${run.run_id}/proposals`)).json() as { items: { kind: string; proposal_id: string }[] }
  const cartProposal = related.items.find(item => item.kind === 'cart')
  expect(cartProposal).toBeDefined()
  await page.getByRole('button', { name: '待确认操作', exact: true }).click()
  const proposal = page.getByRole('region', { name: 'Agent 购物车修改提案', exact: true })
  const currentProposal = proposal.locator(`[data-proposal-id="${cartProposal!.proposal_id}"]`)
  await currentProposal.getByRole('button', { name: '核对购物车修改', exact: true }).click()
  const confirmation = page.getByRole('dialog', { name: '确认修改购物车', exact: true })
  await confirmation.getByRole('button', { name: '已核对，确认修改购物车', exact: true }).click()
  await expect(confirmation).toHaveCount(0)
  await currentProposal.getByRole('button', { name: '前往购物车核对', exact: true }).click()
  await expect(page.getByRole('spinbutton', { name: '数量 · 青岚降噪耳机', exact: true })).toHaveValue('2')
  await page.getByRole('navigation', { name: '商城导航', exact: true }).getByRole('button', { name: 'Agent', exact: true }).click()
  const body = await ask(page, '我想买一件青岚降噪耳机。')
  const outcome = await page.request.get(`/agent/requests/${body.client_request_id}/purchase-outcome`)
  expect(outcome.ok()).toBe(true)
  const { order_id: orderId } = await outcome.json() as { order_id: string }
  await expect.poll(async () => {
    const result = await page.request.get(`/commerce/orders/${orderId}`)
    return (await result.json()).status as string
  }, { timeout: 40_000 }).toBe('paid')
  await expect(page.getByRole('region', { name: '模拟购买结果', exact: true }).getByText('待发货', { exact: true })).toBeVisible()
  await page.reload()
  await expect(page.getByRole('region', { name: '模拟购买结果', exact: true }).getByText('待发货', { exact: true })).toBeVisible()
  await page.screenshot({ path: join(evidence, 'purchase-restored.png'), fullPage: false })
  const replay = await page.request.post('/agent/requests', { data: body, headers: { Origin: new URL(page.url()).origin, 'X-CSRF-Token': (await (await page.request.get('/auth/session')).json()).csrf_token as string } })
  expect(replay.ok()).toBe(true)
  const replayOutcome = await page.request.get(`/agent/requests/${body.client_request_id}/purchase-outcome`)
  expect((await replayOutcome.json()).order_id).toBe(orderId)
  const cart = await page.request.get('/commerce/cart')
  expect((await cart.json()).items.some((item: { quantity: number }) => item.quantity === 2)).toBe(true)
  writeFileSync(join(evidence, 'purchase-record.json'), JSON.stringify({ orderId, requestId: body.client_request_id }, null, 2))
  expect(errors).toEqual([])
})

test('merchant confirms shipment and reviews a customer aftersale through the current dialogs', async ({ page }) => {
  mkdirSync(evidence, { recursive: true })
  const errors: string[] = []
  page.on('pageerror', error => errors.push(error.message))
  await login(page, true)
  await ask(page, '为待发货订单使用模拟承运商和运单号 SYNTH-TRACK-2026 准备发货提案。')
  const task = page.getByRole('article', { name: '准备订单发货', exact: true }).last()
  await task.getByRole('checkbox', { name: /选择订单 \d+ SYNTH-20260916-001$/ }).check()
  await task.getByRole('button', { name: '准备发货提案', exact: true }).click()
  const dispatch = page.getByRole('region', { name: '批量发货方案核对', exact: true })
  await expect(dispatch.getByRole('heading', { name: 'SYNTH-20260916-001', exact: true })).toBeVisible()
  const tracking = await dispatch.locator('.shipment-facts > div').filter({ has: page.locator('dt', { hasText: /^运单号$/ }) }).locator('dd').innerText()
  expect(tracking).toMatch(/^SYNTH-[A-Z0-9]+$/)
  await dispatch.getByRole('button', { name: '确认发货（1笔）', exact: true }).click()
  const receipt = page.getByRole('region', { name: '批量发货结果', exact: true })
  await expect(receipt).toContainText('SYNTH-20260916-001')
  await expect(receipt).toContainText(tracking)
  await page.screenshot({ path: join(evidence, 'merchant-dispatched.png'), fullPage: false })
  await login(page)
  await page.getByRole('button', { name: '购物车与订单', exact: true }).click()
  const order = page.locator('article.purchase-order').filter({ has: page.getByRole('heading', { name: 'SYNTH-20260916-001', exact: true }) })
  await order.getByRole('button', { name: '物流与收货', exact: true }).click()
  const logistics = page.getByRole('dialog', { name: '物流与收货', exact: true })
  await expect(logistics.getByText(tracking, { exact: true })).toBeVisible()
  await logistics.getByRole('button', { name: '关闭物流与收货', exact: true }).click()
  const orders = await page.request.get('/commerce/orders')
  const shipped = (await orders.json()).items.find((item: { order_no: string }) => item.order_no === 'SYNTH-20260916-001') as { order_id: string; status: string }
  expect(shipped.status).toBe('shipped')
  await order.getByRole('button', { name: /申请整单售后/ }).click()
  const request = page.getByRole('dialog', { name: '申请整单售后', exact: true })
  await request.getByLabel('申请原因').fill('项目审查：真实链路整单售后')
  await request.getByRole('checkbox').check()
  await request.getByRole('button', { name: '确认提交售后申请', exact: true }).click()
  await expect(request.getByText('售后申请提交成功', { exact: true })).toBeVisible()
  await login(page, true)
  await page.getByRole('button', { name: '售后审核', exact: true }).click()
  await page.locator('article.aftersale-summary').filter({ hasText: 'SYNTH-20260916-001' }).getByRole('button', { name: '查看售后详情', exact: true }).click()
  const review = page.getByRole('dialog', { name: '售后详情', exact: true })
  await expect(review.getByText('项目审查：真实链路整单售后', { exact: true })).toBeVisible()
  await review.getByLabel('处理说明').fill('人工核对通过，寄回后验收。')
  await review.getByLabel('退货说明').fill('合成退货地址，使用模拟运单。')
  await review.getByRole('checkbox').check()
  await review.getByRole('button', { name: '确认批准售后', exact: true }).click()
  await expect(review.getByText('等待寄回商品', { exact: true })).toBeVisible()
  await page.screenshot({ path: join(evidence, 'merchant-aftersale.png'), fullPage: false })
  expect(errors).toEqual([])
})
