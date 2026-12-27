import { describe, expect, it } from 'vitest'
import { readableValue } from './resultFormatting'

describe('customer-facing task values', () => {
  it('translates the actual catalog use cases on a commuting product', () => {
    expect(readableValue('use_cases', ['commute', 'sport', 'travel'])).toBe('通勤、运动、旅行')
  })

  it.each([
    ['office', '办公'], ['home', '居家'], ['gaming', '游戏'],
  ])('translates the published use case %s', (value, label) => {
    expect(readableValue('use_cases', [value])).toBe(label)
  })

  it('keeps the home product category distinct from the at-home use case', () => {
    expect(readableValue('category', 'home')).toBe('家居')
    expect(readableValue('use_cases', ['home'])).toBe('居家')
  })

  it.each([
    ['recommended', '推荐顺序'], ['price_asc', '价格从低到高'], ['price_desc', '价格从高到低'],
    ['weight_asc', '重量从轻到重'], ['battery_desc', '续航从长到短'],
  ])('describes the sort %s without exposing its raw enum', (value, label) => {
    expect(readableValue('sort_by', value)).toBe(label)
  })

  it.each(['excluded_wearing_styles', 'exclude_terms'])('distinguishes an explicitly empty %s from missing information', field => {
    expect(readableValue(field, [])).toBe('未排除')
    expect(readableValue(field, undefined)).toBe('待确认')
    expect(readableValue(field, null)).toBe('待确认')
  })

  it('retains actual nonempty exclusions and keeps unknown product use cases unknown', () => {
    expect(readableValue('excluded_wearing_styles', ['in_ear', 'on_ear'])).toBe('入耳式、贴耳式')
    expect(readableValue('exclude_terms', ['游戏耳机'])).toBe('游戏耳机')
    expect(readableValue('use_cases', [])).toBe('待确认')
    expect(readableValue('use_cases', undefined)).toBe('待确认')
  })
})
