const messages: Readonly<Record<number, string>> = {
  401: '认证失败，请检查服务端演示配置。',
  403: '当前身份无权执行此操作。',
  404: '资源不可见或不存在。',
  409: '会话忙碌或请求冲突，请稍后重试原请求。',
  422: '请求参数不符合要求，请检查输入。',
  429: '请求频率、并发数或用量达到限额，请稍后重试。',
  502: '模型服务暂时不可用，请稍后重试原请求。',
  503: '服务依赖暂时不可用，请稍后重试原请求。',
  504: '执行超时，请稍后重试原请求。',
}

// An upstream/proxy status alone does not establish that this site's identity expired.
export const trustedAuthenticationFailure = (status: number, code: unknown): boolean => status === 401 && typeof code === 'string' && ['AUTHENTICATION_REQUIRED', 'SESSION_EXPIRED', 'INVALID_LOGIN', 'ASSET_AUTHENTICATION_REQUIRED'].includes(code)

export async function readBoundedErrorCode(response: Response, signal: AbortSignal): Promise<string | null> {
  const reader = response.body?.getReader()
  if (!reader) return null
  let raw = '', size = 0
  const decoder = new TextDecoder()
  try {
    for (;;) {
      const { done, value } = await reader.read()
      if (signal.aborted) return null
      if (done) break
      size += value.byteLength
      if (size > 32768) { await reader.cancel(); return null }
      raw += decoder.decode(value, { stream: true })
    }
    const value: unknown = JSON.parse(raw + decoder.decode())
    if (!value || typeof value !== 'object' || !('error' in value) || !value.error || typeof value.error !== 'object' || !('code' in value.error)) return null
    return typeof value.error.code === 'string' ? value.error.code : null
  } catch { return null } finally { reader.releaseLock() }
}

export class ApiError extends Error {
  readonly status: number
  constructor(status = 0, kind: 'request' | 'timeout' | 'invalid' = 'request') {
    super(kind === 'timeout' ? '请求超时，请稍后重试原请求。'
      : kind === 'invalid' ? '服务响应格式异常，请稍后重试。'
      : messages[status] ?? '请求未能完成，请检查连接后重试原请求。')
    this.name = 'ApiError'
    this.status = status
  }
}

export function safeError(error: unknown): string {
  return error instanceof ApiError ? error.message : new ApiError().message
}
