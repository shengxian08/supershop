import { describe, expect, it } from 'vitest'
import { parsePresentation } from './presentation'
import { parseTaskOutcome } from './taskOutcome'
import { comparisonData, customerOrdersData, customerProduct, customerTaskData, quoteData, taskSnapshot } from '../test/customerTaskFixtures'

describe('customer task snapshot contract', () => {
  it('preserves published specifications and current stock while stripping private product fields', () => {
    const parsed = parsePresentation(taskSnapshot('product_detail', { ...customerProduct, description: '公开描述', private_cost: 1,
      specifications: { ...customerProduct.specifications, private_note: 'internal' } }))
    expect(parsed?.blocks[0]).toEqual({ kind: 'product_detail', data: { ...customerProduct, description: '公开描述' } })
  })

  it.each([
    ['product_comparison', comparisonData], ['purchase_quote', quoteData], ['customer_orders', customerOrdersData],
  ])('accepts a typed %s snapshot', (kind, data) => {
    expect(parsePresentation(taskSnapshot(kind as string, data))).toEqual(taskSnapshot(kind as string, data))
  })

  it('retains unknown optional specifications and legacy products without supplying invented values', () => {
    const { product_id, sku, name, price_minor, currency } = customerProduct
    const legacy = { product_id, sku, name, price_minor, currency }
    const parsed = parsePresentation(taskSnapshot('product_comparison', { ...comparisonData, items: [legacy, {
      ...legacy, specifications: { weight_g: null, battery_hours: null }, available: null, observed_at: null,
    }] }))
    expect(parsed?.blocks[0]).toMatchObject({ data: { items: [legacy, { available: null, observed_at: null,
      specifications: { weight_g: null, battery_hours: null } }] } })
  })

  it.each([
    { specifications: { weight_g: -1 } }, { specifications: { battery_hours: '35' } },
    { specifications: { noise_cancelling: 'yes' } }, { specifications: { use_cases: [1] } }, { available: false },
  ])('rejects malformed published product facts %j', fields => {
    expect(parsePresentation(taskSnapshot('product_detail', { ...customerProduct, description: '公开描述', ...fields }))).toBeNull()
  })

  it.each([
    { shipping_minor: 0 }, { discount_minor: 1 }, { total_minor: 59800 }, { reserved: true }, { requires_revalidation: false },
    { subtotal_minor: 59801 }, { currency: 'USD' },
    { lines: [{ ...quoteData.lines[0], quantity: 0 }] },
    { lines: [{ ...quoteData.lines[0], subtotal_minor: 59799 }] },
  ])('rejects a quote that fabricates payable fees or contradicts merchandise facts %j', fields => {
    expect(parsePresentation(taskSnapshot('purchase_quote', { ...quoteData, ...fields }))).toBeNull()
  })

  it('rejects unknown order state and inconsistent customer-order paging', () => {
    expect(parsePresentation(taskSnapshot('customer_orders', { ...customerOrdersData, items: [{ ...customerOrdersData.items[0], status: 'funds_arrived' }] }))).toBeNull()
    expect(parsePresentation(taskSnapshot('customer_orders', { ...customerOrdersData, has_more: true }))).toBeNull()
  })

  it('preserves readable server labels, summary and clarification fields without marking free text verified', () => {
    const input = { ...customerTaskData, summary: '已找到符合条件的耳机。', clarification_fields: ['budget', 'wearing_style'],
      facts: [{ ...customerTaskData.facts[0], label: '当前售价', display_value: '299 元', subject: '轻盈耳机' }] }
    expect(parseTaskOutcome(input)).toMatchObject({ summary: input.summary, clarification_fields: input.clarification_fields,
      facts: input.facts, free_text_support: 'unverified' })
  })

  it('defaults legacy task additions and accepts their nullable labels', () => {
    expect(parseTaskOutcome(customerTaskData)).toMatchObject({ summary: null, clarification_fields: [] })
    expect(parseTaskOutcome({ ...customerTaskData, summary: null, facts: [{ ...customerTaskData.facts[0], label: null, display_value: null, subject: null }] })).toMatchObject({ facts: [{ label: null, display_value: null, subject: null }] })
  })

  it('does not add recommendation-count fields to legacy task results', () => {
    const parsed = parseTaskOutcome(customerTaskData)
    expect(parsed).not.toHaveProperty('recommendation_count_mode')
    expect(parsed).not.toHaveProperty('requested_recommendation_count')
    expect(parsed.constraints).toEqual(customerTaskData.constraints)
  })

  it.each([
    { recommendation_count_mode: 'default' },
    { recommendation_count_mode: 'default', requested_recommendation_count: null },
    { recommendation_count_mode: 'specified', requested_recommendation_count: 1 },
    { recommendation_count_mode: 'specified', requested_recommendation_count: 2 },
    { recommendation_count_mode: 'specified', requested_recommendation_count: 20 },
    { recommendation_count_mode: 'unlimited' },
    { recommendation_count_mode: 'unlimited', requested_recommendation_count: null },
  ])('preserves a valid optional recommendation-count state %j', fields => {
    const parsed = parseTaskOutcome({ ...customerTaskData, ...fields })
    expect(parsed).toMatchObject(fields)
    expect(parsed.constraints).toEqual(customerTaskData.constraints)
    expect(parsed.facts).toEqual(customerTaskData.facts)
  })

  it.each([
    { recommendation_count_mode: 'future-mode', requested_recommendation_count: 2 },
    { recommendation_count_mode: 3, requested_recommendation_count: 2 },
    { recommendation_count_mode: null, requested_recommendation_count: null },
    { requested_recommendation_count: 2 },
    { recommendation_count_mode: 'specified' },
    { recommendation_count_mode: 'specified', requested_recommendation_count: null },
    { recommendation_count_mode: 'specified', requested_recommendation_count: 0 },
    { recommendation_count_mode: 'specified', requested_recommendation_count: 21 },
    { recommendation_count_mode: 'specified', requested_recommendation_count: 1.5 },
    { recommendation_count_mode: 'specified', requested_recommendation_count: '2' },
    { recommendation_count_mode: 'specified', requested_recommendation_count: true },
    { recommendation_count_mode: 'specified', requested_recommendation_count: {} },
    { recommendation_count_mode: 'default', requested_recommendation_count: 3 },
    { recommendation_count_mode: 'unlimited', requested_recommendation_count: 2 },
  ])('ignores unsupported optional count fields without losing other cards or facts %j', fields => {
    expect(parseTaskOutcome({ ...customerTaskData, ...fields })).toEqual(parseTaskOutcome(customerTaskData))
    const snapshot = { version: 1, truncated: false, blocks: [
      { kind: 'agent_task', data: { ...customerTaskData, ...fields } },
      { kind: 'product_detail', data: { ...customerProduct, description: '公开描述' } },
    ] }
    expect(parsePresentation(snapshot)?.blocks).toEqual([
      { kind: 'agent_task', data: parseTaskOutcome(customerTaskData) },
      { kind: 'product_detail', data: { ...customerProduct, description: '公开描述' } },
    ])
  })

  it('rejects fabricated free-text verification and malformed customer additions', () => {
    for (const fields of [{ free_text_support: 'verified' }, { summary: false }, { clarification_fields: [1] },
      { facts: [{ ...customerTaskData.facts[0], display_value: {} }] }]) {
      expect(() => parseTaskOutcome({ ...customerTaskData, ...fields })).toThrow()
    }
  })

  it('matches the server bounds for readable customer fields', () => {
    const fact = { ...customerTaskData.facts[0], label: '标'.repeat(100), display_value: '价'.repeat(1200), subject: '品'.repeat(200) }
    expect(parseTaskOutcome({ ...customerTaskData, summary: '摘'.repeat(1000), clarification_fields: Array(8).fill('budget'), facts: [fact] }).facts[0]).toMatchObject(fact)
    for (const fields of [{ summary: '摘'.repeat(1001) }, { clarification_fields: Array(9).fill('budget') },
      { facts: [{ ...fact, label: '标'.repeat(101) }] }, { facts: [{ ...fact, display_value: '价'.repeat(1201) }] },
      { facts: [{ ...fact, subject: '品'.repeat(201) }] }]) {
      expect(() => parseTaskOutcome({ ...customerTaskData, ...fields })).toThrow()
    }
  })
})
