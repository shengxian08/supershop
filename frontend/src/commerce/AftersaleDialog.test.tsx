import { StrictMode } from 'react'
import { fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { AftersaleDialog } from './AftersaleDialog'

afterEach(() => { document.body.style.overflow = '' })

it('keeps the underlying order locked while the child closes and restores the original overflow after both close', () => {
  document.body.style.overflow = 'auto'
  const close = vi.fn()
  const view = render(<StrictMode><AftersaleDialog key="order" open busy={false} heading="订单详情" onClose={close}>订单</AftersaleDialog><AftersaleDialog key="case" open busy={false} onClose={close}>售后</AftersaleDialog></StrictMode>)
  expect(document.body.style.overflow).toBe('hidden')
  view.rerender(<StrictMode><AftersaleDialog key="order" open busy={false} heading="订单详情" onClose={close}>订单</AftersaleDialog></StrictMode>)
  expect(document.body.style.overflow).toBe('hidden')
  view.unmount()
  expect(document.body.style.overflow).toBe('auto')
})

it('restores scroll locking correctly even when the underlying dialog unmounts before its child', () => {
  document.body.style.overflow = 'auto'
  const close = vi.fn()
  const view = render(<><AftersaleDialog key="order" open busy={false} heading="订单详情" onClose={close}>订单</AftersaleDialog><AftersaleDialog key="case" open busy={false} onClose={close}>售后</AftersaleDialog></>)
  view.rerender(<AftersaleDialog key="case" open busy={false} onClose={close}>售后</AftersaleDialog>)
  expect(document.body.style.overflow).toBe('hidden')
  view.unmount()
  expect(document.body.style.overflow).toBe('auto')
})

it('handles a child cancel event once without closing its portal ancestor dialog', () => {
  const orderClose = vi.fn(), caseClose = vi.fn()
  render(<AftersaleDialog open busy={false} heading="订单详情" onClose={orderClose}><AftersaleDialog open busy={false} onClose={caseClose}>售后</AftersaleDialog></AftersaleDialog>)
  fireEvent(screen.getByRole('dialog', { name: '售后详情' }), new Event('cancel', { bubbles: true, cancelable: true }))
  expect(caseClose).toHaveBeenCalledOnce()
  expect(orderClose).not.toHaveBeenCalled()
})
