import { api } from './http'
import type { Plugin, PluginDiagnostics } from '../types'

/** 列出已加载插件及其字段定义、启用状态。 */
export const getPlugins = () => api.get<Plugin[]>('/plugins')

/** 启用 / 停用插件。 */
export const updatePlugin = (platform: string, enabled: boolean) =>
  api.put<{ platform: string; enabled: boolean }>(`/plugins/${platform}`, { enabled })

/** 插件目录与最近一次扫描的加载失败信息。 */
export const getPluginDiagnostics = () => api.get<PluginDiagnostics>('/plugins/diagnostics')

/** 重新扫描插件目录（失败时保留已加载的插件与启停状态）。 */
export const reloadPlugins = () =>
  api.post<{ ok: boolean; load_errors: PluginDiagnostics['load_errors'] }>('/plugins/reload')
