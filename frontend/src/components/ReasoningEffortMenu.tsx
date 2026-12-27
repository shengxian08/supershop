import { useEffect, useId, useRef, useState } from 'react'
import type { KeyboardEvent } from 'react'
import type { ReasoningEffort } from '../api/contracts'
import { Icon } from './Icon'
import { announceComposerMenu, listenForOtherComposerMenus } from './composerMenus'
import './reasoning-effort-menu.css'

const options: { value: ReasoningEffort; label: string; description: string }[] = [
  { value: 'low', label: '低', description: '快速响应' },
  { value: 'medium', label: '中', description: '轻量推理' },
  { value: 'high', label: '高', description: '深入推理' },
  { value: 'xhigh', label: '超高', description: '最大推理' },
]

function StrengthBars({ level }: { level: number }) {
  return <span className="reasoning-effort-bars" aria-hidden="true">{[1, 2, 3, 4].map(bar => <span key={bar} data-filled={bar <= level} />)}</span>
}

export function ReasoningEffortMenu({ value, onChange, disabled = false }: {
  value: ReasoningEffort; onChange: (value: ReasoningEffort) => void; disabled?: boolean
}) {
  const [open, setOpen] = useState(false), [offset, setOffset] = useState(0)
  const root = useRef<HTMLDivElement>(null), trigger = useRef<HTMLButtonElement>(null)
  const id = useId(), selected = options.findIndex(option => option.value === value)
  const expanded = open && !disabled, current = options[selected]

  function focusOption(index: number) {
    requestAnimationFrame(() => root.current?.querySelectorAll<HTMLButtonElement>('[role="menuitemradio"]')[index]?.focus())
  }
  function show() {
    if (disabled) return
    announceComposerMenu(id)
    const bounds = trigger.current?.getBoundingClientRect()
    if (bounds) {
      const menuWidth = Math.min(248, window.innerWidth - 32), left = bounds.right - menuWidth
      setOffset(Math.max(16, Math.min(left, window.innerWidth - 16 - menuWidth)) - left)
    }
    setOpen(true); focusOption(selected)
  }
  function choose(effort: ReasoningEffort) {
    onChange(effort); setOpen(false); trigger.current?.focus()
  }
  function navigate(event: KeyboardEvent<HTMLDivElement>) {
    if (disabled || !['ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return
    event.preventDefault()
    if (!expanded) { show(); return }
    const rows = [...(root.current?.querySelectorAll<HTMLButtonElement>('[role="menuitemradio"]') ?? [])]
    const focused = rows.indexOf(document.activeElement as HTMLButtonElement)
    const next = event.key === 'Home' ? 0 : event.key === 'End' ? rows.length - 1 : focused < 0 ? selected
      : (focused + (event.key === 'ArrowUp' || event.key === 'ArrowLeft' ? -1 : 1) + rows.length) % rows.length
    rows[next]?.focus()
  }
  useEffect(() => listenForOtherComposerMenus(id, () => setOpen(false)), [id])
  useEffect(() => {
    if (disabled) { setOpen(false); return }
    if (!expanded) return
    const outside = (event: PointerEvent) => { if (!root.current?.contains(event.target as Node)) setOpen(false) }
    const escape = (event: globalThis.KeyboardEvent) => {
      if (event.key === 'Escape') { event.preventDefault(); setOpen(false); trigger.current?.focus() }
    }
    const resize = () => setOpen(false)
    document.addEventListener('pointerdown', outside); document.addEventListener('keydown', escape)
    window.addEventListener('resize', resize)
    return () => {
      document.removeEventListener('pointerdown', outside); document.removeEventListener('keydown', escape)
      window.removeEventListener('resize', resize)
    }
  }, [disabled, expanded])

  return <div className="reasoning-effort" ref={root} onKeyDown={navigate} onBlur={event => { if (!event.currentTarget.contains(event.relatedTarget)) setOpen(false) }}>
    <button ref={trigger} type="button" className="reasoning-effort-trigger" disabled={disabled}
      aria-label={`推理强度：${current.label}`} aria-haspopup="menu" aria-expanded={expanded} aria-controls={expanded ? id : undefined}
      onClick={() => expanded ? setOpen(false) : show()}>
      <StrengthBars level={selected + 1} /><span>{current.label}</span><Icon name="down" />
    </button>
    {expanded && <div className="reasoning-effort-menu" id={id} role="menu" aria-label="推理强度" aria-orientation="vertical" style={{ transform: `translateX(${offset}px)` }}>
      <span className="reasoning-effort-heading">推理强度</span>
      {options.map((option, index) => <button key={option.value} type="button" role="menuitemradio" aria-label={option.label}
        aria-describedby={`${id}-${option.value}`} aria-checked={value === option.value} tabIndex={value === option.value ? 0 : -1}
        className="reasoning-effort-option" onClick={() => choose(option.value)}>
        <StrengthBars level={index + 1} /><span className="reasoning-effort-copy"><strong>{option.label}</strong><small id={`${id}-${option.value}`}>{option.description}</small></span>
        <span className="reasoning-effort-check" aria-hidden="true">{value === option.value && <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><path d="m5 12 4 4L19 6" /></svg>}</span>
      </button>)}
    </div>}
  </div>
}
