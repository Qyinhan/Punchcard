<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Refresh, Search } from '@element-plus/icons-vue'

import EmptyState from '../components/EmptyState.vue'
import PageHeader from '../components/PageHeader.vue'
import PlatformBadge from '../components/PlatformBadge.vue'
import StatusTag from '../components/StatusTag.vue'
import { getLogs, clearLogs } from '../api/logs'
import { getPlugins } from '../api/plugins'
import { errorMessage } from '../utils/confirm'
import { fmtDateTime, fmtDuration } from '../utils/format'
import type { CheckinLog, LogQuery, LogStatus, Plugin } from '../types'

const PAGE_SIZE = 20

const route = useRoute()
const router = useRouter()

const logs = ref<CheckinLog[]>([])
const plugins = ref<Plugin[]>([])
const total = ref(0)
const page = ref(1)
const loading = ref(true)
const loadError = ref('')
const detailVisible = ref(false)
const selectedLog = ref<CheckinLog | null>(null)
const showDetails = (log: CheckinLog): void => {
  selectedLog.value = log
  detailVisible.value = true
}

/** 已应用的筛选条件（点击「查询」后才生效）。 */
const filters = reactive<{ platform: string; status: LogStatus | '' }>({
  platform: '',
  status: '',
})

const hasFilter = computed(() => Boolean(filters.platform || filters.status))

/** 从 URL 读取初始状态，刷新/分享链接后筛选与页码不丢。 */
const readQuery = (): { page: number; platform: string; status: LogStatus | '' } => {
  const rawPage = Number(route.query.page)
  const rawStatus = route.query.status
  const known: LogStatus[] = ['success', 'failed', 'skipped', 'partial', 'unknown']
  return {
    page: Number.isInteger(rawPage) && rawPage > 0 ? rawPage : 1,
    platform: typeof route.query.platform === 'string' ? route.query.platform : '',
    status: known.find((item) => item === rawStatus) ?? '',
  }
}

/** 把当前筛选写回 URL（replace：不把每次翻页都塞进历史）。 */
const syncQuery = async (): Promise<void> => {
  const query: Record<string, string> = {}
  if (filters.platform) query.platform = filters.platform
  if (filters.status) query.status = filters.status
  if (page.value > 1) query.page = String(page.value)
  await router.replace({ query })
}

const load = async (targetPage = page.value): Promise<void> => {
  loading.value = true
  loadError.value = ''
  try {
    const query: LogQuery = { page: targetPage, page_size: PAGE_SIZE }
    if (filters.platform) query.platform = filters.platform
    if (filters.status) query.status = filters.status
    const data = await getLogs(query)
    logs.value = data.items
    total.value = data.total
    page.value = targetPage
    await syncQuery()
  } catch (error) {
    loadError.value = errorMessage(error, '加载日志失败')
  } finally {
    loading.value = false
  }
}

const search = (): void => {
  void load(1)
}

const resetFilters = (): void => {
  filters.platform = ''
  filters.status = ''
  void load(1)
}

/**
 * 删除当前筛选结果。
 *
 * 只在有筛选条件时可用：没有范围的一键全清容易误删全部历史，界面不提供该入口。
 */
