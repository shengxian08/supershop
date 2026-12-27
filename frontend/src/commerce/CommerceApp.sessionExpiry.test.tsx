import { afterEach, expect, it, vi } from 'vitest'
import { cleanup, render, screen } from '@testing-library/react'

const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), {
  status, headers: { 'Content-Type': 'application/json' },
})

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  window.history.replaceState(null, '', '/app')
})

it('keeps an expired demo session on the demo path and offers the demo login link', async () => {
  window.history.replaceState(null, '', '/demo/app#agent')
  vi.stubGlobal('fetch', vi.fn(async () => json({ error: { code: 'SESSION_EXPIRED' } }, 401)))
  const { CommerceApp } = await import('./CommerceApp')
  render(<CommerceApp />)
  expect(await screen.findByRole('alert')).toHaveTextContent('登录已失效，请重新登录。')
  expect(screen.getByRole('link', { name: '重新登录' })).toHaveAttribute('href', '/demo')
  expect(window.location.pathname).toBe('/demo/app')
  expect(screen.queryByRole('button', { name: '安全登录' })).not.toBeInTheDocument()
})

it('offers demo login for an anonymous demo browser', async () => {
  window.history.replaceState(null, '', '/demo/app')
  vi.stubGlobal('fetch', vi.fn(async () => json({ authenticated: false, login_available: true })))
  const { CommerceApp } = await import('./CommerceApp')
  render(<CommerceApp />)
  expect(await screen.findByRole('link', { name: '重新登录' })).toHaveAttribute('href', '/demo')
  expect(window.location.pathname).toBe('/demo/app')
})

it('preserves the production authentication form after production session expiry', async () => {
  window.history.replaceState(null, '', '/app')
  vi.stubGlobal('fetch', vi.fn(async () => json({ error: { code: 'SESSION_EXPIRED' } }, 401)))
  const { CommerceApp } = await import('./CommerceApp')
  render(<CommerceApp />)
  expect(await screen.findByRole('alert')).toHaveTextContent('登录已过期，请重新登录。')
  expect(screen.getByRole('button', { name: '安全登录' }).closest('form')).toHaveAttribute('action', '/auth/login')
  expect(screen.queryByRole('link', { name: '重新登录' })).not.toBeInTheDocument()
  expect(window.location.pathname).toBe('/app')
})
