import { act, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ProductSpecifications } from './CustomerTaskCards'
import { ResultCards } from './ResultCards'
import { parsePresentation, type Product } from '../api/presentation'
import { parsePublished } from '../commerce/api'

const id = 'e3000000-0000-4000-8000-000000000001'
const otherId = 'e3000000-0000-4000-8000-000000000002'
const specs = { product_type: 'headphones', wearing_style: 'over_ear', weight_g: 260, battery_hours: 40, noise_cancelling: true, use_cases: ['commute', 'office', 'travel'], material: 'ABS 外壳、蛋白皮耳垫', dimensions: '19 × 17 × 8 厘米', source: 'synthetic demo specifications' }
const product = { product_id: id, sku: 'QL-ANC-01', name: '青岚降噪耳机', description: '演示耳机', category: 'digital', price_minor: 12900, currency: 'CNY', images: [] }
const response = (data: unknown) => new Response(JSON.stringify(data), { headers: { 'Content-Type': 'application/json' } })

afterEach(() => vi.restoreAllMocks())

describe('complete sourced product specifications', () => {
  it('refreshes complete conversation specifications after verified publication without changing snapshot price',async()=>{
    const fetcher=vi.spyOn(globalThis,'fetch').mockResolvedValueOnce(response({...product,specifications:specs}))
      .mockResolvedValue(response({...product,price_minor:32900,specifications:{...specs,weight_g:240,battery_hours:50}}))
    render(<ResultCards presentation={{version:1,truncated:false,blocks:[{kind:'product_detail',data:{...product,specifications:specs}}]}} fill={vi.fn()} disabled={false} />)
    await waitFor(()=>expect(fetcher).toHaveBeenCalledTimes(1))
    await act(async()=>window.dispatchEvent(new CustomEvent('commerce-product-published',{detail:{productId:id}})))
    expect(await screen.findByText('240 克')).toBeVisible()
    expect(screen.getByText('50 小时')).toBeVisible()
    expect(screen.queryAllByText(/规格来源|合成演示规格|当前已发布资料/)).toHaveLength(0)
    expect(screen.getByText(/CNY\s*129.00/)).toBeVisible()
    expect(screen.queryByText(/CNY\s*329.00/)).not.toBeInTheDocument()
  })
  it('preserves materials and dimensions through both published and conversation parsing', () => {
    expect(parsePublished({ ...product, specifications: specs })).toHaveProperty('specifications', specs)
    const parsed = parsePresentation({ version: 1, truncated: false, blocks: [{ kind: 'product_detail', data: { ...product, specifications: specs } }] })
    expect(parsed?.blocks[0]).toHaveProperty('data.specifications', specs)
    expect(() => parsePublished({ ...product, specifications: { ...specs, material: {} } })).toThrow()
  })

  it('fills an old empty card from the matching published product without changing saved price or snapshot', async () => {
    const fetcher = vi.spyOn(globalThis, 'fetch').mockResolvedValue(response({ ...product, price_minor: 32900, specifications: specs }))
    const snapshot = { version: 1, truncated: false, blocks: [{ kind: 'product_detail', data: { ...product, specifications: {} } }] }
    const parsed = parsePresentation(snapshot)
    render(<ResultCards presentation={parsed} fill={vi.fn()} disabled={false} />)
    expect(await screen.findByText('260 克')).toBeVisible()
    expect(screen.getByText('40 小时')).toBeVisible()
    expect(screen.getByText('ABS 外壳、蛋白皮耳垫')).toBeVisible()
    expect(screen.getByText('19 × 17 × 8 厘米')).toBeVisible()
    expect(screen.queryAllByText(/规格来源|合成演示规格|当前已发布资料/)).toHaveLength(0)
    expect(document.querySelector('[title="synthetic demo specifications"]')).toBeNull()
    expect(screen.getByText(/CNY\s*129.00/)).toBeVisible()
    expect(screen.queryByText(/CNY\s*329.00/)).not.toBeInTheDocument()
    expect(snapshot.blocks[0].data.specifications).toEqual({})
    expect(fetcher).toHaveBeenCalledTimes(1)
    expect(fetcher).toHaveBeenCalledWith(`/storefront/products/${id}`, expect.objectContaining({ method: 'GET' }))
  })

  it('shows applicable home-product parameters and makes irrelevant fields explicit', () => {
    const fetcher = vi.spyOn(globalThis, 'fetch')
    render(<ProductSpecifications refreshPublished={false} product={{ ...product, specifications: { ...specs, product_type: 'vase', wearing_style: null, battery_hours: 0, noise_cancelling: null, material: '陶瓷', dimensions: '12 × 12 × 24 厘米', use_cases: ['home'] } }} />)
    expect(screen.getByText('花瓶')).toBeVisible()
    expect(screen.getByText('陶瓷')).toBeVisible()
    expect(screen.getAllByText('不适用')).toHaveLength(3)
    expect(screen.queryByText('待确认')).not.toBeInTheDocument()
    expect(fetcher).not.toHaveBeenCalled()
  })

  it('does not display another product or unsourced read as facts', async () => {
    const fetcher = vi.spyOn(globalThis, 'fetch').mockResolvedValue(response({ ...product, product_id: otherId, specifications: specs }))
    const { rerender } = render(<ProductSpecifications product={product} />)
    await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(1))
    await act(async () => {})
    expect(screen.queryByText('260 克')).not.toBeInTheDocument()
    fetcher.mockResolvedValue(response({ ...product, product_id: otherId, specifications: { ...specs, source: null } }))
    rerender(<ProductSpecifications product={{ ...product, product_id: otherId }} />)
    await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(2))
    await act(async () => {})
    expect(screen.queryByText('260 克')).not.toBeInTheDocument()
  })

  it('aborts an old read and ignores its late result after changing products', async () => {
    let resolveFirst!: (result: Response) => void
    const fetcher = vi.spyOn(globalThis, 'fetch').mockImplementationOnce(() => new Promise<Response>(resolve => { resolveFirst = resolve }))
      .mockResolvedValue(response({ ...product, product_id: otherId, specifications: { ...specs, weight_g: 180 } }))
    const { rerender } = render(<ProductSpecifications product={product} />)
    rerender(<ProductSpecifications product={{ ...product, product_id: otherId } as Product} />)
    expect(await screen.findByText('180 克')).toBeVisible()
    await act(async () => resolveFirst(response({ ...product, specifications: specs })))
    expect(screen.queryByText('260 克')).not.toBeInTheDocument()
    const init = fetcher.mock.calls[0][1] as RequestInit
    expect(init.signal?.aborted).toBe(true)
  })
})
