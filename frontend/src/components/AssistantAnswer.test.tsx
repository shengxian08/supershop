import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it } from 'vitest'
import { AssistantAnswer } from './AssistantAnswer'

it('collapses only the matching structured dispatch snapshot table and obsolete slot prompt, preserving other tables and failures', async () => {
  const user = userEvent.setup(), dispatchContext = { version: 1 as const, revision: 1, carrier: '模拟承运商', tracking_mode: 'synthetic_auto' as const, candidate_snapshot_id: '10000000-0000-4000-8000-000000000099', candidates: [{ order_id: '10000000-0000-4000-8000-000000000001', order_no: 'ORDER-1', ordinal: 1 }], has_more: false, next_cursor: null, selected_order_ids: [] }
  const content = '请提供承运商和运单号。\n\n| 订单号 | 商品 |\n|---|---|\n| ORDER-1 | 耳机 × 2 |\n\n| 订单号 | 商品 |\n|---|---|\n| OTHER-ORDER | 其他商品 × 1 |\n\n登记失败：请核对运单号。'
  render(<AssistantAnswer content={content} dispatchContext={dispatchContext} />)
  expect(screen.getByRole('cell', { name: 'ORDER-1', hidden: true })).not.toBeVisible()
  expect(screen.getByRole('cell', { name: 'OTHER-ORDER' })).toBeVisible()
  expect(screen.getByText('登记失败：请核对运单号。')).toBeVisible()
  expect(screen.getByText('请提供承运商和运单号。')).not.toBeVisible()
  await user.click(screen.getByText('查看文字明细')); expect(screen.getByRole('cell', { name: 'ORDER-1' })).toBeVisible()
  await user.click(screen.getByText('查看原任务文字说明')); expect(screen.getByText('请提供承运商和运单号。')).toBeVisible()
})

it('keeps structured result tables available without repeating them in the initial answer', async () => {
  const user = userEvent.setup()
  render(<AssistantAnswer hasCards content={'找到 1 件商品。\n\n| 商品名称 | 价格 |\n|---|---|\n| 青岚耳机 | ¥129.00 |'} />)
  expect(screen.getByText('找到 1 件商品。')).toBeVisible()
  expect(screen.getByRole('table')).not.toBeVisible()
  await user.click(screen.getByText('查看文字明细'))
  expect(screen.getByRole('cell', { name: '青岚耳机' })).toBeVisible()
})

it('puts long proposal explanations behind a disclosure while preserving all facts', async () => {
  const user = userEvent.setup()
  render(<AssistantAnswer hasProposal content={'已准备耳机价格调整方案，尚未执行。\n\n- 原价：129 元\n- 提案新价：329 元\n- 提案 ID：1234\n\n请确认后再执行。'} />)
  expect(screen.getByText('已准备耳机价格调整方案，尚未执行。')).toBeVisible()
  expect(screen.queryByText('原价：129 元')).not.toBeVisible()
  await user.click(screen.getByText('查看完整方案说明'))
  expect(screen.getByText('原价：129 元')).toBeVisible()
  expect(screen.getByText('请确认后再执行。')).toBeVisible()
})

it('renders unsafe HTML as text and blocks executable links and remote image loads', () => {
  const { container } = render(<AssistantAnswer content={'<img src=x onerror=alert(1)>\n\n[点击](javascript:alert%281%29)\n\n![商品图](https://example.com/tracker.png)'} />)
  expect(screen.getByText('<img src=x onerror=alert(1)>')).toBeVisible()
  expect(container.querySelector('img')).toBeNull()
  expect(container.querySelector('a[href^="javascript:"]')).toBeNull()
  expect(screen.getByText('商品图')).toBeVisible()
})

it('omits only the redundant demo purchase footer from the visible purchase answer', () => {
  const footer = '说明：这是 Demo 环境下的模拟订单，不会真实扣款；购物车内容未受影响。后续如需确认支付或发货状态，可随时告诉我订单号，我再为您查询。'
  render(<AssistantAnswer hasPurchase content={`订单已创建，正在确认付款。\n\n订单号 EC-TEST。\n\n${footer}`} />)
  expect(screen.getByText('订单已创建，正在确认付款。')).toBeVisible()
  expect(screen.getByText('订单号 EC-TEST。')).toBeVisible()
  expect(screen.queryByText(/购物车内容未受影响/)).not.toBeInTheDocument()
})

it.each([
  '说明：该订单为 Demo 环境的合成单商品订单，系统已安排模拟自动支付，但这不代表真实扣款；目前已查到的状态仍是待支付，支付结果以后续服务端回执为准',
  '说明：该订单为 Demo 环境的合成单商品订单，系统已安排模拟自动支付，但这不代表真实扣款；目前已查到的状态仍是“待支付”，支付结果以后续服务端回执为准。',
  '说明：该订单为 Demo 环境的合成单商品订单，系统已安排模拟自动支付，但这不代表真实扣款；目前已查到的状态仍是"待支付"，支付结果以后续服务端回执为准。',
  '说明：本订单为 Demo 环境中的模拟订单，系统已安排模拟自动付款，不代表真实扣款；支付结果以后续服务端回执为准。',
])('omits the standalone automatic payment boilerplate while retaining order facts: %s', footer => {
  render(<AssistantAnswer hasPurchase content={`订单已创建。\n\n订单号 EC-SYNTH-1，当前状态：待支付。\n\n${footer}`} />)
  expect(screen.getByText('订单号 EC-SYNTH-1，当前状态：待支付。')).toBeVisible()
  expect(screen.queryByText(/已安排模拟自动/)).not.toBeInTheDocument()
})

