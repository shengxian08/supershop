import { test, expect } from '@playwright/test'
import { spawn } from 'node:child_process'
import type { ChildProcess } from 'node:child_process'
import { resolve } from 'node:path'
import { mkdir, readFile } from 'node:fs/promises'
import type { ImageJob, ImageJobSubmission, ImageProposal, ProductImage, Proposal } from '../src/commerce/api'

// Rendered-UI contract tests use explicit synthetic HTTP fixtures. Real signed
// identity + PostgreSQL composition is covered separately by backend integration.
const origin = 'http://127.0.0.1:5181'
let server: ChildProcess
test.beforeAll(async () => {
  server = spawn(process.execPath, [resolve('node_modules/vite/bin/vite.js'), '--host', '127.0.0.1', '--port', '5181'], {
    cwd: process.cwd(), windowsHide: true, stdio: 'ignore',
  })
  for (let attempt = 0; attempt < 100; attempt++) {
    try { if ((await fetch(origin)).ok) return } catch { /* local server starting */ }
    await new Promise(resolve => setTimeout(resolve, 100))
  }
  throw new Error('Commerce frontend server did not start')
})
test.afterAll(() => { server?.kill() })

for (const viewport of [{ width: 1440, height: 900 }, { width: 976, height: 644 }, { width: 390, height: 844 }]) {
  test(`Agent private proposal removal and stopped polling ${viewport.width}`, async ({ page }) => {
    await page.setViewportSize(viewport)
    const id = '10000000-0000-4000-8000-000000000001', stamp = new Date().toISOString()
    const input = { prompt: 'PRIVATE_AGENT_IMAGE_PROMPT', operation: 'generate', input_asset_ids: [], size: '1024x1024', quality: 'high', output_format: 'png', background: 'opaque' }
    const proposal = { proposal_id: id, client_request_id: id, digest: 'a'.repeat(64), model: 'image-fixture', input, references: [], status: 'accepted', job_id: id, created_at: stamp, expires_at: new Date(Date.now() + 900000).toISOString(), finished_at: stamp }
    let denied = false, jobReads = 0
    const writes: string[] = [], errors: string[] = []
    page.on('pageerror', e => errors.push(e.message))
    await page.route(/^https?:\/\/[^/]+\/(auth|commerce|storefront|agent|health)\//, async route => {
      const request = route.request(), path = new URL(request.url()).pathname
      if (request.method() !== 'GET') writes.push(path)
      const json = (value: unknown, status = 200) => route.fulfill({ status, contentType: 'application/json', headers: { 'Cache-Control': 'no-store' }, body: JSON.stringify(value) })
      if (path === '/auth/session') return json({ authenticated: true, login_available: true, tenant_id: id, customer_id: id, subject: 'merchant', csrf_token: 'c'.repeat(43), expires_at: new Date(Date.now() + 3600000).toISOString() })
      if (path === '/commerce/access') return json({ role: denied ? null : 'catalog_manager' })
      if (path === '/commerce/proposals') return json({ items: [] })
      if (path === '/commerce/image-proposals') return json({ items: [proposal] })
      if (path === `/commerce/image-jobs/${id}`) {
        jobReads++
        if (denied) return json({ error: { code: 'ASSET_FORBIDDEN' } }, 403)
        return json({ job_id: id, client_request_id: id, model: 'image-fixture', input, status: 'running', created_at: stamp, started_at: stamp, finished_at: null, output_asset_id: null, usage: null, provider_request_id: 'PRIVATE_CALL_ID', error_code: null, replayed: false })
      }
      if (path === '/agent/sessions') return json({ sessions: [], has_more: false, next_cursor: null })
      if (path.startsWith('/health/')) return json({ status: 'ok' })
      return json({ items: [], has_more: false, next_cursor: null })
    })
    await page.goto(`${origin}/app#agent`)
    await page.getByRole('button', { name: '待确认操作', exact: true }).click()
    await page.getByRole('button', { name: '图片任务提案', exact: true }).click()
    await expect(page.getByText('图片处理中', { exact: true })).toBeVisible()
    await page.getByRole('button', { name: '商品浏览', exact: true }).click()
    await expect(page.getByText('PRIVATE_AGENT_IMAGE_PROMPT', { exact: true })).toHaveCount(0)
    const stoppedAt = jobReads
    // Observe one complete former polling interval to prove it stays stopped.
    await page.waitForTimeout(2200)
    expect(jobReads).toBe(stoppedAt)
    await page.getByRole('button', { name: 'Agent', exact: true }).click()
    await expect(page.getByText('图片处理中', { exact: true })).toBeVisible()
    expect(jobReads).toBeGreaterThan(stoppedAt)
    denied = true
    await page.getByRole('button', { name: '刷新图片任务' }).click()
    await expect(page.getByRole('button', { name: '待确认操作' })).toBeVisible()
    await expect(page.getByRole('button', { name: '图片任务提案', exact: true })).toHaveCount(0)
    await expect(page.getByRole('button', { name: '商品操作提案', exact: true })).toHaveCount(0)
    await expect(page.getByText('PRIVATE_AGENT_IMAGE_PROMPT', { exact: true })).toHaveCount(0)
    await expect(page.getByText(/PRIVATE_CALL_ID/)).toHaveCount(0)
    await expect(page.getByText(/提案访问权限已变化/)).toBeVisible()
    await page.evaluate(() => window.scrollTo(0, 0))
    await expect(page.getByRole('form', { name: '发送消息' })).toBeInViewport({ ratio: 1 })
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
    await mkdir(resolve('../docs/reviews/phase24/screenshots'), { recursive: true })
    await page.screenshot({ path: resolve(`../docs/reviews/phase24/screenshots/proposal-access-removed-${viewport.width}.png`), fullPage: true })
    denied = false
    await page.getByRole('button', { name: '重新检查提案权限' }).click()
    await expect(page.getByText('PRIVATE_AGENT_IMAGE_PROMPT', { exact: true })).toBeVisible()
    await expect(page.getByText('图片处理中', { exact: true })).toBeVisible()
    expect(writes).toEqual([]); expect(errors).toEqual([])
  })
}

