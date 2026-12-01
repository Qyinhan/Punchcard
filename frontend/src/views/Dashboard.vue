<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { ArrowRight, CircleCheck, Calendar, Refresh, User, WarningFilled } from '@element-plus/icons-vue'

import EmptyState from '../components/EmptyState.vue'
import PageHeader from '../components/PageHeader.vue'
import PlatformBadge from '../components/PlatformBadge.vue'
import StatusTag from '../components/StatusTag.vue'
import { getAccounts, triggerCheckin } from '../api/accounts'
import { getStats } from '../api/dashboard'
import { getLogs } from '../api/logs'
import { getPlugins } from '../api/plugins'
import { errorMessage } from '../utils/confirm'
import { fmtDateTime, fmtDuration, platformName } from '../utils/format'
import { waitForJob } from '../utils/jobs'
import type { Account, CheckinJobResult, CheckinLog, DashboardStats, Plugin } from '../types'

const stats = ref<DashboardStats | null>(null)
const logs = ref<CheckinLog[]>([])
const plugins = ref<Plugin[]>([])
const accounts = ref<Account[]>([])
const loading = ref(true)
const loadError = ref('')
/** 正在手动签到的账户 id，用于按钮 loading 与防重复点击。 */
const checkingId = ref<number | null>(null)

const load = async (): Promise<void> => {
  loading.value = true
  loadError.value = ''
  try {
    const [s, page, pls, accs] = await Promise.all([
      getStats(),
      getLogs({ page_size: 8 }),
      getPlugins(),
      getAccounts(),
    ])
    stats.value = s
    logs.value = page.items
    plugins.value = pls
    accounts.value = accs
  } catch (error) {
    loadError.value = errorMessage(error, '加载概览数据失败')
  } finally {
    loading.value = false
  }
}

/**
 * 今日签到进度：已启用账户中「今日已有确定结果」的账户比例。
 *
 * 用 today_completed_accounts（成功 + 部分完成 + 状态未知，按账户去重）而不是
 * today_success（执行次数）：部分完成说明外部动作已发生过，不能引导用户再跑一次；
 * 同一账户手动补跑一次也不应让完成度超过 100%。
 */
const progress = computed(() => {
  const total = stats.value?.account_enabled ?? 0
  const done = stats.value?.today_enabled_completed_accounts ?? 0
  const rate = total > 0 ? Math.min(100, Math.round((done / total) * 100)) : 0
  return { total, done, rate }
})

/** 调度器的真实状态；未运行就明确显示未运行，不写死「运行中」。 */
const scheduler = computed(() => stats.value?.scheduler ?? null)
const runtime = computed(() => stats.value?.runtime ?? null)

const runtimeWarnings = computed(() => {
  const r = runtime.value
  if (!r) return []
  const warnings: string[] = []
  if (!r.database_ok) warnings.push('数据库不可用')
  if (r.scheduler_state === 'error') warnings.push('最近一次调度扫描失败')
  if (r.scheduler_state === 'stalled') warnings.push('调度器长时间未完成扫描')
  if (r.scheduler_state === 'overdue') warnings.push('存在超时未结束的任务，请查看执行日志')
  if (r.scheduler_state === 'stopped') warnings.push('调度器已停止')
  if (r.scheduler_state === 'unknown') warnings.push('调度状态未知')
  if (r.disk_state === 'critical' || r.disk_state === 'low') {
    warnings.push(`数据磁盘剩余空间不足（${r.disk_free_mb ?? '?'} MiB）`)
  }
  if (r.disk_state === 'unknown') warnings.push('无法读取磁盘状态')
  return warnings
})

const schedulerNextRun = computed(() => {
  const raw = scheduler.value?.next_run_at
  return raw && raw.length >= 16 ? raw.slice(11, 16) : ''
})

