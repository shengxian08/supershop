import { uuid } from '../api/contracts'
import { trustedAuthenticationFailure } from '../api/errors'
import { parseProductSpecifications } from '../api/productSpecifications'
import type { ProductSpecifications } from '../api/productSpecifications'

export type Role = 'catalog_manager' | 'catalog_editor' | null
export type Operation = 'create' | 'update' | 'publish' | 'unpublish' | 'archive'
export type ProductCategory = 'digital' | 'home' | 'daily' | 'other'
export interface BrowseInput { query?: string; category?: ProductCategory | null; cursor?: string | null }
export interface ProductImage { asset_id: string; alt: string }
export interface ImageJobInput {
  prompt: string; operation: 'generate' | 'edit'; input_asset_ids: string[]
  size: '1024x1024' | '1536x1024' | '1024x1536'; quality: 'low' | 'medium' | 'high'
  output_format: 'png' | 'jpeg' | 'webp'; background: 'opaque' | 'transparent' | 'auto'
}
export interface ImageJob {
  job_id: string; client_request_id: string; model: string; input: ImageJobInput
  status: 'queued' | 'running' | 'succeeded' | 'failed' | 'cancelled' | 'interrupted'
  created_at: string; started_at: string | null; finished_at: string | null
  output_asset_id: string | null; error_code: string | null; provider_request_id: string | null
  usage: { input_tokens: number; output_tokens: number; total_tokens: number | null } | null; replayed: boolean
}
export interface ImageJobSubmission { client_request_id: string; input: ImageJobInput }
export interface ImageProposal {
  proposal_id: string; client_request_id: string; digest: string; model: string; input: ImageJobInput
  references: { asset_id: string; sha256: string; media_type: 'image/png' | 'image/jpeg' | 'image/webp'; byte_size: number; width: number; height: number }[]
  status: 'pending' | 'accepted' | 'rejected' | 'expired' | 'stale'
  created_at: string; expires_at: string; finished_at: string | null; job_id: string | null
}
export interface ProposalContent { name: string; description: string; price_minor: number; currency: string; images: ProductImage[]; category?: ProductCategory }
export interface Proposal {
  proposal_id: string; client_request_id: string; digest: string
  input: { operation: Operation; product_id: string | null; expected_version: number | null; sku: string | null; content: ProposalContent | null }
  before: Product | null; published_before: ProposalContent | null; result: Product | null
  status: 'pending' | 'applied' | 'rejected' | 'expired' | 'stale'
  created_at: string; expires_at: string; finished_at: string | null
}
export interface PublishedProduct { product_id: string; sku: string; name: string; price_minor: number; currency: string; category: ProductCategory; images: ProductImage[]; specifications?: ProductSpecifications | null }
export interface Product extends PublishedProduct {
  description: string; status: 'active' | 'draft' | 'archived'; version: number
  draft_revision: number; published_revision: number | null; has_unpublished_changes: boolean
  created_at: string; updated_at: string; archived_at: string | null
}
export interface Page<T> { items: T[]; has_more: boolean; next_cursor: string | null }
export interface Audit { event_id: string; product_id: string; operation: Operation; actor_subject: string
  client_request_id: string; trace_id: string; version: number; before: Product | null; after: Product; occurred_at: string }
export interface SignedIn { authenticated: true; login_available: true; tenant_id: string; customer_id: string
  subject: string; expires_at: string; csrf_token: string }
export type Session = SignedIn | { authenticated: false; login_available: boolean }
export interface Mutation { product: Product; operation: Operation; client_request_id: string; replayed: boolean }
export interface ProductRemoval { product_id: string; client_request_id: string; version: number; deleted: true; replayed: boolean }

