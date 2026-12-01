import { api } from './http'
import type { CredentialsPayload, CurrentUser, SetupState } from '../types'

/** 查询系统是否尚未初始化（首次部署需要创建管理员）。 */
export const getSetupState = () => api.get<SetupState>('/auth/setup-state')

/** 首次部署创建管理员，成功即登录。 */
export const setupAuth = (payload: CredentialsPayload) =>
  api.post<void>('/auth/setup', payload)

/** 用户名密码登录。 */
export const login = (payload: CredentialsPayload) => api.post<void>('/auth/login', payload)

/** 注销当前会话。 */
export const logout = () => api.post<void>('/auth/logout')

/** 获取当前登录用户；未登录时后端返回 401。 */
export const getMe = () => api.get<CurrentUser>('/auth/me')

/** 注销所有设备的会话。 */
export const logoutAll = () => api.post<void>('/auth/logout-all')

/** 修改后台管理员密码；服务端同时注销所有会话。 */
export const changePassword = (currentPassword: string, newPassword: string) =>
  api.post<void>('/auth/password', { current_password: currentPassword, new_password: newPassword })
