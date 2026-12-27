import { StrictMode } from 'react'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { act, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useProposalAutoReveal } from './useProposalAutoReveal'

type Entry = { proposalId?: string; ready: boolean; enabled: boolean }

let viewportHeight: number, contentHeight: number, pageTop: number, comparisonTop: number, actionsTop: number
let frames: Map<number, FrameRequestCallback>, frameId: number, reduced: boolean
let media: MediaQueryList, mediaEvents: EventTarget, rectReads: number
let initialized: WeakSet<HTMLElement>, writes: number[]

function scrollport(node: HTMLDivElement | null) {
  if (!node || initialized.has(node)) return
  initialized.add(node)
  Object.defineProperties(node, {
    clientHeight: { configurable: true, get: () => viewportHeight },
    scrollHeight: { configurable: true, get: () => Math.max(viewportHeight, contentHeight + Number.parseFloat(node.querySelector<HTMLElement>('[data-testid="reveal-space"]')?.style.height || '0')) },
  })
  node.scrollTop = node.dataset.testid === 'outer-scroll' ? 300 : 620
  node.scrollTo = options => {
    const top = typeof options === 'object' ? options.top ?? node.scrollTop : Number(options)
    node.scrollTop = Math.max(0, Math.min(node.scrollHeight - viewportHeight, top))
    writes.push(node.scrollTop)
  }
}

function Harness(props: Partial<Entry> & { innerOverflow?: 'auto' | 'hidden'; outerOverflow?: 'auto' | 'hidden'; actions?: boolean; revealSpace?: boolean; onConfirm?: () => void; editor?: boolean }) {
  const { ready = true, enabled = true, innerOverflow = 'auto', outerOverflow = 'auto', actions = true, onConfirm = () => {} } = props
  const proposalId = 'proposalId' in props ? props.proposalId : 'selected'
  const { panelRef, actionsRef, revealSpaceRef } = useProposalAutoReveal({ proposalId, ready, enabled, ...(props.editor ? { entrySelector: '.catalog-editor-content', startAtTop: true } : {}) })
  return <div data-testid="outer-scroll" ref={scrollport} style={{ overflowY: outerOverflow }}>
    <div data-testid="inner-scroll" ref={scrollport} style={{ overflowY: innerOverflow }}>
      <main className={props.editor ? 'catalog-editor-content' : 'catalog-proposal-page'} tabIndex={-1} data-testid="page">
        <h1>商品提案</h1>
        <section className="proposal-panel" ref={panelRef} data-testid="panel">
          <button type="button">刷新提案</button>
          <div className="proposal-comparison" data-testid="comparison">商品修改对比</div>
          {actions && <div className="proposal-actions" ref={actionsRef} data-testid="actions">
            <button type="button" onClick={onConfirm}>确认执行</button>
            <input aria-label="补充信息" />
          </div>}
          {props.revealSpace !== false && <div ref={revealSpaceRef} data-testid="reveal-space" aria-hidden="true" />}
        </section>
      </main>
    </div>
  </div>
}

function rect(top: number, height = 0): DOMRect {
  return { top, bottom: top + height, left: 0, right: 900, width: 900, height, x: 0, y: top, toJSON: () => ({}) }
}

function currentScrollport() {
  const inner = screen.getByTestId('inner-scroll')
  if (inner.style.overflowY === 'auto') return inner
  const outer = screen.getByTestId('outer-scroll')
  return outer.style.overflowY === 'auto' ? outer : (document.scrollingElement ?? document.documentElement) as HTMLElement
}

function frame(time: number) {
  act(() => {
    const pending = [...frames.values()]
    frames.clear()
    pending.forEach(callback => callback(time))
  })
}

function finish() {
  act(() => vi.advanceTimersByTime(1000))
  frame(0); frame(500); frame(1000)
}

