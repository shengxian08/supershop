import { useEffect, useId, useLayoutEffect, useRef, useState } from 'react'
import type { SourceFile, SourceReference } from './catalog'
import type { LearningNotes, ModuleGuide } from './learningTypes'
import { SourceLine } from './SourceInspector'

type CodePreview = { id: string; via: 'pointer' | 'focus' | 'toggle'; trigger: HTMLButtonElement }

export function LearningExplanation({ notes, reference, file, focusBlock }: { notes: LearningNotes; reference: SourceReference; file: SourceFile; focusBlock: (id: string) => void }) {
  const [open, setOpen] = useState(false)
  const [preview, setPreview] = useState<CodePreview | null>(null)
  const previewPanel = useRef<HTMLDivElement>(null)
  const previewId = useId()

  useLayoutEffect(() => {
    const panel = previewPanel.current
    const row = panel?.parentElement
    const log = panel?.closest('.reference-log')
    if (!panel || !row || !log || preview?.via === 'toggle') return

    const positionPreview = () => {
      const top = Math.max(8, log.getBoundingClientRect().top + 8)
      const room = Math.floor(row.getBoundingClientRect().top - top)
      panel.dataset.placement = room >= 96 ? 'above' : 'inline'
      panel.style.setProperty('--learning-preview-room', `${room}px`)
    }
    positionPreview()
    window.addEventListener('scroll', positionPreview, { passive: true })
    window.addEventListener('resize', positionPreview)
    return () => {
      window.removeEventListener('scroll', positionPreview)
      window.removeEventListener('resize', positionPreview)
    }
  }, [preview])

  useEffect(() => {
    if (!preview) return
    const dismiss = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return
      if (previewPanel.current?.contains(document.activeElement)) preview.trigger.focus({ preventScroll: true })
      setPreview(null)
    }
    window.addEventListener('keydown', dismiss)
    return () => window.removeEventListener('keydown', dismiss)
  }, [preview])

  return <section className="reference-learning" aria-label="本步源码讲解">
    <button className="learning-toggle" type="button" aria-expanded={open} onClick={() => { setOpen(!open); setPreview(null) }}>
      {open ? '▾' : '▸'} 关键代码说明 · {notes.blocks.length} 个重点
    </button>
    {open && <div className="learning-explanation">
      <p><strong>这一步做什么</strong>{notes.purpose}</p>
      <ol>{notes.blocks.map(block => {
        const range = reference.highlights?.find(item => item.id === block.id)
        const showPreview = Boolean(range && preview?.id === block.id)
        return <li key={block.id}
          onPointerLeave={event => {
            if (event.pointerType !== 'mouse' || previewPanel.current?.matches(':focus-visible')) return
            setPreview(current => current?.id === block.id && current.via === 'pointer' ? null : current)
          }}
          onBlur={event => {
            if (event.currentTarget.contains(event.relatedTarget)) return
            const hovering = event.currentTarget.matches(':hover')
            setPreview(current => current?.id === block.id && (current.via === 'focus' || (current.via === 'pointer' && !hovering)) ? null : current)
          }}>
          <div className="learning-block">
            <div className="learning-block-copy">
              <button className="learning-block-button" type="button"
                onPointerEnter={event => {
                  if (!range || event.pointerType !== 'mouse' || previewPanel.current?.matches(':focus-visible')) return
                  // Keyboard scrolling can fire pointer-enter under a stationary cursor.
                  if (preview?.via === 'focus' && preview.trigger.matches(':focus-visible')) return
                  const trigger = event.currentTarget
                  setPreview(current => current?.id === block.id ? current : { id: block.id, via: 'pointer', trigger })
                }}
                onFocus={event => {
                  if (range && event.currentTarget.matches(':focus-visible')) setPreview({ id: block.id, via: 'focus', trigger: event.currentTarget })
                }}
                onClick={() => { setPreview(null); focusBlock(block.id) }}>
                {block.title}{range && <span> L{range.start}–{range.end}</span>}
              </button>
              {range && <button className="learning-preview-toggle" type="button" aria-expanded={showPreview} aria-controls={showPreview ? previewId : undefined} onClick={event => {
                const trigger = event.currentTarget
                setPreview(current => current?.id === block.id ? null : { id: block.id, via: 'toggle', trigger })
              }}>预览源码</button>}
              <p>{block.explanation}</p>
            </div>
            {showPreview && range && <div className="learning-code-preview" id={previewId} role="region" aria-label="源码预览" tabIndex={0} ref={previewPanel}>
              <div className="learning-preview-heading"><span>{reference.path}</span><span>L{range.start}–{range.end}</span></div>
              <code>{file.content.split('\n').slice(range.start - 1, range.end).map((line, offset) => {
                const number = range.start + offset
                return <SourceLine key={number} line={line} number={number} highlighted />
              })}</code>
            </div>}
          </div>
        </li>
      })}</ol>
      <p className="learning-why"><strong>为什么这样写</strong>{notes.why}</p>
      <div className="learning-next"><strong>接下来：{notes.next.module}</strong><p>{notes.next.description}</p><small>传递：{notes.next.data}</small></div>
    </div>}
  </section>
}

export function ModuleExplanation({ guide }: { guide: ModuleGuide }) {
  return <section className="reference-module-guide" aria-label="当前模块说明"><p><strong>关键函数：</strong><code>{guide.functionName}</code></p><p>{guide.description}</p><p><strong>接收：</strong>{guide.input}</p><p><strong>提供：</strong>{guide.output}</p><small>这里浏览的是模块职责与源码，不对应一次业务调用；讲解进度保持不变。</small></section>
}
