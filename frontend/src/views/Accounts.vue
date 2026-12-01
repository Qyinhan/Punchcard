<script setup lang="ts">
import { computed, nextTick, onMounted, reactive, ref, watch } from 'vue'
import { ElMessage, ElMessageBox, type FormInstance, type FormRules } from 'element-plus'
import { Plus, Refresh } from '@element-plus/icons-vue'

import AccountProfile from '../components/AccountProfile.vue'
import ConfigFieldInput from '../components/ConfigFieldInput.vue'
import EmptyState from '../components/EmptyState.vue'
import PageHeader from '../components/PageHeader.vue'
import PlatformAvatar from '../components/PlatformAvatar.vue'
import PlatformBadge from '../components/PlatformBadge.vue'
import StatusTag from '../components/StatusTag.vue'
import QrLoginPanel from '../components/login/QrLoginPanel.vue'
import SmsLoginPanel from '../components/login/SmsLoginPanel.vue'
import {
  createAccount,
  deleteAccount,
  getAccounts,
  startSyncFriends,
  triggerCheckin,
  updateAccount,
} from '../api/accounts'
import { getPlugins } from '../api/plugins'
import { useLoginSession } from '../composables/useLoginSession'
import { errorMessage } from '../utils/confirm'
import { fmtDateTime } from '../utils/format'
import { friendIdentity, friendOptionLabel, normalizeFriendList, restoreFriendTargets, retainFriendTargets, selectableFriends } from '../utils/friends'
import { waitForJob } from '../utils/jobs'
import type { Account, AccountCreatePayload, AccountUpdatePayload, CheckinJobResult, LoginMode, Plugin, SyncFriendsResult } from '../types'

const accounts = ref<Account[]>([])
const plugins = ref<Plugin[]>([])
const loading = ref(true)
const loadError = ref('')

/** 正在手动签到的账户 id。 */
const checkingId = ref<number | null>(null)

// ---------------- 弹窗与表单 ----------------

const dialogVisible = ref(false)
const editingId = ref<number | null>(null)
const saving = ref(false)
const formRef = ref<FormInstance>()
/** 表单级错误（后端 422 等），展示在弹窗顶部。 */
const formError = ref('')
const formErrorBox = ref<HTMLElement>()

/**
 * 是否显式整体覆盖已保存的凭证。
 *
 * 只有「已保存的凭证无法解密」时才需要：此时后端拒绝合并更新（避免把旧密文
 * 抹空），必须由用户明确选择覆盖。
 */
const replaceCredentials = ref(false)

// ---------------- 目标好友（原「任务设置」页的功能，统一收进账户编辑） ----------------

/** 好友列表（来自上次同步），作为可选项。 */
const friendList = ref(normalizeFriendList(undefined))
/** 已勾选的目标好友；点「保存目标」才写回后端。 */
const friendTargets = ref<string[]>([])
const syncing = ref(false)
const savingTargets = ref(false)
const syncHint = ref('')
const legacyFriendTargets = ref(false)
const missingFriendTargets = ref(false)

interface AccountForm {
  platform: string
  name: string
  schedule_time: string
  credentials: Record<string, string>
  /** 插件声明的配置字段值（持久化到 extra_config，明文、非敏感）。 */
  config: Record<string, unknown>
}

const form = reactive<AccountForm>({
  platform: '',
  name: '',
  schedule_time: '',
  credentials: {},
  config: {},
})

/**
 * 打开弹窗时的表单快照。
 *
 * 用于判断「是否有未保存的修改」：凭证属于敏感数据，误关弹窗就要重新登录一次平台，
 * 所以关闭前必须给出确认，而不是静默丢弃。
 */
const formSnapshot = ref('')

const snapshotForm = (): void => {
  formSnapshot.value = JSON.stringify({
    platform: form.platform,
    name: form.name,
    schedule_time: form.schedule_time,
    credentials: form.credentials,
    config: form.config,
  })
}

const isDirty = computed(() => {
  if (!dialogVisible.value) return false
  return (
    JSON.stringify({
      platform: form.platform,
      name: form.name,
      schedule_time: form.schedule_time,
      credentials: form.credentials,
      config: form.config,
    }) !== formSnapshot.value
  )
})

/** 当前所选平台的插件定义；凭证字段完全由它驱动。 */
const currentPlugin = computed(() => plugins.value.find((p) => p.platform === form.platform) ?? null)
const friendsUseIds = computed(() => currentPlugin.value?.friends_use_ids === true)
const friendOptions = computed(() => selectableFriends(friendList.value, friendsUseIds.value))
const legacyFriendList = computed(() => friendsUseIds.value && friendList.value.kind === 'legacy')
const loginModes = computed<LoginMode[]>(() => {
  const plugin = currentPlugin.value
  if (!plugin?.login_supported) return []
  return (plugin.login_modes ?? [plugin.login_mode]).filter((mode) => mode !== '')
})
const selectedLoginMode = ref<LoginMode>('')
const switchingLoginMode = ref(false)
const resetLoginMode = (): void => {
  const defaultMode = currentPlugin.value?.login_mode ?? ''
  selectedLoginMode.value = loginModes.value.includes(defaultMode)
    ? defaultMode
    : loginModes.value[0] ?? ''
}
/** 只允许选择插件可执行的平台（缺失/加载失败/停用的平台后端都会拒绝）。 */
const selectablePlugins = computed(() => plugins.value.filter((p) => p.enabled && p.state === 'ok'))
const editingAccount = computed(() => accounts.value.find((a) => a.id === editingId.value) ?? null)

/**
 * 编辑中的账户是否因插件缺失/加载失败而无法修改平台相关配置。
 *
 * 此时后端会拒绝凭证、计划时间与配置的写入（无法用插件元数据校验），
 * 界面必须提前禁用这些输入，而不是等保存时才报 409。
 */
const platformLocked = computed(() => {
  const account = editingAccount.value
  return (
    account !== null &&
    (account.plugin_state === 'missing' || account.plugin_state === 'error')
  )
})

