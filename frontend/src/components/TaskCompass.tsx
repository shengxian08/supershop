import { useEffect, useId, useRef, useState } from 'react'
import type { KeyboardEvent } from 'react'
import type { TaskMode } from '../api/taskOutcome'
import { Icon } from './Icon'
import type { IconName } from './Icon'
import { announceComposerMenu, listenForOtherComposerMenus } from './composerMenus'
import './task-compass.css'

type Direction = { value: TaskMode | ''; label: string; icon: IconName; position: string }
const directions: Direction[] = [
  { value: 'shopping', label: '多条件选购', icon: 'product', position: 'left' },
  { value: '', label: '自动识别', icon: 'compass', position: 'center' },
  { value: 'aftersales', label: '售后助手', icon: 'shield', position: 'right' },
]
const merchantDirection: Direction = { value: 'merchant_ops', label: '商品内容与运营', icon: 'tag', position: 'bottom' }

export function TaskCompass({ value, onChange, disabled = false, merchant = false }: {
  value: TaskMode | ''; onChange: (value: TaskMode | '') => void; disabled?: boolean; merchant?: boolean
}) {
  const [open, setOpen] = useState(false), [offset, setOffset] = useState(0)
  const root = useRef<HTMLDivElement>(null), trigger = useRef<HTMLButtonElement>(null)
  const closeTimer = useRef<number | null>(null)
  const id = useId(), expanded = open && !disabled
  const options = merchant ? [...directions, merchantDirection] : directions
  const current = options.find(option => option.value === value) ?? directions[1]

  function show() {
    if (disabled) return
    announceComposerMenu(id)
    if (closeTimer.current !== null) window.clearTimeout(closeTimer.current)
    const bounds = trigger.current?.getBoundingClientRect()
    if (bounds) {
      const center = bounds.left + bounds.width / 2, halfWidth = Math.min(324, window.innerWidth - 32) / 2
      setOffset(Math.max(16 + halfWidth, Math.min(center, window.innerWidth - 16 - halfWidth)) - center)
    }
    setOpen(true)
  }
  function leave() {
    if (closeTimer.current !== null) window.clearTimeout(closeTimer.current)
    closeTimer.current = window.setTimeout(() => {
      if (!root.current?.querySelector('[role="menu"]')?.contains(document.activeElement)) setOpen(false)
    }, 140)
  }
  function choose(mode: TaskMode | '') {
    onChange(mode); trigger.current?.focus(); setOpen(false)
  }
  function navigate(event: KeyboardEvent<HTMLDivElement>) {
    if (!['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'Home', 'End'].includes(event.key) || disabled) return
    event.preventDefault(); show()
    const key = event.key
    requestAnimationFrame(() => {
      const buttons = [...(root.current?.querySelectorAll<HTMLButtonElement>('[role="menuitemradio"]') ?? [])]
      const index = buttons.indexOf(document.activeElement as HTMLButtonElement)
      const next = key === 'Home' ? 0 : key === 'End' ? buttons.length - 1 : index < 0
        ? Math.max(0, options.findIndex(option => option.value === value))
        : (index + (key === 'ArrowLeft' || key === 'ArrowUp' ? -1 : 1) + buttons.length) % buttons.length
      buttons[next]?.focus()
    })
  }
  useEffect(() => listenForOtherComposerMenus(id, () => setOpen(false)), [id])
  useEffect(() => {
    if (!expanded) return
    const outside = (event: PointerEvent) => { if (!root.current?.contains(event.target as Node)) setOpen(false) }
    const escape = (event: globalThis.KeyboardEvent) => {
      if (event.key !== 'Escape') return
      event.preventDefault()
      if (root.current?.contains(document.activeElement)) trigger.current?.focus()
      setOpen(false)
    }
    const resize = () => setOpen(false)
    document.addEventListener('pointerdown', outside); document.addEventListener('keydown', escape)
    window.addEventListener('resize', resize)
    return () => {
      document.removeEventListener('pointerdown', outside); document.removeEventListener('keydown', escape)
      window.removeEventListener('resize', resize)
    }
  }, [expanded])
  useEffect(() => () => { if (closeTimer.current !== null) window.clearTimeout(closeTimer.current) }, [])

  return <div className="task-compass" ref={root} data-open={expanded} onKeyDown={navigate}
    onPointerEnter={event => { if (event.pointerType === 'mouse') show() }}
    onPointerLeave={event => { if (event.pointerType === 'mouse') leave() }}
    onBlur={event => { if (!event.currentTarget.contains(event.relatedTarget)) setOpen(false) }}>
    <button className="task-compass-trigger" ref={trigger} type="button" disabled={disabled} data-mode={value || 'auto'}
      aria-label={`任务方向：${current.label}`} aria-haspopup="menu" aria-expanded={expanded} aria-controls={expanded ? id : undefined}
      onClick={show} onFocus={show}><Icon name="compass" /></button>
    {expanded && <div className="task-compass-menu" role="menu" aria-label="任务方向" id={id} style={{ marginLeft: offset }}>
      <span className="task-compass-axis" aria-hidden="true" />
      {options.map(option => <button type="button" key={option.value} role="menuitemradio" aria-checked={value === option.value}
        tabIndex={value === option.value ? 0 : -1} className={`task-compass-option task-compass-${option.position}`} onClick={() => choose(option.value)}>
        <span className="task-compass-node" aria-hidden="true"><Icon name={option.icon} /></span>
        <span>{option.label}</span>
      </button>)}
    </div>}
  </div>
}
