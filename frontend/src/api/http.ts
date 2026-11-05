import axios, { type AxiosRequestConfig } from 'axios'

/**
 * 全局 HTTP 客户端。
 *
 * 约定：
 * - 统一以 /api 为前缀、60s 超时、携带 Cookie 会话（后端使用 HttpOnly Cookie）。
 * - 响应拦截器直接解包 `res.data`，因此本文件的 `request<T>` 返回的即是业务数据。
 * - 错误统一转换成 `Error`，message 为后端 `detail` 的可读文案，页面只需展示即可。
 * - 401 视为会话失效，跳转登录页（登录/初始化接口自身的 401 是「密码错误」，不跳转）。
 */
const http = axios.create({
  baseURL: '/api',
  timeout: 60000,
  withCredentials: true,
})

/**
 * 这些接口的 401 属于业务失败或「未登录」探测结果，不应触发跳转登录页：
 * - `/auth/login`：密码错误；
 * - `/auth/setup`：已初始化；
 * - `/auth/setup-state`：无需鉴权；
 * - `/auth/me`：应用启动时用它探测登录态，未登录返回 401 是预期结果。
 *   若在此处整页跳转，会打断路由守卫的重定向并丢掉 `redirect` 参数，
 *   表现为每次打开页面都多一次整页刷新。
 */
const AUTH_EXEMPT_PATHS = ['/auth/login', '/auth/setup', '/auth/setup-state', '/auth/me']

interface ApiErrorDetailItem {
  msg?: string
  message?: string
}

/** 从 FastAPI 的错误响应中提取可读文案。 */
function resolveErrorMessage(error: unknown): string {
  if (!axios.isAxiosError(error)) {
    return error instanceof Error ? error.message : '请求失败'
  }
  const detail: unknown = error.response?.data?.detail
  if (typeof detail === 'string' && detail) return detail
  if (Array.isArray(detail) && detail.length > 0) {
    const parts = detail.map((item: ApiErrorDetailItem) => {
      if (typeof item?.msg === 'string') return item.msg
      if (typeof item?.message === 'string') return item.message
      return JSON.stringify(item)
    })
    return parts.join('；')
  }
  if (detail && typeof detail === 'object') {
    const obj = detail as ApiErrorDetailItem
    if (typeof obj.msg === 'string') return obj.msg
    if (typeof obj.message === 'string') return obj.message
    return JSON.stringify(detail)
  }
  return error.message || '请求失败'
}

http.interceptors.response.use(
  (response) => response.data,
  (error: unknown) => {
    if (axios.isAxiosError(error)) {
      const url = error.config?.url ?? ''
      const isExempt = AUTH_EXEMPT_PATHS.some((path) => url.includes(path))
      if (error.response?.status === 401 && !isExempt) {
        const { pathname, search } = window.location
        if (pathname !== '/login') {
          // 带上来源地址：登录后由路由守卫 + Login 页跳回原页面，
          // 直接 assign('/login') 会让用户丢失当前所在页面。
          const redirect = encodeURIComponent(`${pathname}${search}`)
          window.location.assign(`/login?redirect=${redirect}`)
        }
      }
    }
    return Promise.reject(new Error(resolveErrorMessage(error)))
  },
)

/**
 * 发起请求并返回已解包的业务数据。
 *
 * 响应拦截器已把 `AxiosResponse` 替换成 `response.data`，但 axios 的类型无法
 * 表达「拦截器改变了返回形状」，因此这里显式断言为 `T`：
 * 唯一的类型不安全点集中在此，调用方拿到的都是具体类型。
 */
function request<T>(config: AxiosRequestConfig): Promise<T> {
  return http.request<unknown, T>(config) as Promise<T>
}

export const api = {
  get: <T>(url: string, params?: Record<string, unknown>) => request<T>({ method: 'GET', url, params }),
  post: <T>(url: string, data?: unknown) => request<T>({ method: 'POST', url, data }),
  put: <T>(url: string, data?: unknown) => request<T>({ method: 'PUT', url, data }),
  delete: <T>(url: string, params?: Record<string, unknown>) =>
    request<T>({ method: 'DELETE', url, params }),
}

export default http
