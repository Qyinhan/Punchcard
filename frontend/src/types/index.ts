// 后端 API 契约对应的 TypeScript 类型。
// 与 backend/app/schemas/*.py 及 plugins/base.py 的 describe() 输出保持一一对应；
// 后端契约变化时先改这里，让类型检查把影响面暴露出来。

// ---------------- 插件 / 字段 ----------------

/** 插件对外暴露的字段类型（决定表单控件）。 */
export type FieldType =
  | 'text'
  | 'password'
  | 'textarea'
  | 'number'
  | 'switch'
  | 'select'
  | 'multiselect'

/** select / multiselect 的可选项。 */
export interface FieldOption {
  label: string
  value: string | number
}

/** 插件描述的单个凭证 / 配置字段。 */
export interface FieldSpec {
  key: string
  label: string
  type: FieldType
  required: boolean
  placeholder: string
  hint: string
  /**
   * 是否敏感字段。敏感字段的值后端永不回显，
   * 因此前端只能展示「已保存」而不能回填。
   */
  sensitive: boolean
  /** 配置字段的默认值（由插件声明，可序列化）。 */
  default?: unknown
  /** 仅 select / multiselect 使用。 */
  options?: FieldOption[]
}

/** 交互式登录方式：扫码 / 极验+短信 / 空串表示无交互登录。 */
export type LoginMode = '' | 'qr' | 'geetest_sms'

/**
 * 插件可执行状态：
 * - `ok` 已加载且启用；
 * - `disabled` 已加载但被停用；
 * - `error` 目录存在但本次加载失败（仅保留旧实例用于展示）。
 */
export type PluginRuntimeState = 'ok' | 'disabled' | 'error'

/** `GET /api/plugins` 返回的插件描述 + 启用状态。 */
export interface Plugin {
  platform: string
  name: string
  description: string
  credential_fields: FieldSpec[]
  config_fields: FieldSpec[]
  default_schedule_time: string
  login_supported: boolean
  login_mode: LoginMode
  /** 未提供时兼容旧版插件的单一登录方式。 */
  login_modes?: LoginMode[]
  friends_supported: boolean
  /** 目标好友使用稳定 ID，而不是昵称。 */
  friends_use_ids?: boolean
  profile_supported?: boolean
  following_supported?: boolean
  /** 界面强调色（HEX）；空串表示由前端按平台标识生成。 */
  accent_color: string
  enabled: boolean
  state: PluginRuntimeState
  /** 仅 `state === 'error'` 时出现。 */
  error?: string
}

/** 账户对应平台的运行时状态（比插件列表多一个「插件缺失」）。 */
export type AccountPluginState = PluginRuntimeState | 'missing'

/** 数据库有记录、但当前没有加载到插件代码的平台。 */
export interface OrphanPlugin {
  platform: string
  name: string
  enabled: boolean
  account_count: number
  state?: 'missing' | 'error'
}

// ---------------- 账户 ----------------

/** 已保存的非敏感凭证值（敏感字段不会出现在这里）。 */
export type CredentialValues = Record<string, string>

/** 同步好友：新插件以稳定 ID 标识好友，旧插件仍可返回昵称字符串。 */
export interface FriendOption {
  id: string
  name: string
  avatar?: string
  handle?: string
}

export type FriendOptions = FriendOption[] | string[]

/** 账户额外配置；由插件决定内容，前端只做透传与少量展示。 */
export interface AccountExtraConfig {
  /** 插件规划的下次实际执行时间（HH:MM，可能含随机浮动）。 */
  next_schedule_time?: string
  /** 每日随机浮动分钟数。 */
  random_offset?: number
  friends?: FriendOptions
  /** 用户勾选的好友 ID；兼容旧插件的昵称目标。 */
  targets?: string[]
  /** 后端记录已明确保存的目标类型，避免将历史昵称误认为 ID。 */
  targets_kind?: 'id' | 'legacy'
  [key: string]: unknown
}

/** `AccountOut`：账户列表 / 详情响应体。 */
export interface Account {
  id: number
  platform: string
  /** 平台展示名；插件缺失时回退到数据库记录的名称。 */
  platform_name: string
  /** 平台插件可执行状态。不是 `ok` 时不允许手动执行。 */
  plugin_state: AccountPluginState
  /** 仅 `plugin_state === 'error'` 时出现。 */
  plugin_error: string | null
  name: string
  enabled: boolean
  schedule_time: string
  /** 是否已存有凭证（含敏感字段），不表示凭证内容。 */
  has_credentials: boolean
  /** 仅非敏感凭证字段名；敏感字段名不会出现。 */
  credential_keys: string[]
  /** 仅非敏感凭证字段值。 */
  credentials: CredentialValues
  /**
   * 已保存的凭证能否用当前密钥解密。
   * false 时不能继续做合并更新，只能显式整体覆盖。
   */
  credentials_decryptable: boolean
  extra_config: AccountExtraConfig | null
  last_checkin_at: string | null
  created_at: string | null
}

/** `POST /api/accounts` 请求体。 */
export interface AccountCreatePayload {
  platform: string
  name: string
  credentials: CredentialValues
  extra_config?: Record<string, unknown>
  enabled?: boolean
  schedule_time?: string
}

/**
 * `PUT /api/accounts/{id}` 请求体：所有字段可选。
 * credentials / extra_config 是**合并更新**，只需提交要改的键。
 */
export interface AccountUpdatePayload {
  name?: string
  credentials?: CredentialValues
  extra_config?: Record<string, unknown>
  enabled?: boolean
  schedule_time?: string
  /** 既有凭证无法解密时，显式整体覆盖（默认合并更新）。 */
  replace_credentials?: boolean
}

// ---------------- 登录会话 ----------------

