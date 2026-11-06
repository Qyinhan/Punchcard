<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { ArrowRight, CircleCheck, Calendar, Refresh, User, VideoPlay, WarningFilled } from '@element-plus/icons-vue'

import EmptyState from '../components/EmptyState.vue'
import PageHeader from '../components/PageHeader.vue'
import PlatformBadge from '../components/PlatformBadge.vue'
import StatusTag from '../components/StatusTag.vue'
import { getAccounts, triggerCheckin } from '../api/accounts'
import { getStats } from '../api/dashboard'
import { getLogs } from '../api/logs'
import { getPlugins } from '../api/plugins'
import { errorMessage } from '../utils/confirm'
import { fmtDateTime, fmtDuration } from '../utils/format'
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
  const done = stats.value?.today_completed_accounts ?? 0
  const rate = total > 0 ? Math.min(100, Math.round((done / total) * 100)) : 0
  return { total, done, rate }
})

/** 调度器的真实状态；未运行就明确显示未运行，不写死「运行中」。 */
const scheduler = computed(() => stats.value?.scheduler ?? null)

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
      label: '今日完成',
      icon: CircleCheck,
      value: s?.today_completed_accounts ?? 0,
      note:
        partial > 0
          ? `成功执行 ${s?.today_success ?? 0} 次，部分完成 ${partial} 次`
          : `今日成功执行 ${s?.today_success ?? 0} 次`,
      tone: 'ok' as const,
    },
    {
      key: 'failed',
      label: '今日失败',
      icon: WarningFilled,
      value: s?.today_failed ?? 0,
      note: skipped > 0 ? `另有 ${skipped} 次错过窗口已跳过` : '暂无失败记录',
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
const activeAccounts = computed(() => accounts.value.filter((item) => item.enabled).slice(0, 6))

const doCheckin = async (account: Account): Promise<void> => {
  checkingId.value = account.id
  try {
    const { job_id } = await triggerCheckin(account.id)
    const job = await waitForJob<CheckinJobResult>(job_id)
    const result = job.result
    if (result?.status === 'success') ElMessage.success(`「${account.name}」签到成功`)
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
  <div class="page">
    <PageHeader title="概览" description="掌握任务进度与执行结果。">
      <template #actions>
        <el-button :icon="Refresh" :loading="loading" @click="load">刷新</el-button>
        <!-- 纯跳转用链接：支持中键/新标签页打开 -->
        <el-button tag="router-link" to="/accounts" type="primary" :icon="VideoPlay">
          管理账户
        </el-button>
      </template>
    </PageHeader>

    <div v-if="loadError" class="alert" role="alert">
      <span>{{ loadError }}</span>
      <el-button size="small" @click="load">重试</el-button>
    </div>

    <!-- 指标区 -->
    <section class="metrics" aria-label="关键指标">
      <article v-for="m in metrics" :key="m.key" class="metric card">
        <div class="metric-head">
          <p class="metric-label">{{ m.label }}</p>
          <span class="metric-icon" :class="m.tone" aria-hidden="true">
            <el-icon :size="17"><component :is="m.icon" /></el-icon>
          </span>
        </div>
        <p class="metric-value mono" :class="m.tone">{{ m.value }}</p>
        <p class="metric-note">{{ m.note }}</p>
      </article>
    </section>

    <div class="grid">
      <!-- 今日进度 -->
      <section class="card progress-card" aria-labelledby="progress-title">
        <div class="card-head">
          <h2 id="progress-title" class="card-title">今日进度</h2>
          <span class="card-sub">
            {{ progress.total ? `${progress.done} / ${progress.total} 个账户` : '暂无启用账户' }}
          </span>
        </div>

        <!-- 调度状态来自后端真实指标；拿不到时明确显示「未知」，绝不写死运行中 -->
        <p class="sched-status" :class="scheduler?.running ? 'is-on' : 'is-off'">
          <span class="sched-dot" aria-hidden="true"></span>
          <span>{{
            scheduler === null
              ? '状态未知'
              : scheduler.running
                ? '调度正常'
                : '调度已停止'
          }}</span>
          <span v-if="schedulerNextRun" class="sched-meta">下次扫描 {{ schedulerNextRun }}</span>
          <span v-if="scheduler?.active_runs" class="sched-meta">
            执行中 {{ scheduler.active_runs }} 个
          </span>
        </p>

        <div class="progress-body">
          <div
            class="progress-track"
            role="progressbar"
            :aria-valuenow="progress.rate"
            aria-valuemin="0"
            aria-valuemax="100"
            :aria-label="`今日签到完成度 ${progress.rate}%`"
          >
            <div class="progress-fill" :style="{ width: `${progress.rate}%` }"></div>
          </div>
          <p class="progress-value mono">{{ progress.rate }}%</p>
        </div>

        <div v-if="activeAccounts.length" class="quick-list">
          <div v-for="account in activeAccounts" :key="account.id" class="quick-row">
            <PlatformBadge :platform="account.platform" :plugins="plugins" :show-name="false" size="sm" />
            <div class="quick-main">
              <span class="quick-name">{{ account.name }}</span>
              <span class="quick-meta">
                每日 {{ account.schedule_time }} · 最近 {{ account.last_checkin_at ? fmtDateTime(account.last_checkin_at) : '未执行' }}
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
          </div>
        </div>

        <EmptyState
          v-else-if="!loading"
          compact
          title="暂无启用账户"
          description="添加账户后即可开始。"
        >
          <el-button tag="router-link" to="/accounts" type="primary" size="small">新增账户</el-button>
        </EmptyState>
      </section>

      <!-- 最近动态 -->
      <section class="card" aria-labelledby="recent-title">
        <div class="card-head">
          <h2 id="recent-title" class="card-title">最近执行</h2>
          <el-button tag="router-link" to="/logs" link type="primary">
            查看全部
            <el-icon :size="12"><ArrowRight /></el-icon>
          </el-button>
        </div>

        <ul v-if="logs.length" class="timeline">
          <li v-for="item in logs" :key="item.id" class="timeline-item">
            <span class="timeline-dot" :class="item.status" aria-hidden="true"></span>
            <div class="timeline-body">
              <div class="timeline-head">
                <span class="timeline-name">{{ item.account_name }}</span>
                <PlatformBadge :platform="item.platform" :plugins="plugins" size="sm" />
                <StatusTag :status="item.status" />
              </div>
              <p class="timeline-msg">{{ item.message || (item.status === 'success' ? '签到成功' : '签到失败') }}</p>
              <p class="timeline-meta mono">
                {{ fmtDateTime(item.executed_at) }} · {{ item.source === 'auto' ? '定时' : '手动' }} ·
                {{ fmtDuration(item.duration_ms) }}
              </p>
            </div>
          </li>
        </ul>

        <EmptyState
          v-else-if="!loading"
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
.alert {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-3);
  padding: var(--sp-3) var(--sp-4);
  border: 1px solid var(--c-bad-border);
  border-left: 3px solid var(--c-bad);
  border-radius: var(--r-sm);
  background: var(--c-bad-soft);
  color: var(--c-bad);
  font-size: var(--fs-sm);
}

/* ---------- 指标 ---------- */

.metrics {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: var(--sp-4);
}

.metric {
  padding: 22px 24px;
  min-height: 148px;
  position: relative;
  overflow: hidden;
}

.metric-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.metric-icon {
  display: grid;
  place-items: center;
  width: 34px;
  height: 34px;
  border-radius: 10px;
  background: var(--c-brand-soft);
  color: var(--c-brand);
}

.metric-icon.ok { background: var(--c-ok-soft); color: var(--c-ok); }
.metric-icon.bad { background: var(--c-bad-soft); color: var(--c-bad); }

.metric-label {
  font-size: var(--fs-sm);
  color: var(--c-ink-3);
}

.metric-value {
  margin-top: 10px;
  font-size: 34px;
  font-weight: 700;
  line-height: 1.15;
  color: var(--c-ink);
}

.metric-value.ok {
  color: var(--c-ok);
}

.metric-value.bad {
  color: var(--c-bad);
}

.metric-note {
  margin-top: 6px;
  font-size: var(--fs-xs);
  color: var(--c-ink-3);
}

/* ---------- 双栏 ---------- */

.grid {
  display: grid;
  grid-template-columns: minmax(0, 1.06fr) minmax(0, .94fr);
  gap: var(--sp-4);
  align-items: start;
}

/* ---------- 进度卡 ---------- */

.sched-status {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
  padding: var(--sp-3) var(--sp-5) 0;
  font-size: var(--fs-xs);
  color: var(--c-ink-3);
}

.sched-dot {
  width: 6px;
  height: 6px;
  border-radius: var(--r-full);
  background: currentcolor;
}

.sched-status.is-on {
  color: var(--c-ok);
}

.sched-status.is-off {
  color: var(--c-warn);
}

.sched-meta {
  color: var(--c-ink-3);
  font-variant-numeric: tabular-nums;
}

.progress-body {
  display: flex;
  align-items: center;
  gap: var(--sp-4);
  padding: var(--sp-4) var(--sp-5) var(--sp-2);
}

.progress-track {
  flex: 1;
  height: 10px;
  border-radius: var(--r-full);
  background: var(--c-surface-3);
  overflow: hidden;
}

.progress-fill {
  height: 100%;
  border-radius: var(--r-full);
  background: var(--c-brand);
  transition: width var(--dur-slow) var(--ease-out);
  box-shadow: 0 0 0 1px rgb(79 70 229 / 5%);
}

.progress-value {
  font-size: var(--fs-lg);
  font-weight: 600;
  color: var(--c-ink);
}

.quick-list {
  display: flex;
  flex-direction: column;
  padding: var(--sp-2) var(--sp-5) var(--sp-4);
}

.quick-row {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  padding: var(--sp-2) 0;
  border-top: 1px solid var(--c-border);
}

.quick-row:first-child {
  border-top: 0;
}

.quick-main {
  display: flex;
  flex-direction: column;
  min-width: 0;
  flex: 1;
}

.quick-name {
  font-size: var(--fs-base);
  font-weight: 500;
  color: var(--c-ink);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.quick-meta {
  font-size: var(--fs-xs);
  color: var(--c-ink-3);
}

/* ---------- 时间线 ---------- */

.timeline {
  display: flex;
  flex-direction: column;
  padding: var(--sp-2) var(--sp-5) var(--sp-4);
}

.timeline-item {
  position: relative;
  display: flex;
  gap: var(--sp-3);
  padding: var(--sp-3) 0;
}

/* 用左侧竖线串起时间线，最后一项不画线 */
.timeline-item:not(:last-child)::before {
  content: '';
  position: absolute;
  left: 3px;
  top: 22px;
  bottom: -6px;
  width: 1px;
  background: var(--c-border);
}

.timeline-dot {
  flex: none;
  width: 7px;
  height: 7px;
  margin-top: 7px;
  border-radius: var(--r-full);
  background: var(--c-ink-4);
}

.timeline-dot.success {
  background: var(--c-ok);
}

.timeline-dot.failed {
  background: var(--c-bad);
}

.timeline-body {
  min-width: 0;
  flex: 1;
}

.timeline-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
}

.timeline-name {
  font-size: var(--fs-base);
  font-weight: 500;
  color: var(--c-ink);
}

.timeline-msg {
  margin-top: 4px;
  font-size: var(--fs-sm);
  color: var(--c-ink-2);
  line-height: 1.5;
  overflow-wrap: anywhere;
}

.timeline-meta {
  margin-top: 2px;
  font-size: var(--fs-xs);
  color: var(--c-ink-3);
}

/* ---------- 响应式 ---------- */

@media (max-width: 1280px) {
  .grid {
    grid-template-columns: minmax(0, 1fr);
  }
}

@media (max-width: 900px) {
  .metrics {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 480px) {
  .metrics {
    grid-template-columns: minmax(0, 1fr);
  }

  .metric-value {
    font-size: var(--fs-2xl);
  }
}
</style>