beforeEach(() => {
  vi.useFakeTimers()
  viewportHeight = 600; contentHeight = 2200; pageTop = 0; comparisonTop = 430; actionsTop = 1460
  frames = new Map(); frameId = 0; reduced = false; rectReads = 0
  initialized = new WeakSet(); writes = []
  mediaEvents = new EventTarget()
  media = {
    get matches() { return reduced },
    media: '(prefers-reduced-motion: reduce)', onchange: null,
    addEventListener: mediaEvents.addEventListener.bind(mediaEvents),
    removeEventListener: mediaEvents.removeEventListener.bind(mediaEvents),
    dispatchEvent: mediaEvents.dispatchEvent.bind(mediaEvents),
    addListener: vi.fn(), removeListener: vi.fn(),
  }
  vi.stubGlobal('matchMedia', () => media)
  vi.stubGlobal('requestAnimationFrame', (callback: FrameRequestCallback) => { frames.set(++frameId, callback); return frameId })
  vi.stubGlobal('cancelAnimationFrame', (id: number) => { frames.delete(id) })
  vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
    rectReads++
    if (this.dataset.testid?.endsWith('-scroll')) return rect(80, viewportHeight)
    const top = currentScrollport().scrollTop
    if (this.dataset.testid === 'page') return rect(80 + pageTop - top, contentHeight)
    if (this.dataset.testid === 'panel') return rect(300 - top, contentHeight - 220)
    if (this.dataset.testid === 'comparison') return rect(80 + comparisonTop - top, actionsTop - comparisonTop)
    if (this.dataset.testid === 'actions') return rect(80 + actionsTop - top, 70)
    if (this.dataset.testid === 'reveal-space') return rect(80 + contentHeight - top, Number.parseFloat(this.style.height || '0'))
    return rect(0)
  })
})

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