for (const viewport of [{ width: 1440, height: 900 }, { width: 976, height: 644 }, { width: 390, height: 844 }]) {
  test(`merchant attention navigation, drafts and refresh ${viewport.width}`, async ({ page }) => {
    await page.setViewportSize(viewport)
    const id = '10000000-0000-4000-8000-000000000001', empty = { items: [], has_more: false, next_cursor: null }
    const errors: string[] = [], writes: string[] = []
    page.on('pageerror', error => errors.push(error.message))
    let reads = 0, failed = false
    await page.route(/^https?:\/\/[^/]+\/(auth|commerce|storefront|agent|health)\//, async route => {
      const request = route.request(), path = new URL(request.url()).pathname
      if (request.method() !== 'GET') writes.push(path)
      const json = (value: unknown, status = 200) => route.fulfill({ status, contentType: 'application/json', headers: { 'Cache-Control': 'no-store' }, body: JSON.stringify(value) })
      if (path === '/auth/session') return json({ authenticated: true, login_available: true, tenant_id: id, customer_id: id, subject: 'merchant', csrf_token: 'c'.repeat(43), expires_at: new Date(Date.now() + 3600000).toISOString() })
      if (path === '/commerce/access') return json({ role: 'catalog_manager' })
      if (path === '/commerce/merchant/overview') {
        reads++
        if (failed) return json({ error: { code: 'PURCHASE_STORAGE_UNAVAILABLE' } }, 503)
        return json({ version: 1, snapshot_at: new Date().toISOString(), buckets: ['payment_review', 'aftersale_requested', 'return_in_transit', 'refund_review', 'bill_attention'].map((kind, i) => ({ kind, count: [2, 3, 1, 1, 1000][i], capped: i === 4 })) })
      }
      return json(empty)
    })
    await page.goto(`${origin}/app#merchant`)
    await expect(page.getByRole('heading', { name: '需要关注' })).toBeVisible()
    await expect(page.getByText('1,000+条', { exact: true })).toBeVisible()
    await expect(page.getByRole('navigation', { name: '商城导航' }).getByRole('button')).toHaveCount(8)
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
    await mkdir(resolve('../docs/reviews/phase23/screenshots'), { recursive: true })
    await page.screenshot({ path: resolve(`../docs/reviews/phase23/screenshots/merchant-overview-${viewport.width}.png`), fullPage: true })
    await page.getByRole('button', { name: '管理商品', exact: true }).click()
    await expect(page.getByRole('heading', { name: '商品管理', exact: true })).toBeFocused()
    await page.getByRole('button', { name: '新建商品' }).click()
    await page.getByLabel('商品名称', { exact: true }).fill('保留的商品草稿')
    for (const [name, heading] of [['进入支付核查', '支付核查'], ['审核售后申请', '售后审核'], ['跟进退货与验收', '售后审核'], ['进入退款核查', '退款核查'], ['处理账单差异', '差异处理']]) {
      await page.getByRole('button', { name, exact: true }).click()
      await expect(page.getByRole('heading', { level: 1, name: heading, exact: true })).toBeVisible()
      await page.getByRole('button', { name: '商家工作台', exact: true }).click()
      await expect(page.getByLabel('商品名称', { exact: true })).toHaveValue('保留的商品草稿')
      await expect(page.getByText('1,000+条', { exact: true })).toBeVisible()
    }
    expect(reads).toBeGreaterThanOrEqual(6)
    failed = true
    await page.getByRole('button', { name: '刷新待办' }).click()
    await expect(page.getByText('待办暂不可用，请刷新重试。当前数量尚未确认。')).toBeVisible()
    await expect(page.getByText('1,000+条', { exact: true })).toHaveCount(0)
    failed = false
    await page.getByRole('button', { name: '刷新待办' }).click()
    await expect(page.getByText('1,000+条', { exact: true })).toBeVisible()
    await page.reload()
    await expect(page.getByText('1,000+条', { exact: true })).toBeVisible()
    expect(errors).toEqual([])
    expect(writes).toEqual([])
  })
}

