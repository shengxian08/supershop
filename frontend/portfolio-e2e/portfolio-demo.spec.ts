import { expect, test, type Page } from '@playwright/test'
import { mkdirSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'

// Browser plugin not available: use the repository Playwright workflow.
const evidence = process.env.PORTFOLIO_AUDIT_EVIDENCE_DIR ?? join(tmpdir(), 'supershop-audit-20261105', 'browser')
const viewports = [
  { width: 1440, height: 900 },
  { width: 976, height: 644 },
  { width: 390, height: 844 },
]

async function evidenceShot(page: Page, name: string) {
  for (const viewport of viewports) {
    await page.setViewportSize(viewport)
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
    await page.screenshot({ path: resolve(evidence, `${name}-${viewport.width}x${viewport.height}.png`), fullPage: true })
  }
  await page.setViewportSize(viewports[0])
}

async function enter(page: Page, persona: 'customer' | 'merchant') {
  const metadata = await page.request.get('/demo/meta')
  expect(metadata.ok()).toBe(true)
  expect((await metadata.json()).external_calls).toBe('disabled-or-simulated')
  await page.goto(persona === 'merchant' ? '/demo?role=merchant' : '/demo')
  await page.getByRole('textbox', { name: '账号' }).fill(persona === 'customer' ? 'linxiao' : 'zhouning')
  await page.getByLabel('密码').fill('demo2026')
  await page.getByRole('button', { name: persona === 'customer' ? /登录顾客空间/ : /登录商家工作台/ }).click()
  await expect(page).toHaveURL(/\/demo\/app/)
  await page.getByRole('navigation', { name: '商城导航', exact: true }).getByRole('button', { name: 'Agent', exact: true }).click()
  await expect(page.locator('.agent-workspace-header')).toHaveCount(1)
  await expect(page.locator('.workbench-sidebar')).toBeVisible()
  await expect(page.getByRole('heading', { name: persona === 'customer' ? '购物助手' : '店铺助手', exact: true })).toBeVisible()
  await expect(page.getByText(persona === 'customer' ? '林晓' : '周宁', { exact: true })).toBeVisible()
}

async function sendPrompt(page: Page, prompt: string) {
  const close = page.getByRole('button', { name: '关闭待确认操作', exact: true })
  if (await close.isVisible()) await close.click()
  await page.getByRole('navigation', { name: '商城导航', exact: true }).getByRole('button', { name: 'Agent', exact: true }).click()
  const shortcut = page.getByRole('button', { name: prompt, exact: true })
  if (await shortcut.isVisible()) await shortcut.click()
  else await page.getByRole('textbox', { name: '消息', exact: true }).fill(prompt)
  await expect(page.getByRole('textbox', { name: '消息' })).toHaveValue(prompt)
  const admission = page.waitForResponse(response => new URL(response.url()).pathname === '/agent/requests' && response.request().method() === 'POST')
  await page.getByRole('button', { name: '发送消息' }).click()
  const admitted = await admission
  expect(admitted.status()).toBe(202)
  const body = admitted.request().postDataJSON() as { client_request_id: string }
  await expect.poll(async () => {
    const response = await page.request.get(`/agent/requests/${body.client_request_id}`)
    expect(response.ok()).toBe(true)
    return (await response.json()).status as string
  }, { timeout: 30_000 }).toBe('succeeded')
  await expect(page.getByRole('button', { name: '执行中…' })).toBeHidden({ timeout: 30_000 })
  await expect(page.getByRole('textbox', { name: '消息' })).toBeEnabled()
  return body
}

test('three portfolio loops use real HTTP and PostgreSQL with simulated providers', async ({ page }) => {
  mkdirSync(evidence, { recursive: true })
  const consoleErrors: string[] = []
  page.on('console', message => { if (message.type() === 'error') consoleErrors.push(message.text()) })
  page.on('pageerror', error => consoleErrors.push(error.message))

  await enter(page, 'customer')
  await page.getByRole('button', { name: 'Agent', exact: true }).click()
  const cartPrompt = '把青岚降噪耳机的购物车数量改为 2。'
  await sendPrompt(page, cartPrompt)
  await expect(page.getByRole('region', { name: '购物车调整方案', exact: true }).getByText('等待你审批', { exact: true })).toBeVisible()
  await evidenceShot(page, 'customer-agent')
  await page.getByRole('button', { name: '待确认操作' }).click()
  const cartProposal = page.getByRole('region', { name: 'Agent 购物车修改提案' }).last().locator('article.proposal-card').first()
  await expect(cartProposal.getByText(/0 件 → 2 件|2 件 → 2 件/)).toBeVisible()
  await evidenceShot(page, 'cart-proposal')
  await cartProposal.getByRole('button', { name: '核对购物车修改' }).click()
  const cartConfirmation = page.getByRole('dialog', { name: '确认修改购物车', exact: true })
  await cartConfirmation.getByRole('button', { name: '已核对，确认修改购物车' }).click()
  await expect(cartConfirmation).toHaveCount(0)
  await expect(cartProposal.getByText('已修改购物车')).toBeVisible()
  await cartProposal.getByRole('button', { name: '前往购物车核对' }).click()
  await expect(page.getByLabel(/数量 · 青岚降噪耳机/)).toHaveValue('2')
  await evidenceShot(page, 'cart-result')

  await enter(page, 'merchant')
  await page.getByRole('button', { name: '商家工作台' }).click()
  await expect(page.getByText('青岚桌面充电座（合成草稿）')).toBeVisible()
  await evidenceShot(page, 'merchant-workspace')
  await page.getByRole('button', { name: 'Agent', exact: true }).click()
  const catalogPrompt = '把青岚降噪耳机的价格改为 329 元，准备商品修改提案。'
  await sendPrompt(page, catalogPrompt)
  await expect(page.getByRole('main', { name: '商品提案页面', exact: true })).toBeVisible()
  await expect(page.getByRole('button', { name: '运行详情', exact: true })).toHaveCount(0)
  const catalogProposal = page.getByRole('region', { name: 'Agent 操作提案' }).last()
  await expect(catalogProposal).toBeVisible()
  await evidenceShot(page, 'catalog-proposal-summary')
  await expect(catalogProposal.getByText('CNY 329.00')).toBeVisible()
  await catalogProposal.getByRole('button', { name: /确认执行/ }).click()
  const publication = page.getByRole('dialog', { name: '商品提案执行成功', exact: true })
  await publication.getByRole('button', { name: '否', exact: true }).click()
  await page.getByRole('button', { name: '待确认操作', exact: true }).click()
  await page.getByRole('button', { name: '商品操作提案', exact: true }).click()
  await expect(catalogProposal.getByText(/执行结果：商品版本/)).toBeVisible()

  const dispatchPrompt = '为待发货订单准备发货提案，使用模拟承运商，并为每笔订单自动生成独立模拟运单号。'
  await sendPrompt(page, dispatchPrompt)
  const task = page.getByRole('article', { name: '准备订单发货', exact: true }).last()
  await task.getByRole('checkbox', { name: /选择订单 \d+ SYNTH-20260916-001$/ }).check()
  await task.getByRole('button', { name: '准备发货提案', exact: true }).click()
  const dispatch = page.getByRole('region', { name: '批量发货方案核对', exact: true })
  await expect(dispatch.getByRole('heading', { name: 'SYNTH-20260916-001', exact: true })).toBeVisible()
  const tracking = await dispatch.locator('.shipment-facts > div').filter({ has: page.locator('dt', { hasText: /^运单号$/ }) }).locator('dd').innerText()
  expect(tracking).toMatch(/^SYNTH-[A-Z0-9]+$/)
  await dispatch.getByRole('button', { name: '确认发货（1笔）', exact: true }).click()
  const dispatchReceipt = page.getByRole('region', { name: '批量发货结果', exact: true })
  await expect(dispatchReceipt).toContainText('SYNTH-20260916-001')
  await expect(dispatchReceipt).toContainText(tracking)
  writeFileSync(join(evidence, 'portfolio-dispatch.json'), JSON.stringify({ order_no: 'SYNTH-20260916-001', tracking_number: tracking }), 'utf8')

  await enter(page, 'customer')
  await page.getByRole('button', { name: '购物车与订单' }).click()
  const shippedOrder = page.locator('article.purchase-order').filter({ has: page.getByRole('heading', { name: 'SYNTH-20260916-001', exact: true }) })
  await shippedOrder.getByRole('button', { name: '物流与收货', exact: true }).click()
  const logistics = page.getByRole('dialog', { name: '物流与收货', exact: true })
  await expect(logistics.getByText(tracking, { exact: true })).toBeVisible()
  await logistics.getByRole('button', { name: '关闭物流与收货', exact: true }).click()
  await shippedOrder.getByRole('button', { name: /申请整单售后 · SYNTH-20260916-001/ }).click()
  const request = page.getByRole('dialog', { name: '申请整单售后', exact: true })
  await request.getByLabel('申请原因').fill('作品集演示：整单人工审核')
  await request.getByRole('checkbox').check()
  await request.getByRole('button', { name: '确认提交售后申请' }).click()
  await expect(request.getByText('售后申请提交成功', { exact: true })).toBeVisible()
  await request.getByRole('button', { name: '查看售后详情', exact: true }).click()
  await expect(page.getByRole('dialog', { name: '售后详情', exact: true }).getByText('等待人工审核', { exact: true })).toBeVisible()

  await enter(page, 'merchant')
  await page.getByRole('button', { name: '售后审核' }).click()
  await page.locator('article.aftersale-summary').filter({ hasText: 'SYNTH-20260916-001' }).getByRole('button', { name: '查看售后详情', exact: true }).click()
  const aftersales = page.getByRole('dialog', { name: '售后详情', exact: true })
  await expect(aftersales.getByText('作品集演示：整单人工审核')).toBeVisible()
  await evidenceShot(page, 'aftersales-review')
  await aftersales.getByLabel('处理说明').fill('人工审核通过；已发货订单需先寄回验收。')
  await aftersales.getByLabel('退货说明').fill('合成退货地址；请使用模拟运单。')
  await aftersales.getByRole('checkbox').check()
  await aftersales.getByRole('button', { name: '确认批准售后' }).click()
  await expect(aftersales.getByText('等待寄回商品')).toBeVisible()

  const unlabeled = await page.evaluate(() => [...document.querySelectorAll('button,input,select,textarea')].filter(element => {
    const node = element as HTMLElement
    if (node.offsetParent === null) return false
    return !(node.getAttribute('aria-label') || node.getAttribute('aria-labelledby') || node.closest('label') || node.textContent?.trim())
  }).length)
  expect(unlabeled).toBe(0)
  expect(consoleErrors).toEqual([])
})

test('customer Agent creates and automatically pays a single-item synthetic order', async ({ page }) => {
  let buyRequestId: string | undefined
  page.on('request', request => {
    if (request.method() !== 'POST' || new URL(request.url()).pathname !== '/agent/requests') return
    const body = request.postDataJSON() as { client_request_id?: string; message?: string }
    if (body.message === '我想买一件青岚降噪耳机。') buyRequestId = body.client_request_id
  })
  await enter(page, 'customer')
  await page.getByRole('button', { name: 'Agent', exact: true }).click()
  await page.getByRole('button', { name: '一键购买' }).click()
  await expect(page.getByRole('textbox', { name: '消息' })).toHaveValue('我想买一件青岚降噪耳机。')
  await page.getByRole('button', { name: '发送消息' }).click()
  await expect(page).toHaveURL(/#agent/)
  const payment = page.getByRole('dialog', { name: '本次付款', exact: true })
  await expect(payment.getByRole('heading', { name: '付款成功', exact: true })).toBeVisible({ timeout: 40_000 })
  await payment.getByRole('button', { name: '关闭本次付款', exact: true }).click()
  await expect(page.getByRole('dialog', { name: '本次付款', exact: true })).toHaveCount(0)
  await expect(page.getByRole('region', { name: '模拟购买结果', exact: true }).getByText('待发货', { exact: true })).toBeVisible({ timeout: 40_000 })
  await expect(page).toHaveURL(/#agent/)
  await page.getByRole('button', { name: '购物车与订单', exact: true }).click()
  await expect(page).toHaveURL(/#purchases/)
  const latest = page.getByRole('region', { name: '本次订单', exact: true })
  await expect(latest.getByText(/青岚降噪耳机.*× 1/)).toBeVisible()
  await expect(latest.getByText('待发货', { exact: true })).toBeVisible({ timeout: 40_000 })
  expect(buyRequestId).toBeDefined()
  const recovered = await page.request.get(`/agent/requests/${buyRequestId}/purchase-outcome`)
  expect(recovered.status()).toBe(200)
  const outcome = await recovered.json() as { order_id: string }
  await expect(latest.getByRole('heading', { name: `EC-${outcome.order_id.replaceAll('-', '').toUpperCase()}` })).toBeVisible()
  await page.getByRole('button', { name: 'Agent', exact: true }).click()
  await expect(page).toHaveURL(/#agent/)
  await expect(page.getByRole('button', { name: '运行详情', exact: true })).toHaveCount(0)
  const result = await page.request.get(`/agent/requests/${buyRequestId}/result`)
  expect(result.status()).toBe(200)
  expect((await result.json() as { model_steps: number }).model_steps).toBe(2)

  await enter(page, 'merchant')
  expect((await page.request.get(`/agent/requests/${buyRequestId}/purchase-outcome`)).status()).toBe(404)
  await page.getByRole('button', { name: 'Agent', exact: true }).click()
  await expect(page.getByRole('button', { name: '一键购买' })).toHaveCount(0)
  await page.getByRole('textbox', { name: '消息' }).fill('我想买一件青岚降噪耳机。')
  await page.getByRole('button', { name: '发送消息' }).click()
  await expect(page.getByText('仅演示顾客身份可使用一键购买。', { exact: true })).toBeVisible()
  await expect(page.getByRole('region', { name: '模拟购买结果', exact: true })).toHaveCount(0)
  await expect(page).toHaveURL(/#agent/)
})

test('customer browses the photographed catalog across desktop and phone', async ({ page }) => {
  mkdirSync(evidence, { recursive: true })
  const errors: string[] = []
  page.on('pageerror', error => errors.push(error.message))
  page.on('console', message => { if (message.type() === 'error') errors.push(message.text()) })
  await enter(page, 'customer')
  await page.getByRole('button', { name: '商品目录', exact: true }).click()
  await expect(page.getByRole('heading', { name: '好物挑选', exact: true })).toBeVisible()
  await expect(page.locator('.shop-hero, .portfolio-banner')).toHaveCount(0)
  await expect(page.getByRole('textbox', { name: '消息', exact: true })).toHaveCount(0)
  await expect(page.getByRole('complementary', { name: '工作台导航', exact: true })).toBeVisible()
  const catalog = page.getByRole('region', { name: '商品列表' })
  const names = [
    '青岚降噪耳机', '便携蓝牙音箱', '桌面机械键盘', '无线充电支架',
    '暖光阅读台灯', '亚麻靠枕', '陶瓷花瓶', '木质边几',
    '随行保温杯', '折叠雨伞', '帆布收纳包', '香氛扩香器',
    '轻行头戴耳机', '旅途头戴降噪耳机', '随行入耳耳机',
  ]
  await expect(catalog.locator('.shop-card')).toHaveCount(names.length)
  for (const name of names) {
    const card = catalog.locator('.shop-card').filter({ has: page.getByRole('button', { name: new RegExp(name) }) })
    await expect(card).toHaveCount(1)
    const photo = card.locator('img')
    await expect(photo).toHaveCount(1)
    await photo.scrollIntoViewIfNeeded()
    await expect.poll(() => photo.evaluate((image: HTMLImageElement) => image.complete && image.naturalWidth > 0)).toBe(true)
  }
  const imageUrls = await catalog.locator('.shop-card img').evaluateAll(images => images.map(image => image.getAttribute('src')).filter((url): url is string => !!url))
  expect(imageUrls).toHaveLength(names.length)
  const imageResponses = await Promise.all(imageUrls.map(url => page.request.get(url)))
  expect(imageResponses.map(response => response.status())).toEqual(Array(names.length).fill(200))
  for (const viewport of viewports) {
    await page.setViewportSize(viewport)
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
    const columns = await catalog.locator('.shop-grid').evaluate(element => getComputedStyle(element).gridTemplateColumns.split(' ').length)
    if (viewport.width === 1440) expect(columns).toBe(4)
    else if (viewport.width === 390) expect(columns).toBe(2)
    else { expect(columns).toBeGreaterThanOrEqual(2); expect(columns).toBeLessThanOrEqual(3) }
    await page.screenshot({ path: resolve(evidence, `editorial-shop-${viewport.width}x${viewport.height}.png`), fullPage: true })
  }
  await page.setViewportSize(viewports[0])
  const categories = page.getByRole('navigation', { name: '商品品类' })
  await categories.getByRole('button', { name: '家居' }).click()
  await expect(categories.getByRole('button', { name: '家居' })).toHaveAttribute('aria-pressed', 'true')
  await expect(catalog.getByRole('button', { name: '陶瓷花瓶', exact: true })).toBeVisible()
  await expect(catalog.getByRole('button', { name: /青岚降噪耳机/ })).toHaveCount(0)
  await catalog.getByRole('searchbox', { name: '搜索商品' }).fill('花瓶')
  await catalog.getByRole('button', { name: '搜索', exact: true }).click()
  await expect(catalog.locator('.shop-card')).toHaveCount(1)
  const trigger = catalog.getByRole('button', { name: '查看陶瓷花瓶详情' })
  await trigger.click()
  const dialog = page.getByRole('dialog', { name: '陶瓷花瓶' })
  await expect(dialog).toBeVisible()
  await expect(dialog.getByText('适合单枝花材的陶瓷花瓶。')).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(dialog).toHaveCount(0)
  await expect(trigger).toBeFocused()
  await catalog.getByRole('button', { name: '加入购物车' }).click()
  await expect(page.getByText('加入购物车成功', { exact: true })).toBeVisible()
  await trigger.click()
  await page.getByRole('dialog', { name: '陶瓷花瓶' }).getByRole('button', { name: '向 Agent 提问' }).click()
  await expect(page).toHaveURL(/#agent/)
  await expect(page.getByRole('textbox', { name: '消息' })).toHaveValue('查看商品「陶瓷花瓶」的详情。')
  expect(errors).toEqual([])
})

test('customer Agent pays for a newly seeded product and rejects a two-product request', async ({ page }) => {
  await enter(page, 'customer')
  await page.getByRole('button', { name: 'Agent', exact: true }).click()
  const input = page.getByRole('textbox', { name: '消息' })
  await input.fill('我想买一件陶瓷花瓶。')
  await page.getByRole('button', { name: '发送消息' }).click()
  await expect(page).toHaveURL(/#agent/)
  const payment = page.getByRole('dialog', { name: '本次付款', exact: true })
  await expect(payment.getByRole('heading', { name: '付款成功', exact: true })).toBeVisible({ timeout: 40_000 })
  await payment.getByRole('button', { name: '关闭本次付款', exact: true }).click()
  await expect(page.getByRole('dialog', { name: '本次付款', exact: true })).toHaveCount(0)
  await expect(page.getByRole('region', { name: '模拟购买结果', exact: true }).getByText('待发货', { exact: true })).toBeVisible({ timeout: 40_000 })
  await expect(page).toHaveURL(/#agent/)
  await page.getByRole('button', { name: '购物车与订单', exact: true }).click()
  await expect(page).toHaveURL(/#purchases/)
  const order = page.getByRole('region', { name: '本次订单', exact: true })
  await expect(order.getByText('陶瓷花瓶 × 1')).toBeVisible()
  await expect(order.getByText('待发货', { exact: true })).toBeVisible({ timeout: 40_000 })
  await expect(page).toHaveURL(/#purchases/)

  let refusedRequestId: string | undefined
  page.on('request', request => {
    if (request.method() !== 'POST' || new URL(request.url()).pathname !== '/agent/requests') return
    const body = request.postDataJSON() as { client_request_id?: string; message?: string }
    if (body.message === '我想买陶瓷花瓶和亚麻靠枕。') refusedRequestId = body.client_request_id
  })
  await page.getByRole('button', { name: 'Agent', exact: true }).click()
  await input.fill('我想买陶瓷花瓶和亚麻靠枕。')
  const refusalAdmission = page.waitForResponse(response => new URL(response.url()).pathname === '/agent/requests' && response.request().method() === 'POST')
  await page.getByRole('button', { name: '发送消息' }).click()
  expect((await refusalAdmission).status()).toBe(202)
  await expect.poll(async () => {
    const response = await page.request.get(`/agent/requests/${refusedRequestId}`)
    expect(response.ok()).toBe(true)
    return (await response.json()).status as string
  }, { timeout: 30_000 }).toBe('succeeded')
  await expect(page.getByRole('button', { name: '执行中…' })).toBeHidden({ timeout: 30_000 })
  await expect(page).toHaveURL(/#agent/)
  expect(refusedRequestId).toBeDefined()
  const refusedOutcome = await page.request.get(`/agent/requests/${refusedRequestId}/purchase-outcome`)
  expect(refusedOutcome.status()).toBe(200)
  expect(await refusedOutcome.json()).toEqual({ order_id: null })
})