/** 主要指标：仅展示后端真实返回的数字，并明确每个数字的口径。 */
const metrics = computed(() => {
  const s = stats.value
  const skipped = s?.today_skipped ?? 0
  const partial = s?.today_partial ?? 0
  return [
    {
      key: 'accounts',
      label: '账户',
      icon: User,
      value: s?.account_total ?? 0,
      note: `已启用 ${s?.account_enabled ?? 0}`,
    },
    {
      key: 'done',
      label: '今日已有结果',
      icon: CircleCheck,
      value: s?.today_completed_accounts ?? 0,
      note: `成功 ${s?.today_success ?? 0} 次 · 部分 ${partial} · 未知 ${s?.today_unknown ?? 0}`,
      tone: 'ok' as const,
    },
    {
      key: 'failed',
      label: '今日失败',
      icon: WarningFilled,
      value: s?.today_failed ?? 0,
      note: skipped > 0 ? `另有 ${skipped} 次跳过` : '仅统计明确失败的执行',
      tone: 'bad' as const,
    },
    {
      key: 'week',
      label: '7 天成功',
      icon: Calendar,
      value: s?.week_success ?? 0,
      note: `已接入 ${s?.plugin_count ?? 0} 个平台`,
    },
  ]
})

/** 已启用且支持手动签到的账户（停用账户仍可查看，但不在此处触发签到）。 */
const activeAccounts = computed(() =>
  accounts.value.filter((item) => item.enabled && item.plugin_state === 'ok').slice(0, 6),
)

const doCheckin = async (account: Account): Promise<void> => {
  checkingId.value = account.id
  try {
    const { job_id } = await triggerCheckin(account.id)
    const job = await waitForJob<CheckinJobResult>(job_id)
    const result = job.result
    if (result?.status === 'success') ElMessage.success(`「${account.name}」签到成功`)
    else if (result?.status === 'partial') ElMessage.warning(`「${account.name}」部分完成：${result.message}`)
    else if (result?.status === 'unknown') ElMessage.warning(`「${account.name}」结果未知，请先确认平台状态，避免重复执行`)
    else if (result?.status === 'skipped') ElMessage.warning(`「${account.name}」本次已跳过：${result.message}`)
    else ElMessage.warning(`「${account.name}」签到失败：${result?.message || '请查看执行记录'}`)
    await load()
  } catch (error) {
    ElMessage.error(errorMessage(error, '签到失败'))
  } finally {
    checkingId.value = null
  }
}

onMounted(load)
</script>