/** 账户对应平台的不可执行原因；可执行时返回空串。 */
const blockedReason = (account: Account): string => {
  if (account.plugin_state === 'missing') return '插件缺失，安装兼容插件后重新扫描可恢复'
  if (account.plugin_state === 'error') return account.plugin_error || '插件加载失败，请修复后重新扫描'
  if (account.plugin_state === 'disabled') return '平台插件已停用'
  return ''
}

const rules = computed<FormRules<AccountForm>>(() => {
  const base: FormRules<AccountForm> = {
    platform: [{ required: true, message: '请选择平台', trigger: 'change' }],
    name: [
      { required: true, message: '请填写账户名称', trigger: 'blur' },
      { max: 64, message: '名称不超过 64 个字符', trigger: 'blur' },
    ],
    schedule_time: [
      { required: true, message: '请选择每日签到时间', trigger: 'change' },
      { pattern: /^([01]\d|2[0-3]):[0-5]\d$/, message: '时间格式需为 HH:MM', trigger: 'change' },
    ],
  }

  // 新建时必须补齐插件的必填凭证；编辑时后端按「合并后的凭证」校验，
  // 已保存的字段无需重填，因此不做前端必填校验。
  // 例外：显式整体覆盖时既没有旧值可合并，必须完整填写。
  if (!editingId.value || replaceCredentials.value) {
    for (const field of currentPlugin.value?.credential_fields ?? []) {
      if (!field.required) continue
      base[`credentials.${field.key}`] = [
        { required: true, message: `请填写${field.label}`, trigger: 'blur' },
      ]
    }
  }
  // 配置字段的必填由插件声明驱动；开关天然有值，不做必填校验
  for (const field of currentPlugin.value?.config_fields ?? []) {
    if (!field.required || field.type === 'switch') continue
    base[`config.${field.key}`] = [
      { required: true, message: `请填写${field.label}`, trigger: 'blur' },
    ]
  }
  return base
})

const load = async (): Promise<void> => {
  loading.value = true
  loadError.value = ''
  try {
    const [accs, pls] = await Promise.all([getAccounts(), getPlugins()])
    accounts.value = accs
    plugins.value = pls
  } catch (error) {
    loadError.value = errorMessage(error, '加载账户失败')
  } finally {
    loading.value = false
  }
}

// ---------------- 交互式登录 ----------------

const {
  loginStage,
  loginBusy,
  loginHint,
  smsCode,
  qrImage,
  geetestParams,
  registerGeetestContainer,
  doQrLogin,
  doSmsLoginStart,
  doLoginCode,
  doLoginCancel,
  resetLoginOps,
} = useLoginSession({
  getAccountId: () => ensureSavedAccount(),
  onMode: (mode) => {
    if (loginModes.value.includes(mode)) selectedLoginMode.value = mode
  },
  onSuccess: () => {
    // 新交互登录已保存凭证，清除表单中可能残留的旧手工凭证。
    const previous = JSON.parse(formSnapshot.value || '{}') as Partial<AccountForm>
    for (const field of currentPlugin.value?.credential_fields ?? []) {
      if (field.sensitive || field.type === 'password') {
        delete form.credentials[field.key]
        if (previous.credentials) delete previous.credentials[field.key]
      }
    }
    formSnapshot.value = JSON.stringify(previous)
    replaceCredentials.value = false
    void load()
  },
})

/** 切换方式先取消旧代登录，防止迟到的 Cookie 覆盖新会话。 */
const selectLoginMode = async (mode: unknown): Promise<void> => {
  if (mode !== 'qr' && mode !== 'geetest_sms') return
  if (switchingLoginMode.value || selectedLoginMode.value === mode) return
  if (!loginModes.value.includes(mode)) return
  switchingLoginMode.value = true
  selectedLoginMode.value = mode
  try {
    await doLoginCancel()
  } finally {
    switchingLoginMode.value = false
  }
}

/** 登录前确保账户已落库（登录会话绑定账户 id）。 */
const ensureSavedAccount = async (): Promise<number | null> => {
  if (editingId.value) return editingId.value
  const created = await submitAccount(false)
  return created?.id ?? null
}

// ---------------- 打开 / 关闭弹窗 ----------------

const resetForm = (): void => {
  form.platform = ''
  form.name = ''
  form.schedule_time = ''
  form.credentials = {}
  form.config = {}
  formError.value = ''
  replaceCredentials.value = false
  friendList.value = normalizeFriendList(undefined)
  friendTargets.value = []
  legacyFriendTargets.value = false
  missingFriendTargets.value = false
  syncHint.value = ''
}

const openCreate = (): void => {
  editingId.value = null
  resetLoginOps()
  resetForm()
  form.platform = selectablePlugins.value[0]?.platform ?? ''
  applyPlatformDefaults()
  snapshotForm()
  dialogVisible.value = true
}

const openEdit = (account: Account): void => {
  editingId.value = account.id
  resetLoginOps()
  resetForm()
  form.platform = account.platform
  resetLoginMode()
  form.name = account.name
  form.schedule_time = account.schedule_time
  // 只回填非敏感凭证（后端不会返回敏感字段值）；敏感字段留空表示不修改
  form.credentials = { ...account.credentials }
  form.config = configFromAccount(currentPlugin.value, account)
  const extra = account.extra_config ?? {}
  friendList.value = normalizeFriendList(extra.friends)
  const restored = restoreFriendTargets(friendList.value, extra.targets, friendsUseIds.value, extra.targets_kind)
  friendTargets.value = restored.selected
  legacyFriendTargets.value = restored.legacy
  missingFriendTargets.value = restored.missing
  snapshotForm()
  dialogVisible.value = true
}

