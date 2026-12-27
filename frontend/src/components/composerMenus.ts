const openEvent = 'commerce:composer-menu-open'

export function announceComposerMenu(id: string) {
  document.dispatchEvent(new CustomEvent(openEvent, { detail: id }))
}

export function listenForOtherComposerMenus(id: string, close: () => void) {
  const opened = (event: Event) => {
    if (event instanceof CustomEvent && event.detail !== id) close()
  }
  document.addEventListener(openEvent, opened)
  return () => document.removeEventListener(openEvent, opened)
}
