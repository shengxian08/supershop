import { useSuccessFeedback } from './SuccessNotice'
import { useEffect, useRef, useState } from 'react'
import { CommerceError, privateImageUrl, type CommerceApi, type ImageJob, type ImageJobInput, type ImageJobSubmission, type ProductImage } from './api'

const statuses: Record<ImageJob['status'], string> = { queued: '排队中', running: '生成处理中', succeeded: '已完成', failed: '失败', cancelled: '已取消', interrupted: '已中断' }
const failures: Record<string, string> = {
  refused: '图片要求未通过供应商审核，请修改要求后再创建任务。',
  permission_revoked: '图片管理权限已撤销。', configuration_changed: '模型配置已变化，请核对后创建新任务。',
  queue_expired: '等待超时，任务未调用模型。', interrupted: '处理已中断，请先核对调用记录。',
  timeout: '等待供应商超时，调用费用可能已产生。', quota: '供应商额度不足。',
  authentication: '模型凭据不可用，请联系管理员。', invalid_response: '输出未通过校验，未保存为可用图片。',
  storage_unavailable: '图片未能保存，请联系管理员检查存储。', rate_limit: '图片处理达到限额。',
}
const activeJob = (job: ImageJob) => job.status === 'queued' || job.status === 'running'
const message = (cause: unknown) => cause instanceof CommerceError ? cause.message : '暂时无法确认操作结果，请刷新任务记录。'
export const imageJobAlt = (prompt: string) => [...prompt.replace(/\s+/gu, ' ').replace(/\p{C}/gu, '').trim()].slice(0, 200).join('') || '商品生成图片'