/** 插件声明的配置字段默认值（与后端 config_defaults 语义一致）。 */
const configDefaults = (plugin: Plugin | null): Record<string, unknown> => {
  const result: Record<string, unknown> = {}
  for (const field of plugin?.config_fields ?? []) {
    if (field.default !== undefined && field.default !== null) {
      result[field.key] = field.default
    }
  }
  return result
}

/** 打开编辑时按「已保存值 → 字段默认值 → 类型空值」初始化配置表单。 */
const configFromAccount = (plugin: Plugin | null, account: Account): Record<string, unknown> => {
  const saved = account.extra_config ?? {}
  const result: Record<string, unknown> = {}
  for (const field of plugin?.config_fields ?? []) {
    const value = saved[field.key]
    if (value !== undefined && value !== null) {
      result[field.key] = value
    } else if (field.default !== undefined && field.default !== null) {
      result[field.key] = field.default
    } else {
      result[field.key] = field.type === 'switch' ? false : field.type === 'multiselect' ? [] : ''
    }
  }
  return result
}

/** 只提交插件声明的配置键；数字字段统一转成 number 再交给后端校验。 */
const configPayload = (): Record<string, unknown> => {
  const result: Record<string, unknown> = {}
  for (const field of currentPlugin.value?.config_fields ?? []) {
    if (!(field.key in form.config)) continue
    const value = form.config[field.key]
    if (field.type === 'number') {
      if (value === '' || value === null || value === undefined) continue
      const number = Number(value)
      if (!Number.isFinite(number)) continue
      result[field.key] = number
      continue
    }
    result[field.key] = value
  }
  return result
}

/**
 * 关闭前拦截未保存的修改。
 *
 * 凭证字段一旦关闭就清空，用户需要重新登录平台才能拿回 Cookie，
 * 因此有改动时先确认，避免误点遮罩或 Esc 丢失输入。
 *
 * 只负责「是否放行」，由调用方决定如何关闭（`v-model` 或 `before-close` 的 done），
 * 避免同一路径触发两次关闭流程。
 */
const confirmDiscard = async (): Promise<boolean> => {
  if (saving.value) return false
  if (!isDirty.value) return true
  try {
    await ElMessageBox.confirm('关闭后本次填写的内容不会保存。', '放弃未保存的修改？', {
      type: 'warning',
      confirmButtonText: '放弃修改',
      cancelButtonText: '继续编辑',
    })
    return true
  } catch {
    return false
  }
}

/** 页脚「取消」按钮：确认后自行关闭弹窗。 */
const requestClose = async (): Promise<void> => {
  if (await confirmDiscard()) dialogVisible.value = false
}

/** 切换平台时套用插件默认签到时间、配置默认值并清空旧凭证。 */
const applyPlatformDefaults = (): void => {
  form.credentials = {}
  const plugin = currentPlugin.value
  resetLoginMode()
  if (plugin) form.schedule_time = plugin.default_schedule_time
  form.config = configDefaults(plugin)
}

const onPlatformChange = (): void => {
  resetLoginOps()
  applyPlatformDefaults()
}

watch(dialogVisible, (visible) => {
  if (visible) return
  // 关闭弹窗时取消进行中的登录会话，否则下次登录会因「已有会话」被拒
  const accountId = editingId.value
  if (accountId !== null && loginStage.value) {
    void doLoginCancel(accountId)
  } else {
    resetLoginOps()
  }
  void load()
})

// ---------------- 保存 ----------------

const focusFormError = async (): Promise<void> => {
  await nextTick()
  formErrorBox.value?.focus()
}

const submitAccount = async (closeAfter: boolean): Promise<Account | null> => {
  formError.value = ''
  const valid = await formRef.value?.validate().catch(() => false)
  if (!valid) return null

  // 只提交有值的凭证：编辑时后端做合并更新，空值不能覆盖已保存内容
  const credentials: Record<string, string> = {}
  for (const [key, value] of Object.entries(form.credentials)) {
    if (value !== '' && value !== null && value !== undefined) credentials[key] = value
  }

  saving.value = true
  try {
    let account: Account
    if (editingId.value !== null) {
      const payload: AccountUpdatePayload = { name: form.name.trim() }
      // 插件不可用时后端禁止写入平台相关字段；此时只提交名称等账户元数据
      if (!platformLocked.value && Object.keys(credentials).length > 0) {
        payload.credentials = credentials
      }
      if (replaceCredentials.value) {
        // 显式整体覆盖：跳过合并，把用户当前填写的凭证当作完整集合
        payload.replace_credentials = true
      } else if (
        !platformLocked.value &&
        editingAccount.value?.credentials_decryptable === false &&
        Object.keys(credentials).length > 0
      ) {
        // 前端也拦一道，避免用户以为「留空不修改」在这里同样成立
        throw new Error('已保存的凭证无法解密，请勾选「整体覆盖凭证」后再保存')
      }
      // 仅在时间被改动时提交，避免无谓地重算下次执行时间
      if (form.schedule_time !== editingAccount.value?.schedule_time) {
        payload.schedule_time = form.schedule_time
      }
      // 插件缺失/加载失败时后端禁止改平台相关配置，这里也不提交
      if (!platformLocked.value && (currentPlugin.value?.config_fields.length ?? 0) > 0) {
        payload.extra_config = configPayload()
      }
      account = await updateAccount(editingId.value, payload)
    } else {
      const payload: AccountCreatePayload = {
        platform: form.platform,
        name: form.name.trim(),
        credentials,
        schedule_time: form.schedule_time,
        extra_config: configPayload(),
      }
      account = await createAccount(payload)
      editingId.value = account.id
    }

    if (closeAfter) {
      ElMessage.success('已保存')
      // 先取快照再关闭：关闭会触发 watch 里的重新加载，避免重复请求
      snapshotForm()
      dialogVisible.value = false
      return account
    }

    await load()
    // 已落库，当前内容不再是「未保存的修改」：否则保存后点取消仍会被拦一次
    snapshotForm()
    return account
  } catch (error) {
    formError.value = errorMessage(error, '保存失败')
    await focusFormError()
    return null
  } finally {
    saving.value = false
  }
}

