/**
 * 主题管理（全站唯一主题状态源）
 * -----------------------------------------------------------------------------
 * 概念区分：
 * - `mode`    用户偏好：'light' | 'dark' | 'auto'，持久化到 localStorage；
 * - `resolved` 当前实际生效的主题：'light' | 'dark'，由 mode + 本地时间推导。
 * 组件只应读取 `resolved` 来决定渲染哪套配色，读 `mode` 仅用于展示当前选中项。
 *
 * 自动模式的规则：07:00–18:59 浅色，19:00–06:59 深色，使用**浏览器本地时间**，
 * 与后端调度时区无关。
 *
 * 关键设计：
 * - 模块级单例状态：多个组件同时调用 useTheme() 共享同一份状态，
 *   不会出现「两套互相冲突的主题状态」，也不会重复注册定时器。
 * - 定时器与事件监听在首次调用时注册、并只在模块销毁时清理；Vue 组件的
 *   onBeforeUnmount 不清除它们，否则任一组件卸载就会让自动切换失效。
 * - 定时器用 setTimeout 精确对齐下一个整点，而不是 setInterval 轮询，
 *   既省电又保证 19:00 / 07:00 边界准时切换。
 */

import { computed, readonly, ref } from 'vue'

/** 用户偏好。 */
export type ThemeMode = 'light' | 'dark' | 'auto'
/** 实际生效的主题。 */
export type ResolvedTheme = 'light' | 'dark'

const STORAGE_KEY = 'punchcard.theme'

/** 浅色时段起点（含）：07:00。 */
const LIGHT_START_HOUR = 7
/** 深色时段起点（含）：19:00。 */
const DARK_START_HOUR = 19

/** 用户偏好：默认自动模式。 */
const mode = ref<ThemeMode>('auto')
/** 当前生效主题。 */
const resolved = ref<ResolvedTheme>('light')

/** 是否已完成初始化（避免重复注册监听器）。 */
let initialized = false
/** 对齐下一个整点的定时器。 */
let boundaryTimer: ReturnType<typeof setTimeout> | null = null
/** 主题过渡用的 class 清理定时器。 */
let transitionTimer: ReturnType<typeof setTimeout> | null = null

// ---------------------------------------------------------------------------
// 纯函数：便于测试与在挂载前复用
// ---------------------------------------------------------------------------

/** 按本地时间判断此刻应有的主题。 */
export function themeForHour(hour: number): ResolvedTheme {
  return hour >= LIGHT_START_HOUR && hour < DARK_START_HOUR ? 'light' : 'dark'
}

/** 把偏好解析为实际主题；auto 走时间规则。 */
export function resolveTheme(preference: ThemeMode, now: Date = new Date()): ResolvedTheme {
  return preference === 'auto' ? themeForHour(now.getHours()) : preference
}

/** 读取持久化偏好；非法值或不可读时回退到 auto。 */
export function readStoredMode(): ThemeMode {
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY)
    if (raw === 'light' || raw === 'dark' || raw === 'auto') return raw
  } catch {
    // 隐私模式 / 禁用存储：不持久化，但本次会话仍可用
  }
  return 'auto'
}

/** 持久化偏好。写失败不影响本次会话内的切换。 */
function persistMode(next: ThemeMode): void {
  try {
    window.localStorage.setItem(STORAGE_KEY, next)
  } catch {
    // 忽略：无存储权限时仅本次会话生效
  }
}

// ---------------------------------------------------------------------------
// DOM 同步
// ---------------------------------------------------------------------------

/** 同步 <meta name="theme-color">，让移动端浏览器地址栏跟随主题。 */
function syncMetaThemeColor(theme: ResolvedTheme): void {
  const meta = document.querySelector<HTMLMetaElement>('meta[name="theme-color"]')
  if (!meta) return
  // 与 tokens.css 里的 --c-bg 保持一致
  meta.content = theme === 'dark' ? '#18181b' : '#ffffff'
}

/**
 * 把主题写到 <html> 上。
 * `withTransition` 用于用户手动切换时加一层克制的颜色过渡；
 * 首次加载与定时切换不加，避免刷新时出现颜色渐变造成的闪烁。
 */
function applyTheme(theme: ResolvedTheme, withTransition: boolean): void {
  const root = document.documentElement
  resolved.value = theme

  if (withTransition) {
    root.classList.add('theme-transition')
    if (transitionTimer !== null) clearTimeout(transitionTimer)
    transitionTimer = setTimeout(() => {
      root.classList.remove('theme-transition')
      transitionTimer = null
    }, 320)
  } else {
    root.classList.remove('theme-transition')
  }

  // Element Plus 的暗色变量由 html.dark 驱动
  root.classList.toggle('dark', theme === 'dark')
  root.style.colorScheme = theme
  syncMetaThemeColor(theme)
}

