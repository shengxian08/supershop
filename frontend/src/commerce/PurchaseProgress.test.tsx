import { render, screen, fireEvent } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import { PurchaseProgress } from './PurchaseProgress'
import { orderFixture } from './purchasingFixtures'

const activity = { requestId: '90000000-0000-4000-8000-000000000001', phase: 'created' as const, orderId: orderFixture.order_id }

it.each(['pending_payment', 'paid'] as const)('shows cancellation verification for a %s order with an accepted cancellation', status => {
  render(<PurchaseProgress activity={activity} order={{ ...orderFixture, status, cancellation_requested: true }} readError="" />)
  expect(screen.queryByRole('heading', { name: '购买成功' })).not.toBeInTheDocument()
  expect(screen.getByRole('heading', { name: '订单取消核实中' })).toBeVisible()
})

it.each(['requested', 'rejected', 'withdrawn'] as const)('reflects %s aftersale state instead of treating every paid order as a completed purchase', status => {
  render(<PurchaseProgress activity={activity}
    order={{ ...orderFixture, status: 'paid', aftersale: { case_id: orderFixture.order_id, status, version: 1, created_at: orderFixture.created_at } }} readError="" />)
  expect(screen.getByRole('heading', { name: status === 'requested' ? '订单售后处理中' : '购买成功' })).toBeVisible()
})

it('shows purchase success only after the server confirms payment, never for an unpaid order', () => {
  const { rerender } = render(<PurchaseProgress activity={activity} order={{ ...orderFixture, status: 'pending_payment' }} readError="" />)
  expect(screen.getByRole('heading', { name: '订单已创建，正在确认付款' })).toBeVisible()
  expect(screen.queryByText('购买成功')).not.toBeInTheDocument()
  rerender(<PurchaseProgress activity={activity} order={{ ...orderFixture, status: 'paid' }} readError="" />)
  expect(screen.getByRole('heading', { name: '购买成功' })).toBeVisible()
  expect(screen.getByText(`订单号：${orderFixture.order_no}`)).toBeVisible()
})

it('lets an uncertain purchase recheck the original request without starting another purchase', () => {
  const resume = vi.fn()
  render(<PurchaseProgress activity={{ ...activity, phase: 'unknown', orderId: undefined }} order={null} readError="" onResume={resume} />)
  expect(screen.getByRole('heading', { name: '购买结果待确认' })).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: '继续核对购买结果' }))
  expect(resume).toHaveBeenCalledOnce()
  expect(screen.queryByRole('button', { name: '一键购买' })).not.toBeInTheDocument()
})

it('shows a failure and a route back to the assistant instead of a permanent spinner', () => {
  const assistant = vi.fn()
  render(<PurchaseProgress activity={{ ...activity, phase: 'failed', orderId: undefined }} order={null} readError="" onAssistant={assistant} />)
  expect(screen.getByRole('heading', { name: '购买未完成' })).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: '查看助手记录' }))
  expect(assistant).toHaveBeenCalledOnce()
})

it('shows an order-read failure without claiming payment succeeded and only refreshes on request', () => {
  const refresh = vi.fn(), view = vi.fn()
  render(<PurchaseProgress activity={activity} order={{ ...orderFixture, status: 'pending_payment' }} readError="暂时无法读取" onRefresh={refresh} onViewOrder={view} />)
  expect(screen.getByRole('heading', { name: '订单状态待核实' })).toBeVisible()
  expect(screen.queryByText('购买成功')).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '重新读取本次订单' }))
  expect(refresh).toHaveBeenCalledOnce()
  fireEvent.click(screen.getByRole('button', { name: '查看本次订单' }))
  expect(view).toHaveBeenCalledOnce()
})

it('ignores a different paid order when presenting purchase progress', () => {
  render(<PurchaseProgress activity={activity} order={{ ...orderFixture, order_id: 'another-order', status: 'paid' }} readError="" />)
  expect(screen.queryByText('购买成功')).not.toBeInTheDocument()
  expect(screen.getByRole('heading', { name: '订单已创建' })).toBeVisible()
  expect(screen.queryByText(`订单号：${orderFixture.order_no}`)).not.toBeInTheDocument()
})

it.each(['failed', 'needs_input'] as const)('keeps %s progress neutral when free text claims payment success without an order', phase => {
  render(<PurchaseProgress activity={{ requestId: 'unverified', phase, detail: '付款成功，购买已完成。' }} order={null} readError="" />)
  expect(screen.queryByText(/付款成功/)).not.toBeInTheDocument()
  expect(screen.getByText('请返回助手查看原因，核对后再继续。')).toBeVisible()
})