for (const viewport of [{ width: 1440, height: 900 }, { width: 976, height: 644 }, { width: 390, height: 844 }]) {
  test(`commerce published prices, merchant writes and account cleanup ${viewport.width}`, async ({ page }) => {
    page.setDefaultTimeout(15_000)
    await page.setViewportSize(viewport)
    const errors: string[] = []
    page.on('pageerror', error => errors.push(error.message))
    const id = '10000000-0000-4000-8000-000000000001'
    const date = new Date().toISOString()
    let authenticated = true, publicPrice = 29900
    const assetId = '20000000-0000-4000-8000-000000000001'
    const outputId = '20000000-0000-4000-8000-000000000002'
    const jobs: ImageJob[] = []
    let proposal: Proposal | null = null
    let imageProposal: ImageProposal | null = null
    const png = await readFile(resolve('e2e/fixtures/product-test.png'))
    let publicImages: ProductImage[] = []
    let product = { product_id: id, sku: 'HEADPHONE-01', name: '无线降噪耳机', description: '舒适佩戴，适合通勤与日常聆听。',
      price_minor: 32900, currency: 'CNY', status: 'active', version: 3, draft_revision: 2, published_revision: 1,
      has_unpublished_changes: true, created_at: date, updated_at: date, archived_at: null, images: [] as ProductImage[] }
    const others = ['便携蓝牙音箱', '桌面充电器', '旅行收纳包'].map((name, i) => ({ ...product,
      product_id: `10000000-0000-4000-8000-00000000000${i + 2}`, name, sku: ['SPEAKER-02', 'CHARGER-03', 'BAG-04'][i],
      price_minor: [19900, 8900, 5900][i], status: i === 1 ? 'active' : 'draft', has_unpublished_changes: false }))
    const csrf = 'c'.repeat(43)
    await page.route(/^https?:\/\/[^/]+\/(auth|commerce|storefront|agent|health)\//, async route => {
      const url = new URL(route.request().url()), path = url.pathname, method = route.request().method()
      const json = (value: unknown, status = 200) => route.fulfill({ status, contentType: 'application/json', headers: { 'Cache-Control': 'no-store' }, body: JSON.stringify(value) })
      if (path === '/auth/session') return json(authenticated ? { authenticated: true, login_available: true, tenant_id: id, customer_id: id,
        subject: 'merchant-fixture', csrf_token: csrf, expires_at: new Date(Date.now() + 3600000).toISOString() } : { authenticated: false, login_available: true })
      if (path === '/auth/logout') {
        expect(route.request().headers()['x-csrf-token']).toBe(csrf)
        authenticated = false; return route.fulfill({ status: 204 })
      }
      if (!authenticated) return json({ error: { code: 'AUTHENTICATION_REQUIRED' } }, 401)
      if (path === '/commerce/access') return json({ role: 'catalog_manager' })
      if (path === '/commerce/image-proposals') {
        imageProposal ??= { proposal_id: id, client_request_id: id, digest: 'c'.repeat(64), model: 'image-test-fixture',
          input: { operation: 'edit', prompt: '保留耳机外观和商品标识，背景改为浅灰色，突出耳罩材质。', input_asset_ids: [assetId],
            size: '1024x1024', quality: 'high', output_format: 'png', background: 'opaque' },
          references: [{ asset_id: assetId, sha256: 'a'.repeat(64), media_type: 'image/png', byte_size: png.length, width: 640, height: 480 }],
          status: 'pending', job_id: null, created_at: date, expires_at: new Date(Date.now() + 900000).toISOString(), finished_at: null }
        return json({ items: [imageProposal] })
      }
      if (path === `/commerce/image-proposals/${id}/confirm`) {
        expect(route.request().headers()['x-csrf-token']).toBe(csrf)
        expect(route.request().postDataJSON()).toEqual({ digest: 'c'.repeat(64) })
        if (imageProposal?.status === 'pending') {
          jobs.unshift({ job_id: id, client_request_id: id, input: imageProposal.input, status: 'succeeded', model: imageProposal.model,
            created_at: date, started_at: date, finished_at: date, output_asset_id: outputId, error_code: null,
            usage: { input_tokens: 12, output_tokens: 24, total_tokens: 36 }, provider_request_id: 'approved-fixture-request', replayed: false })
          imageProposal = { ...imageProposal, status: 'accepted', job_id: id, finished_at: date }
        }
        return json(imageProposal)
      }
      if (path === `/commerce/image-jobs/${id}` && method === 'GET') return json(jobs.find(job => job.job_id === id))
      if (path === '/commerce/proposals') {
        proposal ??= { proposal_id: id, client_request_id: id, digest: 'b'.repeat(64),
          input: { operation: 'publish', product_id: id, expected_version: product.version, sku: null, content: null },
          before: structuredClone(product) as Proposal['before'],
          published_before: { name: product.name, description: product.description, price_minor: publicPrice, currency: 'CNY', images: publicImages },
          result: null, status: 'pending', created_at: date, expires_at: new Date(Date.now() + 900000).toISOString(), finished_at: null }
        return json({ items: [proposal] })
      }
      if (path === `/commerce/proposals/${id}/confirm`) {
        expect(route.request().headers()['x-csrf-token']).toBe(csrf)
        expect(route.request().postDataJSON()).toEqual({ digest: 'b'.repeat(64) })
        if (proposal?.status === 'pending') {
          product = { ...product, version: product.version + 1, published_revision: product.draft_revision, has_unpublished_changes: false }
          publicPrice = product.price_minor
          proposal = { ...proposal, status: 'applied', result: structuredClone(product) as Proposal['result'], finished_at: new Date().toISOString() }
        }
        return json(proposal)
      }
      if (path === '/commerce/image-jobs' && method === 'POST') {
        expect(route.request().headers()['x-csrf-token']).toBe(csrf)
        const body = route.request().postDataJSON() as ImageJobSubmission
        const job: ImageJob = { job_id: body.client_request_id, client_request_id: body.client_request_id,
          input: body.input, status: 'running', model: 'image-test-fixture', created_at: date, started_at: date,
          finished_at: null, output_asset_id: null, error_code: null, usage: null, provider_request_id: null, replayed: false }
        jobs.unshift(job); return json(job, 202)
      }
      if (path === '/commerce/image-jobs') {
        for (const job of jobs) if (job.status === 'running' && job.input.operation === 'generate') Object.assign(job, {
          status: 'succeeded', finished_at: date, output_asset_id: outputId, provider_request_id: 'synthetic-request',
          usage: { input_tokens: 10, output_tokens: 20, total_tokens: 30 },
        })
        return json({ items: jobs })
      }
      if (path.startsWith('/commerce/image-jobs/') && path.endsWith('/cancel')) {
        expect(route.request().headers()['x-csrf-token']).toBe(csrf)
        const job = jobs.find(item => path.includes(item.job_id))!
        Object.assign(job, { status: 'cancelled', finished_at: date, error_code: 'cancelled' }); return json(job)
      }
      if (path === '/commerce/assets/uploads') {
        expect(route.request().headers()['x-csrf-token']).toBe(csrf)
        expect(route.request().postDataBuffer()).toEqual(png)
        return json({ asset: { asset_id: assetId, media_type: 'image/png', width: 640, height: 480, byte_size: png.length,
          sha256: 'a'.repeat(64), source: 'upload', created_at: date },
          client_request_id: route.request().headers()['x-client-request-id'], replayed: false }, 201)
      }
      if ([assetId, outputId].some(asset => path === `/commerce/assets/${asset}/content` || path === `/storefront/products/${id}/images/${asset}`)) {
        return route.fulfill({ status: 200, contentType: 'image/png', body: png, headers: { 'Cache-Control': 'no-store' } })
      }
      if (path === '/commerce/products') return json({ items: [product, ...others], has_more: false, next_cursor: null })
      if (path === `/commerce/products/${id}` && method === 'GET') return json(product)
      if (path === `/commerce/products/${id}` || path === `/commerce/products/${id}/publish`) {
        expect(route.request().headers()['x-csrf-token']).toBe(csrf)
        const body = route.request().postDataJSON() as { expected_version: number; client_request_id: string; name: string; description: string; price_minor: number; currency: string; images: ProductImage[] }
        expect(body.expected_version).toBe(product.version)
        const publish = path.endsWith('/publish')
        product = publish ? { ...product, version: product.version + 1, published_revision: product.draft_revision, has_unpublished_changes: false }
          : { ...product, name: body.name, description: body.description, price_minor: body.price_minor, currency: body.currency,
            images: body.images, version: product.version + 1, draft_revision: product.draft_revision + 1, has_unpublished_changes: true }
        if (publish) { publicPrice = product.price_minor; publicImages = [...product.images] }
        return json({ product, operation: publish ? 'publish' : 'update', client_request_id: body.client_request_id, replayed: false })
      }
      const published = { product_id: id, name: product.name, sku: product.sku, price_minor: publicPrice, currency: 'CNY', images: publicImages }
      if (path === '/storefront/products') return json({ items: [published], has_more: false, next_cursor: null })
      if (path === `/storefront/products/${id}`) return json({ ...published, description: product.description })
      if (path === '/agent/sessions') return json({ sessions: [], has_more: false, next_cursor: null })
      if (path.startsWith('/health/')) return json({ status: 'ok' })
      return json({ error: { code: 'PRODUCT_NOT_FOUND' } }, 404)
    })
    await page.goto(origin + '/app#merchant')
    await expect(page.getByRole('heading', { name: '商品管理' })).toBeVisible()
    await page.getByRole('button', { name: /无线降噪耳机/ }).click()
    await expect(page.getByText('顾客当前售价')).toContainText('299.00')
    await expect(page.getByText('待发布售价', { exact: false }).last()).toContainText('329.00')
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
    await page.getByLabel('选择商品图片').setInputFiles({ name: 'test-product.png', mimeType: 'image/png', buffer: png })
    await page.getByLabel('图片说明 1').fill('商品正面（测试图片）')
    await page.getByRole('button', { name: '保存草稿' }).click()
    await expect(page.getByRole('img', { name: '商品正面（测试图片）' })).toBeVisible()
    await expect(page.getByRole('img', { name: '商品正面（测试图片）' })).toHaveJSProperty('naturalWidth', 640)
    await mkdir(resolve('../docs/reviews/phase8/screenshots'), { recursive: true })
    await page.screenshot({ path: resolve(`../docs/reviews/phase8/screenshots/merchant-${viewport.width}.png`), fullPage: true })
    await page.getByRole('button', { name: '生成 / 编辑图片' }).click()
    await page.getByLabel('图片要求').fill('白色背景的耳机商品图（合成接口测试）')
    await page.getByRole('button', { name: '提交图片任务' }).click()
    await expect(page.getByRole('button', { name: '加入商品草稿' })).toBeVisible()
    await page.reload()
    await page.getByRole('button', { name: /无线降噪耳机/ }).click()
    await page.getByRole('button', { name: '生成 / 编辑图片' }).click()
    await page.getByRole('button', { name: '加入商品草稿' }).click()
    await expect(page.getByLabel('图片说明 2')).toHaveValue('白色背景的耳机商品图（合成接口测试）')
    await page.getByRole('button', { name: '保存草稿' }).click()
    await expect(page.getByRole('button', { name: '生成 / 编辑图片' })).toHaveAttribute('aria-expanded', 'false')
    await page.getByRole('button', { name: '生成 / 编辑图片' }).click()
    await page.getByLabel('处理方式').selectOption('edit')
    await page.getByRole('checkbox', { name: /图片 1：/ }).check()
    await page.getByLabel('图片要求').fill('保留耳机外观，调整背景为浅灰色（合成接口测试）')
    await page.getByRole('button', { name: '提交图片任务' }).click()
    await page.getByRole('button', { name: '取消任务', exact: true }).click()
    await expect(page.getByText('已取消', { exact: true })).toBeVisible()
    expect(jobs).toHaveLength(2)
    expect(jobs[0].input.input_asset_ids).toEqual([assetId])
    await page.getByText('输入与调用记录', { exact: true }).last().click()
    await mkdir(resolve('../docs/reviews/phase9/screenshots'), { recursive: true })
    await page.locator('.image-jobs').screenshot({ path: resolve(`../docs/reviews/phase9/screenshots/image-jobs-${viewport.width}.png`) })
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
    await page.getByRole('button', { name: '生成 / 编辑图片' }).click()
    await page.getByRole('button', { name: '发布修改' }).click()
    await expect(page.getByRole('button', { name: '发布修改' })).toBeDisabled()
    await page.getByLabel('售价（最小货币单位）').fill('34900')
    await page.getByRole('button', { name: '保存草稿' }).click()
    await expect(page.getByText('顾客当前售价')).toContainText('329.00')
    await page.getByRole('button', { name: '商品浏览', exact: true }).click()
    await page.getByRole('button', { name: '刷新', exact: true }).click()
    await expect(page.locator('.store-product .store-price').first()).toContainText('329.00')
    await expect(page.getByRole('img', { name: '商品正面（测试图片）' })).toBeVisible()
    await page.reload()
    await expect(page.getByRole('img', { name: '商品正面（测试图片）' })).toHaveJSProperty('naturalWidth', 640)
    await page.screenshot({ path: resolve(`../docs/reviews/phase8/screenshots/storefront-${viewport.width}.png`), fullPage: true })
    await page.getByRole('button', { name: '向 Agent 提问' }).click()
    await expect(page.getByLabel('消息', { exact: true })).toHaveValue(`查看商品 ${id} 的详情。`)
    await page.getByRole('button', { name: '待确认操作', exact: true }).click()
    const panel = page.getByRole('region', { name: 'Agent 操作提案' })
    await expect(panel.getByText(/329.00/)).toBeVisible()
    await expect(panel.getByText(/349.00/)).toBeVisible()
    await expect(panel.getByText('商品正面（测试图片）', { exact: true }).first()).toBeVisible()
    expect(publicPrice).toBe(32900)
    await mkdir(resolve('../docs/reviews/phase10/screenshots'), { recursive: true })
    await panel.screenshot({ path: resolve(`../docs/reviews/phase10/screenshots/proposal-${viewport.width}.png`) })
    await panel.getByRole('button', { name: '确认执行：发布商品' }).click()
    await expect(panel.getByText('已执行', { exact: true })).toBeVisible()
    expect(publicPrice).toBe(34900)
    await page.reload()
    await page.getByRole('button', { name: '待确认操作', exact: true }).click()
    await expect(panel.getByText('已执行', { exact: true })).toBeVisible()
    await expect(panel.getByRole('button', { name: '确认执行：发布商品' })).toHaveCount(0)
    await page.getByRole('button', { name: '图片任务提案', exact: true }).click()
    const imagePanel = page.getByRole('region', { name: 'Agent 图片任务提案' })
    await expect(imagePanel.getByText('image-test-fixture', { exact: true })).toBeVisible()
    await expect(imagePanel.getByRole('img', { name: '参考图片 1' })).toBeVisible()
    expect(jobs.filter(job => job.job_id === id)).toHaveLength(0)
    await mkdir(resolve('../docs/reviews/phase11/screenshots'), { recursive: true })
    await imagePanel.screenshot({ path: resolve(`../docs/reviews/phase11/screenshots/image-proposal-${viewport.width}.png`) })
    await imagePanel.getByRole('button', { name: '确认并提交图片任务' }).click()
    await expect(imagePanel.getByText('图片已完成', { exact: true })).toBeVisible()
    await expect(imagePanel.getByRole('img', { name: '已生成的商品图片' })).toBeVisible()
    expect(jobs.filter(job => job.job_id === id)).toHaveLength(1)
    await page.reload()
    await page.getByRole('button', { name: '待确认操作', exact: true }).click()
    await page.getByRole('button', { name: '图片任务提案', exact: true }).click()
    await expect(imagePanel.getByText('图片已完成', { exact: true })).toBeVisible()
    await expect(imagePanel.getByRole('button', { name: '确认并提交图片任务' })).toHaveCount(0)
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
    await imagePanel.screenshot({ path: resolve(`../docs/reviews/phase11/screenshots/image-result-${viewport.width}.png`) })
    await page.getByRole('button', { name: '关闭待确认操作', exact: true }).click()
    await expect(page.getByRole('button', { name: '运行详情', exact: true })).toHaveCount(0)
    await page.screenshot({ path: resolve(`../docs/reviews/phase8/screenshots/agent-${viewport.width}.png`), fullPage: true })
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
    await page.getByRole('button', { name: '退出本站' }).click()
    await expect(page.getByRole('button', { name: '安全登录' })).toBeVisible()
    expect(page.url()).toBe(origin + '/app')
    await page.reload()
    await expect(page.getByRole('button', { name: '安全登录' })).toBeVisible()
    expect(errors).toEqual([])
  })
}


