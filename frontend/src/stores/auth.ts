import { computed, ref } from 'vue'

import { changePassword as changePasswordApi, getMe, getSetupState, login as loginApi, logout as logoutApi, logoutAll as logoutAllApi, setupAuth } from '../api/auth'
import type { CurrentUser } from '../types'

/**
 * 全局登录态。
 *
 * 后端使用 HttpOnly Cookie 会话，前端不保存任何 token，因此这里只缓存
 * 「当前用户 + 是否仍需初始化」这两项派生状态，刷新页面后由 `init()` 重新拉取。
 * 采用模块级单例而不是 Pinia：状态极少且无 devtools 需求，少一层依赖。
 */
const user = ref<CurrentUser | null>(null)
const setupRequired = ref(false)
const initialized = ref(false)

/** 是否已登录。 */
const isAuthenticated = computed(() => user.value !== null)

let pendingInit: Promise<void> | null = null

async function doInit(): Promise<void> {
  try {
    const state = await getSetupState()
    setupRequired.value = state.setup_required
    if (state.setup_required) {
      user.value = null
      return
    }
    try {
      user.value = await getMe()
    } catch {
      // 未登录属于正常状态（会被路由守卫重定向），不当作异常抛出
      user.value = null
    }
  } catch {
    // 后端不可用时按「未初始化」处理，登录页会给出提示
    setupRequired.value = false
    user.value = null
  } finally {
    initialized.value = true
  }
}

/** 初始化登录态；并发调用共享同一个请求。 */
function init(): Promise<void> {
  if (initialized.value) return Promise.resolve()
  if (!pendingInit) {
    pendingInit = doInit().finally(() => {
      pendingInit = null
    })
  }
  return pendingInit
}

/** 登录并写入当前用户。 */
async function login(username: string, password: string): Promise<void> {
  await loginApi({ username, password })
  user.value = await getMe()
  setupRequired.value = false
}

/** 首次部署创建管理员，创建成功即视为已登录。 */
async function setup(username: string, password: string): Promise<void> {
  await setupAuth({ username, password })
  setupRequired.value = false
  user.value = await getMe()
}

/** 注销成功后清除本地登录态；网络失败时向用户提示，不假装注销成功。 */
async function logout(): Promise<void> {
  await logoutApi()
  user.value = null
}

async function logoutAll(): Promise<void> {
  await logoutAllApi()
  user.value = null
}

async function changePassword(currentPassword: string, newPassword: string): Promise<void> {
  await changePasswordApi(currentPassword, newPassword)
  user.value = null
}

export function useAuth() {
  return {
    user,
    setupRequired,
    initialized,
    isAuthenticated,
    init,
    login,
    setup,
    logout,
    logoutAll,
    changePassword,
  }
}
