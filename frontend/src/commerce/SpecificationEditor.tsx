import type { ProductSpecifications } from '../api/productSpecifications'
import { readableSpecification } from '../components/resultFormatting'

const productTypes = ['headphones', 'speaker', 'keyboard', 'charger', 'lamp', 'cushion', 'vase', 'table', 'cup', 'umbrella', 'bag', 'diffuser', 'other'] as const
const useCases = ['commute', 'office', 'sport', 'travel', 'home', 'gaming'] as const
const nonElectronic = new Set<string>(['cushion', 'vase', 'table', 'cup', 'umbrella', 'bag', 'diffuser'])
export type SpecificationForm = {
  product_type: string; wearing_style: string; material: string; dimensions: string
  weight_g: string; battery_hours: string; noise_cancelling: string; use_cases: string[]; source: string
}
export function specificationForm(value?: ProductSpecifications | null): SpecificationForm {
  return { product_type: value?.product_type ?? '', wearing_style: value?.wearing_style ?? '', material: value?.material ?? '', dimensions: value?.dimensions ?? '',
    weight_g: value?.weight_g == null ? '' : String(value.weight_g), battery_hours: value?.battery_hours == null ? '' : String(value.battery_hours),
    noise_cancelling: value?.noise_cancelling == null ? '' : String(value.noise_cancelling), use_cases: value?.use_cases ?? [],
    source: value?.source === 'synthetic demo specifications' ? '合成演示规格' : value?.source ?? '商家填写' }
}
export function specificationPayload(value: SpecificationForm): ProductSpecifications {
  const number = (raw: string, min: number, max: number, label: string) => {
    if (!raw.trim()) return null
    if (!/^\d+$/.test(raw) || !Number.isSafeInteger(Number(raw)) || Number(raw) < min || Number(raw) > max) throw new Error(`${label}须为 ${min} 至 ${max} 的整数。`)
    return Number(raw)
  }
  const text = (raw: string) => raw.trim() || null
  const source = text(value.source)
  if (!source) throw new Error('请填写规格来源。')
  return { product_type: text(value.product_type), wearing_style: text(value.wearing_style), material: text(value.material), dimensions: text(value.dimensions),
    weight_g: number(value.weight_g, 1, 100000, '重量'), battery_hours: number(value.battery_hours, 0, 1000, '续航'),
    noise_cancelling: value.noise_cancelling === '' ? null : value.noise_cancelling === 'true', use_cases: value.use_cases,
    source: source === '合成演示规格' ? 'synthetic demo specifications' : source }
}
export function SpecificationEditor({ value, onChange, disabled }: { value: SpecificationForm; onChange: (value: SpecificationForm) => void; disabled: boolean }) {
  const update = (field: keyof SpecificationForm, next: string) => onChange({ ...value, [field]: next })
  const headphones = value.product_type === 'headphones' || value.product_type === '' || value.product_type === 'other'
  return <fieldset className="specification-editor" disabled={disabled}>
    <legend>商品规格</legend>
    <div className="form-pair">
      <label>商品类型<select aria-label="商品类型" value={value.product_type} onChange={event => { const type = event.target.value; onChange({ ...value, product_type: type, ...(type !== 'headphones' && type !== 'other' ? { wearing_style: '', noise_cancelling: '' } : {}), ...(nonElectronic.has(type) ? { battery_hours: '' } : {}) }) }}>
        <option value="">待确认</option>{productTypes.map(type => <option key={type} value={type}>{readableSpecification(type)}</option>)}
      </select></label>
      <label>佩戴方式<select aria-label="佩戴方式" value={value.wearing_style} disabled={!headphones} onChange={event => update('wearing_style', event.target.value)}>
        <option value="">{headphones ? '待确认 / 不适用' : '不适用'}</option>{['over_ear', 'on_ear', 'in_ear'].map(style => <option key={style} value={style}>{readableSpecification(style)}</option>)}
      </select></label>
    </div>
    <div className="form-pair"><label>材质<input value={value.material} maxLength={200} onChange={event => update('material', event.target.value)} /></label><label>尺寸<input value={value.dimensions} maxLength={200} onChange={event => update('dimensions', event.target.value)} /></label></div>
    <div className="form-pair"><label>重量（克）<input inputMode="numeric" value={value.weight_g} onChange={event => update('weight_g', event.target.value)} /></label><label>续航（小时）<input inputMode="numeric" disabled={nonElectronic.has(value.product_type)} placeholder={nonElectronic.has(value.product_type) ? '不适用' : '0 表示无内置电池'} value={value.battery_hours} onChange={event => update('battery_hours', event.target.value)} /></label></div>
    <label>降噪<select aria-label="降噪" value={value.noise_cancelling} disabled={!headphones} onChange={event => update('noise_cancelling', event.target.value)}><option value="">{headphones ? '待确认 / 不适用' : '不适用'}</option><option value="true">支持</option><option value="false">不支持</option></select></label>
    <div role="group" aria-label="适用场景" className="specification-use-cases"><span>适用场景</span>{useCases.map(use => <label key={use}><input type="checkbox" checked={value.use_cases.includes(use)} onChange={event => onChange({ ...value, use_cases: event.target.checked ? [...value.use_cases, use] : value.use_cases.filter(item => item !== use) })} />{use === 'home' ? '居家' : readableSpecification(use)}</label>)}</div>
    <label>规格来源<input value={value.source} maxLength={200} required onChange={event => update('source', event.target.value)} /></label>
    <p className="muted">规格随草稿保存，发布后才会更新到商品详情和对话。</p>
  </fieldset>
}
