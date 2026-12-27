import { render, screen } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import { CatalogCompletionReply } from './CatalogCompletionReply'
import type { CatalogRunCompletion } from './catalogCompletion'

const completion: CatalogRunCompletion = { proposalId: 'proposal', digest: 'a'.repeat(64), productId: 'product', draftRevision: 5,
  name: '合成耳机', sku: 'SYNTH-PRICE', confirmedAt: '2026-10-22T00:00:00Z', needsPublication: true,
  publication: { proposalId: 'proposal', productId: 'product', name: '合成耳机', sku: 'SYNTH-PRICE', version: 9, draftRevision: 5,
    publishedAt: '2026-10-22T00:00:00Z', priceMinor: 32900, currency: 'CNY', priorPublished: { priceMinor: 49900, currency: 'CNY', revision: 4 } } }

it('shows a signed fall and its percentage using the prior published price', () => {
  render(<CatalogCompletionReply completion={completion} onPublish={vi.fn()} />)
  expect(screen.getByText(/商品价格修改成功/)).toBeVisible()
  expect(screen.getByText(/−CNY\s*170.00/)).toBeVisible()
  expect(screen.getByText('下跌 34.07%')).toBeVisible()
})

it.each(['missing', 'zero', 'currency', 'unchanged'] as const)('reports a %s original-price comparison truthfully', mode => {
  const publication = { ...completion.publication!, priorPublished: mode === 'missing' ? null : { priceMinor: mode === 'zero' ? 0 : mode === 'unchanged' ? 32900 : 49900, currency: mode === 'currency' ? 'USD' : 'CNY', revision: 4 } }
  const { container } = render(<CatalogCompletionReply completion={{ ...completion, publication }} onPublish={vi.fn()} />)
  expect(container).not.toHaveTextContent(/NaN|Infinity|∞/)
  if (mode === 'missing') { expect(screen.getByText(/缺少可核对的原商城售价/)).toBeVisible(); expect(screen.queryByText('差额')).not.toBeInTheDocument() }
  if (mode === 'zero') { expect(screen.getByText(/原售价为零/)).toBeVisible(); expect(screen.queryByText('涨跌幅')).not.toBeInTheDocument() }
  if (mode === 'currency') { expect(screen.getByText(/不计算跨币种差额/)).toBeVisible(); expect(screen.queryByText('差额')).not.toBeInTheDocument() }
  if (mode === 'unchanged') { expect(screen.getByText(/售价未变化/)).toBeVisible(); expect(screen.queryByText(/商品价格修改成功/)).not.toBeInTheDocument(); expect(screen.getByText('未变化 0%')).toBeVisible() }
})
