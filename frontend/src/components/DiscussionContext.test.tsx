import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it, vi } from 'vitest'
import { DiscussionContext } from './DiscussionContext'
import { UiContextProvider, usePageContext, useUiContext } from '../context/UiContext'
import type { UiEntity } from '../api/interaction'

const products: UiEntity[] = Array.from({ length: 15 }, (_, index) => ({
  kind: 'product', id: `10000000-0000-4000-8000-${String(index + 1).padStart(12, '0')}`, label: `办公商品${index + 1}`,
}))
function Harness({ selected = [], previews = [] }: { selected?: UiEntity[]; previews?: import('../context/UiContext').DiscussionPreview[] }) {
  const context = useUiContext()
  usePageContext('shop', { selection: selected, candidates: products, truncated: true, filters: { query: '办公' }, previews })
  return <><DiscussionContext /><output data-testid="snapshot">{JSON.stringify(context.snapshot() ?? null)}</output>
    <button type="button" onClick={() => context.activate('agent')}>进入助手</button>
    <button type="button" onClick={() => context.activate('shop')}>返回商品页</button></>
}
function mount(selected: UiEntity[] = []) {
  return render(<UiContextProvider initialPage="shop"><Harness selected={selected} /></UiContextProvider>)
}
const snapshot = () => JSON.parse(screen.getByTestId('snapshot').textContent!)

it('shows trusted item details on hover and keyboard focus without sending preview data to the agent', async () => {
  const user = userEvent.setup()
  const selected: UiEntity = { kind: 'aftersale', id: products[0].id, label: '售后 · EC-REAL' }
  render(<UiContextProvider initialPage="shop"><Harness selected={[selected]} previews={[{ kind: selected.kind, id: selected.id, products: [{ product_id: products[1].id, name: '青岚降噪耳机', sku: 'QL-ANC-01', quantity: 2, images: [] }], amount_minor: 65800, currency: 'CNY', amount_label: '售后金额' }]} /></UiContextProvider>)
  const trigger = screen.getByText('售后 · EC-REAL')
  await user.hover(trigger)
  const tooltip = await screen.findByRole('tooltip')
  expect(tooltip).toHaveTextContent('青岚降噪耳机')
  expect(tooltip).toHaveTextContent('QL-ANC-01')
  expect(tooltip).toHaveTextContent('数量 × 2')
  expect(tooltip).toHaveTextContent('658.00')
  expect(snapshot()).not.toHaveProperty('previews')
  await user.unhover(trigger)
  await waitFor(() => expect(screen.queryByRole('tooltip')).not.toBeInTheDocument())
  trigger.focus()
  expect(await screen.findByRole('tooltip')).toHaveTextContent('青岚降噪耳机')
  fireEvent.keyDown(trigger, { key: 'Escape' })
  expect(screen.queryByRole('tooltip')).not.toBeInTheDocument()
})

it('does not display or attach automatic page references when nothing is selected', () => {
  mount()
  expect(screen.queryByRole('region', { name: '当前讨论对象' })).not.toBeInTheDocument()
  expect(screen.queryByText(/页面参考/)).not.toBeInTheDocument()
  expect(snapshot()).toBeNull()
})

it('keeps explicit choices and individual cancellation without attaching the page list or filters', async () => {
  const user = userEvent.setup()
  mount([products[1], products[4]])
  expect(screen.getByText('已选 2 项')).toBeVisible()
  expect(snapshot()).toMatchObject({ selection: [products[1], products[4]], candidates: [], filters: {}, truncated: false })
  await user.click(screen.getByRole('button', { name: '取消选择办公商品2' }))
  expect(snapshot().selection).toEqual([products[4]])
  await user.click(screen.getByRole('button', { name: '取消选择办公商品5' }))
  expect(snapshot()).toBeNull()
  expect(screen.queryByRole('region', { name: '当前讨论对象' })).not.toBeInTheDocument()
})

it('keeps cancelled choices cancelled across navigation and accepts a new explicit choice', async () => {
  const user = userEvent.setup()
  const view = mount([products[1], products[4]])
  await user.click(screen.getByRole('button', { name: '进入助手' }))
  await user.click(screen.getByRole('button', { name: '取消选择办公商品2' }))
  await user.click(screen.getByRole('button', { name: '返回商品页' }))
  expect(snapshot().selection).toEqual([products[4]])
  view.rerender(<UiContextProvider initialPage="shop"><Harness selected={[products[8]]} /></UiContextProvider>)
  expect(snapshot().selection).toEqual([products[8]])
})

it('clears all choices without restoring automatic references when returning to the page', async () => {
  const user = userEvent.setup()
  mount([products[0]])
  await user.click(screen.getByRole('button', { name: '进入助手' }))
  await user.click(screen.getByRole('button', { name: '清除讨论对象' }))
  await user.click(screen.getByRole('button', { name: '返回商品页' }))
  expect(snapshot()).toBeNull()
  expect(screen.queryByRole('region', { name: '当前讨论对象' })).not.toBeInTheDocument()
})

it('does not submit a message when cancelling a selected object', () => {
  const submitted = vi.fn((event: React.FormEvent) => event.preventDefault())
  render(<UiContextProvider initialPage="shop"><form onSubmit={submitted}><Harness selected={[products[0]]} /></form></UiContextProvider>)
  fireEvent.click(screen.getByRole('button', { name: '取消选择办公商品1' }))
  expect(submitted).not.toHaveBeenCalled()
  expect(snapshot()).toBeNull()
})
