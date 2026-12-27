import { useCallback, useRef, useState } from 'react'

const TOP = 4

export function useConversationIntro(enabled: boolean, hasConversation: boolean, conversationKey: string | null) {
  const [visibility, setVisibility] = useState<{ conversationKey: string | null; expanded: boolean | null }>(() => ({ conversationKey, expanded: null }))
  // A new draft may be reached through deletion or browser navigation too.
  if (visibility.conversationKey !== conversationKey) setVisibility({ conversationKey, expanded: null })
  const revealed = visibility.conversationKey === conversationKey ? visibility.expanded : null
  const setRevealed = useCallback((expanded: boolean | null) => {
    setVisibility(previous => previous.conversationKey === conversationKey && previous.expanded === expanded
      ? previous : { conversationKey, expanded })
  }, [conversationKey])
  const previousTop = useRef(0)
  const direction = useRef(0)
  const touchY = useRef<number | null>(null)
  const active = enabled

  const reset = useCallback(() => {
    setRevealed(null)
    direction.current = 0
    previousTop.current = 0
    touchY.current = null
  }, [setRevealed])

  const collapse = useCallback(() => {
    setRevealed(false)
    direction.current = 0
    previousTop.current = 0
  }, [setRevealed])

  const recordAutomaticScroll = useCallback((top: number) => {
    previousTop.current = Math.max(0, top)
    direction.current = 0
  }, [])

  const scrollIntent = (delta: number, top: number) => {
    if (!active || delta === 0) return
    direction.current = Math.sign(delta)
    if (delta > 0) setRevealed(false)
    else if (top <= TOP) setRevealed(true)
  }

  const scrolled = (top: number) => {
    const current = Math.max(0, top)
    if (active) {
      if (current <= TOP && direction.current < 0) setRevealed(true)
      else if (current > previousTop.current) setRevealed(false)
    }
    previousTop.current = current
  }

  const touchStart = (y?: number) => { touchY.current = y ?? null }
  const touchMove = (y: number | undefined, top: number) => {
    if (y === undefined || touchY.current === null || Math.abs(touchY.current - y) < 4) return
    scrollIntent(touchY.current - y, top)
    touchY.current = y
  }
  const keyScroll = (key: string, top: number) => {
    if (['ArrowUp', 'PageUp', 'Home'].includes(key)) scrollIntent(-1, top)
    else if (['ArrowDown', 'PageDown', 'End', ' '].includes(key)) scrollIntent(1, top)
  }

  return { expanded: !active || (revealed ?? !hasConversation), collapse, reset, recordAutomaticScroll, scrollIntent, scrolled, touchStart, touchMove, keyScroll }
}