describe('selected proposal automatic reveal', () => {
  it('shows the page top first, pauses, then eases toward visible actions without changing focus or confirming', () => {
    const onConfirm = vi.fn()
    render(<Harness onConfirm={onConfirm} />)
    const scroller = currentScrollport()
    expect(scroller.scrollTop).toBe(0)
    expect(screen.getByTestId('outer-scroll').scrollTop).toBe(300)
    expect(document.activeElement).toBe(document.body)
    act(() => vi.advanceTimersByTime(999))
    expect(scroller.scrollTop).toBe(0)
    expect(frames.size).toBe(0)
    act(() => vi.advanceTimersByTime(1))
    const measured = rectReads
    frame(0); frame(250)
    expect(scroller.scrollTop).toBeCloseTo(954 * 0.15625)
    frame(500)
    expect(scroller.scrollTop).toBeCloseTo(477)
    frame(1000)
    expect(scroller.scrollTop).toBe(954)
    expect(rectReads).toBe(measured)
    expect(screen.getByTestId('actions').getBoundingClientRect().bottom).toBe(656)
    expect(document.activeElement).toBe(document.body)
    expect(onConfirm).not.toHaveBeenCalled()
    expect(frames.size).toBe(0)
  })

  it('uses the real scrolling ancestor and leaves a hidden overflow wrapper alone', () => {
    render(<Harness innerOverflow="hidden" />)
    expect(screen.getByTestId('inner-scroll').scrollTop).toBe(620)
    expect(screen.getByTestId('outer-scroll').scrollTop).toBe(0)
    finish()
    expect(screen.getByTestId('outer-scroll').scrollTop).toBe(954)
    expect(screen.getByTestId('inner-scroll').scrollTop).toBe(620)
  })

  it('starts at the page heading when earlier content shares its scroll container', () => {
    pageTop = 120
    render(<Harness />)
    expect(currentScrollport().scrollTop).toBe(120)
    expect(screen.getByTestId('page').getBoundingClientRect().top).toBe(80)
    finish()
    expect(currentScrollport().scrollTop).toBe(954)
  })

  it('falls back to the document scrollport when no vertical scrolling ancestor exists', () => {
    const root = (document.scrollingElement ?? document.documentElement) as HTMLElement
    const descriptors = ['clientHeight', 'scrollHeight', 'scrollTo'].map(key => [key, Object.getOwnPropertyDescriptor(root, key)] as const)
    Object.defineProperties(root, {
      clientHeight: { configurable: true, value: viewportHeight },
      scrollHeight: { configurable: true, value: contentHeight },
      scrollTo: { configurable: true, value: (options: ScrollToOptions) => { root.scrollTop = options.top ?? root.scrollTop } },
    })
    root.scrollTop = 620
    try {
      render(<Harness innerOverflow="hidden" outerOverflow="hidden" />)
      expect(root.scrollTop).toBe(80)
      finish()
      expect(root.scrollTop).toBe(1034)
      expect(screen.getByTestId('actions').getBoundingClientRect().bottom).toBe(576)
    } finally {
      root.scrollTop = 0
      descriptors.forEach(([key, descriptor]) => {
        if (descriptor) Object.defineProperty(root, key, descriptor)
        else Reflect.deleteProperty(root, key)
      })
    }
  })

  it('clamps the destination to the scroll range', () => {
    contentHeight = 900
    render(<Harness revealSpace={false} />)
    finish()
    expect(currentScrollport().scrollTop).toBe(300)
  })

  it('keeps the proposal heading above the comparison when the panel and confirm actions fit together', () => {
    actionsTop = 650
    render(<Harness />)
    finish()
    expect(currentScrollport().scrollTop).toBe(196)
    expect(screen.getByTestId('panel').getBoundingClientRect().top).toBe(104)
    expect(screen.getByTestId('actions').getBoundingClientRect().bottom).toBeLessThanOrEqual(656)
  })

  it('still reveals the panel heading when comparison and actions already fit', () => {
    comparisonTop = 100; actionsTop = 400
    render(<Harness />)
    finish()
    expect(currentScrollport().scrollTop).toBe(196)
    expect(frames.size).toBe(0)
  })

  it('creates only the missing scroll range on a tall scrollport that does not initially overflow', () => {
    viewportHeight = 1000; contentHeight = 800; actionsTop = 650
    render(<Harness />)
    const scroller = currentScrollport()
    expect(scroller.scrollTop).toBe(0)
    expect(screen.getByTestId('reveal-space').style.height).toBe('')
    finish()
    expect(scroller.scrollTop).toBe(196)
    expect(screen.getByTestId('reveal-space').style.height).toBe('396px')
    expect(screen.getByTestId('panel').getBoundingClientRect().top).toBe(104)
    expect(screen.getByTestId('actions').getBoundingClientRect().bottom).toBeLessThanOrEqual(1056)
    expect(screen.getByTestId('outer-scroll').scrollTop).toBe(300)
  })

  it.each([
    { proposalId: undefined, enabled: true },
    { proposalId: 'selected', enabled: false },
  ])('does not scroll an ineligible entry ($proposalId, $enabled)', entry => {
    render(<Harness {...entry} />)
    finish()
    expect(currentScrollport().scrollTop).toBe(620)
    expect(writes).toHaveLength(0)
  })

  it('does not begin motion until matching proposal data is ready', () => {
    const view = render(<Harness ready={false} />)
    finish()
    expect(currentScrollport().scrollTop).toBe(0)
    view.rerender(<Harness ready />)
    finish()
    expect(currentScrollport().scrollTop).toBe(954)
  })

  it.each([false, true])('allows the initial owning page landmark focus before motion (ready=%s)', ready => {
    const onConfirm = vi.fn()
    const view = render(<Harness ready={ready} onConfirm={onConfirm} />)
    const page = screen.getByTestId('page')
    act(() => page.focus({ preventScroll: true }))
    expect(document.activeElement).toBe(page)
    if (!ready) view.rerender(<Harness ready onConfirm={onConfirm} />)
    act(() => vi.advanceTimersByTime(999))
    expect(currentScrollport().scrollTop).toBe(0)
    expect(frames.size).toBe(0)
    act(() => vi.advanceTimersByTime(1))
    frame(0); frame(500); frame(1000)
    expect(currentScrollport().scrollTop).toBe(954)
    expect(document.activeElement).toBe(page)
    expect(onConfirm).not.toHaveBeenCalled()
  })

  it('cancels when a real button takes focus after the entry landmark', () => {
    render(<Harness />)
    const page = screen.getByTestId('page')
    act(() => page.focus({ preventScroll: true }))
    const button = screen.getByRole('button', { name: '确认执行' })
    act(() => button.focus())
    currentScrollport().scrollTop = 160
    finish()
    expect(currentScrollport().scrollTop).toBe(160)
    expect(document.activeElement).toBe(button)
  })

  it('cancels an already moving reveal when the owning page takes focus', () => {
    render(<Harness />)
    act(() => vi.advanceTimersByTime(1000))
    frame(0); frame(300)
    const interrupted = currentScrollport().scrollTop
    const page = screen.getByTestId('page')
    act(() => page.focus({ preventScroll: true }))
    frame(1000); frame(2000)
    expect(currentScrollport().scrollTop).toBe(interrupted)
    expect(frames.size).toBe(0)
    expect(document.activeElement).toBe(page)
  })

  it('allows only one initial landmark focus per selected entry', () => {
    render(<Harness />)
    const page = screen.getByTestId('page')
    act(() => page.focus({ preventScroll: true }))
    act(() => { page.blur(); page.focus({ preventScroll: true }) })
    currentScrollport().scrollTop = 150
    finish()
    expect(currentScrollport().scrollTop).toBe(150)
  })

  it.each(['pointerdown', 'keydown', 'wheel'])('still cancels %s directly on the entry landmark', event => {
    render(<Harness />)
    const page = screen.getByTestId('page')
    act(() => page.focus({ preventScroll: true }))
    fireEvent(page, new Event(event, { bubbles: true }))
    currentScrollport().scrollTop = 170
    finish()
    expect(currentScrollport().scrollTop).toBe(170)
  })

  it.each(['wheel', 'touchstart', 'pointerdown', 'keydown', 'focusin'])('remembers %s during loading and never starts a delayed reveal', event => {
    const view = render(<Harness ready={false} />)
    fireEvent(screen.getByRole('button', { name: '刷新提案' }), new Event(event, { bubbles: true }))
    currentScrollport().scrollTop = 160
    view.rerender(<Harness ready />)
    finish()
    expect(currentScrollport().scrollTop).toBe(160)
    expect(frames.size).toBe(0)
  })

  it('cancels before a page button click and preserves the actual click action', () => {
    const onConfirm = vi.fn()
    render(<Harness onConfirm={onConfirm} />)
    const button = screen.getByRole('button', { name: '确认执行' })
    fireEvent.pointerDown(button)
    fireEvent.click(button)
    finish()
    expect(onConfirm).toHaveBeenCalledTimes(1)
    expect(currentScrollport().scrollTop).toBe(0)
  })

  it('keeps the user focus on an input without a later scroll or focus change', () => {
    render(<Harness />)
    const input = screen.getByRole('textbox', { name: '补充信息' })
    act(() => input.focus())
    currentScrollport().scrollTop = 180
    finish()
    expect(currentScrollport().scrollTop).toBe(180)
    expect(document.activeElement).toBe(input)
  })

  it('stops at the current position when the user interrupts an animation', () => {
    render(<Harness />)
    act(() => vi.advanceTimersByTime(1000))
    frame(0); frame(400)
    const interrupted = currentScrollport().scrollTop
    expect(interrupted).toBeGreaterThan(0)
    fireEvent.wheel(screen.getByTestId('page'))
    frame(800); frame(1800)
    act(() => vi.advanceTimersByTime(10000))
    expect(currentScrollport().scrollTop).toBe(interrupted)
    expect(frames.size).toBe(0)
  })

  it.each(['ready', 'enabled'] as const)('cancels permanently if %s becomes false', field => {
    const view = render(<Harness />)
    act(() => vi.advanceTimersByTime(1000))
    frame(0); frame(400)
    const interrupted = currentScrollport().scrollTop
    view.rerender(<Harness {...{ [field]: false }} />)
    view.rerender(<Harness ready enabled />)
    finish()
    expect(currentScrollport().scrollTop).toBe(interrupted)
  })

  it.each(['resize', 'popstate', 'hashchange', 'pagehide'])('cancels on %s without later movement', event => {
    render(<Harness />)
    fireEvent(window, new Event(event))
    finish()
    expect(currentScrollport().scrollTop).toBe(0)
  })

  it('cancels when the document becomes hidden', () => {
    render(<Harness />)
    vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden')
    fireEvent(document, new Event('visibilitychange'))
    finish()
    expect(currentScrollport().scrollTop).toBe(0)
  })

  it('never repeats a finished reveal when the same entry refreshes', () => {
    const view = render(<Harness />)
    finish()
    currentScrollport().scrollTop = 200
    view.rerender(<Harness ready={false} />)
    view.rerender(<Harness ready />)
    finish()
    expect(currentScrollport().scrollTop).toBe(200)
  })

  it('invalidates the old entry and reveals a newly selected proposal once', () => {
    const view = render(<Harness />)
    act(() => vi.advanceTimersByTime(300))
    view.rerender(<Harness proposalId="another" />)
    act(() => vi.advanceTimersByTime(300))
    expect(frames.size).toBe(0)
    finish()
    expect(currentScrollport().scrollTop).toBe(954)
  })

  it('does not revive an old entry after its selection was cleared', () => {
    const view = render(<Harness />)
    act(() => vi.advanceTimersByTime(300))
    view.rerender(<Harness proposalId={undefined} />)
    currentScrollport().scrollTop = 140
    view.rerender(<Harness />)
    finish()
    expect(currentScrollport().scrollTop).toBe(140)
    expect(frames.size).toBe(0)
  })

  it('survives StrictMode replay with one pause and one animation', () => {
    render(<StrictMode><Harness /></StrictMode>)
    expect(currentScrollport().scrollTop).toBe(0)
    expect(writes).toEqual([0])
    expect(vi.getTimerCount()).toBe(1)
    finish()
    expect(currentScrollport().scrollTop).toBe(954)
    expect(vi.getTimerCount()).toBe(0)
    expect(frames.size).toBe(0)
  })

  it('clears delayed and active work on unmount', () => {
    const view = render(<Harness />)
    act(() => vi.advanceTimersByTime(1000))
    frame(0); frame(300)
    const count = writes.length
    view.unmount()
    frame(2000)
    act(() => vi.advanceTimersByTime(10000))
    expect(writes).toHaveLength(count)
    expect(frames.size).toBe(0)
    expect(vi.getTimerCount()).toBe(0)
  })

  it('waits at the top under reduced motion, then runs one full entrance when animations are enabled', () => {
    reduced = true
    render(<Harness />)
    expect(currentScrollport().scrollTop).toBe(0)
    expect(vi.getTimerCount()).toBe(0)
    finish()
    expect(currentScrollport().scrollTop).toBe(0)
    reduced = false; act(() => { mediaEvents.dispatchEvent(new Event('change')) })
    act(() => vi.advanceTimersByTime(999))
    expect(currentScrollport().scrollTop).toBe(0)
    expect(frames.size).toBe(0)
    act(() => vi.advanceTimersByTime(1))
    frame(0); frame(500); frame(1000)
    expect(currentScrollport().scrollTop).toBe(954)
    currentScrollport().scrollTop = 120
    act(() => { mediaEvents.dispatchEvent(new Event('change')); window.dispatchEvent(new Event('focus')) })
    finish()
    expect(currentScrollport().scrollTop).toBe(120)
  })

  it('waits for a blurred settings window to return before resuming initially blocked motion', () => {
    reduced = true
    render(<Harness />)
    fireEvent(window, new Event('blur'))
    reduced = false; act(() => { mediaEvents.dispatchEvent(new Event('change')) })
    finish()
    expect(currentScrollport().scrollTop).toBe(0)
    fireEvent(window, new Event('focus'))
    finish()
    expect(currentScrollport().scrollTop).toBe(954)
  })

  it('can return from settings before initially blocked proposal data finishes loading', () => {
    reduced = true
    const view = render(<Harness ready={false} />)
    fireEvent(window, new Event('blur'))
    reduced = false; act(() => { mediaEvents.dispatchEvent(new Event('change')) })
    fireEvent(window, new Event('focus'))
    view.rerender(<Harness ready />)
    finish()
    expect(currentScrollport().scrollTop).toBe(954)
  })

  it('waits for visibility to return after enabling initially reduced motion in the background', () => {
    reduced = true
    render(<Harness />)
    const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden')
    fireEvent(document, new Event('visibilitychange'))
    reduced = false; act(() => { mediaEvents.dispatchEvent(new Event('change')) })
    finish()
    expect(currentScrollport().scrollTop).toBe(0)
    visibility.mockReturnValue('visible'); fireEvent(document, new Event('visibilitychange'))
    finish()
    expect(currentScrollport().scrollTop).toBe(954)
  })

  it('keeps waiting if proposal loading completes in the background after animations are enabled', () => {
    reduced = true
    const view = render(<Harness ready={false} />)
    const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden')
    fireEvent(document, new Event('visibilitychange'))
    reduced = false; act(() => { mediaEvents.dispatchEvent(new Event('change')) })
    view.rerender(<Harness ready />)
    finish()
    expect(currentScrollport().scrollTop).toBe(0)
    visibility.mockReturnValue('visible'); fireEvent(document, new Event('visibilitychange'))
    finish()
    expect(currentScrollport().scrollTop).toBe(954)
  })

  it.each(['wheel', 'keydown', 'pointerdown'])('does not revive blocked motion after the user supplied %s', event => {
    reduced = true
    render(<Harness />)
    fireEvent(screen.getByTestId('page'), new Event(event, { bubbles: true }))
    currentScrollport().scrollTop = 160
    reduced = false; act(() => { mediaEvents.dispatchEvent(new Event('change')); window.dispatchEvent(new Event('focus')) })
    finish()
    expect(currentScrollport().scrollTop).toBe(160)
  })

  it('allows the initial owning-landmark focus while motion is initially blocked', () => {
    reduced = true
    render(<Harness />)
    act(() => screen.getByTestId('page').focus({ preventScroll: true }))
    reduced = false; act(() => { mediaEvents.dispatchEvent(new Event('change')) })
    finish()
    expect(currentScrollport().scrollTop).toBe(954)
  })

  it('does not resume a disabled or unmounted initially blocked entry', () => {
    reduced = true
    const view = render(<Harness />)
    view.rerender(<Harness enabled={false} />)
    reduced = false; act(() => { mediaEvents.dispatchEvent(new Event('change')) })
    view.rerender(<Harness enabled />)
    finish()
    expect(currentScrollport().scrollTop).toBe(0)
    view.unmount()
    act(() => { mediaEvents.dispatchEvent(new Event('change')); window.dispatchEvent(new Event('focus')) })
    expect(frames.size).toBe(0)
    expect(vi.getTimerCount()).toBe(0)
  })

  it('cancels immediately when reduced motion is enabled during the animation', () => {
    render(<Harness />)
    act(() => vi.advanceTimersByTime(1000))
    frame(0); frame(300)
    const interrupted = currentScrollport().scrollTop
    reduced = true; act(() => { mediaEvents.dispatchEvent(new Event('change')) })
    frame(2000)
    expect(currentScrollport().scrollTop).toBe(interrupted)
    expect(frames.size).toBe(0)
    reduced = false; act(() => { mediaEvents.dispatchEvent(new Event('change')) })
    finish()
    expect(currentScrollport().scrollTop).toBe(interrupted)
  })

  it('does not schedule a late reveal when eligible actions are absent', () => {
    render(<Harness actions={false} />)
    finish()
    expect(currentScrollport().scrollTop).toBe(0)
    expect(frames.size).toBe(0)
  })
})