const clearFiltered = async (): Promise<void> => {
  if (!hasFilter.value) return
  try {
    await ElMessageBox.confirm(
      '将删除当前筛选条件下的全部日志（不影响已执行任务的每日状态），此操作不可恢复。',
      '删除筛选结果',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }

  try {
    await clearLogs({
      ...(filters.platform ? { platform: filters.platform } : {}),
      ...(filters.status ? { status: filters.status } : {}),
    })
    ElMessage.success('已删除筛选结果')
    await load(1)
  } catch (error) {
    ElMessage.error(errorMessage(error, '删除失败'))
  }
}

onMounted(async () => {
  const initial = readQuery()
  filters.platform = initial.platform
  filters.status = initial.status

  try {
    plugins.value = await getPlugins()
  } catch (error) {
    // 插件列表只用于筛选下拉与平台名展示，失败不阻塞日志加载
    ElMessage.warning(errorMessage(error, '加载平台列表失败，平台名称可能显示为标识符'))
  }
  await load(initial.page)
})

// 浏览器前进/后退会改 URL：跟随 URL 重新加载，保持「URL 即状态」
watch(
  () => route.query,
  (next, prev) => {
    if (next.page === prev?.page && next.platform === prev?.platform && next.status === prev?.status) return
    const target = readQuery()
    if (target.page === page.value && target.platform === filters.platform && target.status === filters.status) return
    filters.platform = target.platform
    filters.status = target.status
    void load(target.page)
  },
)
</script>

<template>
  <div class="page">
    <PageHeader title="执行记录" description="查看任务结果与运行详情。">
      <template #actions>
        <el-button :icon="Refresh" :loading="loading" @click="load()">刷新</el-button>
      </template>
    </PageHeader>

    <section class="card log-panel" aria-labelledby="log-table-title">
      <div class="card-head log-panel-head">
        <h2 id="log-table-title" class="card-title">全部记录</h2>
        <span class="card-sub result-count">共 {{ total }} 条</span>
      </div>

      <form class="filters" role="search" @submit.prevent="search">
        <!-- 用 <label> 包裹控件：Element Plus 内部 input 是其后代，点击文字即可聚焦 -->
        <label class="filter">
          <span class="filter-label">平台</span>
          <el-select v-model="filters.platform" clearable placeholder="全部平台" aria-label="按平台筛选">
            <el-option v-for="p in plugins" :key="p.platform" :label="p.name" :value="p.platform" />
          </el-select>
        </label>

        <label class="filter">
          <span class="filter-label">结果</span>
          <el-select v-model="filters.status" clearable placeholder="全部结果" aria-label="按结果筛选">
            <el-option label="成功" value="success" />
            <el-option label="失败" value="failed" />
            <el-option label="跳过" value="skipped" />
            <el-option label="部分完成" value="partial" />
            <el-option label="状态未知" value="unknown" />
          </el-select>
        </label>

        <div class="filter-actions">
          <el-button type="primary" native-type="submit" :icon="Search">查询</el-button>
          <el-button native-type="button" :disabled="!hasFilter" @click="resetFilters">重置</el-button>
          <el-button
            v-if="hasFilter"
            type="danger"
            plain
            native-type="button"
            :disabled="total === 0"
            @click="clearFiltered"
          >
            删除筛选结果
          </el-button>
        </div>
      </form>

      <div v-if="loadError" class="alert" role="alert">
        <span>{{ loadError }}</span>
        <el-button size="small" @click="load()">重试</el-button>
      </div>

      <div v-if="loading" class="loading-block" role="status">正在加载日志…</div>

      <template v-else-if="logs.length">
        <!-- 桌面按列扫读；窄屏使用相同数据的纵向列表，避免横向滚动。 -->
        <div class="table-scroll">
          <el-table :data="logs" style="width: 100%" :border="false">
            <el-table-column label="时间" width="146">
              <template #default="{ row }: { row: CheckinLog }">
                <span class="mono time" :title="`执行日期：${row.execution_date || '—'}`">{{ fmtDateTime(row.executed_at, { withSeconds: true }) }}</span>
              </template>
            </el-table-column>

            <el-table-column prop="account_name" label="账户" min-width="120" show-overflow-tooltip />

            <el-table-column label="平台" width="120">
              <template #default="{ row }: { row: CheckinLog }">
                <PlatformBadge :platform="row.platform" :plugins="plugins" size="sm" />
              </template>
            </el-table-column>

            <el-table-column label="触发" width="68">
              <template #default="{ row }: { row: CheckinLog }">
                {{ row.source === 'auto' ? '定时' : '手动' }}
              </template>
            </el-table-column>

            <el-table-column label="结果" width="106">
              <template #default="{ row }: { row: CheckinLog }">
                <StatusTag :status="row.status" />
              </template>
            </el-table-column>

            <el-table-column label="耗时" width="84" align="right">
              <template #default="{ row }: { row: CheckinLog }">
                <span class="mono">{{ fmtDuration(row.duration_ms) }}</span>
              </template>
            </el-table-column>

            <el-table-column prop="message" label="信息" min-width="210">
              <template #default="{ row }: { row: CheckinLog }">
                <div class="message-cell">
                  <span class="message">{{ row.message || '—' }}</span>
                  <el-button v-if="row.result_details?.length" type="primary" link @click="showDetails(row)">
                    目标详情（{{ row.result_details.length }}）
                  </el-button>
                </div>
              </template>
            </el-table-column>
          </el-table>
        </div>

        <ul class="log-list" aria-label="执行记录">
          <li v-for="log in logs" :key="log.id" class="log-item">
            <header class="log-item-head">
              <div class="log-identity">
                <strong>{{ log.account_name }}</strong>
                <PlatformBadge :platform="log.platform" :plugins="plugins" size="sm" />
              </div>
              <StatusTag :status="log.status" />
            </header>
            <p class="message">{{ log.message || '—' }}</p>
            <footer class="log-item-foot">
              <div class="log-meta">
                <time class="mono time" :datetime="log.executed_at" :title="`执行日期：${log.execution_date || '—'}`">
                  {{ fmtDateTime(log.executed_at, { withSeconds: true }) }}
                </time>
                <span>{{ log.source === 'auto' ? '定时' : '手动' }}</span>
                <span class="mono">{{ fmtDuration(log.duration_ms) }}</span>
              </div>
              <el-button v-if="log.result_details?.length" type="primary" link @click="showDetails(log)">
                目标详情（{{ log.result_details.length }}）
              </el-button>
            </footer>
          </li>
        </ul>

        <div class="pager">
          <el-pagination
            background
            layout="prev, pager, next, jumper"
            :total="total"
            :page-size="PAGE_SIZE"
            :pager-count="5"
            :current-page="page"
            @current-change="(p: number) => load(p)"
          />
        </div>
      </template>

      <EmptyState
        v-else
        :title="hasFilter ? '没有匹配结果' : '暂无执行记录'"
        :description="
          hasFilter
            ? '试试其他筛选条件。'
            : '任务执行后会自动生成记录。'
        "
      >
        <el-button v-if="hasFilter" @click="resetFilters">重置筛选</el-button>
      </EmptyState>
    </section>
    <el-dialog v-model="detailVisible" title="目标执行详情" width="min(640px, calc(100vw - 32px))" destroy-on-close>
      <p v-if="selectedLog" class="detail-summary">
        {{ selectedLog.account_name }} · {{ selectedLog.execution_date }} · {{ selectedLog.message }}
      </p>
      <ul class="detail-list" aria-label="目标结果">
        <li v-for="(result, index) in selectedLog?.result_details ?? []" :key="index" class="detail-item">
          <div class="detail-item-head">
            <strong>{{ result.target }}</strong>
            <StatusTag :status="result.status" />
          </div>
          <p>{{ result.detail || '—' }}</p>
        </li>
      </ul>
    </el-dialog>
  </div>
</template>

<style scoped>
.log-panel {
  container: log-panel / inline-size;
  min-width: 0;
  overflow: hidden;
}

.result-count {
  font-variant-numeric: tabular-nums;
}

.alert {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-3);
  margin: var(--sp-3) var(--sp-4);
  padding: var(--sp-3) var(--sp-4);
  border: 1px solid var(--c-bad-border);
  border-radius: var(--r-md);
  background: var(--c-bad-soft);
  color: var(--c-bad);
  font-size: var(--fs-sm);
}

