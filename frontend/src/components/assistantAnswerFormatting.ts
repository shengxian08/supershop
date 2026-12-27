const legacyDemoPurchaseFooter = '说明：这是Demo环境下的模拟订单，不会真实扣款；购物车内容未受影响。后续如需确认支付或发货状态，可随时告诉我订单号，我再为您查询。'
const automaticDemoPurchaseFooter = /^说明[:：](?:该订单为|本订单为|这是)Demo环境(?:下|中)?的(?:合成单商品|模拟)订单[，,](?:系统)?已安排模拟自动(?:支付|付款)[，,](?:但这不代表|不代表|不会)真实扣款[；;](?:目前已查到的状态仍是(?:待支付|“待支付”|"待支付")[，,])?支付结果以后续服务端回执为准[。.！!]?$/u

function numberedParagraph(paragraph: string): string {
  // Mask existing Markdown code and links before locating list markers. Their
  // source offsets stay intact, so their content and destinations are untouched.
  const searchable = paragraph.replace(/(`+)[\s\S]*?\1|!?\[[^\]\n]*\]\([^\n]*?\)/gu, value => '\uFFFC'.repeat(value.length))
  const markers = [...searchable.matchAll(/(^|[\s。；;！？!?：:])([1-9]\d{0,2})[.．、][ \t]*(?=[^\d\s])/gu)]
    .map(match => ({ index: match.index + match[1].length, end: match.index + match[0].length, number: Number(match[2]) }))
  if (markers.length < 2 || markers.some((marker, index) => marker.number !== index + 1)) return paragraph
  const entries = markers.map((marker, index) => paragraph.slice(marker.end, markers[index + 1]?.index).trim())
  if (entries.some(entry => !entry)) return paragraph
  const introduction = paragraph.slice(0, markers[0].index).trimEnd()
  return `${introduction ? `${introduction}\n\n` : ''}${entries.map((entry, index) => `${index + 1}. ${entry}`).join('\n')}`
}

export function formatAssistantAnswer(content: string, hasPurchase: boolean): string {
  let fence: { marker: string; length: number } | null = null
  const output: string[] = [], paragraph: string[] = []
  const flush = () => {
    if (!paragraph.length) return
    const source = paragraph.join('\n'), compact = source.replace(/\s/gu, '')
    if (!(automaticDemoPurchaseFooter.test(compact) || hasPurchase && compact === legacyDemoPurchaseFooter)) output.push(numberedParagraph(source))
    paragraph.length = 0
  }
  for (const line of content.split('\n')) {
    const boundary = line.match(/^ {0,3}(`{3,}|~{3,})/u)
    if (fence) {
      output.push(line)
      if (boundary?.[1][0] === fence.marker && boundary[1].length >= fence.length && line.slice(boundary[0].length).trim() === '') fence = null
    } else if (boundary) {
      flush(); output.push(line); fence = { marker: boundary[1][0], length: boundary[1].length }
    } else if (!line.trim() || /^(?: {4}|\t| {0,3}[|>#])/u.test(line) || line.includes('|')) {
      flush(); output.push(line)
    } else paragraph.push(line)
  }
  flush()
  return output.join('\n')
}
