import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import { parsePresentation } from '../api/presentation'
import { comparisonData, customerOrdersData, customerProduct, customerTaskData, observedAt, productId, quoteData, secondProductId, taskSnapshot } from '../test/customerTaskFixtures'
import { ResultCards } from './ResultCards'
import { TaskOutcomeCard } from './TaskOutcomeCard'
import { parseTaskOutcome } from '../api/taskOutcome'

function show(kind: string, data: unknown, fill = vi.fn(), disabled = false) {
  if (kind === 'agent_task') return render(<TaskOutcomeCard data={parseTaskOutcome(data)} />)
  return render(<ResultCards presentation={parsePresentation(taskSnapshot(kind, data))} fill={fill} disabled={disabled} />)
}

describe('customer task result cards', () => {
  it('renders comparison specifications and fills the actual selected product ID after reordering', async () => {
    const user = userEvent.setup(), fill = vi.fn()
    show('product_comparison', { ...comparisonData, items: [...comparisonData.items].reverse() }, fill)
    const card = screen.getByRole('region', { name: '商品比较结果' })
    const options = within(card).getAllByRole('article')
    expect(options[0]).toHaveTextContent('待核对耳机')
    expect(options[1]).toHaveTextContent('轻盈耳机')
    expect(within(options[1]).getByText(/CNY\s*299.00/)).toBeVisible()
    expect(within(options[1]).getByText('头戴式')).toBeVisible()
    expect(within(options[1]).getByText('215 克')).toBeVisible()
    expect(within(options[1]).getByText('35 小时')).toBeVisible()
    expect(within(options[1]).getByText('支持')).toBeVisible()
    expect(within(options[1]).queryByText(/规格来源|合成演示数据/)).not.toBeInTheDocument()
    expect(within(options[0]).getAllByText('待确认').length).toBeGreaterThanOrEqual(5)
    await user.click(within(options[0]).getByRole('button', { name: '选这款' }))
    expect(fill).toHaveBeenLastCalledWith('我选商品「待核对耳机」，请按当前条件继续，先核对价格和库存。', { kind: 'product', id: secondProductId, label: '待核对耳机' })
    await user.click(within(options[1]).getByRole('button', { name: '查看详情' }))
    expect(fill).toHaveBeenLastCalledWith('查看商品「轻盈耳机」的详情。', { kind: 'product', id: productId, label: '轻盈耳机' })
  })

  it('keeps legacy product specifications and stock explicitly unknown in comparison cards', () => {
    show('product_comparison', { ...comparisonData, has_more: true, items: [{ product_id: productId,
      sku: 'OLD', name: '旧快照商品', price_minor: 299, currency: 'JPY' }] }, vi.fn(), true)
    const card = screen.getByRole('region', { name: '商品比较结果' })
    expect(within(card).getByText(/JPY\s*299/)).toBeVisible()
    expect(within(card).getAllByText('待确认').length).toBeGreaterThanOrEqual(6)
    expect(within(card).getByText('库存待确认')).toBeVisible()
    expect(within(card).getByText(/仅展示部分候选/)).toBeVisible()
    expect(within(card).getByRole('button', { name: '选这款' })).toBeDisabled()
    expect(within(card).getByRole('button', { name: '查看详情' })).toBeDisabled()
  })

  it('shows published specifications and stock on the existing product-detail surface', () => {
    show('product_detail', { ...customerProduct, description: '公开的商品描述。' })
    const card = screen.getByRole('region', { name: '商品详情结果' })
    expect(within(card).getByText('215 克')).toBeVisible()
    expect(within(card).getByText(/查询时可用 8 件/)).toBeVisible()
  })

  it('separates merchandise subtotal from unknown fees and payable total without reserving stock', () => {
    show('purchase_quote', quoteData)
    const card = screen.getByRole('region', { name: '购买方案报价' })
    expect(within(card).getByText('商品小计')).toBeVisible()
    expect(within(card).getAllByText(/CNY\s*598.00/).length).toBeGreaterThanOrEqual(1)
    for (const label of ['运费', '优惠', '应付总额']) {
      expect(within(card).getByText(label).parentElement).toHaveTextContent('待结算时确认')
    }
    expect(card).toHaveTextContent('查询时库存足够')
    expect(card).toHaveTextContent('确认前重新核对价格和库存')
    expect(card).toHaveTextContent('尚未预留库存')
    expect(within(card).queryByText(/CNY\s*0.00/)).not.toBeInTheDocument()
    expect(within(card).queryByRole('button', { name: /确认购买|提交订单/ })).not.toBeInTheDocument()
  })

  it('makes a quoted shortage visible instead of treating the estimate as a purchasable order', () => {
    show('purchase_quote', { ...quoteData, stock_sufficient: false,
      lines: [{ ...quoteData.lines[0], product: { ...customerProduct, available: 1 }, stock_sufficient: false }] })
    const card = screen.getByRole('region', { name: '购买方案报价' })
    expect(card).toHaveTextContent('库存不足')
    expect(card).toHaveTextContent('当前可用 1 件')
  })

  it('selects an owned order by its public order number and distinguishes refunded orders', async () => {
    const user = userEvent.setup(), fill = vi.fn()
    show('customer_orders', { ...customerOrdersData, intent: 'aftersale_request', has_more: true, next_cursor: 'cursor-1', items: [
      customerOrdersData.items[0], { ...customerOrdersData.items[0], order_id: secondProductId, order_no: 'ORDER-2', status: 'refunded' },
    ] }, fill)
    const card = screen.getByRole('region', { name: '我的订单选择' })
    expect(within(card).getAllByText(/CNY\s*299.00/)).toHaveLength(2)
    expect(within(card).getByText('已退款')).toBeVisible()
    expect(within(card).getByText(/申请提交不表示退款到账/)).toBeVisible()
    expect(within(card).getByText(/还有订单未展示/)).toBeVisible()
    await user.click(within(card).getByRole('button', { name: '选择订单' }))
    expect(fill).toHaveBeenLastCalledWith('选择订单 ORDER-1 办理售后，请查询当前订单状态和适用政策。')
    await user.click(within(card).getByRole('button', { name: '查看退款记录' }))
    expect(fill).toHaveBeenLastCalledWith('查看订单 ORDER-2 的当前售后与退款状态。')
  })

  it('provides an honest empty-order result and disables order follow-ups while a query is active', () => {
    const view = show('customer_orders', { ...customerOrdersData, items: [] })
    expect(screen.getByText(/未查询到你的订单/)).toBeVisible()
    view.rerender(<ResultCards presentation={parsePresentation(taskSnapshot('customer_orders', customerOrdersData))} fill={vi.fn()} disabled />)
    expect(screen.getByRole('button', { name: '查看订单' })).toBeDisabled()
  })

  it('uses readable server fact labels without exposing technical query evidence in the customer card', () => {
    show('agent_task', { ...customerTaskData, summary: '这款耳机售价 299 元，符合已核对的条件。',
      facts: [{ ...customerTaskData.facts[0], label: '当前售价', display_value: '299 元', subject: '轻盈耳机' }],
      constraints: { max_price_minor: 30000, currency: 'CNY', wearing_style: 'over_ear', max_weight_g: 250, min_battery_hours: 30, excluded_wearing_styles: ['in_ear'] } })
    const card = screen.getByRole('region', { name: '任务核查结果' })
    expect(within(card).getByText('299 元')).toBeVisible()
    expect(within(card).getByText(/这款耳机售价 299 元/)).toBeVisible()
    expect(within(card).queryByText(/自由文本.*尚未验证/)).not.toBeInTheDocument()
    expect(within(card).getByText('预算上限').parentElement).toHaveTextContent(/CNY\s*300.00/)
    expect(within(card).getByText('重量上限').parentElement).toHaveTextContent('250 克')
    expect(within(card).getByText('排除佩戴方式').parentElement).toHaveTextContent('入耳式')
    expect(within(card).queryByText('查看查询依据')).not.toBeInTheDocument()
    expect(within(card).queryByText('compare-call-1')).not.toBeInTheDocument()
    expect(within(card).queryByText('items.0.price_minor')).not.toBeInTheDocument()
    expect(card.querySelector('pre')).toBeNull()
  })

  it('converts legacy monetary and specification paths using the matching observation currency', () => {
    show('agent_task', { ...customerTaskData, facts: [
      ...customerTaskData.facts,
      { ...customerTaskData.facts[0], path: 'items.0.specifications.weight_g', value: 215 },
      { ...customerTaskData.facts[0], path: 'items.0.specifications.battery_hours', value: 35 },
      { ...customerTaskData.facts[0], tool_call_id: 'other-call', path: 'subtotal_minor', value: 900 },
    ] })
    const card = screen.getByRole('region', { name: '任务核查结果' })
    expect(within(card).getByText('当前售价').parentElement).toHaveTextContent(/CNY\s*299.00/)
    expect(within(card).getByText('重量').parentElement).toHaveTextContent('215 克')
    expect(within(card).getByText('续航').parentElement).toHaveTextContent('35 小时')
    expect(within(card).getByText('商品小计').parentElement).toHaveTextContent('900（最小货币单位，币种待确认）')
  })

  it('turns missing task fields into a specific next step without implying an aftersales application is submitted', () => {
    show('agent_task', { ...customerTaskData, task_mode: 'aftersales', outcome: 'needs_input', facts: [],
      summary: null, clarification_fields: ['order', 'reason'], constraints: {} })
    const card = screen.getByRole('region', { name: '任务核查结果' })
    expect(card).toHaveTextContent('请补充订单号和售后原因')
    expect(card).toHaveTextContent('确认后才会提交申请')
    expect(card).not.toHaveTextContent('申请已提交')
    expect(card).not.toHaveTextContent(observedAt)
  })

  it.each([
    ['constraints', '可以放宽的筛选条件'], ['selection', '要继续比较或选择的商品'], ['use_case', '使用场景'],
  ])('explains the shopping follow-up field %s in plain language', (field, label) => {
    show('agent_task', { ...customerTaskData, outcome: 'needs_input', facts: [], clarification_fields: [field] })
    expect(screen.getByRole('region', { name: '任务核查结果' })).toHaveTextContent(`请补充${label}`)
  })
})