for (const viewport of [{ width: 1440, height: 900 }, { width: 976, height: 644 }, { width: 390, height: 844 }]) {
  test(`failed Agent run proposal remains available in tasks and restores accepted result ${viewport.width}`, async ({ page }) => {
    await page.setViewportSize(viewport)
    const id = '10000000-0000-4000-8000-000000000001', proposalId = '10000000-0000-4000-8000-000000000099'
    const stamp = new Date().toISOString(), expiry = new Date(Date.now() + 900000).toISOString()
    const input = { prompt: '为青绿色无线耳机制作白底商品主图，保留耳机外形与商标，不增加文字。', operation: 'generate', input_asset_ids: [], size: '1024x1024', quality: 'high', output_format: 'png', background: 'opaque' }
    let accepted = false, listReads = 0
    const writes: string[] = [], errors: string[] = []
    page.on('pageerror', e => errors.push(e.message))
    await page.route(/^https?:\/\/[^/]+\/(auth|commerce|storefront|agent|health)\//, async route => {
      const request = route.request(), path = new URL(request.url()).pathname
      if (request.method() !== 'GET') writes.push(path)
      const json = (value: unknown, status = 200) => route.fulfill({ status, contentType: 'application/json', headers: { 'Cache-Control': 'no-store' }, body: JSON.stringify(value) })
      const proposal = () => ({ proposal_id: proposalId, client_request_id: id, digest: 'a'.repeat(64), model: 'image-fixture', input, references: [], status: accepted ? 'accepted' : 'pending', job_id: accepted ? id : null, created_at: stamp, expires_at: expiry, finished_at: accepted ? stamp : null })
      if (path === '/auth/session') return json({ authenticated: true, login_available: true, tenant_id: id, customer_id: id, subject: 'merchant', csrf_token: 'c'.repeat(43), expires_at: new Date(Date.now() + 3600000).toISOString() })
      if (path === '/commerce/access') return json({ role: 'catalog_manager' })
      if (path === '/agent/sessions') return json({ sessions: [{ session_id: id, status: 'active', title: '准备耳机商品主图', created_at: stamp, updated_at: stamp, last_activity_at: stamp, version: 1 }], has_more: false, next_cursor: null })
      if (path === `/agent/sessions/${id}/turns`) return json({ turns: [], has_more: false, next_cursor: null })
      if (path === `/agent/sessions/${id}/runs`) return json({ runs: [{ session_id: id, run_id: id, trace_id: id, client_request_id: id, status: 'failed', started_at: stamp, completed_at: stamp, model_step_count: 2, tool_call_count: 1, failure_category: 'MODEL_PROVIDER_FAILED' }], has_more: false, next_offset: null })
      if (path === `/commerce/agent-runs/${id}/steps`) return json({ version: 1, run_id: id, run_status: 'failed', access_role: 'catalog_manager', items: [
        { sequence: 1, model_step: 1, kind: 'model', tool_name: null, status: 'succeeded', started_at: stamp, completed_at: stamp, duration_ms: 520, error: null, display: { input: [{ key: 'user_message', value: '为耳机制作白底商品主图', currency: null }], output: [{ fields: [{ key: 'response_type', value: 'tool_request', currency: null }] }], presentation: null, proposal: null, truncated: false } },
        { sequence: 2, model_step: 1, kind: 'tool', tool_name: 'propose_image_task', status: 'succeeded', started_at: stamp, completed_at: stamp, duration_ms: 35, error: null, display: { input: [{ key: 'prompt', value: input.prompt, currency: null }, { key: 'size', value: '1024x1024', currency: null }], output: [{ fields: [{ key: 'requires_explicit_confirmation', value: true, currency: null }] }], presentation: null, proposal: { kind: 'image', proposal_id: proposalId }, truncated: false } },
        { sequence: 3, model_step: 2, kind: 'model', tool_name: null, status: 'failed', started_at: stamp, completed_at: stamp, duration_ms: 2000, error: 'unavailable', display: { input: [], output: [], presentation: null, proposal: null, truncated: false } },
      ], has_more: false, next_after: null })
      if (path === `/commerce/agent-runs/${id}/proposals`) return json({ version: 1, run_id: id, access_role: 'catalog_manager', items: [{ kind: 'image', proposal_id: proposalId, status: accepted ? 'accepted' : 'pending', created_at: stamp, expires_at: expiry }], has_more: false, next_cursor: null })
      if (path === '/commerce/image-proposals') { listReads++; return json({ items: [proposal()] }) }
      if (path === `/commerce/image-proposals/${proposalId}`) return json(proposal())
      if (path === `/commerce/image-proposals/${proposalId}/confirm`) { expect(request.postDataJSON()).toEqual({ digest: 'a'.repeat(64) }); accepted = true; return json(proposal()) }
      if (path === `/commerce/image-jobs/${id}`) return json({ job_id: id, client_request_id: id, model: 'image-fixture', input, status: 'queued', created_at: stamp, started_at: null, finished_at: null, output_asset_id: null, usage: null, provider_request_id: null, error_code: null, replayed: false })
      if (path.startsWith('/health/')) return json({ status: 'ok' })
      return json({ items: [], has_more: false, next_cursor: null })
    })
    await page.goto(`${origin}/app#agent`)
    if (viewport.width < 768) await page.getByRole('button', { name: '会话列表', exact: true }).click()
    await page.getByRole('button', { name: `打开会话 ${id}` }).click()
    await page.getByRole('textbox', { name: '消息', exact: true }).fill('继续核对耳机主图')
    await expect(page.getByRole('button', { name: '运行详情', exact: true })).toHaveCount(0)
    await page.getByRole('button', { name: '待确认操作', exact: true }).click()
    await page.getByRole('button', { name: '图片任务提案', exact: true }).click()
    const imageProposal = page.getByRole('region', { name: 'Agent 图片任务提案', exact: true })
    await expect(imageProposal.getByText(input.prompt, { exact: true })).toBeVisible()
    await mkdir(resolve('../docs/reviews/phase25/screenshots'), { recursive: true })
    expect(writes).toEqual([])
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
    expect(listReads).toBeGreaterThanOrEqual(1)
    const openedReads = listReads
    await page.screenshot({ path: resolve(`../docs/reviews/phase25/screenshots/exact-image-proposal-${viewport.width}.png`), fullPage: true })
    await page.getByRole('button', { name: '确认并提交图片任务' }).click()
    await expect(page.getByText('图片任务排队中', { exact: true })).toBeVisible()
    await page.getByRole('button', { name: '刷新图片提案', exact: true }).click()
    await expect(page.getByText('已提交任务', { exact: true })).toBeVisible()
    expect(listReads).toBeGreaterThan(openedReads); expect(writes).toHaveLength(1)
    await page.getByRole('button', { name: '关闭待确认操作', exact: true }).click()
    await expect(page.getByRole('textbox', { name: '消息', exact: true })).toHaveValue('继续核对耳机主图')
    await expect(page.getByRole('form', { name: '发送消息' })).toBeInViewport({ ratio: 1 })
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
    await page.getByRole('button', { name: '待确认操作', exact: true }).click()
    await expect(imageProposal.getByText('已提交任务', { exact: true })).toBeVisible()
    expect(listReads).toBeGreaterThan(openedReads)
    await page.keyboard.press('Escape')
    await expect(page.getByRole('button', { name: '待确认操作', exact: true })).toBeFocused()
    expect(errors).toEqual([])
  })
}