// ---------------------------------------------------------------------------
// 自动模式：按整点对齐的定时器
// ---------------------------------------------------------------------------

/** 距离下一个整点的毫秒数（至少 1 秒，避免 0 或负值导致空转）。 */
function msUntilNextHour(now: Date = new Date()): number {
  const next = new Date(now)
  next.setHours(now.getHours() + 1, 0, 1, 0) // 多给 1 秒，避开边界抖动
  return Math.max(1_000, next.getTime() - now.getTime())
}

/**
 * 重新评估并（必要时）应用主题。
 * 定时器、页面重新可见、系统唤醒后都会调用它。
 */
function reevaluate(withTransition = false): void {
  const next = resolveTheme(mode.value)
  if (next !== resolved.value) applyTheme(next, withTransition)
  scheduleBoundaryCheck()
}

/** 排下一次整点检查。只有 auto 模式需要；手动模式下不占用定时器。 */
function scheduleBoundaryCheck(): void {
  if (boundaryTimer !== null) {
    clearTimeout(boundaryTimer)
    boundaryTimer = null
  }
  if (mode.value !== 'auto') return
  boundaryTimer = setTimeout(() => {
    boundaryTimer = null
    reevaluate()
  }, msUntilNextHour())
}

// ---------------------------------------------------------------------------
// 生命周期事件
// ---------------------------------------------------------------------------

/**
 * 后台标签页会被浏览器节流甚至冻结定时器，设备休眠唤醒后系统时钟也可能跳变。
 * 因此在这些时机补一次评估，保证回到前台时主题立刻正确。
 */
const onVisibilityChange = (): void => {
  if (document.visibilityState === 'visible') reevaluate()
}

/** 从 bfcache 恢复（前进/后退）时同样需要重新判断。 */
const onPageShow = (event: PageTransitionEvent): void => {
  if (event.persisted) reevaluate()
}

/** 其他标签页改了主题偏好时同步过来。 */
const onStorage = (event: StorageEvent): void => {
  if (event.key !== STORAGE_KEY) return
  const next = readStoredMode()
  if (next === mode.value) return
  mode.value = next
  applyTheme(resolveTheme(next), true)
  scheduleBoundaryCheck()
}

function ensureInitialized(): void {
  if (initialized) return
  initialized = true
  document.addEventListener('visibilitychange', onVisibilityChange)
  window.addEventListener('pageshow', onPageShow)
  window.addEventListener('storage', onStorage)
  scheduleBoundaryCheck()
}

// ---------------------------------------------------------------------------
// 对外 API
// ---------------------------------------------------------------------------

/**
 * 在应用挂载前调用：读取偏好、立即写 <html>，避免首屏闪白/闪黑。
 * 与 main.ts 里的内联预置脚本配合，这里负责补齐响应式状态。
 */
export function initTheme(): void {
  mode.value = readStoredMode()
  applyTheme(resolveTheme(mode.value), false)
  ensureInitialized()
}

/** 切换用户偏好。手动选择优先于时间规则。 */
export function setThemeMode(next: ThemeMode): void {
  if (next === mode.value) return
  mode.value = next
  persistMode(next)
  applyTheme(resolveTheme(next), true)
  scheduleBoundaryCheck()
}

/** 在 light → dark → auto 之间循环，供顶部按钮一键切换。 */
export function cycleThemeMode(): ThemeMode {
  const order: ThemeMode[] = ['light', 'dark', 'auto']
  const index = order.indexOf(mode.value)
  const next = order[(index + 1) % order.length] ?? 'auto'
  setThemeMode(next)
  return next
}

/** 手动重新评估（测试与「自动」模式下的即时校准用）。 */
export function refreshTheme(): void {
  reevaluate(true)
}

export function useTheme() {
  ensureInitialized()
  return {
    /** 用户偏好（只读，改用 setThemeMode 修改）。 */
    mode: readonly(mode),
    /** 当前实际生效的主题。 */
    resolved: readonly(resolved),
    /** 是否为自动模式。 */
    isAuto: computed(() => mode.value === 'auto'),
    isDark: computed(() => resolved.value === 'dark'),
    setThemeMode,
    cycleThemeMode,
    refreshTheme,
  }
}