it('preserves demo explanations containing additional order facts and the source content', () => {
  const content = '说明：该订单为 Demo 环境的合成单商品订单，系统已安排模拟自动支付，但这不代表真实扣款；目前已查到的状态仍是待支付，支付结果以后续服务端回执为准。订单号 EC-SYNTH-KEEP。'
  render(<AssistantAnswer hasPurchase content={content} />)
  expect(screen.getByText(content)).toBeVisible()
})

it('retains other pending and refund warnings and the generic demo explanation outside purchase rendering', () => {
  const footer = '说明：这是 Demo 环境下的模拟订单，不会真实扣款；购物车内容未受影响。后续如需确认支付或发货状态，可随时告诉我订单号，我再为您查询。'
  const warning = '说明：目前已查到的状态仍是“待支付”，退款结果尚未确认，请继续核对原订单。'
  const { rerender } = render(<AssistantAnswer hasPurchase content={warning} />)
  expect(screen.getByText(warning)).toBeVisible()
  rerender(<AssistantAnswer content={footer} />)
  expect(screen.getByText(footer)).toBeVisible()
})

it('omits the exact standalone automatic-order footer in a plain-text reply without a purchase block', () => {
  const footer = '说明：该订单为 Demo 环境的合成单商品订单，系统已安排模拟自动支付，但这不代表真实扣款；目前已查到的状态仍是“待支付”，支付结果以后续服务端回执为准。'
  render(<AssistantAnswer content={`订单号 EC-SYNTH-TEXT，当前状态：待支付。\n\n${footer}`} />)
  expect(screen.getByText('订单号 EC-SYNTH-TEXT，当前状态：待支付。')).toBeVisible()
  expect(screen.queryByText(/系统已安排模拟自动支付/)).not.toBeInTheDocument()
})

it.each([
  '已找到两笔订单。 1. EC-SYNTH-1：待发货，金额 129.00 元。 2. EC-SYNTH-2：已送达，金额 259.50 元。',
  '已找到两笔订单。1.EC-SYNTH-1：待发货，金额 129.00 元。2.EC-SYNTH-2：已送达，金额 259.50 元。',
])('renders inline numbered orders in their original order and keeps prices intact: %s', content => {
  const { container } = render(<AssistantAnswer content={content} />)
  expect(screen.getByText('已找到两笔订单。')).toBeVisible()
  const list = screen.getByRole('list')
  const entries = within(list).getAllByRole('listitem')
  expect(entries.map(entry => entry.textContent)).toEqual([
    'EC-SYNTH-1：待发货，金额 129.00 元。',
    'EC-SYNTH-2：已送达，金额 259.50 元。',
  ])
  expect(container.querySelector('.assistant-answer')?.children[0].tagName).toBe('P')
  expect(container.querySelector('.assistant-answer')?.children[1]).toBe(list)
})

it('preserves decimals, identifiers, markdown links and code examples outside numbered lists', () => {
  const content = '价格 129.00 元，版本 1.2，SKU EC-20261024-1.2。\n\n`1. EC-CODE-1 2. EC-CODE-2`\n\n[1. 说明 2. 示例](https://example.com/1.2)\n\n```text\n1. EC-RAW-1 2. EC-RAW-2\n```'
  const { container } = render(<AssistantAnswer content={content} />)
  expect(container.querySelector('ol')).toBeNull()
  expect(screen.getByText('价格 129.00 元，版本 1.2，SKU EC-20261024-1.2。')).toBeVisible()
  expect(screen.getByText('1. EC-CODE-1 2. EC-CODE-2')).toBeVisible()
  expect(screen.getByRole('link', { name: '1. 说明 2. 示例' })).toHaveAttribute('href', 'https://example.com/1.2')
  expect(container.querySelector('pre')).toHaveTextContent('1. EC-RAW-1 2. EC-RAW-2')
})

it('retains formatted identifiers and links when separating inline numbered entries', () => {
  render(<AssistantAnswer content={'查询结果。 1. `EC-SYNTH-1`：待发货。 2. [EC-SYNTH-2](https://example.com/orders/2)：已送达。'} />)
  const entries = within(screen.getByRole('list')).getAllByRole('listitem')
  expect(entries[0].querySelector('code')).toHaveTextContent('EC-SYNTH-1')
  expect(within(entries[1]).getByRole('link', { name: 'EC-SYNTH-2' })).toHaveAttribute('href', 'https://example.com/orders/2')
})
