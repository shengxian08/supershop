import { useEffect, useState } from 'react'
import type { ProductImage } from './api'
import { createCommerceApi, privateImageUrl, publishedImageUrl } from './api'
import { displayProductName } from '../components/resultFormatting'

export function ProductPhoto({ image, productId, className = '' }: { image: ProductImage; productId?: string; className?: string }) {
  const src = productId ? publishedImageUrl(productId, image.asset_id) : privateImageUrl(image.asset_id)
  const [failedSrc, setFailedSrc] = useState<string | null>(null)
  return failedSrc === src ? <div className={`photo-unavailable ${className}`} role="img" aria-label={displayProductName(image.alt)}>图片暂不可用</div>
    : <img className={className} src={src} alt={displayProductName(image.alt)} loading="lazy" decoding="async" onError={() => setFailedSrc(src)} />
}

export function ProductThumbnail({ product, className = '' }: { product: { product_id: string; name: string; images?: ProductImage[] | null }; className?: string }) {
  const { product_id: id, images } = product
  const [legacy, setLegacy] = useState<{ id: string; images: ProductImage[] } | null>(null)
  useEffect(() => {
    if (images != null) return
    const controller = new AbortController()
    void createCommerceApi().published(id, controller.signal).then(value => {
      if (!controller.signal.aborted) setLegacy({ id, images: value.product_id === id ? value.images : [] })
    }).catch(() => { if (!controller.signal.aborted) setLegacy({ id, images: [] }) })
    return () => controller.abort()
  }, [id, images])
  const loading = images == null && legacy?.id !== id
  const image = (images ?? (legacy?.id === id ? legacy.images : []))[0]
  return <div className={`product-thumbnail ${className}`}>
    {image ? <ProductPhoto image={image} productId={product.product_id} />
      : <span className="photo-unavailable" role="img" aria-label={`${displayProductName(product.name)}${loading ? '正在读取商品图片' : '暂无商品图片'}`}>{loading ? '加载图片…' : '暂无商品图片'}</span>}
  </div>
}