// ---------------- 目标好友 ----------------

/** 同步好友到本地可选列表（后端在后台任务里执行，前端只轮询结果）。 */
const syncFriends = async (): Promise<void> => {
  const accountId = editingId.value
  if (accountId === null) return
  syncing.value = true
  syncHint.value = '正在启动同步…'
  try {
    const { job_id } = await startSyncFriends(accountId)
    syncHint.value = '正在读取好友列表，请稍候…'
    const job = await waitForJob<SyncFriendsResult>(job_id, { timeoutMs: 6 * 60 * 1000 })
    const friends = job.result?.friends ?? []
    // 切换账户后，不把旧任务结果覆盖到新账户编辑窗口。
    if (editingId.value !== accountId || !dialogVisible.value) return
    const latest = normalizeFriendList(friends)
    const retained = retainFriendTargets(friendList.value, latest, friendTargets.value, friendsUseIds.value)
    missingFriendTargets.value ||= retained.length !== friendTargets.value.length
    friendList.value = latest
    friendTargets.value = retained
    const account = editingAccount.value
    if (account) account.extra_config = { ...(account.extra_config ?? {}), friends }
    syncHint.value =
      friendOptions.value.length > 0 ? `已同步 ${friendOptions.value.length} 个好友` : '未获取到可选好友，请确认账户是否已完成登录'
  } catch (error) {
    syncHint.value = ''
    ElMessage.error(errorMessage(error, '同步好友失败'))
  } finally {
    syncing.value = false
  }
}

/** 保存目标好友（只提交 extra_config，不影响凭证）。 */
const saveTargets = async (): Promise<void> => {
  const accountId = editingId.value
  if (accountId === null || savingTargets.value || syncing.value) return
  const targets = [...friendTargets.value]
  savingTargets.value = true
  try {
    // 仅更新目标好友，避免旧页面快照覆盖调度器或同步任务刚写入的其他配置。
    const updated = await updateAccount(accountId, {
      extra_config: { targets },
    })
    const current = accounts.value.find((item) => item.id === accountId)
    if (current) current.extra_config = updated.extra_config
    if (editingId.value === accountId && dialogVisible.value) {
      legacyFriendTargets.value = false
      missingFriendTargets.value = false
    }
    ElMessage.success(
      targets.length > 0
        ? `目标好友已保存（${targets.length} 个）`
        : '已清空目标好友（该账户不会向任何人发送消息）',
    )
  } catch (error) {
    ElMessage.error(errorMessage(error, '保存目标好友失败'))
  } finally {
    savingTargets.value = false
  }
}

// ---------------- 行内操作 ----------------

const toggleEnabled = async (account: Account, enabled: boolean): Promise<void> => {
  try {
    const updated = await updateAccount(account.id, { enabled })
    account.enabled = updated.enabled
    ElMessage.success(enabled ? `已启用「${account.name}」` : `已停用「${account.name}」`)
  } catch (error) {
    account.enabled = !enabled
    ElMessage.error(errorMessage(error, '操作失败'))
  }
}

const checkin = async (account: Account): Promise<void> => {
  checkingId.value = account.id
  try {
    // 签到可能包含浏览器自动化：后端立即返回 job_id，这里轮询真实结果，
    // 不把「请求已发出」当成「签到成功」。
    const { job_id } = await triggerCheckin(account.id)
    const job = await waitForJob<CheckinJobResult>(job_id, { timeoutMs: 6 * 60 * 1000 })
    const result = job.result
    if (result?.status === 'success') {
      ElMessage.success(`「${account.name}」${result.message || '执行完成'}`)
    } else if (result?.status === 'partial') {
      ElMessage.warning(`「${account.name}」部分完成：${result.message}，请查看执行记录`)
    } else if (result?.status === 'unknown') {
      ElMessage.warning(`「${account.name}」结果尚不确定，请先确认平台状态，避免重复执行`)
    } else if (result?.status === 'skipped') {
      ElMessage.warning(`「${account.name}」本次触发已跳过：${result.message}`)
    } else {
      ElMessage.error(`「${account.name}」签到失败：${result?.message || '请查看执行记录'}`)
    }
    await load()
  } catch (error) {
    ElMessage.error(errorMessage(error, '签到失败'))
  } finally {
    checkingId.value = null
  }
}

