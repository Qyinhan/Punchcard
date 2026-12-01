import { api } from './http'
import type {
  Account,
  AccountCreatePayload,
  AccountUpdatePayload,
  LoginCaptchaPayload,
  LoginSessionState,
} from '../types'

/** 列出全部账户（按创建时间升序）。 */
export const getAccounts = () => api.get<Account[]>('/accounts')

/** 新建账户；凭证由后端加密存储。 */
export const createAccount = (payload: AccountCreatePayload) =>
  api.post<Account>('/accounts', payload)

/**
 * 部分更新账户。
 *
 * credentials / extra_config 是合并更新：只提交要改的键即可，
 * 未提交的已保存字段不会被清除。
 */
export const updateAccount = (id: number, payload: AccountUpdatePayload) =>
  api.put<Account>(`/accounts/${id}`, payload)

/** 删除账户（同时清理其凭证与进程内资源）。 */
export const deleteAccount = (id: number) => api.delete<void>(`/accounts/${id}`)

/** 手动触发一次签到。签到可能包含浏览器自动化，因此返回 job_id 供轮询。 */
export const triggerCheckin = (id: number) =>
  api.post<{ job_id: string; status: string }>(`/accounts/${id}/checkin`)

// ---------------- 交互式登录会话 ----------------

/** 启动短信验证码登录（先取极验参数）。 */
export const loginStart = (id: number, phone: string) =>
  api.post<{ ok: boolean; stage: string; session_id: string }>(`/accounts/${id}/login?replace_existing=false`, { phone })

/** 启动扫码登录。 */
export const qrLogin = (id: number) =>
  api.post<{ ok: boolean; stage: string; session_id: string }>(`/accounts/${id}/login/qr?replace_existing=false`)

/** 轮询登录会话状态；无会话时后端返回 404「无登录会话」。 */
export const loginStatus = (id: number, sessionId?: string) =>
  api.get<LoginSessionState>(`/accounts/${id}/login`, sessionId ? { session_id: sessionId } : undefined)

/** 提交极验滑块验证结果，后端据此发送短信。 */
export const loginCaptcha = (id: number, payload: LoginCaptchaPayload, sessionId: string) =>
  api.post<{ ok: boolean; stage: string }>(`/accounts/${id}/login/captcha`, { ...payload, session_id: sessionId })

/** 提交短信 / 设备授权验证码。 */
export const loginCode = (id: number, code: string, sessionId: string) =>
  api.post<{ ok: boolean; stage: string }>(`/accounts/${id}/login/code`, { code, session_id: sessionId })

/** 取消进行中的登录会话。 */
export const loginCancel = (id: number, sessionId: string) =>
  api.delete<{ ok: boolean }>(`/accounts/${id}/login`, { session_id: sessionId })

/** 启动同步好友任务，返回 job_id 供轮询。 */
export const startSyncFriends = (id: number) => api.post<{ job_id: string }>(`/accounts/${id}/sync-friends`)
