import type { ShippingAddress } from './purchasingApi'

export const emptyShipping: ShippingAddress = { recipient: '', phone: '', country: 'CN', region: '', city: '', address_line: '', postal_code: '' }
export function ShippingFields({ value, onChange, disabled }: { value: ShippingAddress; onChange: (value: ShippingAddress) => void; disabled: boolean }) {
  return <fieldset disabled={disabled} className="shipping-fields">
    <div className="form-pair"><label>收货人<input autoComplete="shipping name" maxLength={80} required value={value.recipient} onChange={e => onChange({ ...value, recipient: e.target.value })} /></label>
      <label>联系电话<input autoComplete="shipping tel" type="tel" maxLength={40} required value={value.phone} onChange={e => onChange({ ...value, phone: e.target.value })} /></label></div>
    <div className="form-pair"><label>国家代码<input autoComplete="shipping country" maxLength={2} pattern="[A-Z]{2}" required value={value.country} onChange={e => onChange({ ...value, country: e.target.value.toUpperCase() })} /><small>ISO 两位代码，例如 CN</small></label>
      <label>省 / 州<input autoComplete="shipping address-level1" maxLength={120} required value={value.region} onChange={e => onChange({ ...value, region: e.target.value })} /></label></div>
    <label>城市<input autoComplete="shipping address-level2" maxLength={120} required value={value.city} onChange={e => onChange({ ...value, city: e.target.value })} /></label>
    <label>详细地址<input autoComplete="shipping street-address" maxLength={300} required value={value.address_line} onChange={e => onChange({ ...value, address_line: e.target.value })} /></label>
    <label>邮政编码（可选）<input autoComplete="shipping postal-code" maxLength={32} value={value.postal_code} onChange={e => onChange({ ...value, postal_code: e.target.value })} /></label>
  </fieldset>
}