<template>
  <div class="page overview-page">
    <PageHeader title="概览" description="查看任务进度、执行记录和系统状态。">
      <template #actions>
        <el-button :icon="Refresh" :loading="loading" @click="load">刷新</el-button>
        <!-- 纯跳转用链接：支持中键/新标签页打开 -->
        <el-button tag="router-link" to="/accounts" type="primary" :icon="User">
          管理账户
        </el-button>
      </template>
    </PageHeader>

    <div v-if="loadError" class="alert" role="alert">
      <span>{{ loadError }}</span>
      <el-button size="small" @click="load">重试</el-button>
    </div>
    <div v-if="runtimeWarnings.length" class="alert" role="status">
      <span>运行异常：{{ runtimeWarnings.join('；') }}</span>
    </div>

    <section class="metrics card" aria-label="关键指标" :aria-busy="loading">
      <article v-for="m in metrics" :key="m.key" class="metric">
        <div class="metric-head">
          <p class="metric-label">{{ m.label }}</p>
          <el-icon :size="16" class="metric-icon" aria-hidden="true">
            <component :is="m.icon" />
          </el-icon>
        </div>
        <p class="metric-value" :class="stats && m.value > 0 ? m.tone : undefined">
          {{ stats ? m.value : '—' }}
        </p>
        <p class="metric-note">{{ stats ? m.note : loading ? '读取中…' : '暂无数据' }}</p>
      </article>
    </section>

    <section class="daily-progress" aria-labelledby="progress-title">
      <div class="progress-head">
        <div>
          <h2 id="progress-title" class="card-title">今日进度</h2>
          <p class="card-sub">已启用账户中今日已有结果的比例</p>
        </div>
        <p v-if="stats" class="progress-count">
          {{ progress.done }}<span> / {{ progress.total }}</span>
        </p>
      </div>

      <div v-if="stats" class="progress-body">
        <div
          class="progress-track"
          role="progressbar"
          :aria-valuenow="progress.rate"
          aria-valuemin="0"
          aria-valuemax="100"
          :aria-valuetext="`${progress.done} / ${progress.total} 个启用账户已有结果`"
          aria-labelledby="progress-title"
        >
          <div class="progress-fill" :style="{ width: `${progress.rate}%` }"></div>
        </div>
        <span class="progress-value">{{ progress.rate }}%</span>
      </div>
      <p v-if="!stats || !progress.total" class="progress-empty">
        {{ !stats ? (loading ? '正在读取进度…' : '进度暂不可用') : '暂无启用账户' }}
      </p>

      <!-- 调度状态来自后端实时指标；不把缺失数据当作运行正常。 -->
      <div class="sched-status">
        <span class="sched-label" :class="runtime?.scheduler_state === 'ok' ? 'is-on' : 'is-off'">
          <span class="sched-dot" aria-hidden="true"></span>
          {{
            scheduler === null || !runtime || runtime.scheduler_state === 'unknown'
              ? '调度状态未知'
              : runtime.scheduler_state === 'ok'
                ? '调度正常'
                : scheduler.running ? '调度异常' : '调度已停止'
          }}
        </span>
        <span v-if="schedulerNextRun" class="sched-meta">下次扫描 {{ schedulerNextRun }}</span>
        <span v-if="scheduler?.active_runs" class="sched-meta">
          执行中 {{ scheduler.active_runs }} 个
        </span>
      </div>
    </section>

    <div class="detail-grid">
      <section class="card detail-panel" aria-labelledby="quick-title" :aria-busy="loading">
        <div class="card-head detail-head">
          <div>
            <h2 id="quick-title" class="card-title">快捷签到</h2>
            <p class="card-sub">最多显示 6 个已启用的可执行账户</p>
          </div>
          <el-button tag="router-link" to="/accounts" link type="primary">
            全部账户
            <el-icon :size="12"><ArrowRight /></el-icon>
          </el-button>
        </div>

        <div v-if="activeAccounts.length" class="list-header" aria-hidden="true">
          <span>账户 / 计划</span>
          <span>操作</span>
        </div>
        <ul v-if="activeAccounts.length" class="quick-list">
          <li v-for="account in activeAccounts" :key="account.id" class="quick-row">
            <PlatformBadge :platform="account.platform" :plugins="plugins" :show-name="false" />
            <div class="quick-main">
              <span class="quick-name">{{ account.name }}</span>
              <span class="quick-meta">
                <span>{{ platformName(plugins, account.platform) }}</span>
                <span>每日 {{ account.schedule_time }}</span>
                <span>最近 {{ account.last_checkin_at ? fmtDateTime(account.last_checkin_at) : '未执行' }}</span>
              </span>
            </div>
            <el-button
              size="small"
              :loading="checkingId === account.id"
              :disabled="checkingId !== null && checkingId !== account.id"
              @click="doCheckin(account)"
            >
              签到
            </el-button>
          </li>
        </ul>
        <p v-else-if="loading || !stats" class="list-pending" role="status">
          {{ loading ? '正在加载账户…' : '账户数据暂不可用' }}
        </p>
        <EmptyState
          v-else
          compact
          title="暂无可执行账户"
          description="启用账户并检查对应平台状态。"
        >
          <el-button tag="router-link" to="/accounts" type="primary" size="small">新增账户</el-button>
        </EmptyState>
      </section>

      <section class="card detail-panel" aria-labelledby="recent-title" :aria-busy="loading">
        <div class="card-head detail-head">
          <div>
            <h2 id="recent-title" class="card-title">最近执行</h2>
            <p class="card-sub">最多显示 8 条运行记录</p>
          </div>
          <el-button tag="router-link" to="/logs" link type="primary">
            查看全部
            <el-icon :size="12"><ArrowRight /></el-icon>
          </el-button>
        </div>
        <div v-if="logs.length" class="list-header" aria-hidden="true">
          <span>执行详情</span>
          <span>状态</span>
        </div>
        <ul v-if="logs.length" class="recent-list">
          <li v-for="item in logs" :key="item.id" class="recent-row">
            <div class="recent-body">
              <div class="recent-account">
                <span class="recent-name">{{ item.account_name }}</span>
                <PlatformBadge :platform="item.platform" :plugins="plugins" size="sm" />
              </div>
              <p class="recent-msg">{{ item.message || '无详细信息' }}</p>
              <p class="recent-meta">
                {{ fmtDateTime(item.executed_at) }} · {{ item.source === 'auto' ? '定时' : '手动' }} ·
                {{ fmtDuration(item.duration_ms) }}
              </p>
            </div>
            <StatusTag :status="item.status" />
          </li>
        </ul>
        <p v-else-if="loading || !stats" class="list-pending" role="status">
          {{ loading ? '正在加载记录…' : '执行记录暂不可用' }}
        </p>
        <EmptyState
          v-else
          compact
          title="暂无执行记录"
          description="任务运行后，记录会显示在这里。"
        >
          <el-button tag="router-link" to="/accounts" size="small">管理账户</el-button>
        </EmptyState>
      </section>
    </div>
  </div>
