import { useId } from 'react'
import type { AddressBookApi } from './addressBookApi'
import type { ShippingAddress } from './purchasingApi'
import { ShippingFields } from './ShippingFields'
import { SuccessNotice } from './SuccessNotice'
import { useAddressBook } from './useAddressBook'

export function AddressBook({ api, active, blocked, onSelect }: { api: AddressBookApi; active: boolean; blocked: boolean; onSelect: (shipping: ShippingAddress) => void }) {
  const model = useAddressBook(api, active), panelId = useId()
  const locked = model.loading || model.saving || !!model.pending || !model.book || blocked
  const items = [...(model.book?.items ?? [])].sort((a, b) => Number(b.address_id === model.book?.default_address_id) - Number(a.address_id === model.book?.default_address_id))
  return <section className="address-book" aria-label="常用地址簿">
    <button type="button" className="address-book-toggle" aria-expanded={model.opened} aria-controls={panelId} onClick={() => model.setOpened(!model.opened)}>常用收货地址<span aria-hidden="true">{model.opened ? '−' : '+'}</span></button>
    <div id={panelId} hidden={!model.opened}>
      <p className="muted">明确保存后，可在下次登录时选用。更改常用地址不会修改历史订单。</p>
      <div className="editor-actions"><button type="button" disabled={model.loading || model.saving || !!model.pending} onClick={() => void model.refresh()}>刷新地址簿</button>
        <button type="button" disabled={locked || items.length >= 20} onClick={() => model.edit()}>新增地址</button><span className="muted">{items.length} / 20 条</span></div>
      {model.error && <p role="alert" className="safe-error">{model.error}</p>}
      {model.notice && <SuccessNotice eventKey={`address:${model.noticeEvent}`} title={model.notice.startsWith('地址已删除') ? '地址删除成功' : model.notice.startsWith('默认地址') ? '默认地址设置成功' : model.notice.startsWith('已填入') ? '收货地址已填入' : '地址保存成功'} detail={model.notice} />}
      {(model.loading || model.saving) && <p role="status">{model.saving ? '正在保存地址操作…' : '正在读取地址簿…'}</p>}
      {model.pending && !model.saving && <div className="catalog-notice"><p>原地址请求结果尚未确认，已保留内容。请重试确认。</p><button type="button" onClick={model.retry}>重试原地址请求</button></div>}
      {model.book && !items.length && <p className="commerce-empty">尚未保存常用地址。</p>}
      {items.length === 20 && <p className="catalog-notice">地址簿已满，仍可编辑或删除现有地址。</p>}
      <div className="address-list">{items.map(item => <article className="saved-address" key={item.address_id}>
        <div className="card-title"><h3>{item.label || '常用地址'}</h3>{item.address_id === model.book?.default_address_id && <span className="catalog-badge">默认地址</span>}</div>
        <p>{item.shipping.recipient} · {item.shipping.phone}</p><p>{item.shipping.region} {item.shipping.city} {item.shipping.address_line}</p><small className="muted">{item.shipping.country} {item.shipping.postal_code}</small>
        <div className="editor-actions"><button type="button" className="primary" disabled={locked} onClick={() => { onSelect({ ...item.shipping }); model.acknowledge('已填入结算，请重新核对收货信息。') }}>使用此地址</button>
          <button type="button" disabled={locked} onClick={() => model.edit(item)}>编辑地址</button>
          {item.address_id !== model.book?.default_address_id && <button type="button" disabled={locked} onClick={() => model.change('default', item.address_id)}>设为默认</button>}
          <button type="button" className="subtle" disabled={locked} onClick={() => model.setDeleting(item.address_id)}>删除地址</button></div>
        {model.deleting === item.address_id && <div className="catalog-notice"><p>删除这条常用地址？历史订单不受影响。</p><button type="button" disabled={locked} onClick={() => model.change('delete', item.address_id)}>确认删除地址</button><button type="button" disabled={locked} onClick={() => model.setDeleting(null)}>保留地址</button></div>}
      </article>)}</div>
      {model.draft && <form className="product-form address-editor" aria-label="编辑收货地址" onSubmit={event => { event.preventDefault(); model.save() }}>
        <h3>{model.draft.address_id ? '编辑常用地址' : '新增常用地址'}</h3>
        {model.draftStale && <p role="alert" className="catalog-notice">地址簿已更新，草稿仍保留。请取消编辑，再重新选择新增或编辑地址，核对最新信息。</p>}
        <label>地址备注（可选）<input maxLength={40} disabled={locked} value={model.draft.label} placeholder="例如：家、公司" onChange={event => model.setDraft({ ...model.draft!, label: event.target.value })} /></label>
        <ShippingFields disabled={locked} value={model.draft.shipping} onChange={shipping => model.setDraft({ ...model.draft!, shipping })} />
        <div className="editor-actions"><button className="primary" disabled={locked || model.draftStale}>保存地址</button><button type="button" disabled={model.saving || !!model.pending} onClick={() => model.setDraft(null)}>取消编辑</button></div>
        <small className="muted">保存到当前账号的地址簿；选用后仍需核对结算信息。</small>
      </form>}
    </div>
  </section>
}
