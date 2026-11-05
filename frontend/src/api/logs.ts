import { api } from './http'
import type { LogClearFilter, LogPage, LogQuery } from '../types'

/** 分页查询签到日志。 */
export const getLogs = (params: LogQuery = {}) => api.get<LogPage>('/logs', { ...params })

/**
 * 删除签到日志。
 *
 * 后端拒绝「无条件的删除」：必须带过滤条件，或显式传 `all: true`。
 * 界面只提供「删除当前筛选结果」，不提供一键全清。
 */
export const clearLogs = (filter: LogClearFilter) => api.delete<void>('/logs', { ...filter })
