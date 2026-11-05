import type { Plugin } from '../types'

/** 两位补零。 */
export const pad2 = (value: number): string => String(value).padStart(2, '0')

/** 星期名称，索引与 `Date.getDay()` 对齐（0 = 周日）。 */
export const WEEK_NAMES = ['日', '一', '二', '三', '四', '五', '六'] as const

/**
 * 时间格式化交给 `Intl`：月份/日期/时分由运行时按区域规则产出，
 * 不手写补零与分隔符，避免不同环境下数字宽度、12/24 小时制不一致。
 * `hourCycle: 'h23'` 避免部分引擎把 0 点输出成 24。
 */
const DATE_TIME_FORMAT = new Intl.DateTimeFormat('zh-CN', {
  month: '2-digit',
  day: '2-digit',
  hour: '2-digit',
  minute: '2-digit',
  hourCycle: 'h23',
})

const DATE_TIME_SECOND_FORMAT = new Intl.DateTimeFormat('zh-CN', {
  month: '2-digit',
  day: '2-digit',
  hour: '2-digit',
  minute: '2-digit',
  second: '2-digit',
  hourCycle: 'h23',
})

const DURATION_SECONDS_FORMAT = new Intl.NumberFormat('zh-CN', {
  minimumFractionDigits: 1,
  maximumFractionDigits: 1,
})

export interface FormatDateTimeOptions {
  /** 是否输出秒。 */
  withSeconds?: boolean
  /** 空值（null / 空串）展示内容，默认 `—`。 */
  empty?: string
  /** 无法解析时展示内容，默认与 `empty` 相同。 */
  invalid?: string
}

/** 从 `formatToParts` 结果里按类型取值，缺失时返回空串。 */
function part(parts: Intl.DateTimeFormatPart[], type: Intl.DateTimeFormatPartTypes): string {
  return parts.find((item) => item.type === type)?.value ?? ''
}

/**
 * 把后端返回的 ISO 时间格式化为 `MM-DD HH:mm[:ss]`。
 *
 * 只做展示，不做时区换算：后端写入的是本地时间字符串，
 * 因此直接用 `Date` 解析后按本地时区读取各字段。
 */
export function fmtDateTime(
  value: string | null | undefined,
  options: FormatDateTimeOptions = {},
): string {
  const empty = options.empty ?? '—'
  if (!value) return empty
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return options.invalid ?? empty

  const formatter = options.withSeconds ? DATE_TIME_SECOND_FORMAT : DATE_TIME_FORMAT
  const parts = formatter.formatToParts(date)
  const clock = `${part(parts, 'hour')}:${part(parts, 'minute')}`
  const head = `${part(parts, 'month')}-${part(parts, 'day')} ${clock}`
  return options.withSeconds ? `${head}:${part(parts, 'second')}` : head
}

/**
 * 把毫秒耗时格式化为可读文本（小于 1s 用 ms，否则用 s）。
 *
 * 数字与单位之间用不换行空格，避免在窄列里被折成两行。
 */
export function fmtDuration(ms: number | null | undefined): string {
  if (ms === null || ms === undefined || Number.isNaN(ms)) return '—'
  if (ms < 1000) return `${Math.round(ms)}\u00a0ms`
  return `${DURATION_SECONDS_FORMAT.format(ms / 1000)}\u00a0s`
}

/** 平台 key → 插件展示名；插件未安装时回退显示 key 本身。 */
export function platformName(plugins: readonly Plugin[], platform: string): string {
  return plugins.find((item) => item.platform === platform)?.name ?? platform
}

/** 平台简称：取展示名首字（中文）或前两位（英文），用于头像占位。 */
export function platformShort(plugins: readonly Plugin[], platform: string): string {
  const name = platformName(plugins, platform)
  if (!name) return '?'
  return /[\u4e00-\u9fa5]/.test(name) ? name.slice(0, 1) : name.slice(0, 2).toUpperCase()
}

/**
 * 平台标识色。
 *
 * 优先使用插件元数据里声明的 `accent_color`（平台列表完全由后端驱动，前端不再
 * 维护平台 ID → 颜色的映射）；未声明或格式非法时按平台标识哈希取色，
 * 保证新增插件也有稳定、可区分的颜色。
 */
const HEX_COLOR = /^#(?:[0-9a-f]{3}|[0-9a-f]{6})$/i

const FALLBACK_COLORS = ['#3b5bdb', '#0f766e', '#b45309', '#6d28d9', '#be185d', '#0e7490'] as const

export function platformColor(plugins: readonly Plugin[], platform: string): string {
  const accent = plugins.find((item) => item.platform === platform)?.accent_color
  if (accent && HEX_COLOR.test(accent)) return accent
  let hash = 0
  for (let i = 0; i < platform.length; i += 1) {
    hash = (hash * 31 + platform.charCodeAt(i)) % 997
  }
  return FALLBACK_COLORS[hash % FALLBACK_COLORS.length] ?? '#475467'
}