/**
 * 交互式登录会话阶段。
 * `success` / `failed` 为终态；其余为进行中。
 */
export type LoginStage =
  | ''
  | 'initializing'
  | 'qr'
  | 'captcha'
  | 'code'
  | 'device_confirm'
  | 'success'
  | 'failed'

/** 极验滑块参数。 */
export interface GeetestParams {
  gt: string
  challenge: string
  token: string
}

/** `GET /api/accounts/{id}/login` 响应体（后端白名单输出，绝不含 Cookie）。 */
export interface LoginSessionState {
  account_id: number
  session_id: string
  /** 恢复已有会话时显示正确的登录面板。 */
  mode?: LoginMode
  stage: Exclude<LoginStage, ''>
  message?: string
  /** base64 PNG（不带 data: 前缀）。 */
  qr_image?: string
  scanned?: boolean
  sent?: boolean
  device_code?: boolean
  geetest?: GeetestParams
  error?: string
  /**
   * 仅在 stage=success 时出现：凭证是否已成功写入。
   * false 表示仍在保存/保存失败，前端不能当作已登录。
   */
  saved?: boolean
}

/** 提交极验验证结果的请求体。 */
export interface LoginCaptchaPayload {
  validate: string
  seccode: string
  challenge: string
  token: string
}

// ---------------- 任务 ----------------

export type JobStatus = 'running' | 'success' | 'failed'

/** `GET /api/jobs/{jobId}` 响应体。 */
export interface Job<TResult = unknown> {
  job_id: string
  kind: string
  account_id: number
  status: JobStatus
  result: TResult | null
  /** 已脱敏的错误文案，可直接展示。 */
  error: string | null
  /** 稳定错误码：timeout / network / internal。 */
  error_code: string | null
}

/** `checkin` 任务的 result。 */
export interface CheckinJobResult {
  log_id: number | null
  /** success / failed / skipped */
  status: string
  message: string
}

/** `sync_friends` 任务的 result。 */
export interface SyncFriendsResult {
  friends: FriendOptions
}

// ---------------- 日志 ----------------

/** 执行结果：成功 / 失败 / 跳过（超出补执行窗口）/ 部分完成 / 未知。 */
export type LogStatus = 'success' | 'failed' | 'skipped' | 'partial' | 'unknown'
export type LogSource = 'auto' | 'manual'

export interface TargetOutcome {
  target: string
  status: 'success' | 'failed' | 'partial' | 'unknown'
  detail: string
}

/** 单条签到日志。 */
export interface CheckinLog {
  id: number
  account_id: number
  account_name: string
  platform: string
  status: LogStatus
  message: string
  source: LogSource
  executed_at: string
  execution_date: string
  duration_ms: number
  result_details?: TargetOutcome[] | null
}

/** `GET /api/logs` 分页响应。 */
export interface LogPage {
  total: number
  items: CheckinLog[]
}

/** `GET /api/logs` 查询参数。 */
export interface LogQuery {
  account_id?: number
  platform?: string
  status?: LogStatus
  page?: number
  page_size?: number
}

/** `DELETE /api/logs` 过滤条件；后端要求至少一个条件，或显式 all=true。 */
export interface LogClearFilter {
  account_id?: number
  platform?: string
  status?: LogStatus
  all?: true
}

// ---------------- 概览 ----------------

/** 调度器的真实运行状态（不可用字段为 null，不做假）。 */
export interface SchedulerStatus {
  running: boolean
  started_at: string | null
  next_run_at: string | null
  active_runs: number
  catch_up_minutes: number
  lease_seconds: number
  max_concurrent_runs: number
  last_tick_at?: string | null
  last_tick_error?: string | boolean | null
  overdue_runs?: number
  queued_and_running_jobs?: number
}

export interface RuntimeStatus {
  database_ok: boolean
  scheduler_state: 'ok' | 'stopped' | 'error' | 'stalled' | 'overdue' | 'unknown'
  disk_state: 'ok' | 'low' | 'critical' | 'unknown'
  disk_free_mb: number | null
}

/** `GET /api/dashboard/stats` 响应体。 */
export interface DashboardStats {
  account_total: number
  account_enabled: number
  plugin_count: number
  /** 今日执行次数（同一账户重复执行各计一次）。 */
  today_total: number
  /** 今日成功**执行次数**。 */
  today_success: number
  /** 今日成功**账户数**（按账户去重）。 */
  today_success_accounts: number
  /** 今日部分完成次数（多目标任务只有部分成功）。 */
  today_partial: number
  today_unknown: number
  /** 今日已有确定结果的账户数（成功 + 部分 + 状态未知，按账户去重）。 */
  today_completed_accounts: number
  today_enabled_completed_accounts: number
  /** 今日因超出补执行窗口被跳过的次数。 */
  today_skipped: number
  today_failed: number
  week_success: number
  scheduler: SchedulerStatus
  runtime: RuntimeStatus
}

// ---------------- 插件诊断 ----------------

/** 单个插件目录的加载失败原因。 */
export interface PluginLoadError {
  path: string
  error: string
}

/** `GET /api/plugins/diagnostics` 响应体。 */
export interface PluginDiagnostics {
  plugins_dir: string
  load_errors: PluginLoadError[]
  /** 数据库有记录、但当前未加载到插件代码的平台（不可执行，数据保留）。 */
  orphans: OrphanPlugin[]
}

// ---------------- 鉴权 ----------------

/** `GET /api/auth/setup-state` 响应体。 */
export interface SetupState {
  setup_required: boolean
}

/** `GET /api/auth/me` 响应体。 */
export interface CurrentUser {
  username: string
}

/** 登录 / 初始化请求体。 */
export interface CredentialsPayload {
  username: string
  password: string
}
