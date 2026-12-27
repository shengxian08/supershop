import { test, expect } from '@playwright/test'
import type { Page } from '@playwright/test'
import { spawn } from 'node:child_process'
import { mkdir, writeFile } from 'node:fs/promises'
import { createInterface } from 'node:readline'
import { resolve } from 'node:path'
import { tmpdir } from 'node:os'

const root = resolve(import.meta.dirname, '../..')
const evidence = process.env.ECOMMERCE_UI_EVIDENCE_DIR ?? resolve(tmpdir(), 'ecommerce-ui-redesign')
const markers = ['E2E_SYNTHETIC_KEY_91f2', 'E2E_SYNTHETIC_JWT_a843', 'E2E_SYNTHETIC_PRIVATE_KEY_b938',
  'E2E_SYNTHETIC_CONTINUATION_c417', 'E2E_SYNTHETIC_DB_PASSWORD_d129', '"arguments":', '"price_minor":']
interface Ready { urls: Record<'owner' | 'tenant' | 'customer' | 'subject', string>; instance: string }
interface Database {
  version: number
  title: string | null
  runs: { id: string; trace_id: string; status: string; version: number; steps: number; tools: number }[]
  turns: { run_id: string; role: string; content: string; presentation: unknown }[]
}

class Harness {
  private child = spawn(process.env.ECOMMERCE_E2E_PYTHON ?? resolve(root,
    process.platform === 'win32' ? '.venv/Scripts/python.exe' : '.venv/bin/python'),
  ['-u', resolve(root, 'scripts/demo_e2e_harness.py')], {
    cwd: root, windowsHide: true, stdio: ['pipe', 'pipe', 'pipe'],
    env: { ...process.env, PYTHONIOENCODING: 'utf-8' },
  })
  private messages: unknown[] = []
  private wake: (() => void) | undefined
  private ended = false
  private protocolFailed = false
  readonly exited = new Promise<number | null>(done => this.child.once('exit', code => {
    this.ended = true; this.wake?.(); done(code)
  }))
  constructor() {
    createInterface({ input: this.child.stdout }).on('line', line => {
      try { this.messages.push(JSON.parse(line) as unknown) } catch { this.protocolFailed = true }
      this.wake?.()
    })
    // Drain stderr, but never echo arbitrary child messages/secrets on failure.
    this.child.stderr.resume()
    this.child.on('error', () => { this.protocolFailed = true; this.wake?.() })
  }
  private async read<T>(): Promise<T> {
    const deadline = Date.now() + 90_000
    while (!this.messages.length) {
      if (this.ended || this.protocolFailed || Date.now() >= deadline) throw new Error('E2E harness unavailable.')
      await new Promise<void>(done => {
        const timer = setTimeout(done, Math.min(1000, deadline - Date.now()))
        this.wake = () => { clearTimeout(timer); done() }
      })
    }
    const message = this.messages.shift() as { ok: boolean; result?: T; ready?: T; stopped?: boolean }
    if (!message.ok) throw new Error('E2E real-stack harness failed.')
    return (message.result ?? message.ready ?? message) as T
  }
  ready() { return this.read<Ready>() }
  async call<T>(request: object): Promise<T> {
    this.child.stdin.write(JSON.stringify(request) + '\n')
    return this.read<T>()
  }
  async stop() {
    if (!this.ended) {
      this.child.stdin.end('{"op":"stop"}\n')
      await this.read()
    }
    const code = await this.exited
    expect(code, 'owned harness exits cleanly after removing its container').toBe(0)
  }
}

async function healthyPage(page: Page, url: string) {
  await page.goto(url)
  await expect(page).toHaveTitle('电商 Agent · 交互演示')
  await expect(page.getByRole('heading', { name: '与电商 Agent 对话' })).toBeVisible()
  await expect(page.locator('vite-error-overlay, nextjs-portal')).toHaveCount(0)
  expect(new URL(page.url()).origin).toBe(new URL(url).origin)
}

