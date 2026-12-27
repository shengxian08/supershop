import { render, screen, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { parseTaskOutcome } from '../api/taskOutcome'
import { customerTaskData } from '../test/customerTaskFixtures'
import { TaskOutcomeCard } from './TaskOutcomeCard'

const baseFact = customerTaskData.facts[0]
const priceFact = { ...baseFact, label: '当前售价', display_value: '299.00 元', subject: '青岚耳机' }

describe('customer-facing supported task facts', () => {
  it.each([
    ['default', null, '默认3款'],
    ['specified', 2, '指定2款'],
    ['unlimited', null, '数量不限'],
  ])('shows the %s count state in the existing task conditions', (mode, count, label) => {
    const data = parseTaskOutcome({ ...customerTaskData, recommendation_count_mode: mode,
      requested_recommendation_count: count, constraints: { max_price_minor: 40000, currency: 'CNY' } })
    render(<TaskOutcomeCard data={data} />)
    const conditions = screen.getByRole('heading', { name: '本次理解的任务条件（请核对）' }).parentElement!
    expect(within(conditions).getByText('推荐款数')).toBeVisible()
    expect(within(conditions).getByText(label!)).toBeVisible()
    expect(within(conditions).getByText(/CNY\s*400.00/)).toBeVisible()
    expect(conditions).not.toHaveTextContent(/default|specified|unlimited|recommendation_count/)
    expect(screen.queryByText('原始任务条件')).not.toBeInTheDocument()
    expect(data.constraints).toEqual({ max_price_minor: 40000, currency: 'CNY' })
    expect(screen.queryByRole('button')).not.toBeInTheDocument()
  })

  it('updates only the count condition from the current parsed task props', () => {
    const { rerender } = render(<TaskOutcomeCard data={parseTaskOutcome({ ...customerTaskData,
      recommendation_count_mode: 'default' })} />)
    expect(screen.getByText('默认3款')).toBeVisible()
    rerender(<TaskOutcomeCard data={parseTaskOutcome({ ...customerTaskData,
      recommendation_count_mode: 'specified', requested_recommendation_count: 2 })} />)
    expect(screen.queryByText('默认3款')).not.toBeInTheDocument()
    expect(screen.getByText('指定2款')).toBeVisible()
    rerender(<TaskOutcomeCard data={parseTaskOutcome({ ...customerTaskData,
      recommendation_count_mode: 'unlimited', requested_recommendation_count: null })} />)
    expect(screen.queryByText('指定2款')).not.toBeInTheDocument()
    expect(screen.getByText('数量不限')).toBeVisible()
    expect(screen.getByText(/CNY\s*299.00/)).toBeVisible()
  })

  it.each([
    {},
    { recommendation_count_mode: null, requested_recommendation_count: null },
    { recommendation_count_mode: 'future-mode', requested_recommendation_count: 2 },
    { recommendation_count_mode: 'specified', requested_recommendation_count: null },
    { recommendation_count_mode: 'specified', requested_recommendation_count: 0 },
    { recommendation_count_mode: 'specified', requested_recommendation_count: 21 },
    { recommendation_count_mode: 'specified', requested_recommendation_count: 1.5 },
    { recommendation_count_mode: 'specified', requested_recommendation_count: '2' },
  ])('keeps facts and existing conditions without inventing a count for %j', fields => {
    render(<TaskOutcomeCard data={parseTaskOutcome({ ...customerTaskData, ...fields,
      constraints: { max_price_minor: 40000, currency: 'CNY' } })} />)
    const conditions = screen.getByRole('heading', { name: '本次理解的任务条件（请核对）' }).parentElement!
    expect(within(conditions).getByText(/CNY\s*400.00/)).toBeVisible()
    expect(within(conditions).queryByText('推荐款数')).not.toBeInTheDocument()
    expect(conditions).not.toHaveTextContent(/默认3款|指定|数量不限|future-mode/)
    expect(screen.getByText(/CNY\s*299.00/)).toBeVisible()
  })

  it('leaves legacy results without conditions unchanged', () => {
    render(<TaskOutcomeCard data={parseTaskOutcome(customerTaskData)} />)
    expect(screen.queryByRole('heading', { name: '本次理解的任务条件（请核对）' })).not.toBeInTheDocument()
    expect(screen.queryByText('推荐款数')).not.toBeInTheDocument()
  })

  it('hides implementation versions and technical evidence while retaining the complete parsed observations', () => {
    const facts = [priceFact,
      { ...baseFact, path: 'items.0.product_version', value: 2, label: '商品版本', display_value: '2' },
      { ...baseFact, path: 'items[0].published_revision', value: 1, label: '发布版本', display_value: '1' },
      { ...baseFact, path: 'policy.version', value: 3, label: '资料版本', display_value: '3' },
    ]
    const data = parseTaskOutcome({ ...customerTaskData, facts, subtasks: ['INTERNAL_SUBTASK'], issues: ['INTERNAL_ISSUE'] })
    const saved = structuredClone(data)
    render(<TaskOutcomeCard data={data} />)
    expect(screen.getByText('299.00 元')).toBeVisible()
    for (const label of ['商品版本', '发布版本', '资料版本']) {
      expect(screen.queryByText(label)).not.toBeInTheDocument()
    }
    for (const technical of ['查看查询依据', '字段', '原始值', '查询工具', '调用编号', 'items.0.product_version', 'items[0].published_revision', 'policy.version', baseFact.tool_call_id, baseFact.tool_name, 'INTERNAL_SUBTASK', 'INTERNAL_ISSUE']) {
      expect(screen.queryByText(technical)).not.toBeInTheDocument()
    }
    expect(data).toEqual(saved)
    expect(data.facts).toHaveLength(facts.length)
    expect(screen.getByText(/部分依据待核对/)).toBeVisible()
  })

  it('shows repeated observations once per subject, label and displayed value without dropping distinct facts', () => {
    const facts = [priceFact,
      { ...priceFact, tool_call_id: 'quote-observation', tool_name: 'quote_purchase_plan', path: 'lines.0.product.price_minor' },
      { ...priceFact, subject: '另一款耳机' },
      { ...priceFact, value: 34900, display_value: '349.00 元' },
    ]
    const data = parseTaskOutcome({ ...customerTaskData, facts })
    render(<TaskOutcomeCard data={data} />)
    expect(screen.getAllByText('299.00 元')).toHaveLength(2)
    expect(screen.getByText('349.00 元')).toBeVisible()
    expect(screen.getByText('另一款耳机')).toBeVisible()
    expect(screen.queryByText('查看查询依据')).not.toBeInTheDocument()
    expect(screen.queryByText('quote-observation')).not.toBeInTheDocument()
    expect(data.facts).toHaveLength(facts.length)
  })

  it('uses the actual readable fallback when deduplicating old facts without customer labels', () => {
    const facts = [
      { ...baseFact, path: 'subtotal_minor', value: 29900 },
      { ...baseFact, path: 'subtotal_minor', value: 29900 },
      { ...baseFact, path: 'subtotal_minor', value: 39900 },
      { ...baseFact, path: 'currency', value: 'CNY' },
    ]
    const data = parseTaskOutcome({ ...customerTaskData, facts })
    render(<TaskOutcomeCard data={data} />)
    expect(screen.getAllByText(/CNY\s*299.00/)).toHaveLength(1)
    expect(screen.getByText(/CNY\s*399.00/)).toBeVisible()
    expect(screen.queryByText('查看查询依据')).not.toBeInTheDocument()
    expect(data.facts).toHaveLength(facts.length)
  })

  it('renders the summary prose before distinct ordered order entries while preserving the saved summary', () => {
    const summary = '已找到两笔订单。1.EC-SYNTH-1：待发货。2.EC-SYNTH-2：已送达。'
    const data = parseTaskOutcome({ ...customerTaskData, summary })
    render(<TaskOutcomeCard data={data} />)
    const card = screen.getByRole('region', { name: '任务核查结果' })
    const ordered = card.querySelector('ol')
    expect(ordered).not.toBeNull()
    expect(within(ordered!).getAllByRole('listitem')).toHaveLength(2)
    expect(within(ordered!).getAllByRole('listitem')[0]).toHaveTextContent('EC-SYNTH-1：待发货。')
    expect(within(ordered!).getAllByRole('listitem')[1]).toHaveTextContent('EC-SYNTH-2：已送达。')
    const introduction = within(card).getByText('已找到两笔订单。')
    expect(introduction.compareDocumentPosition(ordered!)).toBe(Node.DOCUMENT_POSITION_FOLLOWING)
    expect(data.summary).toBe(summary)
  })
})