.filters {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  gap: var(--sp-2) var(--sp-3);
  padding: var(--sp-3) var(--sp-4);
  border-bottom: 1px solid var(--c-border);
  background: var(--c-surface);
}

.filter {
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
  min-width: 0;
  width: 152px;
}

.filter-label {
  font-size: var(--fs-xs);
  font-weight: 500;
  color: var(--c-ink-3);
}

.filter-actions {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-2);
  margin-left: auto;
}

.filter-actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

.loading-block {
  padding: var(--sp-10);
  text-align: center;
  font-size: var(--fs-sm);
  color: var(--c-ink-3);
}

.table-scroll {
  overflow-x: auto;
}

.table-scroll :deep(.el-table) {
  min-width: 854px;
}

.time {
  font-size: var(--fs-xs);
  color: var(--c-ink-2);
}

.message {
  color: var(--c-ink-2);
  font-size: var(--fs-sm);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.message-cell {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: var(--sp-1);
}

.log-list {
  display: none;
}

.log-item {
  display: grid;
  gap: var(--sp-2);
  padding: var(--sp-3) var(--sp-4);
}

.log-item + .log-item {
  border-top: 1px solid var(--c-border);
}

.log-item-head,
.log-item-foot {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--sp-2);
}

.log-identity {
  min-width: 0;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-1) var(--sp-3);
}

.log-identity strong,
.detail-item-head strong {
  font-weight: 600;
  color: var(--c-ink);
  overflow-wrap: anywhere;
}

.log-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-1) var(--sp-3);
  color: var(--c-ink-3);
  font-size: var(--fs-xs);
}

.log-item-foot {
  flex-wrap: wrap;
}

.pager {
  display: flex;
  justify-content: flex-end;
  padding: var(--sp-3) var(--sp-4);
  border-top: 1px solid var(--c-border);
}

.detail-summary {
  margin-bottom: var(--sp-3);
  color: var(--c-ink-3);
  font-size: var(--fs-sm);
  overflow-wrap: anywhere;
}

.detail-list {
  max-height: 420px;
  overflow-y: auto;
  overscroll-behavior: contain;
  border: 1px solid var(--c-border);
  border-radius: var(--r-md);
}

.detail-item {
  padding: var(--sp-3);
  font-size: var(--fs-sm);
}

.detail-item + .detail-item {
  border-top: 1px solid var(--c-border);
}

.detail-item-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: var(--sp-3);
  margin-bottom: var(--sp-1);
}

.detail-item p {
  overflow-wrap: anywhere;
  white-space: pre-wrap;
}

@container log-panel (max-width: 879px) {
  .table-scroll {
    display: none;
  }

  .log-list {
    display: block;
  }
}

@container log-panel (max-width: 620px) {
  .filters {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .filter {
    width: 100%;
  }

  .filter-actions {
    grid-column: 1 / -1;
    width: 100%;
    margin-left: 0;
  }

  .filter-actions :deep(.el-button) {
    flex: 1;
  }

  .pager {
    justify-content: center;
    padding: var(--sp-2);
  }

  .pager :deep(.el-pagination) {
    flex-wrap: wrap;
    justify-content: center;
    gap: var(--sp-1);
  }

  .pager :deep(.el-pagination__jump) {
    flex-basis: 100%;
    justify-content: center;
    margin-left: 0;
  }

  .alert {
    margin-inline: var(--sp-4);
  }
}

@media (max-width: 640px) {
  .log-item {
    padding-inline: var(--sp-3);
  }
}
</style>
