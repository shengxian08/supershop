import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import { parsePresentation } from '../api/presentation'
import type { Product } from '../api/presentation'
import { AssistantAnswer } from './AssistantAnswer'
import { ResultCards } from './ResultCards'

const candidates: Product[] = Array.from({ length: 10 }, (_, index) => ({
  product_id: `d3000000-0000-4000-8000-${String(index + 1).padStart(12, '0')}`,
  sku: `SKU-${index + 1}`, name: `耳机${index + 1}`, price_minor: (index + 1) * 10000,
  currency: 'CNY', images: [], available: 10,
}))
const finalItems = [candidates[7], candidates[2], candidates[5]]
finalItems[1] = { ...finalItems[1], images: [{ asset_id: 'd4000000-0000-4000-8000-000000000003', alt: '耳机3实物照片' }] }
const recommendation = () => parsePresentation({ version: 1, truncated: false, blocks: [
  { kind: 'product_search', data: { display_mode: 'recommendation', items: finalItems, has_more: false, next_offset: null } },
] })

describe('recommended product results', () => {
  it('renders only the final three products in recommendation order instead of the ten raw candidates', () => {
    render(<ResultCards presentation={recommendation()} fill={vi.fn()} disabled={false} />)
    const results = screen.getByRole('region', { name: '为你推荐' })
    expect(within(results).getByRole('heading', { name: '为你推荐' })).toBeVisible()
    expect(within(results).getAllByRole('heading', { level: 4 }).map(heading => heading.textContent))
      .toEqual(['1. 耳机8', '2. 耳机3', '3. 耳机6'])
    expect(screen.queryByText('耳机1')).not.toBeInTheDocument()
    expect(screen.queryByText('耳机10')).not.toBeInTheDocument()
    expect(within(results).getByText(/CNY\s*300.00/)).toBeVisible()
    expect(within(results).getByRole('img', { name: '耳机3实物照片' })).toHaveAttribute('src', `/storefront/products/${candidates[2].product_id}/images/d4000000-0000-4000-8000-000000000003`)
  })

  it('keeps ordinal two details and purchase actions bound to the second final product real identity', async () => {
    const fill = vi.fn(), onBuy = vi.fn(), user = userEvent.setup()
    render(<ResultCards presentation={recommendation()} fill={fill} onBuy={onBuy} disabled={false} />)
    const second = screen.getByRole('heading', { name: '2. 耳机3' }).closest('.product-row')!
    await user.click(within(second as HTMLElement).getByRole('button', { name: '查看商品详情' }))
    expect(fill).toHaveBeenLastCalledWith('查看商品「耳机3」的详情。', { kind: 'product', id: candidates[2].product_id, label: '耳机3' })
    await user.click(within(second as HTMLElement).getByRole('button', { name: '一键购买' }))
    expect(onBuy).toHaveBeenLastCalledWith(expect.objectContaining({ product_id: candidates[2].product_id }))
  })

  it('restores old search history without recommendation numbering', () => {
    const restored = parsePresentation({ version: 1, truncated: false, blocks: [
      { kind: 'product_search', data: { items: [candidates[0]], has_more: false, next_offset: null } },
    ] })
    render(<ResultCards presentation={restored} fill={vi.fn()} disabled={false} />)
    expect(screen.getByRole('region', { name: '商品搜索结果' })).toBeVisible()
    expect(screen.getByRole('heading', { name: '耳机1', level: 4 })).toBeVisible()
    expect(screen.queryByText('1.')).not.toBeInTheDocument()
  })

  it('shows an explanation answer once without repeating cards from its shopping task metadata', () => {
    const explanation = '第2款更轻，适合你在通勤时随身携带。'
    const presentation = parsePresentation({ version: 1, truncated: false, blocks: [{ kind: 'agent_task', data: {
      task_mode: 'shopping', outcome: 'verified', intent: 'explain_recommendation', constraints: {},
      constraint_origin: 'model_interpretation', free_text_support: 'unverified', issues: [], subtasks: [],
      facts: [{ tool_call_id: 'search-1', tool_name: 'search_products', path: 'items[2].specifications.weight_g', value: 180 }],
      recommendations: [{ product_id: candidates[2].product_id, reason: explanation, fact_refs: [{ tool_call_id: 'search-1', path: 'items[2].specifications.weight_g' }] }],
    } }] })
    expect(presentation).not.toBeNull()
    const { container } = render(<><AssistantAnswer content={explanation} /><ResultCards presentation={presentation} fill={vi.fn()} disabled={false} /></>)
    expect(screen.getAllByText(explanation)).toHaveLength(1)
    expect(container.querySelector('.result-cards')).toBeNull()
  })
})
