import { useEffect, useState } from 'react'
import type { ProductSpecifications as Specifications } from '../api/productSpecifications'
import { createCommerceApi } from '../commerce/api'
import { readableSpecification, readableValue } from './resultFormatting'
import { watchProductPublication } from '../commerce/productPublication'

const nonElectronic = new Set(['cushion', 'vase', 'table', 'cup', 'umbrella', 'bag', 'diffuser'])
const knownTypes = new Set(['headphones', 'speaker', 'keyboard', 'charger', 'lamp', ...nonElectronic])
export function ProductSpecifications({ product, refreshPublished = true }: { product: { product_id: string; specifications?: Specifications | null }; refreshPublished?: boolean }) {
  const { product_id: id, specifications: snapshot } = product
  const [generation, setGeneration] = useState(0)
  const needsRead = refreshPublished || generation > 0
  const [published, setPublished] = useState<{ id: string; specs: Specifications } | null>(null)
  useEffect(() => {
    const refresh = () => { if (!document.hidden) setGeneration(value => value + 1) }
    const stop = watchProductPublication(id, () => setGeneration(value => value + 1))
    window.addEventListener('focus', refresh)
    document.addEventListener('visibilitychange', refresh)
    return () => { stop(); window.removeEventListener('focus', refresh); document.removeEventListener('visibilitychange', refresh) }
  }, [id])
  useEffect(() => {
    if (!needsRead) return
    const controller = new AbortController()
    void createCommerceApi().published(id, controller.signal).then(value => {
      const specs = value.specifications
      const empty = specs && Object.entries(specs).every(([key, field]) => key === 'source' || field == null || Array.isArray(field) && !field.length)
      if (!controller.signal.aborted && value.product_id === id && specs && (specs.source || empty)) {
        setPublished({ id, specs })
      }
    }).catch(() => { /* Keep the sourced snapshot when current published facts are unavailable. */ })
    return () => controller.abort()
  }, [id, needsRead, generation])
  const current = needsRead && published?.id === id ? published.specs : null
  const specifications = current ?? snapshot
  const type = specifications?.product_type
  const nonHeadphone = !!type && knownTypes.has(type) && type !== 'headphones'
  const battery = type && nonElectronic.has(type) ? '不适用'
    : specifications?.battery_hours === 0 ? '无内置电池' : readableValue('battery_hours', specifications?.battery_hours)
  return <div className="product-specification-section">
    <dl className="product-specifications">
      <div><dt>商品类型</dt><dd>{readableSpecification(type)}</dd></div>
      <div><dt>佩戴方式</dt><dd>{nonHeadphone ? '不适用' : readableSpecification(specifications?.wearing_style)}</dd></div>
      <div><dt>材质</dt><dd>{specifications?.material || '待确认'}</dd></div>
      <div><dt>尺寸</dt><dd>{specifications?.dimensions || '待确认'}</dd></div>
      <div><dt>重量</dt><dd>{readableValue('weight_g', specifications?.weight_g)}</dd></div>
      <div><dt>续航</dt><dd>{battery}</dd></div>
      <div><dt>降噪</dt><dd>{nonHeadphone ? '不适用' : readableValue('noise_cancelling', specifications?.noise_cancelling)}</dd></div>
      <div><dt>适用场景</dt><dd>{readableValue('use_cases', specifications?.use_cases)}</dd></div>
    </dl>
  </div>
}