</template>

<style scoped>
.overview-page {
  container-type: inline-size;
}

.alert {
  display: flex;
  flex-wrap: wrap;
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

.alert > span {
  min-width: 0;
  overflow-wrap: anywhere;
}

/* 指标共享一个边界，保持各项的数字口径独立。 */
.metrics {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  overflow: hidden;
}

.metric {
  min-width: 0;
  padding: var(--sp-4);
}

.metric + .metric {
  border-left: 1px solid var(--c-border);
}

.metric-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
}

.metric-icon {
  flex: none;
  color: var(--c-ink-3);
}

.metric-label {
  font-size: var(--fs-sm);
  font-weight: 500;
  color: var(--c-ink-2);
}

.metric-value {
  margin-top: var(--sp-2);
  font-size: var(--fs-3xl);
  font-weight: 650;
  font-variant-numeric: tabular-nums;
  line-height: 1.2;
  letter-spacing: -0.025em;
  color: var(--c-ink);
  overflow-wrap: anywhere;
}

.metric-value.bad {
  color: var(--c-bad);
}

.metric-note {
  margin-top: var(--sp-1);
  font-size: var(--fs-xs);
  color: var(--c-ink-3);
  overflow-wrap: anywhere;
}

/* 不用额外图表、背景卡片，直接展示去重后的每日进度。 */
.daily-progress {
  padding-bottom: var(--sp-4);
  border-bottom: 1px solid var(--c-border);
}

.progress-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--sp-3);
}

.progress-head .card-sub {
  margin-top: var(--sp-1);
}