const remove = async (account: Account): Promise<void> => {
  try {
    await ElMessageBox.confirm(
      `删除「${account.name}」将永久移除该账户及保存的凭证，历史执行记录仍会保留用于审计。此操作不可恢复。`,
      '删除账户',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }

  try {
    await deleteAccount(account.id)
    ElMessage.success('已删除')
    await load()
  } catch (error) {
    ElMessage.error(errorMessage(error, '删除失败'))
  }
}

/** 已保存的非敏感凭证字段名，用于在列表里说明「哪些凭证已配置」。 */
const credentialSummary = (account: Account): string => {
  if (!account.has_credentials) return '未配置'
  if (!account.credentials_decryptable) return '无法解密（请检查密钥）'
  const plugin = plugins.value.find((p) => p.platform === account.platform)
  const labels = account.credential_keys.map(
    (key) => plugin?.credential_fields.find((f) => f.key === key)?.label ?? key,
  )
  // 只有敏感字段时后端不会回显任何值，这里说明「有凭证但不可见」
  return labels.length > 0 ? labels.join('、') : '已保存（敏感凭证）'
}

onMounted(load)
</script>

<template>
  <div class="page">
    <PageHeader
      title="账户"
      description="管理账号、凭证与执行计划。"
    >
      <template #actions>
        <el-button :icon="Refresh" :loading="loading" @click="load">刷新</el-button>
        <el-button type="primary" :icon="Plus" @click="openCreate">新增账户</el-button>
      </template>
    </PageHeader>

    <div v-if="loadError" class="alert" role="alert">
      <span>{{ loadError }}</span>
      <el-button size="small" @click="load">重试</el-button>
    </div>

    <section class="card accounts-panel" aria-labelledby="account-list-title">
      <div class="card-head">
        <div class="list-heading">
          <h2 id="account-list-title" class="card-title">全部账户</h2>
          <span class="list-count">{{ accounts.length }} 个</span>
        </div>
        <span class="card-sub">
          <span class="dot" :class="{ ok: accounts.some((a) => a.enabled) }" aria-hidden="true"></span>
          已启用 {{ accounts.filter((a) => a.enabled).length }} 个
        </span>
      </div>

      <div v-if="loading" class="loading-block" role="status">正在加载账户…</div>

      <template v-else-if="accounts.length">
        <div class="list-columns" aria-hidden="true">
          <span>账户 / 平台</span>
          <div class="column-facts">
            <span>签到时间</span>
            <span>最近执行</span>
            <span>凭证</span>
          </div>
          <span>启用</span>
          <span class="column-ops">操作</span>
        </div>
        <ul class="rows">
          <li v-for="account in accounts" :key="account.id" class="row" :class="{ off: !account.enabled }">
            <div class="row-main">
              <PlatformBadge :platform="account.platform" :plugins="plugins" :show-name="false" />
              <div class="row-identity">
                <span class="row-name">{{ account.name }}</span>
                <span class="row-sub">
                  {{ account.platform_name || account.platform }}
                  <StatusTag
                    v-if="account.plugin_state === 'missing'"
                    status="idle"
                    label="插件缺失"
                    :dot="false"
                  />
                  <StatusTag
                    v-else-if="account.plugin_state === 'error'"
                    status="failed"
                    label="插件加载失败"
                    :dot="false"
                  />
                  <StatusTag
                    v-else-if="account.plugin_state === 'disabled'"
                    status="disabled"
                    label="平台已停用"
                    :dot="false"
                  />
                  <StatusTag
                    v-if="!account.enabled"
                    status="disabled"
                    label="账户已停用"
                    :dot="false"
                  />
                </span>
              </div>
            </div>

            <dl class="row-facts">
              <div class="fact">
                <dt>签到时间</dt>
                <dd class="mono">
                  {{ account.schedule_time }}
                  <span
                    v-if="account.extra_config?.next_schedule_time"
                    class="fact-extra"
                    :title="`下次预计 ${account.extra_config.next_schedule_time}（±${account.extra_config.random_offset ?? 10} 分钟随机浮动）`"
                  >
                    下次 {{ account.extra_config.next_schedule_time }}
                  </span>
                </dd>
              </div>
              <div class="fact">
                <dt>最近执行</dt>
                <dd class="mono" :class="{ muted: !account.last_checkin_at }">
                  {{ account.last_checkin_at ? fmtDateTime(account.last_checkin_at) : '从未' }}
                </dd>
              </div>
              <div class="fact">
                <dt>凭证</dt>
                <dd
                  :class="{
                    muted: !account.has_credentials,
                    'fact-bad': !account.credentials_decryptable,
                  }"
                >
                  {{ credentialSummary(account) }}
                </dd>
              </div>
            </dl>

            <div class="row-enabled">
              <span class="enabled-label" aria-hidden="true">启用</span>
              <el-switch
                :model-value="account.enabled"
                :aria-label="`启用 ${account.name}`"
                @update:model-value="(v: boolean | string | number) => toggleEnabled(account, Boolean(v))"
              />
            </div>

            <div class="row-ops">
              <el-button
                size="small"
                :loading="checkingId === account.id"
                :disabled="
                  !account.enabled ||
                  account.plugin_state !== 'ok' ||
                  (checkingId !== null && checkingId !== account.id)
                "
                :title="blockedReason(account) || undefined"
                @click="checkin(account)"
              >
                签到
              </el-button>
              <el-button size="small" @click="openEdit(account)">编辑</el-button>
              <el-button size="small" type="danger" text @click="remove(account)">删除</el-button>
            </div>
          </li>
        </ul>
      </template>

      <EmptyState
        v-else
        title="暂无账户"
        description="添加账户，开始管理每日任务。"
      >
        <el-button type="primary" :icon="Plus" @click="openCreate">新增账户</el-button>
        <el-button v-if="!plugins.length" tag="router-link" to="/plugins">查看平台插件</el-button>
      </EmptyState>
    </section>

    <!-- 新增 / 编辑 -->
    <el-dialog
      v-model="dialogVisible"
      :title="editingId ? '编辑账户' : '新增账户'"
      width="640px"
      class="account-editor"
      align-center
      destroy-on-close
      :close-on-click-modal="false"
      :before-close="(done: () => void) => void confirmDiscard().then((ok) => ok && done())"
    >
      <div v-if="formError" ref="formErrorBox" class="form-error" role="alert" tabindex="-1">
        {{ formError }}
      </div>

      <el-form ref="formRef" :model="form" :rules="rules" label-position="top">
        <div v-if="platformLocked" class="form-warn" role="alert">
          <p>
            该平台插件当前{{
              editingAccount?.plugin_state === 'missing' ? '缺失' : '加载失败'
            }}，暂不能修改凭证与计划。数据已保留，修复后请重新扫描。
          </p>
        </div>
        <div v-else-if="editingAccount?.plugin_state === 'disabled'" class="form-warn" role="alert">
          <p>
            平台已停用，任务不会执行。可在「平台」页启用。
          </p>
        </div>

        <div class="form-section form-section-first">
          <h3 class="form-section-title">基本信息</h3>
          <p class="form-section-note">选择平台并设置每日执行时间。</p>
        </div>

        <div class="form-row">
          <el-form-item label="平台" prop="platform" class="grow">
            <el-select
              v-model="form.platform"
              :disabled="editingId !== null"
              placeholder="选择平台…"
              aria-label="平台"
              style="width: 100%"
              @change="onPlatformChange"
            >
              <el-option v-for="p in selectablePlugins" :key="p.platform" :label="p.name" :value="p.platform" />
            </el-select>
          </el-form-item>

          <el-form-item label="每日签到时间" prop="schedule_time" class="shrink">
            <el-time-select
              v-model="form.schedule_time"
              start="00:00"
              end="23:59"
              step="00:05"
              :clearable="false"
              :disabled="platformLocked"
              placeholder="选择时间…"
              aria-label="每日签到时间"
              class="schedule-field"
            />
          </el-form-item>
        </div>

        <el-form-item label="账户名称" prop="name">
          <el-input v-model="form.name" name="account-name" autocomplete="off" placeholder="例如：主账号" maxlength="64" />
        </el-form-item>

        <template v-if="currentPlugin">
          <div class="form-section">
            <h3 class="form-section-title">凭证</h3>
            <p v-if="editingId" class="form-section-note">
              已保存的凭证不会显示。留空表示不修改，填写则覆盖对应字段。
            </p>
          </div>

          <div
            v-if="editingAccount && !editingAccount.credentials_decryptable && !platformLocked"
            class="form-warn"
            role="alert"
          >
            <p>
              当前密钥无法解密已有凭证。为保护原数据，更新已被禁用。若需替换，请勾选下方选项并填写全部凭证。
            </p>
            <el-checkbox v-model="replaceCredentials" :disabled="platformLocked">
              整体覆盖已保存的凭证
            </el-checkbox>
          </div>

          <el-form-item
            v-for="field in currentPlugin.credential_fields"
            :key="field.key"
            :label="field.label"
            :prop="`credentials.${field.key}`"
            :required="(field.required && !editingId) || replaceCredentials"
          >
            <el-input
              v-if="field.type === 'textarea'"
              v-model="form.credentials[field.key]"
              type="textarea"
              :rows="3"
              :name="field.key"
              :disabled="platformLocked"
              autocomplete="off"
              spellcheck="false"
              :placeholder="editingId ? '留空则不修改' : field.placeholder"
            />
            <el-input
              v-else-if="field.type === 'password'"
              v-model="form.credentials[field.key]"
              type="password"
              show-password
              :name="field.key"
              :disabled="platformLocked"
              autocomplete="off"
              spellcheck="false"
              :placeholder="editingId ? '留空则不修改' : field.placeholder"
            />
            <el-input
              v-else
              v-model="form.credentials[field.key]"
              :name="field.key"
              :disabled="platformLocked"
              autocomplete="off"
              spellcheck="false"
              :placeholder="editingId ? '留空则不修改' : field.placeholder"
            />
            <p v-if="field.hint" class="field-hint">{{ field.hint }}</p>
          </el-form-item>

          <div class="form-section">
            <h3 class="form-section-title">登录</h3>
            <p class="form-section-note">
              {{
                platformLocked
                  ? '平台不可用，请修复后重试。'
                  : currentPlugin.login_supported
                    ? '登录后自动保存凭证；新账户将先创建。'
                    : '请手动填写平台凭证。'
              }}
            </p>
          </div>

          <div v-if="loginModes.length && !platformLocked && currentPlugin.state === 'ok'" class="login-panel">
            <el-radio-group
              v-if="loginModes.length > 1"
              :model-value="selectedLoginMode"
              :disabled="switchingLoginMode"
              class="login-mode-selector"
              aria-label="登录方式"
              @change="selectLoginMode"
            >
              <el-radio-button v-for="mode in loginModes" :key="mode" :value="mode">
                {{ mode === 'qr' ? '扫码登录' : '短信验证码' }}
              </el-radio-button>
            </el-radio-group>
            <QrLoginPanel
              v-if="selectedLoginMode === 'qr' && !switchingLoginMode"
              v-model:sms-code="smsCode"
              :stage="loginStage"
              :busy="loginBusy"
              :hint="loginHint"
              :qr-image="qrImage"
              @refresh="doQrLogin"
              @cancel="doLoginCancel()"
              @submit-code="doLoginCode"
            />
            <SmsLoginPanel
              v-else-if="selectedLoginMode === 'geetest_sms' && !switchingLoginMode"
              v-model:sms-code="smsCode"
              :stage="loginStage"
              :busy="loginBusy"
              :hint="loginHint"
              :geetest-params="geetestParams"
              :register-container="registerGeetestContainer"
              @send="doSmsLoginStart(form.credentials.phone ?? '')"
              @cancel="doLoginCancel()"
              @submit-code="doLoginCode"
            />
          </div>

          <!-- 平台配置：控件完全由插件 config_fields 声明驱动 -->
          <template v-if="currentPlugin.config_fields.length">
            <div class="form-section">
              <h3 class="form-section-title">平台配置</h3>
              <p class="form-section-note">
                由平台提供。Cookie、令牌等敏感信息请填写在「凭证」。
              </p>
            </div>

            <el-form-item
              v-for="field in currentPlugin.config_fields"
              :key="field.key"
              :label="field.label"
              :prop="`config.${field.key}`"
              :required="field.required && field.type !== 'switch'"
            >
              <ConfigFieldInput
                v-model="form.config[field.key]"
                :field="field"
                :disabled="platformLocked"
              />
              <p v-if="field.hint" class="field-hint">{{ field.hint }}</p>
            </el-form-item>
          </template>

          <AccountProfile
            v-if="dialogVisible && editingId && (currentPlugin.profile_supported || currentPlugin.following_supported)"
            :key="editingId"
            :account-id="editingId"
            :profile-supported="currentPlugin.profile_supported"
            :following-supported="currentPlugin.following_supported"
            :disabled="platformLocked || !currentPlugin.enabled || currentPlugin.state !== 'ok' || !editingAccount?.has_credentials || !editingAccount?.credentials_decryptable || loginBusy || saving"
            :target-strategy="form.config.target_strategy"
            :target-uids="form.config.target_uids"
            :coin-count="form.config.coin_count"
            @update:target-uids="form.config.target_uids = $event"
          />

          <!-- 目标好友（原「任务设置」页）：同步 → 勾选 → 保存，全部在这一处完成 -->
          <template v-if="editingId && currentPlugin.friends_supported && !platformLocked">
            <div class="form-section">
              <h3 class="form-section-title">目标好友</h3>
              <p class="form-section-note">
                同步、选择并保存目标好友。已保存的目标为空时不会发送消息。
              </p>
            </div>

            <div class="friends-panel">
              <div class="friends-actions">
                <el-button size="small" :loading="syncing" :disabled="savingTargets" @click="syncFriends">
                  {{ friendOptions.length ? '重新同步好友' : '同步好友列表' }}
                </el-button>
                <span class="friends-count">
                  {{
                    friendOptions.length
                      ? `已同步 ${friendOptions.length} 个好友`
                      : '尚未同步好友列表'
                  }}
                </span>
              </div>

              <p v-if="legacyFriendList" class="friends-warning" role="alert">
                旧好友列表仅包含昵称，请先重新同步。
              </p>
              <p v-if="legacyFriendTargets" class="friends-warning" role="alert">
                已保存的旧昵称目标不能自动转换为好友 ID，请重新选择并保存目标好友。
              </p>
              <p v-else-if="missingFriendTargets" class="friends-warning" role="alert">
                原有目标中有好友不在当前列表，请确认后重新保存目标好友。
              </p>

              <el-select
                v-model="friendTargets"
                multiple
                filterable
                collapse-tags
                collapse-tags-tooltip
                fit-input-width
                class="friends-select"
                popper-class="friend-select-dropdown"
                aria-label="目标好友"
                :disabled="!friendOptions.length || syncing || savingTargets"
                :placeholder="friendOptions.length ? '选择要签到的好友' : '请先同步好友列表'"
              >
                <el-option
                  v-for="friend in friendOptions"
                  :key="friend.id"
                  :label="friendOptionLabel(friend, friendList.kind)"
                  :value="friend.id"
                >
                  <span class="friend-option">
                    <PlatformAvatar :url="friend.avatar" :name="friend.name" class="friend-avatar" />
                    <span class="friend-label">
                      {{ friend.name }}
                      <small v-if="friendList.kind === 'id'">{{ friendIdentity(friend) }}</small>
                    </span>
                  </span>
                </el-option>
              </el-select>

              <div class="friends-actions">
                <el-button
                  size="small"
                  type="primary"
                  :loading="savingTargets"
                  :disabled="syncing"
                  @click="saveTargets"
                >
                  保存目标好友
                </el-button>
              </div>

              <p v-if="syncHint" class="friends-hint" role="status">{{ syncHint }}</p>
            </div>
          </template>
        </template>

        <el-form-item v-else>
          <p class="field-hint">
            {{
              editingId
                ? '平台不可用，请修复插件后重试。'
                : '请选择平台后填写凭证。'
            }}
          </p>
        </el-form-item>
      </el-form>

      <template #footer>
        <div class="editor-footer">
          <span v-if="isDirty" class="footer-note" role="status"><span class="dot warn"></span> 未保存的修改</span>
          <div class="editor-actions">
            <el-button @click="requestClose()">取消</el-button>
            <el-button type="primary" :loading="saving" @click="submitAccount(true)">保存</el-button>
          </div>
        </div>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.alert {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-3);
  padding: var(--sp-3) var(--sp-4);
  border: 1px solid var(--c-bad-border);
  border-radius: var(--r-md);
  background: var(--c-bad-soft);
  color: var(--c-bad);
  font-size: var(--fs-sm);
}

