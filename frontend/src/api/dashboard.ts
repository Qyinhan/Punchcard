import { api } from './http'
import type { DashboardStats } from '../types'

/** 概览统计：账户数、今日 / 近 7 天签到结果与插件数。 */
export const getStats = () => api.get<DashboardStats>('/dashboard/stats')
