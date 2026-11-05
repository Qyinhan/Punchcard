import { api } from './http'
import type { Job } from '../types'

/** 查询后台任务（签到 / 同步好友）的执行状态与结果。 */
export const getJobStatus = <TResult = unknown>(jobId: string) =>
  api.get<Job<TResult>>(`/jobs/${jobId}`)
