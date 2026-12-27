import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { CommerceError } from './api'
import type { AddressBookApi, AddressBookView, AddressCommand, SavedAddress } from './addressBookApi'
import { definitivePurchaseFailure, purchaseFailure } from './purchasingApi'
import type { ShippingAddress } from './purchasingApi'
import { emptyShipping } from './ShippingFields'

interface Draft { baseVersion: number; address_id: string | null; label: string; shipping: ShippingAddress }
export function useAddressBook(api: AddressBookApi, active: boolean) {
  const [opened, setOpened] = useState(false), [book, setBook] = useState<AddressBookView | null>(null)
  const [draft, setDraft] = useState<Draft | null>(null), [deleting, setDeleting] = useState<string | null>(null)
  const [pending, setPending] = useState<AddressCommand | null>(null), [loading, setLoading] = useState(false), [saving, setSaving] = useState(false)
  const [error, setError] = useState(''), [notice, setNotice] = useState(''), [noticeEvent, setNoticeEvent] = useState('')
  function acknowledge(message: string, key: string = crypto.randomUUID()) { setNotice(message); setNoticeEvent(key) }
  const pendingRef = useRef<AddressCommand | null>(null), locked = useRef(false), mounted = useRef(true), activeRef = useRef(active)
  const reader = useRef<AbortController | null>(null)
  useLayoutEffect(() => { activeRef.current = active }, [active])
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; reader.current?.abort() } }, [])
  useEffect(() => {
    const protect = (event: BeforeUnloadEvent) => { if (pending || draft) { event.preventDefault(); event.returnValue = '' } }
    window.addEventListener('beforeunload', protect)
    return () => window.removeEventListener('beforeunload', protect)
  }, [pending, draft])
  const refresh = useCallback(async () => {
    if (!activeRef.current || pendingRef.current || document.visibilityState === 'hidden') return
    reader.current?.abort(); const control = new AbortController(); reader.current = control
    setLoading(true); setError('')
    try {
      const next = await api.read(control.signal)
      if (!control.signal.aborted && mounted.current && reader.current === control) setBook(next)
    } catch (cause) {
      if (!control.signal.aborted && mounted.current && reader.current === control) {
        setBook(null); setError(purchaseFailure(cause))
        if (cause instanceof CommerceError && [401, 403].includes(cause.status)) setDraft(null)
      }
    } finally {
      if (mounted.current && reader.current === control) { reader.current = null; setLoading(false) }
    }
  }, [api])
  useEffect(() => {
    const sync = () => {
      if (opened && active && document.visibilityState !== 'hidden') void refresh()
      else { reader.current?.abort(); reader.current = null; setLoading(false) }
    }
    sync(); document.addEventListener('visibilitychange', sync)
    return () => { reader.current?.abort(); reader.current = null; document.removeEventListener('visibilitychange', sync) }
  }, [opened, active, refresh])
  async function execute(command: AddressCommand) {
    if (locked.current) return
    locked.current = true; reader.current?.abort(); reader.current = null; setLoading(false)
    pendingRef.current = command; setPending(command); setSaving(true); setError(''); setNotice('')
    try {
      await api.change(command)
      if (!mounted.current) return
      pendingRef.current = null; setPending(null); setBook(null); setDeleting(null)
      if (command.operation === 'create' || command.operation === 'update' || draft?.address_id === command.address_id && command.operation === 'delete') setDraft(null)
      acknowledge(command.operation === 'delete' ? '地址已删除，历史订单的收货信息保持原值。' : command.operation === 'default' ? '默认地址已更新。' : '地址已保存。', command.client_request_id)
      await refresh()
    } catch (cause) {
      if (!mounted.current) return
      setError(purchaseFailure(cause))
      if (definitivePurchaseFailure(cause)) {
        pendingRef.current = null; setPending(null); setBook(null)
        if (cause instanceof CommerceError && [401, 403].includes(cause.status)) { setDraft(null); setDeleting(null) }
      }
    } finally { locked.current = false; if (mounted.current) setSaving(false) }
  }
  function change(operation: 'delete' | 'default', address_id: string) {
    if (!book || pendingRef.current || locked.current || loading || !activeRef.current) return
    void execute({ client_request_id: crypto.randomUUID(), expected_version: book.version, operation, address_id })
  }
  function save() {
    if (!book || !draft || draft.baseVersion !== book.version || pendingRef.current || locked.current || loading || !activeRef.current) return
    void execute({ client_request_id: crypto.randomUUID(), expected_version: draft.baseVersion,
      operation: draft.address_id ? 'update' : 'create', ...(draft.address_id ? { address_id: draft.address_id } : {}),
      label: draft.label, shipping: { ...draft.shipping } })
  }
  function edit(item?: SavedAddress) {
    if (!book || pendingRef.current || locked.current) return
    setDeleting(null); setNotice('')
    setDraft(item ? { baseVersion: book.version, address_id: item.address_id, label: item.label, shipping: { ...item.shipping } } : { baseVersion: book.version, address_id: null, label: '', shipping: { ...emptyShipping } })
  }
  return { opened, setOpened, book, draft, setDraft, draftStale: !!book && !!draft && draft.baseVersion !== book.version, deleting, setDeleting, loading, saving, pending, error, notice, noticeEvent, setNotice, acknowledge, refresh, change, save, edit,
    retry: () => { if (pendingRef.current && activeRef.current) void execute(pendingRef.current) } }
}