.loading-block {
  padding: var(--sp-10);
  text-align: center;
  font-size: var(--fs-sm);
  color: var(--c-ink-3);
}

/* 列表在宽屏采用统一列头；按面板实际宽度而非窗口宽度切换行布局。 */
.accounts-panel {
  container-type: inline-size;
}

.list-heading,
.accounts-panel .card-sub {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
}

.list-count {
  color: var(--c-ink-3);
  font-size: var(--fs-xs);
  font-variant-numeric: tabular-nums;
  background: var(--c-surface-3);
  border-radius: var(--r-sm);
  padding: 2px var(--sp-2);
}

.rows {
  display: flex;
  flex-direction: column;
}

.list-columns {
  display: none;
}

.row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  grid-template-areas:
    'main enabled'
    'facts facts'
    'ops ops';
  align-items: center;
  gap: var(--sp-3);
  padding: var(--sp-4);
  border-top: 1px solid var(--c-border);
  transition: background var(--dur-fast) var(--ease-out);
}

.row:first-child {
  border-top: 0;
}

.row:hover {
  background: var(--c-surface-2);
}

.row.off .row-name {
  color: var(--c-ink-3);
}

.row-main {
  grid-area: main;
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  min-width: 0;
}

.row-identity {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.row-name {
  font-size: var(--fs-base);
  font-weight: 600;
  color: var(--c-ink);
  overflow-wrap: anywhere;
}

.row-sub {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-1);
  font-size: var(--fs-xs);
  color: var(--c-ink-3);
}