test('A–E: real PostgreSQL, browser history/restart/isolation and non-vacuous privacy', async ({ page, browser }) => {
  const harness = new Harness()
  const consoleMessages: string[] = []
  const errors: string[] = []
  const remoteRequests: string[] = []
  const requests: Record<string, unknown>[] = []
  const observe = (target: Page) => {
    target.on('console', message => {
      consoleMessages.push(message.text())
      // Deliberate D safe-404 responses produce Chromium's generic resource message.
      if (['error', 'warning'].includes(message.type()) && !message.text().includes('404 (Not Found)')) errors.push(message.text())
    })
    target.on('pageerror', () => errors.push('Uncaught browser error'))
    target.on('request', request => {
      if (new URL(request.url()).hostname !== '127.0.0.1') remoteRequests.push(request.url())
      if (request.method() === 'POST' && request.url().endsWith('/agent/requests')) {
        requests.push(request.postDataJSON() as Record<string, unknown>)
      }
    })
  }
  observe(page)
  try {
    const ready = await harness.ready()
    await page.setViewportSize({ width: 1440, height: 900 })
    await page.setExtraHTTPHeaders({ Authorization: 'Bearer E2E_SYNTHETIC_JWT_a843',
      'X-E2E-Private-Key': 'E2E_SYNTHETIC_PRIVATE_KEY_b938' })
    await healthyPage(page, ready.urls.owner)
    await page.getByRole('button', { name: '新建会话', exact: true }).click()
    await expect(page.getByRole('complementary', { name: '运行详情' })).toHaveCount(0)
    await page.getByRole('button', { name: '查询商品与订单', exact: true }).click()
    await expect(page.getByRole('textbox', { name: '消息', exact: true })).toHaveValue(/DEMO-10086/)
    const completed = page.waitForResponse(response => response.url().endsWith('/result') && response.request().method() === 'GET')
    await page.getByRole('button', { name: '发送消息', exact: true }).click()
    const response = await completed
    expect(response.status()).toBe(200)
    const result = await response.json() as { session_id: string; run_id: string; trace_id: string; answer: string; model_steps: number; tool_calls: number; presentation: { version: number; blocks: { kind: string }[]; truncated: boolean } }
    expect(result.model_steps).toBe(5)
    expect(result.tool_calls).toBe(4)
    expect(result.presentation.version).toBe(1)
    expect(result.presentation.blocks.map(block => block.kind)).toEqual(['product_search', 'product_detail', 'order_detail', 'order_status'])
    expect(result.presentation.truncated).toBe(false)
    await expect(page.locator('[data-result-kind]')).toHaveCount(4)
    for (const fact of ['259.00 CNY', '299.00 CNY', 'Demo Express']) {
      await expect(page.getByRole('article', { name: '助手消息' })).toContainText(fact)
    }
    await page.getByRole('button', { name: '运行详情', exact: true }).click()
    const inspector = page.getByRole('complementary', { name: '运行详情' })
    for (const id of [result.session_id, result.run_id, result.trace_id]) {
      expect(id).toMatch(/^[0-9a-f-]{36}$/)
      await expect(inspector).toContainText(id)
    }
    await expect(inspector.locator('.metadata-row').filter({ hasText: '模型步骤' })).toHaveText('模型步骤5')
    await expect(inspector.locator('.metadata-row').filter({ hasText: '工具调用' })).toHaveText('工具调用4')
    const before = await harness.call<Database>({ op: 'database', session_id: result.session_id })
    expect(before.version).toBe(1)
    expect(before.runs).toEqual([{ id: result.run_id, trace_id: result.trace_id, status: 'succeeded', version: 1, steps: 5, tools: 4 }])
    expect(before.turns.map(turn => turn.role)).toEqual(['user', 'assistant'])
    expect(before.turns[1].content).toBe(result.answer)
    expect(before.turns[0].presentation).toBeNull()
    expect(before.turns[1].presentation).toEqual(result.presentation)
    expect(before.title).toBe('搜索耳机，查看商品详情，再查询订单 DEMO-10086 的详情和物流。')
    expect(before.turns.every(turn => turn.run_id === result.run_id)).toBe(true)
    await mkdir(resolve(evidence, 'visuals'), { recursive: true })
    await page.screenshot({ path: resolve(evidence, 'visuals/desktop-inspector.png'), fullPage: false })
    await page.getByRole('button', { name: '关闭运行详情', exact: true }).click()
    await page.screenshot({ path: resolve(evidence, 'visuals/desktop.png'), fullPage: false })

    // A replay restores the original presentation without creating another turn.
    const replayResponse = await page.request.post(`${ready.urls.owner}/agent/chat`, { data: requests[0] })
    expect(replayResponse.status()).toBe(200)
    const replay = await replayResponse.json() as typeof result & { replayed: boolean }
    expect(replay.replayed).toBe(true)
    expect(replay.presentation).toEqual(result.presentation)
    expect((await harness.call<Database>({ op: 'database', session_id: result.session_id })).turns).toHaveLength(2)

    // B: URL refresh restoration, then explicit selection from the server list.
    await page.reload()
    await expect(page.locator('[data-result-kind]')).toHaveCount(4)
    await expect(page.getByRole('article', { name: '助手消息' })).toHaveText(new RegExp('259.00 CNY'))
    await page.getByRole('button', { name: '新建会话', exact: true }).click()
    await expect(page.getByRole('article')).toHaveCount(0)
    await page.getByRole('button', { name: `打开会话 ${result.session_id}`, exact: true }).click()
    await expect(page.getByRole('article', { name: '助手消息' })).toContainText('Demo Express')
    await expect(page.getByRole('article', { name: '用户消息' })).toHaveCount(1)
    await expect(page.getByRole('button', { name: `打开会话 ${result.session_id}`, exact: true })).toContainText(before.title!)

    // C: await old Uvicorn task/lifespan/engine shutdown, create fresh real App on same PG.
    const restart = await harness.call<{ old_instance: string; new_instance: string; old_lifespan_closed: boolean; old_server_done: boolean; url: string }>({ op: 'restart' })
    expect(restart.old_instance).toBe(ready.instance)
    expect(restart.new_instance).not.toBe(restart.old_instance)
    expect(restart.old_lifespan_closed && restart.old_server_done).toBe(true)
    await healthyPage(page, `${restart.url}/?session=${result.session_id}`)
    await expect(page.getByRole('article', { name: '助手消息' })).toContainText('259.00 CNY')
    await expect(page.locator('[data-result-kind]')).toHaveCount(4)
    const historical = await page.request.get(`${restart.url}/agent/sessions/${result.session_id}/turns`)
    expect((await historical.json() as { turns: { presentation: unknown }[] }).turns[0].presentation).toEqual(result.presentation)
    // Real identifiers populate the input; actions never send implicitly.
    await page.locator('[data-result-kind="order_detail"]').getByRole('button', { name: '查询物流' }).click()
    await expect(page.getByRole('textbox', { name: '消息', exact: true })).toHaveValue(/DEMO-10086/)
    expect(requests).toHaveLength(1)
    await page.setViewportSize({ width: 976, height: 644 })
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
    await expect(page.getByRole('button', { name: '发送消息', exact: true })).toBeInViewport()
    await page.screenshot({ path: resolve(evidence, 'visuals/compact.png'), fullPage: false })
    await page.getByRole('button', { name: '运行详情', exact: true }).click()
    await expect(page.getByRole('dialog')).toBeVisible()
    await page.keyboard.press('Escape')
    await expect(page.getByRole('dialog')).toHaveCount(0)
    await expect(page.getByRole('button', { name: '运行详情', exact: true })).toBeFocused()
    await page.setViewportSize({ width: 1440, height: 900 })
    await page.getByRole('button', { name: '搜索耳机', exact: true }).click()
    await page.getByRole('button', { name: '发送消息', exact: true }).click()
    await expect(page.getByRole('article', { name: '助手消息' })).toHaveCount(2)
    const after = await harness.call<Database>({ op: 'database', session_id: result.session_id })
    expect(after.version).toBe(2)
    expect(after.title).toBe(before.title)
    expect(after.runs.map(run => run.version)).toEqual([1, 2])
    expect(after.runs[1]).toMatchObject({ status: 'succeeded', steps: 2, tools: 1 })
    expect(after.runs[1].id).not.toBe(result.run_id)
    expect(after.turns.map(turn => turn.role)).toEqual(['user', 'assistant', 'user', 'assistant'])
    const mobile = await browser.newPage({ viewport: { width: 390, height: 844 } })
    observe(mobile)
    await healthyPage(mobile, `${restart.url}/?session=${result.session_id}`)
    await expect(mobile.getByRole('article', { name: '助手消息' })).toHaveCount(2)
    expect(await mobile.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
    await expect(mobile.getByRole('button', { name: '发送消息', exact: true })).toBeInViewport()
    await mobile.getByRole('button', { name: '会话列表', exact: true }).click()
    const sessionDialog = mobile.getByRole('dialog')
    await expect(sessionDialog).toBeVisible()
    await mobile.keyboard.press('Shift+Tab')
    expect(await sessionDialog.evaluate(element => element.contains(document.activeElement))).toBe(true)
    await mobile.keyboard.press('Escape')
    await expect(mobile.getByRole('button', { name: '会话列表', exact: true })).toBeFocused()
    await mobile.screenshot({ path: resolve(evidence, 'visuals/mobile.png'), fullPage: false })
    await mobile.close()

    // D: each fixed server Actor differs in exactly one ownership dimension.
    const missing = '00000000-0000-4000-8000-000000000000'
    const isolation: object[] = []
    for (const actor of ['tenant', 'customer', 'subject'] as const) {
      const denied = await browser.newPage()
      observe(denied)
      for (const suffix of ['', '/turns', '/runs']) {
        const ownResponse = await denied.request.get(`${ready.urls[actor]}/agent/sessions/${result.session_id}${suffix}`)
        const missingResponse = await denied.request.get(`${ready.urls[actor]}/agent/sessions/${missing}${suffix}`)
        expect(ownResponse.status()).toBe(404)
        expect(missingResponse.status()).toBe(404)
        const inaccessible = await ownResponse.json() as { trace_id: string; error: unknown; status: string }
        const absent = await missingResponse.json() as typeof inaccessible
        for (const body of [inaccessible, absent]) {
          expect(Object.keys(body).sort()).toEqual(['error', 'status', 'trace_id'])
          expect(body.trace_id).toMatch(/^[0-9a-f-]{36}$/)
        }
        // Independently generated request trace IDs are intentionally different.
        expect(inaccessible.error).toEqual(absent.error)
        expect(inaccessible.status).toBe(absent.status)
      }
      const list = await denied.request.get(`${ready.urls[actor]}/agent/sessions`)
      expect((await list.json() as { sessions: unknown[] }).sessions).toEqual([])
      for (const id of [result.session_id, missing]) {
        await healthyPage(denied, `${ready.urls[actor]}/?session=${id}`)
        await expect(denied.getByRole('alert')).toHaveText('资源不可见或不存在。')
        await expect(denied.getByRole('article')).toHaveCount(0)
      }
      isolation.push({ actor, routes: ['session', 'turns', 'runs'], uniform_status: 404, safe_ui: true })
      await denied.close()
    }

    // E: assert real nonempty exporter/log/metric observations before sentinel absence.
    const privacy = await harness.call<Record<string, unknown>>({ op: 'privacy' })
    const runSpans = privacy.run_spans as Record<string, { steps: number; tools: number }>
    expect(runSpans[result.run_id]).toEqual({ steps: 5, tools: 4 })
    expect(runSpans[after.runs[1].id]).toEqual({ steps: 2, tools: 1 })
    for (const marker of markers) {
      expect(consoleMessages.some(message => message.includes(marker))).toBe(false)
      expect(await page.locator('body').innerText()).not.toContain(marker)
    }
    expect(errors).toEqual([])
    expect(remoteRequests).toEqual([])
    expect(requests).toHaveLength(2)
    expect(Object.keys(requests[0]).sort()).toEqual(['client_request_id', 'message'])
    expect(Object.keys(requests[1]).sort()).toEqual(['client_request_id', 'message', 'session_id'])
    expect(requests[0].client_request_id).not.toBe(requests[1].client_request_id)
    await writeFile(resolve(evidence, 'task-6-browser-evidence.json'), JSON.stringify({
      framework: 'Playwright Chromium', browser_plugin: 'CUA browser available; separate interactive verification',
      real_stack: 'PostgreSQL -> migrations -> explicit seed -> Demo factory -> persistent service -> Runtime -> Registry -> four tools -> SQLAlchemy repositories',
      page: { title: await page.title(), origin: new URL(page.url()).origin, desktop: '1440x900', compact: '976x644', mobile: '390x844' },
      first_run: before, continued_run: after, restart, isolation, privacy,
      console_error_count: errors.length, remote_request_count: remoteRequests.length,
      expected_console_404_count: consoleMessages.filter(message => message.includes('404 (Not Found)')).length,
    }, null, 2) + '\n')
  } finally {
    await harness.stop()
  }
})

test('search result detail action queries the actual second product', async ({ page }) => {
  const harness = new Harness()
  try {
    const ready = await harness.ready()
    await healthyPage(page, ready.urls.owner)
    await page.getByRole('button', { name: '搜索耳机', exact: true }).click()
    await page.getByRole('button', { name: '发送消息', exact: true }).click()
    const search = page.locator('[data-result-kind="product_search"]')
    await expect(search.getByRole('button', { name: '查看商品详情' })).toHaveCount(2)
    await search.getByRole('button', { name: '查看商品详情' }).nth(1).click()
    await expect(page.getByRole('textbox', { name: '消息', exact: true })).toHaveValue('查看商品 d3000000-0000-4000-8000-000000000002 的详情。')
    await expect(page.getByRole('article', { name: '助手消息' })).toHaveCount(1)
    await page.getByRole('button', { name: '发送消息', exact: true }).click()
    const detail = page.locator('[data-result-kind="product_detail"]')
    await expect(detail).toContainText('Demo 有线耳机')
    await expect(detail).toContainText('99.00')
    await expect(page.getByRole('article', { name: '用户消息' })).toHaveCount(2)
  } finally { await harness.stop() }
})

test('shows real progress, recovers after refresh and cancels without saving a successful turn', async ({ page }) => {
  const harness = new Harness()
  try {
    const ready = await harness.ready()
    await healthyPage(page, ready.urls.owner)
    await page.getByRole('textbox', { name: '消息', exact: true }).fill('E2E 慢查询取消验证')
    await page.getByRole('button', { name: '发送消息', exact: true }).click()
    await expect(page.getByText('正在理解问题并整理结果…')).toBeVisible()
    const session = new URL(page.url()).searchParams.get('session')
    const request = new URL(page.url()).searchParams.get('request')
    expect(session).toBeTruthy(); expect(request).toBeTruthy()
    await mkdir(resolve(evidence, 'visuals'), { recursive: true })
    await page.screenshot({ path: resolve(evidence, 'visuals/query-progress.png') })
    await page.reload()
    await expect(page.getByText('正在理解问题并整理结果…')).toBeVisible()
    await page.getByRole('button', { name: '取消查询', exact: true }).click()
    await expect(page.getByText('本次查询已取消。')).toBeVisible()
    const response = await page.request.get(`${ready.urls.owner}/agent/requests/${request}`)
    expect(response.status()).toBe(200)
    const status = await response.json()
    expect(status.status).toBe('interrupted')
    expect(status.cancel_requested).toBe(true)
    const database = await harness.call<Database>({ op: 'database', session_id: session })
    expect(database.turns).toHaveLength(0)
    await page.screenshot({ path: resolve(evidence, 'visuals/query-cancelled.png') })
    await page.getByRole('button', { name: '搜索耳机', exact: true }).click()
    await page.getByRole('button', { name: '发送消息', exact: true }).click()
    await expect(page.locator('[data-result-kind="product_search"]')).toBeVisible()
    await page.getByRole('button', { name: '运行详情', exact: true }).click()
    await expect(page.getByText('暂无用量记录')).toBeVisible()
  } finally { await harness.stop() }
})

test('closing the page preserves admitted work and reopening the session does not submit again', async ({ page, context }) => {
  const harness = new Harness()
  const submissions: string[] = []
  context.on('request', request => {
    if (request.method() === 'POST' && request.url().endsWith('/agent/requests')) submissions.push(request.url())
  })
  try {
    const ready = await harness.ready()
    await healthyPage(page, ready.urls.owner)
    await page.getByRole('textbox', { name: '消息', exact: true }).fill('E2E 页面关闭后继续查询')
    await page.getByRole('button', { name: '发送消息', exact: true }).click()
    await expect(page.getByText('正在理解问题并整理结果…')).toBeVisible()
    const session = new URL(page.url()).searchParams.get('session')
    const request = new URL(page.url()).searchParams.get('request')
    expect(session).toBeTruthy(); expect(request).toBeTruthy()
    await expect(page.getByRole('button', { name: '新建会话', exact: true })).toBeEnabled()
    await page.getByRole('button', { name: '新建会话', exact: true }).click()
    await expect(page.getByRole('textbox', { name: '消息', exact: true })).toBeEnabled()
    await page.close()
    const running = await context.request.get(`${ready.urls.owner}/agent/requests/${request}`)
    expect((await running.json()).status).toBe('running')
    const reopened = await context.newPage()
    await healthyPage(reopened, `${ready.urls.owner}/?session=${session}`)
    await expect(reopened.getByRole('article', { name: '用户消息' })).toHaveText('E2E 页面关闭后继续查询')
    await harness.call({ op: 'release_query' })
    await expect(reopened.locator('[data-result-kind="product_search"]')).toBeVisible()
    await expect(reopened.getByRole('article', { name: '用户消息' })).toHaveCount(1)
    await expect(reopened.getByRole('article', { name: '助手消息' })).toHaveCount(1)
    expect(submissions).toHaveLength(1)
    const status = await context.request.get(`${ready.urls.owner}/agent/requests/${request}`)
    expect((await status.json()).status).toBe('succeeded')
    const database = await harness.call<Database>({ op: 'database', session_id: session })
    expect(database.turns).toHaveLength(2)
    await mkdir(resolve(evidence, 'visuals'), { recursive: true })
    await reopened.screenshot({ path: resolve(evidence, 'visuals/background-completed.png') })
    await reopened.close()
  } finally { await harness.stop() }
})

test('clarifies ambiguous products and restores the selected reference after service restart', async ({ page }) => {
  const harness = new Harness()
  try {
    const ready = await harness.ready()
    await healthyPage(page, ready.urls.owner)
    const input = page.getByRole('textbox', { name: '消息', exact: true })
    const send = page.getByRole('button', { name: '发送消息', exact: true })
    await page.getByRole('button', { name: '搜索耳机', exact: true }).click()
    await send.click()
    const search = page.locator('[data-result-kind="product_search"]')
    await expect(search.getByRole('button', { name: '查看商品详情' })).toHaveCount(2)
    await input.fill('这个商品多少钱？')
    const clarification = page.waitForResponse(response => response.url().endsWith('/result'))
    await send.click()
    expect((await (await clarification).json()).tool_calls).toBe(0)
    await expect(page.getByRole('article', { name: '助手消息' }).last()).toContainText(/请选择|请提供|请明确/)
    await search.getByRole('button', { name: '查看商品详情' }).nth(1).click()
    await send.click()
    await expect(page.locator('[data-result-kind="product_detail"]')).toContainText('99.00')
    const session = new URL(page.url()).searchParams.get('session')
    const restart = await harness.call<{ url: string }>({ op: 'restart' })
    await healthyPage(page, `${restart.url}/?session=${session}`)
    await expect(page.getByRole('article', { name: '助手消息' })).toHaveCount(3)
    await input.fill('这个商品多少钱？')
    await send.click()
    await expect(page.locator('[data-result-kind="product_detail"]')).toHaveCount(2)
    await expect(page.locator('[data-result-kind="product_detail"]').last()).toContainText('Demo 有线耳机')
    await expect(page.locator('[data-result-kind="product_detail"]').last()).toContainText('99.00')
    await expect(page.locator('[data-result-kind="product_detail"]').last()).toBeInViewport()
    await mkdir(resolve(evidence, 'visuals'), { recursive: true })
    await page.screenshot({ path: resolve(evidence, 'visuals/reference-followup.png') })
  } finally { await harness.stop() }
})

test('service restart marks claimed work interrupted and retries only after an explicit click', async ({ page }) => {
  const harness = new Harness()
  try {
    const ready = await harness.ready()
    await healthyPage(page, ready.urls.owner)
    await page.getByRole('textbox', { name: '消息', exact: true }).fill('E2E 服务重启恢复验证')
    await page.getByRole('button', { name: '发送消息', exact: true }).click()
    await expect(page.getByText('正在理解问题并整理结果…')).toBeVisible()
    const previous = new URL(page.url())
    const session = previous.searchParams.get('session')
    const request = previous.searchParams.get('request')
    const restart = await harness.call<{ url: string; all_workers_stopped: boolean }>({ op: 'restart_all' })
    expect(restart.all_workers_stopped).toBe(true)
    await healthyPage(page, `${restart.url}/?session=${session}&request=${request}`)
    await expect(page.getByText('本次执行已中断，可以重试原请求。')).toBeVisible()
    await expect(page.getByRole('button', { name: '重试原请求' })).toBeEnabled()
    const interrupted = await harness.call<Database>({ op: 'database', session_id: session })
    expect(interrupted.runs.map(run => run.status)).toEqual(['interrupted'])
    expect(interrupted.turns).toHaveLength(0)
    await page.getByRole('button', { name: '重试原请求' }).click()
    await expect(page.getByText('正在理解问题并整理结果…')).toBeVisible()
    await harness.call({ op: 'release_query' })
    await expect(page.locator('[data-result-kind="product_search"]')).toBeVisible()
    const complete = await harness.call<Database>({ op: 'database', session_id: session })
    expect(complete.runs.map(run => run.status)).toEqual(['interrupted', 'succeeded'])
    expect(complete.turns).toHaveLength(2)
  } finally { await harness.stop() }
})
