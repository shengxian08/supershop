const paths = {
  plus: 'M12 5v14M5 12h14', search: 'M21 21l-5-5M18 10a8 8 0 1 1-16 0 8 8 0 0 1 16 0',
  product: 'M3 7l9-5 9 5v10l-9 5-9-5V7zm0 0 9 5 9-5M12 12v10M7 4l10 5',
  order: 'M8 4H5v18h14V4h-3M8 2h8v5H8V2zm0 10h8m-8 5h8',
  truck: 'M1 5h14v12H1V5zm14 4h4l4 5v3h-8M5 21a2 2 0 1 0 0-4 2 2 0 0 0 0 4zm14 0a2 2 0 1 0 0-4 2 2 0 0 0 0 4z',
  grid: 'M3 3h6v6H3V3zm12 0h6v6h-6V3zM3 15h6v6H3v-6zm12 0h6v6h-6v-6z',
  send: 'M22 2 9 15m13-13-8 20-5-7-7-5L22 2z',
  arrowUp: 'M12 19V5M5 12l7-7 7 7',
  user: 'M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM4 22v-3a8 8 0 0 1 16 0v3H4z',
  bot: 'M12 2v3M5 7h14v14H5V7zm3 5h1m6 0h1m-7 5h6M2 11v6m20-6v6',
  info: 'M12 11v6m0-10v1M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0',
  trash: 'M4 7h16M10 4h4M6 7l1 14h10l1-14M10 11v6m4-6v6',
  archive: 'M5 8v10a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8M5 4h14a1 1 0 0 1 1 1v3H4V5a1 1 0 0 1 1-1zM10 12h4',
  chat: 'M21 11a9 9 0 0 1-9 9H4l-3 3V11a10 10 0 0 1 20 0zM7 11h.01M12 11h.01M17 11h.01',
  book: 'M12 5v16M3 3l9 2 9-2v16l-9 2-9-2V3z',
  settings: 'M9 3h6l1 3 3 1 2 5-2 5-3 1-1 3H9l-1-3-3-1-2-5 2-5 3-1 1-3zM16 12a4 4 0 1 1-8 0 4 4 0 0 1 8 0',
  tag: 'M3 3h8l10 10-8 8L3 11V3zM7 7h.01',
  audit: 'M5 3h11v7M5 3v18h7M8 7h5M8 11h3M8 15h2M20 20l-3-3M20 14a4 4 0 1 1-8 0 4 4 0 0 1 8 0',
  arrow: 'M4 12h16M14 6l6 6-6 6',
  chevron: 'M9 5l7 7-7 7',
  down: 'M5 9l7 7 7-7',
  compass: 'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0m-4.76-4.24-2.12 6.36-6.36 2.12 2.12-6.36 6.36-2.12zM12 3v1m0 16v1M3 12h1m16 0h1',
  clock: 'M12 7v5l3 2M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0',
  refresh: 'M20 7v5h-5M20 12a8 8 0 1 0-2.34 5.66',
  bell: 'M18 8a6 6 0 0 0-12 0c0 7-3 7-3 9h18c0-2-3-2-3-9M10 21h4',
  attachment: 'M8 17l8-8a3 3 0 0 0-4-4L4 13a5 5 0 0 0 7 7l9-9M8 17l7-7',
  shield: 'M12 2l8 3v7c0 5-8 10-8 10S4 17 4 12V5l8-3zM8 12l3 3 5-6',
  leaf: 'M12 21V11M12 16C5 17 3 12 3 9c5-1 9 1 9 7zm0-5C11 5 16 2 21 3c0 5-4 9-9 8z',
} as const
export type IconName = keyof typeof paths
export function Icon({ name }: { name: IconName }) {
  return <svg width="20" height="20" viewBox="0 0 24 24" fill={name === 'leaf' ? 'currentColor' : 'none'} stroke="currentColor"
    strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={paths[name]} /></svg>
}