.row-facts,
.column-facts {
  display: grid;
  grid-template-columns: minmax(0, 0.9fr) minmax(0, 1.2fr) minmax(0, 1fr);
  gap: var(--sp-3);
  margin: 0;
}

.row-facts {
  grid-area: facts;
  padding: var(--sp-3);
  border: 1px solid var(--c-border);
  border-radius: var(--r-md);
}

.fact dt {
  font-size: var(--fs-xs);
  color: var(--c-ink-3);
  margin-bottom: 2px;
}

.fact dd {
  margin: 0;
  font-size: var(--fs-sm);
  color: var(--c-ink-2);
  overflow-wrap: anywhere;
}

.fact dd.muted {
  color: var(--c-ink-3);
}

.fact dd.fact-bad {
  color: var(--c-bad);
}

.fact-extra {
  display: block;
  margin-top: 2px;
  color: var(--c-ink-3);
  font-family: var(--font-sans);
  font-size: var(--fs-xs);
  font-variant-numeric: tabular-nums;
}

.row-enabled {
  grid-area: enabled;
  display: flex;
  align-items: center;
  justify-content: flex-start;
  gap: var(--sp-2);
}

.enabled-label {
  font-size: var(--fs-xs);
  color: var(--c-ink-3);
}

.row-ops {
  grid-area: ops;
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-2);
}