it('suppresses the focused page rectangle while preserving button and input focus indicators', () => {
  const style = document.createElement('style')
  // Vitest stubs CSS imports; load the real stylesheet into jsdom for its computed-style assertion.
  style.textContent = '.catalog-proposal-page:focus { outline: 2px solid black; } button:focus, input:focus { outline: 3px solid blue; }\n' + readFileSync(resolve('src/commerce/catalog-proposal-page.css'), 'utf8')
  document.head.append(style)
  try {
    render(<Harness enabled={false} />)
    const page = screen.getByTestId('page')
    act(() => page.focus())
    expect(getComputedStyle(page).outline).toBe('none')
    // Role queries compute styles before focus; jsdom caches those pseudo-class styles.
    const button = page.querySelector<HTMLButtonElement>('.proposal-actions button')!
    act(() => button.focus())
    expect(getComputedStyle(button).outline).toBe('3px solid blue')
    const input = page.querySelector<HTMLInputElement>('input')!
    act(() => input.focus())
    expect(getComputedStyle(input).outline).toBe('3px solid blue')
  } finally { style.remove() }
})


describe('editor reveal configuration', () => {
  it('starts at the true scroll body top and allows its initial editor landmark focus', () => {
    pageTop = 120
    render(<Harness editor />)
    expect(currentScrollport().scrollTop).toBe(0)
    act(() => screen.getByTestId('page').focus({ preventScroll: true }))
    finish()
    expect(currentScrollport().scrollTop).toBe(954)
  })
  it('cancels a direct manual scroll while waiting for metadata', () => {
    const view = render(<Harness editor ready={false} />)
    currentScrollport().scrollTop = 180
    fireEvent.scroll(currentScrollport())
    view.rerender(<Harness editor ready />)
    finish()
    expect(currentScrollport().scrollTop).toBe(180)
  })
})
