import { getJobStatus } from '../api/jobs'
import type { Job } from '../types'

/** 轮询间隔：后端任务通常几十秒内结束。 */
const DEFAULT_INTERVAL_MS = 1200
/** 默认最长等待时间：浏览器自动化可能较慢，但不应无限等待。 */
const DEFAULT_TIMEOUT_MS = 3 * 60 * 1000

export interface WaitForJobOptions {
  intervalMs?: number
  timeoutMs?: number
  /** 每次拿到任务状态时的回调（可用于展示进度）。 */
  onUpdate?: (job: Job) => void
}

/**
 * 轮询后台任务直到结束。
 *
 * 失败语义必须诚实：
 * - 任务本身失败 → 抛出后端脱敏后的错误文案；
 * - 服务重启导致 job 丢失（404）→ 抛「状态未知」，不猜测成功或失败；
 * - 超时 → 抛超时提示，用户可去执行记录页确认真实结果。
 */
export async function waitForJob<T>(
  jobId: string,
  options: WaitForJobOptions = {},
): Promise<Job<T>> {
  const interval = options.intervalMs ?? DEFAULT_INTERVAL_MS
  const deadline = Date.now() + (options.timeoutMs ?? DEFAULT_TIMEOUT_MS)
  let missing = false

  while (Date.now() < deadline) {
    let job: Job<T>
    try {
      job = await getJobStatus<T>(jobId)
    } catch (error) {
      // 404：服务重启后内存任务表已清空，真实结果只能去日志页确认
      if (error instanceof Error && error.message.includes('任务不存在')) {
        missing = true
        break
      }
      throw error
    }
    options.onUpdate?.(job as Job)
    if (job.status !== 'running') {
      if (job.status === 'failed') {
        throw new Error(job.error || '任务执行失败')
      }
      return job
    }
    await new Promise((resolve) => setTimeout(resolve, interval))
  }

  if (missing) {
    throw new Error('任务状态未知（服务可能已重启），请到执行记录确认结果')
  }
  throw new Error('任务耗时较长仍未结束，请稍后到执行记录查看结果')
}