.progress-count {
  color: var(--c-ink);
  font-size: var(--fs-xl);
  font-weight: 650;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.progress-count > span {
  color: var(--c-ink-3);
  font-size: var(--fs-base);
  font-weight: 400;
}

.progress-body {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  margin: var(--sp-2) 0 var(--sp-3);
}

.progress-track {
  flex: 1;
  height: 6px;
  border-radius: var(--r-full);
  background: var(--c-surface-3);
  overflow: hidden;
}

.progress-fill {
  height: 100%;
  border-radius: var(--r-full);
  background: var(--c-brand);
  transition: width var(--dur-base) var(--ease-out);
}

.progress-value {
  font-size: var(--fs-sm);
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  color: var(--c-ink-2);
}

.progress-empty {
  margin: var(--sp-2) 0;
  font-size: var(--fs-xs);
  color: var(--c-ink-3);
}

.sched-status,
.sched-label {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
}

.sched-status {
  column-gap: var(--sp-4);
  color: var(--c-ink-3);
  font-size: var(--fs-xs);
}

.sched-dot {
  flex: none;
  width: 6px;
  height: 6px;
  border-radius: var(--r-full);
  background: currentColor;
}

.sched-label {
  font-weight: 500;
}

.sched-label.is-on {
  color: var(--c-ok);
}

.sched-label.is-off {
  color: var(--c-warn);
}

.sched-meta {
  font-variant-numeric: tabular-nums;
}

/* 详情布局以内容区实际宽度为准，侧栏折叠也能正确重排。 */
.detail-grid {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1.2fr);
  align-items: start;
  gap: var(--sp-4);
}

.detail-panel {
  min-width: 0;
  overflow: hidden;
}

.detail-head {
  align-items: flex-start;
  gap: var(--sp-3);
  padding: var(--sp-4);
}

.detail-head .card-sub {
  margin-top: var(--sp-1);
}

.detail-head :deep(.el-button) {
  flex: none;
}

.list-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: var(--sp-3);
  padding: var(--sp-2) var(--sp-4);
  background: var(--c-surface-2);
  border-bottom: 1px solid var(--c-border);
  font-size: var(--fs-xs);
  color: var(--c-ink-3);
  font-weight: 500;
}

.quick-list,
.recent-list {
  display: flex;
  flex-direction: column;
}

.quick-row,
.recent-row {
  display: flex;
  gap: var(--sp-3);
  padding: var(--sp-3) var(--sp-4);
  align-items: flex-start;
}

.quick-row {
  align-items: center;
}

.quick-row + .quick-row,
.recent-row + .recent-row {
  border-top: 1px solid var(--c-border);
}

.quick-main,
.recent-body {
  flex: 1;
  min-width: 0;
}

.quick-main {
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
}

.quick-row :deep(.el-button),
.recent-row :deep(.status-tag) {
  flex: none;
}

.quick-name,
.recent-name {
  font-size: var(--fs-base);
  font-weight: 600;
  color: var(--c-ink);
  overflow-wrap: anywhere;
}

.quick-meta,
.recent-meta {
  font-size: var(--fs-xs);
  color: var(--c-ink-3);
  font-variant-numeric: tabular-nums;
  overflow-wrap: anywhere;
}

.quick-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-1) var(--sp-2);
}

.recent-account {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-1) var(--sp-2);
}

.recent-account :deep(.platform) {
  max-width: 100%;
}

.recent-msg {
  margin-top: var(--sp-1);
  color: var(--c-ink-2);
  font-size: var(--fs-sm);
  overflow-wrap: anywhere;
}

.recent-meta {
  margin-top: var(--sp-1);
}

.list-pending {
  padding: var(--sp-5) var(--sp-4);
  text-align: center;
  color: var(--c-ink-3);
  font-size: var(--fs-sm);
}

@container (max-width: 820px) {
  .detail-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}

@container (max-width: 710px) {
  .metrics {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .metric:nth-child(2n + 1) {
    border-left: 0;
  }

  .metric:nth-child(n + 3) {
    border-top: 1px solid var(--c-border);
  }
}

@container (max-width: 420px) {
  .metric {
    padding: var(--sp-3);
  }

  .metric-value {
    font-size: var(--fs-2xl);
  }

  .metric-icon {
    display: none;
  }

  .detail-head,
  .quick-row,
  .recent-row {
    padding-inline: var(--sp-3);
    gap: var(--sp-2);
  }

  .list-header {
    padding-inline: var(--sp-3);
  }
}
</style>