for (const viewport of [{ width: 1440, height: 900 }, { width: 976, height: 644 }, { width: 390, height: 844 }]) {
  test(`customer conversation results restore and fill follow-up without sending ${viewport.width}`, async ({ page }) => {
    await page.setViewportSize(viewport)
    const id = '10000000-0000-4000-8000-000000000001', stamp = new Date().toISOString()
    const writes: string[] = [], errors: string[] = []
    page.on('pageerror', e => errors.push(e.message))
    const empty = { input: [], output: [], presentation: null, proposal: null, truncated: false }
    const presentation = { version: 1, blocks: [{ kind: 'order_detail', data: { order_no: 'ORDER-259', status: 'paid', created_at: stamp, currency: 'CNY', total_amount_minor: 25900, items: [{ line_no: 1, sku_snapshot: 'EARPHONE', product_name_snapshot: '无线降噪耳机', quantity: 1, unit_price_minor: 25900 }], items_has_more: false } }], truncated: false }
    await page.route(/^https?:\/\/[^/]+\/(auth|commerce|storefront|agent|health)\//, async route => {
      const request = route.request(), path = new URL(request.url()).pathname
      if (request.method() !== 'GET') writes.push(path)
      const json = (value: unknown, status = 200) => route.fulfill({ status, contentType: 'application/json', headers: { 'Cache-Control': 'no-store' }, body: JSON.stringify(value) })
      if (path === '/auth/session') return json({ authenticated: true, login_available: true, tenant_id: id, customer_id: id, subject: 'customer', csrf_token: 'c'.repeat(43), expires_at: new Date(Date.now() + 3600000).toISOString() })
      if (path === '/commerce/access') return json({ role: null })
      if (path === '/agent/sessions') return json({ sessions: [{ session_id: id, status: 'active', title: '核对耳机订单', created_at: stamp, updated_at: stamp, last_activity_at: stamp, version: 1 }], has_more: false, next_cursor: null })
      if (path === `/agent/sessions/${id}/turns`) return json({ turns: [{ run_id: id, completed_at: stamp, messages: [{ role: 'user', content: '核对耳机订单成交价格' }, { role: 'assistant', content: '已查询订单，请核对成交总额。' }], presentation }], has_more: false, next_cursor: null })
      if (path === `/agent/sessions/${id}/runs`) return json({ runs: [{ session_id: id, run_id: id, trace_id: id, client_request_id: id, status: 'succeeded', started_at: stamp, completed_at: stamp, model_step_count: 2, tool_call_count: 1, failure_category: null }], has_more: false, next_offset: null })
      if (path === `/commerce/agent-runs/${id}/steps`) return json({ version: 1, run_id: id, run_status: 'succeeded', access_role: null, items: [
        { sequence: 1, model_step: 1, kind: 'model', tool_name: null, status: 'succeeded', started_at: stamp, completed_at: stamp, duration_ms: 500, error: null, display: { ...empty, input: [{ key: 'user_message', value: '核对耳机订单成交价格', currency: null }] } },
        { sequence: 2, model_step: 1, kind: 'tool', tool_name: 'get_order', status: 'succeeded', started_at: stamp, completed_at: stamp, duration_ms: 30, error: null, display: { ...empty, input: [{ key: 'order_no', value: 'ORDER-259', currency: null }], presentation } },
      ], has_more: false, next_after: null })
      if (path.endsWith('/proposals')) return json({ version: 1, run_id: id, access_role: null, items: [], has_more: false, next_cursor: null })
      if (path.startsWith('/health/')) return json({ status: 'ok' })
      return json({ items: [], has_more: false, next_cursor: null })
    })
    await page.goto(`${origin}/app#agent`)
    const selectRun = async () => {
      if (viewport.width < 768) await page.getByRole('button', { name: '会话列表', exact: true }).click()
      await page.getByRole('button', { name: `打开会话 ${id}` }).click()
      await expect(page.getByRole('button', { name: '运行详情', exact: true })).toHaveCount(0)
      await expect(page.getByRole('region', { name: '订单详情结果', exact: true })).toBeVisible()
    }
    await selectRun()
    const result = page.getByRole('region', { name: '订单详情结果', exact: true })
    await expect(result.getByText('成交总额', { exact: false })).toBeVisible()
    await expect(result.getByText(/259.00/).first()).toBeVisible()
    await mkdir(resolve('../docs/reviews/phase26/screenshots'), { recursive: true })
    await result.scrollIntoViewIfNeeded()
    await page.screenshot({ path: resolve(`../docs/reviews/phase26/screenshots/customer-steps-${viewport.width}.png`), fullPage: true })
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
    await page.reload()
    await selectRun()
    await result.getByRole('button', { name: '查询物流' }).click()
    await expect(page.getByRole('textbox', { name: '消息', exact: true })).toHaveValue(/ORDER-259/)
    await expect(page.getByRole('form', { name: '发送消息' })).toBeInViewport({ ratio: 1 })
    expect(writes).toEqual([]); expect(errors).toEqual([])
  })
}