.row-ops :deep(.el-button) {
  flex: 1;
}

.row-ops :deep(.el-button + .el-button),
.editor-actions :deep(.el-button + .el-button),
.friends-actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

@container (min-width: 850px) {
  .list-columns,
  .row {
    display: grid;
    grid-template-columns: minmax(135px, 1.05fr) minmax(0, 2.25fr) 44px auto;
    grid-template-areas: 'main facts enabled ops';
    align-items: center;
    gap: var(--sp-3);
    padding: var(--sp-3) var(--sp-4);
  }

  .list-columns {
    font-size: var(--fs-xs);
    font-weight: 500;
    color: var(--c-ink-3);
    background: var(--c-surface-2);
    border-bottom: 1px solid var(--c-border);
    /* 与操作列按钮组保持一致宽度，避免表头和行不同宽。 */
    grid-template-columns: minmax(135px, 1.05fr) minmax(0, 2.25fr) 44px 156px;
  }

  .row {
    grid-template-columns: minmax(135px, 1.05fr) minmax(0, 2.25fr) 44px 156px;
    min-height: 66px;
  }

  .column-ops {
    text-align: right;
  }

  .row-facts {
    padding: 0;
    border: none;
  }

  /* 视觉上由统一列头承担标签，读屏仍按每行的 dt/dd 读取。 */
  .fact dt,
  .enabled-label {
    position: absolute;
    width: 1px;
    height: 1px;
    margin: -1px;
    overflow: hidden;
    clip: rect(0, 0, 0, 0);
    white-space: nowrap;
  }

  .row-ops {
    justify-content: flex-end;
    flex-wrap: nowrap;
    gap: var(--sp-1);
  }

  .row-ops :deep(.el-button) {
    flex: none;
    padding-inline: var(--sp-2);
  }
}

@media (pointer: coarse) {
  .row-enabled {
    min-height: 44px;
  }
}

/* ---------- 账户编辑器 ---------- */

.form-row {
  display: flex;
  gap: var(--sp-3);
}

.form-row .grow {
  flex: 1;
  min-width: 0;
}

.form-row .shrink {
  flex: none;
}

.schedule-field {
  width: 140px;
}

.form-section {
  margin: var(--sp-5) 0 var(--sp-3);
  padding-top: var(--sp-4);
  border-top: 1px solid var(--c-border);
}

.form-section-first {
  margin-top: 0;
  padding-top: 0;
  border-top: 0;
}

.form-section-title {
  font-size: var(--fs-base);
  font-weight: 600;
  color: var(--c-ink);
}

.form-section-note,
.field-hint {
  width: 100%;
  margin-top: var(--sp-1);
  font-size: var(--fs-xs);
  color: var(--c-ink-3);
  line-height: var(--lh-base);
  overflow-wrap: anywhere;
}

.form-error {
  margin-bottom: var(--sp-3);
  padding: var(--sp-3);
  border: 1px solid var(--c-bad-border);
  border-radius: var(--r-md);
  background: var(--c-bad-soft);
  color: var(--c-bad);
  font-size: var(--fs-sm);
  line-height: var(--lh-base);
  overflow-wrap: anywhere;
}

.login-mode-selector {
  margin-bottom: var(--sp-3);
}

.login-panel,
.friends-panel {
  padding: var(--sp-4);
  border: 1px solid var(--c-border);
  border-radius: var(--r-md);
  background: var(--c-surface);
}

.form-warn {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  margin-bottom: var(--sp-3);
  padding: var(--sp-3);
  border: 1px solid var(--c-warn-border);
  border-radius: var(--r-md);
  background: var(--c-warn-soft);
  color: var(--c-ink-2);
  font-size: var(--fs-sm);
  line-height: var(--lh-base);
}

.editor-footer {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  justify-content: space-between;
  gap: var(--sp-2);
}

.footer-note {
  display: inline-flex;
  align-items: center;
  gap: var(--sp-2);
  font-size: var(--fs-xs);
  color: var(--c-ink-3);
}

.editor-actions {
  margin-left: auto;
  display: flex;
  gap: var(--sp-2);
}

.friends-panel {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
}

.friends-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
}

.friends-count,
.friends-hint {
  font-size: var(--fs-xs);
  color: var(--c-ink-3);
}

.friends-select {
  width: 100%;
}

.friends-warning {
  color: var(--c-warn);
  font-size: var(--fs-xs);
  line-height: var(--lh-base);
}

.friend-option {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  min-width: 0;
}

.friend-avatar {
  width: 24px;
  height: 24px;
  font-size: var(--fs-xs);
}

.friend-label {
  min-width: 0;
  white-space: normal;
  overflow-wrap: anywhere;
}

.friend-label small {
  display: block;
  color: var(--c-ink-3);
  font-size: var(--fs-xs);
}

:global(.friend-select-dropdown .el-select-dropdown__item) {
  height: auto;
  min-height: 40px;
  padding-block: var(--sp-1);
  line-height: var(--lh-base);
}

@media (max-width: 640px) {
  .row-facts {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .row-facts .fact:last-child {
    grid-column: 1 / -1;
  }

  .form-row {
    flex-direction: column;
    gap: 0;
  }

  .schedule-field {
    width: 100%;
  }

  .login-panel,
  .friends-panel {
    padding: var(--sp-3);
  }

  .editor-actions {
    flex: 1;
    justify-content: flex-end;
  }
}
</style>