export function ImageJobs({ api, images, disabled, onChange, onActivity }: {
  api: CommerceApi; images: ProductImage[]; disabled: boolean
  onChange: (images: ProductImage[]) => void; onActivity: (busy: boolean) => void
}) {
  const success = useSuccessFeedback()
  const [jobs, setJobs] = useState<ImageJob[]>([]), [error, setError] = useState('')
  const [prompt, setPrompt] = useState(''), [operation, setOperation] = useState<ImageJobInput['operation']>('generate')
  const [size, setSize] = useState<ImageJobInput['size']>('1024x1024'), [quality, setQuality] = useState<ImageJobInput['quality']>('medium')
  const [selected, setSelected] = useState<string[]>([]), [pending, setPending] = useState<ImageJobSubmission | null>(null)
  const [busy, setBusy] = useState(false), [refresh, setRefresh] = useState(0), [loaded, setLoaded] = useState(false)
  const action = useRef<AbortController | null>(null), locked = useRef(false), sequence = useRef(0)
  const inputIds = selected.filter(id => images.some(image => image.asset_id === id))
  useEffect(() => () => { action.current?.abort() }, [])
  useEffect(() => {
    const controller = new AbortController(), version = ++sequence.current
    let timer: ReturnType<typeof setTimeout> | undefined
    async function load() {
      try {
        const result = await api.imageJobs(controller.signal)
        if (controller.signal.aborted || version !== sequence.current) return
        setJobs(result); setLoaded(true)
        if (result.some(activeJob)) timer = setTimeout(() => void load(), 2000)
      } catch (cause) {
        if (!controller.signal.aborted && version === sequence.current) { setError(message(cause)); setLoaded(true) }
      }
    }
    void load()
    return () => { controller.abort(); clearTimeout(timer) }
  }, [api, refresh])
  function received(job: ImageJob) {
    ++sequence.current
    setJobs(current => [job, ...current.filter(item => item.job_id !== job.job_id)].slice(0, 20))
  }
  async function submit(request: ImageJobSubmission) {
    if (locked.current) return
    const uncertain = pending !== null
    locked.current = true; ++sequence.current; setBusy(true); setPending(request); setError(''); onActivity(true)
    const controller = new AbortController(); action.current = controller
    try {
      const job = await api.submitImageJob(request, controller.signal)
      if (controller.signal.aborted) return
      success({ eventKey: `image-job:${request.client_request_id}`, title: uncertain ? '原图片任务已确认' : '图片任务提交成功', detail: '任务请求已记录，生成结果请以任务状态为准。' })
      received(job); setPending(null); onActivity(false)
    } catch (cause) {
      if (controller.signal.aborted) return
      setError(message(cause))
      if (cause instanceof CommerceError && ([400, 403, 413, 422].includes(cause.status)
        || (!uncertain && (cause.code === 'IMAGE_MODEL_UNAVAILABLE' || (cause.status === 429 && cause.code === 'ASSET_CAPACITY_EXCEEDED'))))) {
        setPending(null); onActivity(false)
      }
    } finally { locked.current = false; if (!controller.signal.aborted) { setBusy(false); setRefresh(value => value + 1) } }
  }
  async function cancel(job: ImageJob) {
    if (locked.current) return
    locked.current = true; ++sequence.current; setBusy(true); setError('')
    const controller = new AbortController(); action.current = controller
    try { const result = await api.cancelImageJob(job.job_id, controller.signal); if (!controller.signal.aborted) { if (result.status === 'cancelled') success({ eventKey: `image-cancel:${job.job_id}`, title: '图片任务已取消', detail: '取消不代表供应商退款。' }); received(result) } }
    catch (cause) { if (!controller.signal.aborted) setError(message(cause)) }
    finally { locked.current = false; if (!controller.signal.aborted) { setBusy(false); setRefresh(value => value + 1) } }
  }
  return <section className="image-jobs" aria-label="图片生成与编辑">
    <p className="muted">提交后由独立图片模型处理，可能产生调用费用。完成的图片可预览并加入草稿。取消不代表供应商退款。</p>
    <fieldset disabled={disabled || busy || pending !== null} className="image-job-input"><legend>创建图片任务</legend>
      <div className="image-job-options">
        <label>处理方式<select value={operation} onChange={event => setOperation(event.target.value as ImageJobInput['operation'])}>
          <option value="generate">生成新图片</option><option value="edit">编辑已有图片</option></select></label>
        <label>输出尺寸<select value={size} onChange={event => setSize(event.target.value as ImageJobInput['size'])}>
          <option value="1024x1024">正方形 1024 × 1024</option><option value="1536x1024">横图 1536 × 1024</option><option value="1024x1536">竖图 1024 × 1536</option></select></label>
        <label>图片质量<select value={quality} onChange={event => setQuality(event.target.value as ImageJobInput['quality'])}>
          <option value="low">低</option><option value="medium">中</option><option value="high">高</option></select></label>
      </div>
      {operation === 'edit' && <div className="image-job-references"><p>选择 1–4 张草稿图片作为编辑输入。</p>
        {images.length === 0 && <p>请先上传商品图片。</p>}
        {images.map((image, index) => <label key={image.asset_id}><input type="checkbox" checked={inputIds.includes(image.asset_id)}
          disabled={!inputIds.includes(image.asset_id) && inputIds.length >= 4}
          onChange={event => setSelected(event.target.checked ? [...inputIds, image.asset_id] : inputIds.filter(id => id !== image.asset_id))} />图片 {index + 1}：{image.alt}</label>)}
      </div>}
      <label>图片要求<textarea value={prompt} maxLength={4000} rows={3} placeholder="描述商品、背景、构图与需要保留的细节…" onChange={event => setPrompt(event.target.value)} /></label>
      <button type="button" disabled={!prompt.trim() || (operation === 'edit' && inputIds.length === 0)} onClick={() => void submit({
        client_request_id: crypto.randomUUID(), input: { prompt, operation, input_asset_ids: operation === 'edit' ? inputIds : [], size, quality, output_format: 'png', background: 'opaque' },
      })}>提交图片任务</button>
    </fieldset>
    {busy && <p role="status">正在确认任务状态…</p>}
    {error && <p role="alert" className="safe-error">{error}</p>}
    {pending && !busy && <button type="button" onClick={() => void submit(pending)}>重试原任务请求</button>}
    <div className="image-actions"><strong>最近 20 个图片任务</strong><button type="button" disabled={busy} onClick={() => setRefresh(value => value + 1)}>刷新任务</button></div>
    {!loaded && <p role="status">正在读取任务…</p>}
    {loaded && jobs.length === 0 && !error && <p className="muted">还没有图片任务。</p>}
    <div className="image-job-list">{jobs.map(job => <article className="image-job-card" key={job.job_id}>
      <div className="image-actions"><strong>{job.input.operation === 'generate' ? '生成图片' : '编辑图片'}</strong><span role="status">{statuses[job.status]}</span></div>
      <p className="image-job-prompt">{job.input.prompt}</p>
      <small>{new Date(job.created_at).toLocaleString('zh-CN')} · {job.input.size} · {job.model}</small>
      {job.status === 'succeeded' && job.output_asset_id && <>
        <img className="image-job-output" src={privateImageUrl(job.output_asset_id)} alt={job.input.prompt.slice(0, 200)} loading="lazy" />
        <button type="button" disabled={disabled || busy || pending !== null || images.length >= 8 || images.some(image => image.asset_id === job.output_asset_id)}
          onClick={() => { onChange([...images, { asset_id: job.output_asset_id!, alt: imageJobAlt(job.input.prompt) }]); success({ eventKey: `image-adopt:${crypto.randomUUID()}`, title: '图片已加入编辑内容', detail: '请保存草稿后发布给顾客。' }) }}>
          {images.some(image => image.asset_id === job.output_asset_id) ? '已加入草稿' : '加入商品草稿'}</button>
      </>}
      {job.error_code && job.status !== 'cancelled' && <p className="safe-error">{failures[job.error_code] ?? '任务未完成，请核对调用记录后再创建新任务。'}</p>}
      {activeJob(job) && <button type="button" disabled={busy || pending !== null} onClick={() => void cancel(job)}>取消任务</button>}
      <details><summary>输入与调用记录</summary>
        <p>模型：{job.model} · 质量：{({ low: '低', medium: '中', high: '高' })[job.input.quality]} · 格式：{job.input.output_format}</p>
        {job.input.input_asset_ids.length > 0 && <div className="image-job-input-previews">{job.input.input_asset_ids.map((id, index) => <img key={id} src={privateImageUrl(id)} alt={`编辑输入 ${index + 1}`} loading="lazy" />)}</div>}
        <p>{job.usage ? `用量：输入 ${job.usage.input_tokens} / 输出 ${job.usage.output_tokens} tokens` : '用量：暂无记录'}</p>
        <p>任务标识：{job.job_id}</p><p>供应商请求标识：{job.provider_request_id ?? '暂无记录'}</p>
      </details>
    </article>)}</div>
  </section>
}