const messages: Record<string, string> = {
  ADDRESS_FORBIDDEN: '当前身份无法访问地址簿。', ADDRESS_NOT_FOUND: '地址或操作回执不存在，或当前身份不可访问。',
  ADDRESS_BOOK_CHANGED: '地址簿已在其他页面更新，请刷新后核对再保存。', ADDRESS_REQUEST_CONFLICT: '原地址请求标识与内容冲突，请核对已保存的地址。',
  ADDRESS_CAPACITY: '最多保存 20 条常用地址，请先删除不再使用的地址。', ADDRESS_STORAGE_UNAVAILABLE: '暂时无法确认地址操作结果，请重试原请求。',
  BILL_REVIEW_CONFLICT: '处理记录已变化或原请求内容冲突，请刷新详情后核对。', BILL_REVIEW_INVALID: '当前处理状态不支持该操作，请刷新详情。',
  BILL_REVIEW_CAPACITY: '差异处理记录已达到上限，可继续查看历史。', BILL_REVIEW_STORAGE_UNAVAILABLE: '处理记录暂时无法确认，请查询并恢复原请求。',
  BILL_UNAVAILABLE: '交易账单渠道暂不可用，请稍后恢复原请求。', BILL_NOT_READY: '渠道账单尚未生成，请稍后重试。',
  BILL_VERIFICATION_FAILED: '交易账单认证或完整性校验未通过。', BILL_FORMAT_UNSUPPORTED: '暂不支持该渠道账单格式。',
  BILL_TOO_LARGE: '账单或本地记录超过单次处理上限。', BILL_SCOPE_CONFLICT: '账单账户归属存在冲突，请由管理员核实配置。',
  BILL_STORAGE_UNAVAILABLE: '对账存储暂不可用，请恢复原请求。', BILL_CONFLICT: '已有对账进行中、处于冷却期或原请求内容冲突，请核对历史记录。',
  BILL_CAPACITY: '对账记录已达到限额。', BILL_INVALID: '对账日期或原因不符合规则。',
  AUTHENTICATION_REQUIRED: '登录已过期，请重新登录。', SESSION_EXPIRED: '登录已过期，请重新登录。', INVALID_LOGIN: '登录验证未通过，请重新登录。', ASSET_AUTHENTICATION_REQUIRED: '登录已过期，请重新登录。', IDENTITY_CONFLICT: '当前账号的身份授权已失效，请重新登录。',
  REFUND_UNAVAILABLE: '退款渠道暂不可用，请保留原请求并稍后核实。',
  REFUND_VERIFICATION_FAILED: '退款结果校验未通过，请核实原退款记录。',
  REFUND_REVIEW_REQUIRED: '退款条件需要人工核实，请刷新售后详情。',
  REFUND_STORAGE_UNAVAILABLE: '退款存储暂不可用，请稍后恢复原请求。',
  PAYMENT_UNAVAILABLE: '微信支付暂时不可用，请稍后查询原支付结果。',
  PAYMENT_NOT_FOUND: '尚未发起支付，或当前身份不可访问该支付记录。',
  PAYMENT_CONFLICT: '支付请求已存在或订单状态已变化，请恢复原支付记录。',
  PAYMENT_INVALID: '支付请求不符合规则，请刷新订单后核对。',
  PAYMENT_AMOUNT_UNSUPPORTED: '微信支付仅支持有效的人民币金额，请联系商家。',
  PAYMENT_VERIFICATION_FAILED: '支付结果校验未通过，请联系商家核实。',
  PAYMENT_REVIEW_REQUIRED: '支付结果需要人工核实，请联系商家并提供订单号。',
  PAYMENT_STORAGE_UNAVAILABLE: '支付存储暂时不可用，请稍后查询原支付结果。',
  PAYMENT_IN_PROGRESS: '支付已发起，请在支付面板核实关单结果后再释放库存。',
  PURCHASE_FORBIDDEN: '当前身份没有此交易操作权限。',
  PURCHASE_NOT_FOUND: '订单或库存记录不存在，或当前身份不可访问。',
  PURCHASE_CONFLICT: '原请求标识与内容冲突，请核对已提交的记录。',
  CART_CHANGED: '购物车已变化，请刷新并重新核对。',
  CHECKOUT_CHANGED: '商品价格或状态已变化，请刷新购物车并重新核对。',
  CART_EMPTY: '购物车为空，请先添加商品。',
  PRODUCT_UNAVAILABLE: '部分商品已下架或不可购买，请刷新购物车。',
  STOCK_INSUFFICIENT: '可售库存不足，请调整数量并刷新核对。',
  STOCK_CHANGED: '库存版本已变化，请刷新库存并重新核对。',
  INVALID_PURCHASE: '交易输入不完整或不符合规则，请检查数量及收货信息。',
  PURCHASE_CAPACITY: '购物车或交易记录已达到限额，请调整后重试。',
  ORDER_STATE_CONFLICT: '订单状态已变化，请刷新订单确认。',
  PURCHASE_STORAGE_UNAVAILABLE: '交易存储暂时不可用，请稍后重试原请求。',
  PROPOSAL_NOT_FOUND: '提案不存在或当前身份不可读取。',
  PROPOSAL_CONTENT_MISMATCH: '提案内容校验不一致，请重新读取并核对。',
  PROPOSAL_REQUEST_CONFLICT: '提案请求标识已用于其他内容。',
  PROPOSAL_CAPACITY_EXCEEDED: '待确认提案或记录数量已达到限额，请先处理已有提案。',
  INVALID_PROPOSAL: '提案内容不完整或不符合业务规则。',
  IMAGE_MODEL_UNAVAILABLE: '图片模型尚未启用，请联系管理员配置模型和私有图片存储。',
  ASSET_CONFLICT: '原请求标识与内容不一致，请核对任务记录。',
  PRODUCT_VERSION_CONFLICT: '商品已被修改。请重新读取最新版本，核对后再保存。',
  INVALID_IMAGE: '图片格式或尺寸不符合要求，请选择静态 PNG、JPEG 或 WebP。',
  ASSET_FORBIDDEN: '当前账号没有图片管理权限。',
  ASSET_IN_PROGRESS: '原图片仍在处理中，请稍后重试原请求。',
  ASSET_CAPACITY_EXCEEDED: '图片处理或存储已达到限额，请稍后重试或联系管理员。',
  ASSET_NOT_FOUND: '图片不存在或当前不可访问。',
  PRODUCT_SKU_CONFLICT: '这个 SKU 已被使用，请更换后保存。',
  PRODUCT_STATE_CONFLICT: '商品状态已变化，请刷新后重试。',
  IDEMPOTENCY_CONFLICT: '请求标识与内容不一致，请重新发起操作。',
  FORBIDDEN: '当前账号没有此操作的权限。', REQUEST_FORBIDDEN: '请求校验未通过，请重新登录。',
  PRODUCT_NOT_FOUND: '商品已下架、归档或不可访问。', INVALID_CATALOG_INPUT: '请检查商品名称、描述、整数金额和币种。',
}
export class CommerceError extends Error {
  constructor(public status = 0, public code = 'unknown') {
    super(messages[code] ?? (status === 422 ? '输入格式不正确，请检查后重试。'
        : '暂时无法确认操作结果，请重试原请求。'))
  }
}
const invalid = (): never => { throw new CommerceError(0, 'invalid') }
const obj = (v: unknown): Record<string, unknown> => v !== null && typeof v === 'object' && !Array.isArray(v) ? v as Record<string, unknown> : invalid()
const str = (v: unknown, max = 200): string => typeof v === 'string' && [...v].length > 0 && [...v].length <= max ? v : invalid()
const int = (v: unknown, min = 0): number => typeof v === 'number' && Number.isSafeInteger(v) && v >= min && v <= 9e12 ? v : invalid()
const bool = (v: unknown): boolean => typeof v === 'boolean' ? v : invalid()
const date = (v: unknown): string => typeof v === 'string' && v.length <= 40 && /^\d{4}-\d{2}-\d{2}T/.test(v) && Number.isFinite(Date.parse(v)) ? v : invalid()
const oneOf = <T extends string>(v: unknown, choices: readonly T[]): T => typeof v === 'string' && choices.includes(v as T) ? v as T : invalid()
const operation = (v: unknown) => oneOf(v, ['create', 'update', 'publish', 'unpublish', 'archive'] as const)
const category = (v: unknown): ProductCategory => oneOf(v, ['digital', 'home', 'daily', 'other'] as const)
export function parseImageJobInput(value: unknown): ImageJobInput {
  const input = obj(value)
  const prompt = str(input.prompt, 4000)
  if (!prompt.trim() || prompt.includes(String.fromCharCode(0)) || /[\uD800-\uDFFF]/u.test(prompt) || !Array.isArray(input.input_asset_ids) || input.input_asset_ids.length > 4) return invalid()
  const ids = input.input_asset_ids.map(uuid), op = oneOf(input.operation, ['generate', 'edit'] as const)
  if (new Set(ids).size !== ids.length || (op === 'generate' ? ids.length !== 0 : ids.length === 0)) return invalid()
  const output_format = oneOf(input.output_format, ['png', 'jpeg', 'webp'] as const)
  const background = oneOf(input.background, ['opaque', 'transparent', 'auto'] as const)
  if (output_format === 'jpeg' && background === 'transparent') return invalid()
  return { prompt, operation: op, input_asset_ids: ids, size: oneOf(input.size, ['1024x1024', '1536x1024', '1024x1536'] as const),
      quality: oneOf(input.quality, ['low', 'medium', 'high'] as const), output_format, background }
}
export function parseImageJob(value: unknown): ImageJob {
  const v = obj(value), input = parseImageJobInput(v.input)
  const status = oneOf(v.status, ['queued', 'running', 'succeeded', 'failed', 'cancelled', 'interrupted'] as const)
  const started_at = v.started_at === null ? null : date(v.started_at), finished_at = v.finished_at === null ? null : date(v.finished_at)
  const output_asset_id = v.output_asset_id === null ? null : uuid(v.output_asset_id)
  if ((status === 'succeeded') !== (output_asset_id !== null)
    || (['queued', 'running'].includes(status)) !== (finished_at === null)
    || (status === 'queued' && started_at !== null) || (status === 'running' && started_at === null)) return invalid()
  let usage: ImageJob['usage'] = null
  if (v.usage !== null) {
    const raw = obj(v.usage), input_tokens = int(raw.input_tokens), output_tokens = int(raw.output_tokens)
    const total_tokens = raw.total_tokens === null ? null : int(raw.total_tokens)
    if (input_tokens > 1e9 || output_tokens > 1e9 || (total_tokens !== null && (total_tokens > 1e9 || total_tokens !== input_tokens + output_tokens))) return invalid()
    usage = { input_tokens, output_tokens, total_tokens }
  }
  const provider_request_id = v.provider_request_id === null ? null : str(v.provider_request_id, 512)
  if (provider_request_id !== null && (!/^[\x20-\x7E]+$/.test(provider_request_id) || !provider_request_id.trim())) return invalid()
  return { job_id: uuid(v.job_id), client_request_id: uuid(v.client_request_id), model: str(v.model, 256), status,
    input,
    created_at: date(v.created_at), started_at, finished_at, output_asset_id, usage, provider_request_id,
    error_code: v.error_code === null ? null : str(v.error_code, 64), replayed: bool(v.replayed) }
}
export function parseImageProposal(value: unknown): ImageProposal {
  const v = obj(value), input = parseImageJobInput(v.input), model = str(v.model, 256), digest = str(v.digest, 64)
  if (!/^[\x21-\x7E]+$/.test(model) || !/^[0-9a-f]{64}$/.test(digest) || !Array.isArray(v.references) || v.references.length !== input.input_asset_ids.length) return invalid()
  const references = v.references.map((value, index) => {
    const raw = obj(value), asset_id = uuid(raw.asset_id), sha256 = str(raw.sha256, 64), byte_size = int(raw.byte_size, 1)
    if (asset_id !== input.input_asset_ids[index] || !/^[0-9a-f]{64}$/.test(sha256) || byte_size > 10_485_760) return invalid()
    return { asset_id, sha256, byte_size, width: int(raw.width, 1), height: int(raw.height, 1), media_type: oneOf(raw.media_type, ['image/png', 'image/jpeg', 'image/webp'] as const) }
  })
  if (references.reduce((sum, ref) => sum + ref.byte_size, 0) > 20_971_520) return invalid()
  const status = oneOf(v.status, ['pending', 'accepted', 'rejected', 'expired', 'stale'] as const)
  const finished_at = v.finished_at === null ? null : date(v.finished_at), job_id = v.job_id === null ? null : uuid(v.job_id)
  if ((status === 'pending') !== (finished_at === null) || (status === 'accepted') !== (job_id !== null)) return invalid()
  return { proposal_id: uuid(v.proposal_id), client_request_id: uuid(v.client_request_id), digest, model, input, references,
    status, finished_at, job_id, created_at: date(v.created_at), expires_at: date(v.expires_at) }
}
export const confirmedSessionExpired = (cause: unknown) => cause instanceof CommerceError && trustedAuthenticationFailure(cause.status, cause.code)
export const confirmedAccessDenied = (cause: unknown) => confirmedSessionExpired(cause) || cause instanceof CommerceError && cause.status === 403 && ['PURCHASE_FORBIDDEN', 'FORBIDDEN', 'ASSET_FORBIDDEN', 'IDENTITY_CONFLICT'].includes(cause.code)
export function parsePublished(value: unknown, missingCategory?: ProductCategory): PublishedProduct {
  const v = obj(value), currency = str(v.currency, 3)
  if (!/^[A-Z]{3}$/.test(currency)) return invalid()
  return { product_id: uuid(v.product_id), sku: str(v.sku, 64), name: str(v.name), price_minor: int(v.price_minor), currency,
    category: category(v.category === undefined ? missingCategory : v.category), images: parseImages(v.images),
    ...('specifications' in v ? { specifications: v.specifications === null ? null : parseProductSpecifications(v.specifications, invalid) } : {}) }
}
export function parseImages(value: unknown): ProductImage[] {
  if (value === undefined) return []
  if (!Array.isArray(value) || value.length > 8) return invalid()
  const images = value.map(raw => { const image = obj(raw); return { asset_id: uuid(image.asset_id), alt: str(image.alt) } })
  if (new Set(images.map(image => image.asset_id)).size !== images.length) return invalid()
  return images
}
export const privateImageUrl = (id: string) => `/commerce/assets/${uuid(id)}/content`
export const publishedImageUrl = (product: string, id: string) => `/storefront/products/${uuid(product)}/images/${uuid(id)}`
function parseUpload(value: unknown) {
  const result = obj(value), asset = obj(result.asset)
  const width = int(asset.width, 1), height = int(asset.height, 1), byte_size = int(asset.byte_size, 1)
  if (width * height > 16_000_000 || byte_size > 16_777_216 || !/^[a-f0-9]{64}$/.test(str(asset.sha256, 64))) return invalid()
  return { asset_id: uuid(asset.asset_id), width, height, byte_size,
    media_type: oneOf(asset.media_type, ['image/png', 'image/jpeg', 'image/webp'] as const),
    source: oneOf(asset.source, ['upload', 'generated', 'edited'] as const), created_at: date(asset.created_at),
    client_request_id: uuid(result.client_request_id), replayed: bool(result.replayed) }
}
export function parseProduct(value: unknown, missingCategory?: ProductCategory): Product {
  const v = obj(value)
  return { ...parsePublished(v, missingCategory), description: str(v.description, 2000), status: oneOf(v.status, ['active', 'draft', 'archived']),
    version: int(v.version, 1), draft_revision: int(v.draft_revision, 1), published_revision: v.published_revision === null ? null : int(v.published_revision, 1),
    has_unpublished_changes: bool(v.has_unpublished_changes), created_at: date(v.created_at), updated_at: date(v.updated_at),
    archived_at: v.archived_at === null ? null : date(v.archived_at) }
}
export function parseProposal(value: unknown): Proposal {
  const v = obj(value), input = obj(v.input), op = operation(input.operation)
  const product_id = input.product_id === null ? null : uuid(input.product_id)
  const expected_version = input.expected_version === null ? null : int(input.expected_version, 1)
  const sku = input.sku === null ? null : str(input.sku, 64)
  const parseContent = (value: unknown): ProposalContent | null => {
    if (value === null) return null
    const raw = obj(value), currency = str(raw.currency, 3)
    if (!/^[A-Z]{3}$/.test(currency) || raw.images === undefined) return invalid()
    return { name: str(raw.name), description: str(raw.description, 2000), price_minor: int(raw.price_minor), currency, images: parseImages(raw.images),
      ...(raw.category === undefined || raw.category === null ? {} : { category: category(raw.category) }) }
  }
  const content = parseContent(input.content), published_before = parseContent(v.published_before)
  const before = v.before === null ? null : parseProduct(v.before, 'other'), result = v.result === null ? null : parseProduct(v.result, 'other')
  if (op === 'create' ? product_id !== null || expected_version !== null || sku === null || content === null || before !== null
    : product_id === null || expected_version === null || sku !== null || before?.product_id !== product_id || before?.version !== expected_version
      || (op === 'update' ? content === null : content !== null)) return invalid()
  const status = oneOf(v.status, ['pending', 'applied', 'rejected', 'expired', 'stale'] as const)
  const finished_at = v.finished_at === null ? null : date(v.finished_at), digest = str(v.digest, 64)
  if (!/^[a-f0-9]{64}$/.test(digest) || (status === 'pending') !== (finished_at === null) || (status === 'applied') !== (result !== null)
    || (result !== null && product_id !== null && result.product_id !== product_id)) return invalid()
  return { proposal_id: uuid(v.proposal_id), client_request_id: uuid(v.client_request_id), digest,
    input: { operation: op, product_id, expected_version, sku, content }, before, published_before, result, status,
    created_at: date(v.created_at), expires_at: date(v.expires_at), finished_at }
}
function parsePage<T>(value: unknown, parse: (value: unknown) => T): Page<T> {
  const v = obj(value)
  if (!Array.isArray(v.items) || v.items.length > 50) return invalid()
  const has_more = bool(v.has_more), next_cursor = v.next_cursor === null ? null : str(v.next_cursor, 2048)
  if (has_more !== (next_cursor !== null) || (has_more && v.items.length === 0)) return invalid()
  return { items: v.items.map(parse), has_more, next_cursor }
}
export function parseSession(value: unknown): Session {
  const v = obj(value)
  if (v.authenticated === false) return { authenticated: false, login_available: bool(v.login_available) }
  if (v.authenticated !== true || v.login_available !== true || typeof v.csrf_token !== 'string' || !/^[\w-]{43}$/.test(v.csrf_token)) return invalid()
  return { authenticated: true, login_available: true, tenant_id: uuid(v.tenant_id), customer_id: uuid(v.customer_id),
    subject: str(v.subject, 256), expires_at: date(v.expires_at), csrf_token: v.csrf_token }
}
function parseMutation(value: unknown): Mutation {
  const v = obj(value)
  return { product: parseProduct(v.product), operation: operation(v.operation), client_request_id: uuid(v.client_request_id), replayed: bool(v.replayed) }
}
function parseAudit(value: unknown): Audit {
  const v = obj(value)
  return { event_id: uuid(v.event_id), product_id: uuid(v.product_id), operation: operation(v.operation), actor_subject: str(v.actor_subject, 256),
    client_request_id: uuid(v.client_request_id), trace_id: uuid(v.trace_id), version: int(v.version, 1),
    before: v.before === null ? null : parseProduct(v.before), after: parseProduct(v.after), occurred_at: date(v.occurred_at) }
}
export function createCommerceApi({ fetcher = globalThis.fetch.bind(globalThis), csrf, signal: lifetime, onExpired }: {
  fetcher?: typeof fetch; csrf?: string; signal?: AbortSignal | (() => AbortSignal); onExpired?: () => void
} = {}) {
  async function request<T>(path: string, parse: (v: unknown) => T, signal?: AbortSignal, method = 'GET', body?: unknown, upload?: { file: File; id: string }, timeoutMs = 15000): Promise<T> {
    const timer = new AbortController()
    const timeout = setTimeout(() => timer.abort(), upload ? 75000 : timeoutMs)
    const combined = AbortSignal.any([timer.signal, ...[signal, typeof lifetime === 'function' ? lifetime() : lifetime].filter((s): s is AbortSignal => !!s)])
    try {
      const response = await fetcher(path, { method, signal: combined,
        cache: 'no-store', credentials: 'same-origin', redirect: 'error',
        headers: { Accept: 'application/json', ...(body ? { 'Content-Type': 'application/json' } : {}),
          ...(upload ? { 'Content-Type': upload.file.type, 'X-Client-Request-Id': uuid(upload.id) } : {}),
          ...(method !== 'GET' && csrf ? { 'X-CSRF-Token': csrf } : {}) },
        ...(upload ? { body: upload.file } : body ? { body: JSON.stringify(body) } : {}),
      })
      if (combined.aborted) throw new CommerceError()
      // Bound even malformed/error replies before parsing or displaying anything.
      const reader = response.body?.getReader()
      let size = 0, raw = ''
      const decoder = new TextDecoder()
      if (reader) {
        try { for (;;) {
          const { done, value } = await reader.read()
          if (done) break
          size += value.byteLength
          if (size > 2 * 1024 * 1024) { await reader.cancel(); return invalid() }
          raw += decoder.decode(value, { stream: true })
        } raw += decoder.decode() } finally { reader.releaseLock() }
      }
      if (combined.aborted) throw new CommerceError()
      if (!response.ok) {
        let code = 'unknown'
        try { const v = obj(JSON.parse(raw)); const error = obj(v.error); if (typeof error.code === 'string' && error.code in messages) code = error.code } catch { /* fixed error only */ }
        if (trustedAuthenticationFailure(response.status, code)) onExpired?.()
        throw new CommerceError(response.status, code)
      }
      if (response.status === 204) return parse(null)
      if (!response.headers.get('Content-Type')?.toLowerCase().includes('application/json')) return invalid()
      return parse(JSON.parse(raw) as unknown)
    } catch (cause) { if (cause instanceof CommerceError) throw cause; throw new CommerceError() }
    finally { clearTimeout(timeout) }
  }
  const pageQuery = (cursor?: string | null, query?: string) => {
    const p = new URLSearchParams({ limit: '20' }); if (cursor) p.set('cursor', cursor); if (query) p.set('query', query); return p.toString()
  }
  const storefrontQuery = ({ query = '', category = null, cursor = null }: BrowseInput) => {
    const params = new URLSearchParams({ query })
    if (category) params.set('category', category)
    if (cursor) params.set('cursor', cursor)
    return params.toString()
  }
  return {
    request,
    removeProduct: (id: string, body: { client_request_id: string; expected_version: number }, signal?: AbortSignal) => request(`/commerce/products/${uuid(id)}/delete`, (value): ProductRemoval => {
      const raw = obj(value), product_id = uuid(raw.product_id), client_request_id = uuid(raw.client_request_id)
      const version = int(raw.version, 1)
      if (product_id !== id || client_request_id !== body.client_request_id || raw.deleted !== true || version !== body.expected_version + 1) return invalid()
      return { product_id, client_request_id, version, deleted: true, replayed: bool(raw.replayed) }
    }, signal, 'POST', body),
    imageProposal: (id: string, signal?: AbortSignal) => request(`/commerce/image-proposals/${uuid(id)}`, parseImageProposal, signal).then(result => {
      if (result.proposal_id !== id) return invalid()
      return result
    }),
    imageProposals: (signal?: AbortSignal) => request('/commerce/image-proposals', value => {
      const v = obj(value)
      if (!Array.isArray(v.items) || v.items.length > 20) return invalid()
      const items = v.items.map(parseImageProposal)
      if (new Set(items.map(item => item.proposal_id)).size !== items.length) return invalid()
      return items
    }, signal),
    confirmImageProposal: (id: string, digest: string, signal?: AbortSignal) => request(`/commerce/image-proposals/${uuid(id)}/confirm`, parseImageProposal, signal, 'POST', { digest }).then(result => {
      if (result.proposal_id !== id || result.digest !== digest) return invalid()
      return result
    }),
    rejectImageProposal: (id: string, signal?: AbortSignal) => request(`/commerce/image-proposals/${uuid(id)}/reject`, parseImageProposal, signal, 'POST').then(result => {
      if (result.proposal_id !== id) return invalid()
      return result
    }),
    imageJob: (id: string, signal?: AbortSignal) => request(`/commerce/image-jobs/${uuid(id)}`, parseImageJob, signal).then(job => {
      if (job.job_id !== id) return invalid()
      return job
    }),
    proposal: (id: string, signal?: AbortSignal) => request(`/commerce/proposals/${uuid(id)}`, parseProposal, signal).then(result => {
      if (result.proposal_id !== id) return invalid()
      return result
    }),
    proposals: (signal?: AbortSignal) => request('/commerce/proposals', value => {
      const v = obj(value)
      if (!Array.isArray(v.items) || v.items.length > 20) return invalid()
      const items = v.items.map(parseProposal)
      if (new Set(items.map(item => item.proposal_id)).size !== items.length) return invalid()
      return items
    }, signal),
    confirmProposal: (id: string, digest: string, signal?: AbortSignal) => request(`/commerce/proposals/${uuid(id)}/confirm`, parseProposal, signal, 'POST', { digest }).then(result => {
      if (result.proposal_id !== id || result.digest !== digest) return invalid()
      return result
    }),
    rejectProposal: (id: string, signal?: AbortSignal) => request(`/commerce/proposals/${uuid(id)}/reject`, parseProposal, signal, 'POST').then(result => {
      if (result.proposal_id !== id) return invalid()
      return result
    }),
    imageJobs: (signal?: AbortSignal) => request('/commerce/image-jobs', value => {
      const v = obj(value)
      if (!Array.isArray(v.items) || v.items.length > 20) return invalid()
      const jobs = v.items.map(parseImageJob)
      if (new Set(jobs.map(job => job.job_id)).size !== jobs.length) return invalid()
      return jobs
    }, signal),
    submitImageJob: (body: ImageJobSubmission, signal?: AbortSignal) => request('/commerce/image-jobs', parseImageJob, signal, 'POST', body).then(job => {
      if (job.client_request_id !== body.client_request_id) return invalid()
      return job
    }),
    cancelImageJob: (id: string, signal?: AbortSignal) => request(`/commerce/image-jobs/${uuid(id)}/cancel`, parseImageJob, signal, 'POST').then(job => {
      if (job.job_id !== id) return invalid()
      return job
    }),
    uploadImage: (file: File, id: string, signal?: AbortSignal) => {
      if (!['image/png', 'image/jpeg', 'image/webp'].includes(file.type) || file.size <= 0 || file.size > 10_485_760) return Promise.reject(new CommerceError(422, 'INVALID_IMAGE'))
      return request('/commerce/assets/uploads', parseUpload, signal, 'POST', undefined, { file, id }).then(result => {
        if (result.client_request_id !== id) return invalid()
        return result
      })
    },
    session: (signal?: AbortSignal) => request('/auth/session', parseSession, signal),
    logout: () => request('/auth/logout', () => undefined, undefined, 'POST'),
    access: (signal?: AbortSignal) => request('/commerce/access', value => {
      const v = obj(value); return v.role === null ? null : oneOf(v.role, ['catalog_editor', 'catalog_manager'] as const)
    }, signal),
    products: (cursor?: string | null, signal?: AbortSignal) => request(`/commerce/products?${pageQuery(cursor)}`, v => parsePage(v, parseProduct), signal),
    product: (id: string, signal?: AbortSignal) => request(`/commerce/products/${uuid(id)}`, parseProduct, signal),
    audit: (id: string, cursor?: string | null, signal?: AbortSignal) => request(`/commerce/products/${uuid(id)}/audit?${pageQuery(cursor)}`, v => parsePage(v, parseAudit), signal),
    browse: (input: BrowseInput | string = {}, cursorOrSignal?: string | null | AbortSignal, signal?: AbortSignal) => {
      const options = typeof input === 'string' ? { query: input, cursor: typeof cursorOrSignal === 'string' ? cursorOrSignal : null } : input
      const control = cursorOrSignal instanceof AbortSignal ? cursorOrSignal : signal
      return request(`/storefront/products?${storefrontQuery(options)}`, v => parsePage(v, parsePublished), control)
    },
    published: (id: string, signal?: AbortSignal) => request(`/storefront/products/${uuid(id)}`, v => ({ ...parsePublished(v), description: str(obj(v).description, 2000) }), signal),
    mutate: (op: Operation, body: object, id?: string) => request(op === 'create' ? '/commerce/products' : `/commerce/products/${uuid(id)}${op === 'update' ? '' : `/${op}`}`,
      parseMutation, undefined, op === 'update' ? 'PUT' : 'POST', body),
  }
}
export type CommerceApi = ReturnType<typeof createCommerceApi>
