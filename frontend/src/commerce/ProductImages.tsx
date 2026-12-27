import { useEffect, useRef, useState } from 'react'
import type { CommerceApi, ProductImage } from './api'
import { CommerceError } from './api'
import { ImageJobs } from './ImageJobs'
import { ProductPhoto } from './ProductPhoto'
import { SuccessNotice } from './SuccessNotice'
export { ProductPhoto } from './ProductPhoto'

export function ProductImages({ api, images, disabled, onChange, onActivity }: {
  api: CommerceApi; images: ProductImage[]; disabled: boolean
  onChange: (images: ProductImage[]) => void; onActivity: (busy: boolean) => void
}) {
  const [pending, setPending] = useState<{ file: File; id: string; uncertain?: boolean } | null>(null)
  const [busy, setBusy] = useState(false), [error, setError] = useState('')
  const [uploadedAsset, setUploadedAsset] = useState<string | null>(null), [uploadEvent, setUploadEvent] = useState('')
  const active = useRef<AbortController | null>(null), locked = useRef(false)
  const input = useRef<HTMLInputElement>(null)
  const [showJobs, setShowJobs] = useState(false)
  useEffect(() => () => { active.current?.abort() }, [])
  async function upload(request: { file: File; id: string; uncertain?: boolean }) {
    if (locked.current) return
    locked.current = true; onActivity(true); setPending(request); setBusy(true); setError('')
    setUploadedAsset(null)
    const controller = new AbortController(); active.current = controller
    try {
      const result = await api.uploadImage(request.file, request.id, controller.signal)
      if (controller.signal.aborted) return
      if (!images.some(image => image.asset_id === result.asset_id)) onChange([...images, { asset_id: result.asset_id, alt: `商品图片 ${images.length + 1}` }])
      setPending(null); onActivity(false)
      setUploadEvent(request.id); setUploadedAsset(result.asset_id)
    } catch (cause) {
      if (controller.signal.aborted) return
      setError(cause instanceof CommerceError ? cause.message : '图片上传结果暂时无法确认，请重试原图片。')
      const rejected = cause instanceof CommerceError && ([400, 403, 413, 422].includes(cause.status)
        || (!request.uncertain && cause.code === 'ASSET_CAPACITY_EXCEEDED' && cause.status === 429))
      if (rejected) { setPending(null); onActivity(false) }
      else setPending({ ...request, uncertain: true })
    } finally { locked.current = false; if (!controller.signal.aborted) setBusy(false) }
  }
  function move(index: number, delta: number) {
    const next = [...images]; [next[index], next[index + delta]] = [next[index + delta], next[index]]; onChange(next)
  }
  const editable = !disabled && !pending && !busy
  return <fieldset className="product-images"><legend>商品图片 <small>{images.length} / 8</small></legend>
    <p className="muted">第一张为主图。上传后保存草稿，再发布给顾客。支持静态 PNG、JPEG、WebP，每张不超过 10 MiB。</p>
    <div className="image-editor-grid">{images.map((image, index) => <div className="image-editor-item" key={image.asset_id}>
      <ProductPhoto image={image} />
      <label>图片说明 {index + 1}<input value={image.alt} maxLength={200} required disabled={!editable}
        onChange={event => onChange(images.map((item, i) => i === index ? { ...item, alt: event.target.value } : item))} /></label>
      <div className="image-actions"><button type="button" disabled={!editable || index === 0} onClick={() => move(index, -1)} aria-label={`前移图片 ${index + 1}`}>前移</button>
        <button type="button" disabled={!editable || index === images.length - 1} onClick={() => move(index, 1)} aria-label={`后移图片 ${index + 1}`}>后移</button>
        <button type="button" disabled={!editable} onClick={() => onChange(images.filter((_, i) => i !== index))} aria-label={`移除图片 ${index + 1}`}>移除</button></div>
    </div>)}</div>
    <input ref={input} type="file" hidden accept="image/png,image/jpeg,image/webp" aria-label="选择商品图片" disabled={!editable || images.length >= 8}
      onChange={event => { const file = event.target.files?.[0]; event.target.value = ''; if (file) void upload({ file, id: crypto.randomUUID() }) }} />
    <button type="button" disabled={!editable || images.length >= 8} onClick={() => input.current?.click()}>上传商品图片</button>
    {busy && <p role="status">正在上传和校验图片…</p>}
    {uploadedAsset && images.some(image => image.asset_id === uploadedAsset) && <SuccessNotice eventKey={`upload:${uploadEvent}`} title="图片上传成功" detail="已加入当前编辑内容，请保存草稿后发布给顾客。" />}
    {error && <p role="alert" className="safe-error">{error}</p>}
    {pending && !busy && <button type="button" onClick={() => void upload(pending)}>重试原图片</button>}
    <button type="button" aria-expanded={showJobs} disabled={!editable} onClick={() => setShowJobs(value => !value)}>生成 / 编辑图片</button>
    {showJobs && <ImageJobs api={api} images={images} disabled={!editable} onChange={onChange} onActivity={onActivity} />}
  </fieldset>
}
