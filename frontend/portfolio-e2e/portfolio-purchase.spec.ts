import { expect, test, type Page } from '@playwright/test'
import { mkdirSync, writeFileSync } from 'node:fs'
import { resolve } from 'node:path'

const evidence = resolve('../docs/reviews/buy-now-reliability')

async function enter(page: Page) {
  await page.goto('/demo')
  await page.getByRole('textbox', { name: '账号' }).fill('linxiao')
  await page.getByLabel('密码').fill('demo2026')
  await page.getByRole('button', { name: /登录顾客空间/ }).click()
  await expect(page).toHaveURL(/\/demo\/app/)
  await page.getByRole('button', { name: 'Agent', exact: true }).click()
}

for (const effort of ['medium', 'high'] as const) {
  test(`one-click purchase stays in conversation, opens orders explicitly and replays with ${effort} effort`, async ({ page }) => {
    mkdirSync(evidence, { recursive: true })
    const errors: string[] = []
    page.on('pageerror', error => errors.push(error.message))
    page.on('console', message => { if (message.type() === 'error') errors.push(message.text()) })
    await enter(page)
    if (effort === 'medium') {
      await page.getByRole('button', { name: '推理强度：高' }).click()
      await page.getByRole('menuitemradio', { name: '中' }).click()
    }
    const message = '我想买一件青岚降噪耳机。'
    await page.getByRole('region', { name: '快捷查询' }).getByRole('button', { name: '一键购买' }).click()
    await expect(page.getByRole('textbox', { name: '消息' })).toHaveValue(message)
    expect(new URL(page.url()).searchParams.has('purchase')).toBe(false)
    const admission = page.waitForResponse(response => response.url().endsWith('/agent/requests') && response.request().method() === 'POST')
    await page.getByRole('button', { name: '发送消息' }).click()
    const admitted = await admission
    expect(admitted.status()).toBe(202)
    const sent = admitted.request().postDataJSON()
    expect(sent.message).toBe(message)
    expect(sent.response_mode).toBe('detailed')
    expect(sent.reasoning_effort).toBe(effort)
    const requestId = sent.client_request_id as string
    await expect(page).toHaveURL(/#agent/)
    await expect(page.getByRole('dialog', { name: '本次付款', exact: true })).toHaveCount(0)
    await expect(page.getByRole('region', { name: '模拟购买结果', exact: true }).getByText('待发货', { exact: true })).toBeVisible({ timeout: 90_000 })
    const outcomeResponse = await page.request.get(`/agent/requests/${requestId}/purchase-outcome`)
    expect(outcomeResponse.status()).toBe(200)
    const outcome = await outcomeResponse.json()
    expect(outcome.order_id).toMatch(/^[0-9a-f-]{36}$/)
    const orderId = outcome.order_id as string
    await expect.poll(async () => {
      const response = await page.request.get(`/commerce/orders/${orderId}`)
      expect(response.status()).toBe(200)
      return (await response.json()).status
    }, { timeout: 60_000 }).toBe('paid')
    const order = await (await page.request.get(`/commerce/orders/${orderId}`)).json()
    expect(order.items).toHaveLength(1)
    expect(order.items[0]).toMatchObject({ product_id: 'e3000000-0000-4000-8000-000000000001', quantity: 1 })
    expect(order.total_amount_minor).toBe(order.items[0].unit_price_minor)
    await expect(page).toHaveURL(/#agent/)
    await page.getByRole('button', { name: '购物车与订单', exact: true }).click()
    await expect(page).toHaveURL(/#purchases/)
    const orderCard = page.getByRole('region', { name: '本次订单', exact: true })
    await expect(orderCard.getByRole('heading', { name: order.order_no, exact: true })).toBeVisible()
    await expect(orderCard.getByText('待发货', { exact: true })).toBeVisible({ timeout: 30_000 })
    await orderCard.screenshot({ path: resolve(evidence, `${effort}-paid.png`) })
    const original = await page.request.get(`/agent/requests/${requestId}/input`)
    expect(await original.json()).toMatchObject({ message, response_mode: 'detailed', reasoning_effort: effort })
    const csrfResponse = await page.request.get('/auth/session')
    expect(csrfResponse.status()).toBe(200)
    const identity = await csrfResponse.json()
    const headers = { 'X-CSRF-Token': identity.csrf_token, Origin: new URL(page.url()).origin }
    const replay = await page.request.post('/agent/requests', { data: sent, headers })
    expect(replay.status()).toBe(200)
    expect((await replay.json()).run_id).toBe((await admitted.json()).run_id)
    expect(await (await page.request.get(`/agent/requests/${requestId}/purchase-outcome`)).json()).toEqual(outcome)
    const conflict = await page.request.post('/agent/requests', { data: { ...sent, response_mode: 'concise' }, headers })
    expect(conflict.status()).toBe(409)
    await page.reload()
    await expect(page.getByRole('region', { name: '本次订单', exact: true }).getByText('待发货', { exact: true })).toBeVisible()
    await expect(page.getByRole('dialog', { name: '本次付款', exact: true })).toHaveCount(0)
    expect(errors).toEqual([])
    writeFileSync(resolve(evidence, `${effort}-result.json`), JSON.stringify({ effort, sent, order, original: await original.json(), outcome, replay_status: replay.status(), conflict_status: conflict.status(), console_errors: errors }, null, 2))
  })
}

test('ambiguous multi-product request has no purchase outcome', async ({ page }) => {
  await enter(page)
  await page.getByRole('textbox', { name: '消息' }).fill('我想买耳机和音箱。')
  const admission = page.waitForResponse(response => response.url().endsWith('/agent/requests') && response.request().method() === 'POST')
  await page.getByRole('button', { name: '发送消息' }).click()
  const response = await admission
  const requestId = response.request().postDataJSON().client_request_id as string
  await expect(page.getByRole('button', { name: '执行中…' })).toBeHidden({ timeout: 90_000 })
  await expect(page).toHaveURL(/#agent/)
  const outcome = await page.request.get(`/agent/requests/${requestId}/purchase-outcome`)
  expect(outcome.status()).toBe(200)
  expect(await outcome.json()).toEqual({ order_id: null })
})
