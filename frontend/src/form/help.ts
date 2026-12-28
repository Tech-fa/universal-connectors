const ALLOWED_HREF = /^https?:\/\//i

function escapeHtml(value: string): string {
  return value
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
}

function renderInline(text: string): string {
  const escaped = escapeHtml(text)
  const withCode = escaped.replace(/`([^`]+)`/g, '<code>$1</code>')
  const withBold = withCode.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
  return withBold.replace(/\[([^\]]+)\]\(([^)]+)\)/g, (_match, label: string, href: string) => {
    const decoded = href.replaceAll('&amp;', '&')
    if (!ALLOWED_HREF.test(decoded)) return label
    const safeHref = escapeHtml(decoded)
    return `<a href="${safeHref}" target="_blank" rel="noopener noreferrer">${label}</a>`
  })
}

/** Render connector help. Only links, lists, bold and code survive. */
export function renderHelp(markdown: string): string {
  const lines = markdown.replaceAll('\r\n', '\n').split('\n')
  const blocks: string[] = []
  let list: string[] | null = null

  const flushList = (): void => {
    if (!list) return
    blocks.push(`<ul>${list.map((item) => `<li>${renderInline(item)}</li>`).join('')}</ul>`)
    list = null
  }

  for (const line of lines) {
    const item = line.match(/^\s*[-*]\s+(.*)$/)
    if (item) {
      list ??= []
      list.push(item[1] ?? '')
      continue
    }
    flushList()
    if (line.trim() === '') continue
    blocks.push(`<p>${renderInline(line)}</p>`)
  }
  flushList()
  return blocks.join('')
}
