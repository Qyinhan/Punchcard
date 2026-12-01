import { api } from './http'
import { waitForJob } from '../utils/jobs'

export interface DailyTaskStatus {
  login: boolean | null
  watch: boolean | null
  share: boolean | null
  coin_exp: number | null
  coin_count: number | null
  coin_balance: number | null
  daily_exp: number | null
}

export interface AccountProfileData {
  uid: string
  nickname: string
  avatar: string | null
  level: number | null
  current_exp: number | null
  current_min_exp: number | null
  next_exp: number | null
  daily_exp: number | null
  remaining_exp: number | null
  estimated_days: number | null
  coins: number | null
  bcoin: number | null
  vip_status: boolean | null
  vip_type: number | null
  vip_due_at: string | null
  daily_tasks?: DailyTaskStatus | null
}

export interface Following {
  uid: string
  name: string
  avatar: string | null
}

export interface FollowingList {
  followings: Following[]
  total: number | null
  truncated: boolean
}

/** Read-only platform operations share the normal bounded background job API. */
async function readAccountData<T>(
  id: number,
  kind: 'profile' | 'followings',
  signal: AbortSignal,
): Promise<T> {
  signal.throwIfAborted()
  const { job_id } = await api.post<{ job_id: string }>(`/accounts/${id}/${kind}`)
  signal.throwIfAborted()
  const job = await waitForJob<T>(job_id, {
    // Stop the polling loop on the next response when the dialog is closed.
    // A read already submitted can safely complete on the server.
    onUpdate: () => signal.throwIfAborted(),
  })
  signal.throwIfAborted()
  if (!job.result || job.account_id !== id) throw new Error('平台未返回有效数据')
  return job.result
}

export const readAccountProfile = (id: number, signal: AbortSignal) =>
  readAccountData<AccountProfileData>(id, 'profile', signal)

export const readAccountFollowings = (id: number, signal: AbortSignal) =>
  readAccountData<FollowingList>(id, 'followings', signal)
