/** Only load HTTPS avatar URLs from the platform's known image hosts. */
export function safeAvatarUrl(value: unknown): string {
  if (typeof value !== 'string' || value.length > 2048) return ''
  try {
    const url = new URL(value)
    const official = /^i[012]\.hdslb\.com$/.test(url.hostname) ||
      url.hostname === 'static.hdslb.com' ||
      ['douyinpic.com', 'douyincdn.com', 'byteimg.com'].some(
        (domain) => url.hostname === domain || url.hostname.endsWith('.' + domain),
      )
    if (url.protocol !== 'https:' || !official || url.username || url.password || url.port || url.search || url.hash) return ''
    return url.href
  } catch {
    return ''
  }
}

/** Preserve UID precision: never coerce string identifiers through Number. */
export function parseTargetUids(value: unknown): string[] {
  const input = Array.isArray(value) ? value : typeof value === 'string' ? value.split(/[,，\s]+/) : []
  return [...new Set(input.map((part) => {
    if (typeof part === 'string') return part.trim()
    if (typeof part === 'number' && Number.isSafeInteger(part)) return String(part)
    return ''
  }).filter((part) => /^[1-9]\d*$/.test(part)))]
}

export function formatMetric(value: number | null | undefined): string {
  return typeof value === 'number' && Number.isFinite(value)
    ? new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 2 }).format(value)
    : '—'
}

/** Actual progress within the level, not the cumulative experience ratio. */
export function experienceProgress(
  current: number | null,
  minimum: number | null,
  next: number | null,
): number | null {
  if (current === null || minimum === null || next === null ||
      ![current, minimum, next].every(Number.isFinite) || minimum < 0 || next <= minimum) return null
  return Math.max(0, Math.min(100, ((current - minimum) / (next - minimum)) * 100))
}
