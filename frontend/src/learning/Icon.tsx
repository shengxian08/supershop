import type { SVGProps } from 'react'

const paths = {
  play: 'M8 5v14l11-7Z', pause: 'M8 5v14M16 5v14',
  back: 'm14 6-6 6 6 6', next: 'm10 6 6 6-6 6', reset: 'M3 10a9 9 0 1 1 2.4 8M3 4v6h6',
  code: 'm8 7-5 5 5 5m8-10 5 5-5 5M14 4l-4 16',
  grid: 'M3 3h7v7H3ZM14 3h7v7h-7ZM3 14h7v7H3ZM14 14h7v7h-7Z',
  flow: 'M6 8V4h12v4M6 8v8m12-8v8M3 16h6v5H3ZM15 16h6v5h-6ZM9 1h6v6H9Z',
  browser: 'M3 5h18v15H3ZM3 9h18M6 7h.01M9 7h.01',
  layers: 'm12 3 10 5-10 5L2 8Zm-10 9 10 5 10-5M2 16l10 5 10-5',
  database: 'M20 6c0 2-3.6 3.5-8 3.5S4 8 4 6s3.6-3.5 8-3.5S20 4 20 6ZM4 6v12c0 2 3.6 3.5 8 3.5s8-1.5 8-3.5V6M4 12c0 2 3.6 3.5 8 3.5s8-1.5 8-3.5',
  box: 'm12 2 9 5v10l-9 5-9-5V7Zm0 10 9-5M12 12 3 7m9 5v10',
  bolt: 'm13 2-9 12h7l-1 8 10-13h-7Z',
  settings: 'M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8ZM9 3l-1 3-3 1-2 3 2 2-1 3 3 3 3-1 2 2 3-1 1-3 3-1 2-3-2-2 1-3-3-3-3 1-2-2Z',
  tool: 'M14 5a6 6 0 0 0-7 7L2 17l5 5 5-5a6 6 0 0 0 7-7l-4 4-5-5Z',
  brain: 'M12 4v16M12 5c-2-4-7-2-7 2-4 1-4 7 0 8-2 5 5 8 7 4m0-14c2-4 7-2 7 2 4 1 4 7 0 8 2 5-5 8-7 4M5 7l3 2m-3 6 3-2m11-6-3 2m3 6-3-2',
  check: 'm5 12 4 4L19 6', info: 'M12 11v6m0-10v.01M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0Z',
  search: 'M10 3a7 7 0 1 0 0 14 7 7 0 0 0 0-14Zm5 12 6 6',
  file: 'M14 2H4v20h16V8ZM14 2v6h6M8 13h8M8 17h6',
  copy: 'M8 8h13v13H8ZM16 8V3H3v13h5', external: 'M14 3h7v7m0-7L10 14M10 3H3v18h18v-7',
  plus: 'M12 5v14M5 12h14', minus: 'M5 12h14', fit: 'M8 3H3v5m13-5h5v5M3 16v5h5m13-5v5h-5',
  book: 'M12 5C8 2 4 3 2 4v15c3-1 7-1 10 2m0-16c4-3 8-2 10-1v15c-3-1-7-1-10 2Zm0 0v16',
  close: 'm6 6 12 12M6 18 18 6', link: 'm10 13 4-4M8 16l-2 2a4 4 0 0 1-6-6l5-5a4 4 0 0 1 6 0m2 1 2-2a4 4 0 0 1 6 6l-5 5a4 4 0 0 1-6 0',
} as const
export type IconName = keyof typeof paths
export function Icon({ name, ...props }: SVGProps<SVGSVGElement> & { name: IconName }) {
  return <svg className="atlas-icon" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" {...props}><path d={paths[name]} /></svg>
}
