export interface ProductSpecifications {
  product_type?: string | null; wearing_style?: string | null; weight_g?: number | null
  battery_hours?: number | null; noise_cancelling?: boolean | null; use_cases?: string[] | null; source?: string | null
  material?: string | null; dimensions?: string | null
}

export function parseProductSpecifications(value: unknown, fail: () => never): ProductSpecifications {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return fail()
  const raw = value as Record<string, unknown>, result: ProductSpecifications = {}
  const text = (value: unknown, max: number) => typeof value === 'string' && value.length <= max ? value : fail()
  for (const key of ['product_type', 'wearing_style', 'source', 'material', 'dimensions'] as const) {
    if (key in raw) result[key] = raw[key] === null ? null : text(raw[key], key === 'material' || key === 'dimensions' ? 200 : 300)
  }
  for (const key of ['weight_g', 'battery_hours'] as const) {
    if (key in raw) {
      const number = raw[key]
      result[key] = number === null ? null : typeof number === 'number' && Number.isFinite(number) && number >= 0 && number <= Number.MAX_SAFE_INTEGER ? number : fail()
    }
  }
  if ('noise_cancelling' in raw) result.noise_cancelling = raw.noise_cancelling === null ? null : typeof raw.noise_cancelling === 'boolean' ? raw.noise_cancelling : fail()
  if ('use_cases' in raw) result.use_cases = raw.use_cases === null ? null : Array.isArray(raw.use_cases) ? raw.use_cases.map(item => text(item, 300)) : fail()
  return result
}
