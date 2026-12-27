import { useState } from 'react'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it, vi } from 'vitest'
import { CommerceError, createCommerceApi } from './api'
import { createPurchasingApi } from './purchasingApi'
import { Purchasing, usePurchasing } from './Purchasing'
import { createFulfillmentApi } from './fulfillmentApi'
import { detailFixture, fulfillmentFixture, receivedFixture } from './fulfillmentFixtures'

it('retains a second-page unknown receipt across refresh, navigation and card remount with the original identity', async () => {
  const user = userEvent.setup(), target = { ...detailFixture.order, status: 'shipped' as const }
  const firstPage = Array.from({ length: 20 }, (_, index) => ({ ...detailFixture.order, order_id: `30000000-0000-4000-8000-${String(index + 1).padStart(12, '0')}`, order_no: `PAGE1-${index + 1}` }))
  const purchasing = { ...createPurchasingApi(createCommerceApi()), cart: vi.fn().mockResolvedValue({ version: 1, items: [], total_amount_minor: 0, currency: null, quote_digest: 'a'.repeat(64) }),
    orders: vi.fn(async (cursor?: string | null) => cursor ? { items: [target], has_more: false, next_cursor: null } : { items: firstPage, has_more: true, next_cursor: firstPage.at(-1)!.order_id }), order: vi.fn().mockResolvedValue({ ...target, status: 'delivered' }) }
  let received = false
  const fulfillment = { ...createFulfillmentApi(createCommerceApi()), get: vi.fn(async () => received ? receivedFixture : fulfillmentFixture), receive: vi.fn().mockRejectedValueOnce(new CommerceError()).mockImplementation(async () => { received = true; return receivedFixture }) }
  function Harness() {
    const model = usePurchasing(purchasing), [active, setActive] = useState(true)
    return <><button onClick={() => setActive(v => !v)}>切换导航</button><div hidden={!active}><Purchasing model={model} active={active} fulfillments={fulfillment} /></div></>
  }
  render(<Harness />)
  await user.click(await screen.findByRole('button', { name: '加载更多订单' }))
  let panel = await screen.findByRole('region', { name: `订单物流 ${target.order_no}` })
  await user.click(within(panel).getByRole('button', { name: '物流与收货' }))
  let logistics = screen.getByRole('dialog', { name: '物流与收货' })
  expect(panel).not.toContainElement(logistics)
  await user.click(await within(logistics).findByRole('button', { name: '确认收货' }))
  const confirmation = await screen.findByRole('dialog', { name: '确认收货' })
  expect(confirmation).toBe(logistics)
  await user.click(within(confirmation).getByRole('button', { name: '我已收到全部商品，确认收货' }))
  await within(confirmation).findByRole('button', { name: '恢复并重试原收货请求' })
  await user.click(within(confirmation).getByRole('button', { name: '暂不确认' }))
  logistics = screen.getByRole('dialog', { name: '物流与收货' })
  await within(logistics).findByRole('button', { name: '恢复并重试原收货请求' })
  expect(within(logistics).getByRole('button', { name: '关闭物流与收货' })).toBeDisabled()
  const original = fulfillment.receive.mock.calls[0].slice(0, 2)
  await user.click(screen.getByRole('button', { name: '刷新订单' }))
  await waitFor(() => expect(screen.queryByRole('region', { name: `订单物流 ${target.order_no}` })).not.toBeInTheDocument())
  const unload = new Event('beforeunload', { cancelable: true }); fireEvent(window, unload)
  expect(unload.defaultPrevented).toBe(true)
  await user.click(screen.getByRole('button', { name: '切换导航' })); await user.click(screen.getByRole('button', { name: '切换导航' }))
  await user.click(await screen.findByRole('button', { name: '加载更多订单' }))
  panel = await screen.findByRole('region', { name: `订单物流 ${target.order_no}` })
  await user.click(within(panel).getByRole('button', { name: '物流与收货' }))
  logistics = screen.getByRole('dialog', { name: '物流与收货' })
  await user.click(await within(logistics).findByRole('button', { name: '恢复并重试原收货请求' }))
  await within(logistics).findByText('顾客已确认收货')
  await waitFor(() => expect(purchasing.order).toHaveBeenCalledWith(target.order_id))
  expect(within(logistics).getByRole('status')).toHaveTextContent('确认收货成功')
  expect(fulfillment.receive).toHaveBeenCalledTimes(2)
  expect(fulfillment.receive.mock.calls[1].slice(0, 2)).toEqual(original)
  const settledUnload = new Event('beforeunload', { cancelable: true }); fireEvent(window, settledUnload)
  expect(settledUnload.defaultPrevented).toBe(false)
})
