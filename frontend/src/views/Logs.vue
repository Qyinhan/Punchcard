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
      '将删除当前筛选条件下的全部日志，此操作不可恢复。',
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
    <PageHeader title="执行记录" description="全部执行记录，可按平台与结果筛选；错误信息已在服务端脱敏。">
      <template #actions>
        <el-button :icon="Refresh" :loading="loading" @click="load()">刷新</el-button>
      </template>
    </PageHeader>

    <section class="card" aria-labelledby="log-table-title">
      <div class="card-head">
        <h2 id="log-table-title" class="card-title">执行记录</h2>
        <span class="card-sub">共 {{ total }} 条</span>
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
        <!-- 窄屏横向滚动，避免把表格挤成不可读的窄列 -->
        <div class="table-scroll">
          <el-table :data="logs" style="width: 100%" :border="false">
            <el-table-column label="时间" width="160">
              <template #default="{ row }: { row: CheckinLog }">
                <span class="mono time">{{ fmtDateTime(row.executed_at, { withSeconds: true }) }}</span>
              </template>
            </el-table-column>

            <el-table-column prop="account_name" label="账户" min-width="140" show-overflow-tooltip />

            <el-table-column label="平台" width="140">
              <template #default="{ row }: { row: CheckinLog }">
                <PlatformBadge :platform="row.platform" :plugins="plugins" size="sm" />
              </template>
            </el-table-column>

            <el-table-column label="触发" width="80">
              <template #default="{ row }: { row: CheckinLog }">
                {{ row.source === 'auto' ? '定时' : '手动' }}
              </template>
            </el-table-column>

            <el-table-column label="结果" width="90">
              <template #default="{ row }: { row: CheckinLog }">
                <StatusTag :status="row.status" />
              </template>
            </el-table-column>

            <el-table-column label="耗时" width="90" align="right">
              <template #default="{ row }: { row: CheckinLog }">
                <span class="mono">{{ fmtDuration(row.duration_ms) }}</span>
              </template>
            </el-table-column>

            <el-table-column prop="message" label="信息" min-width="240" show-overflow-tooltip>
              <template #default="{ row }: { row: CheckinLog }">
                <span class="message">{{ row.message || '—' }}</span>
              </template>
            </el-table-column>
          </el-table>
        </div>

        <div class="pager">
          <el-pagination
            background
            layout="total, prev, pager, next, jumper"
            :total="total"
            :page-size="PAGE_SIZE"
            :current-page="page"
            @current-change="(p: number) => load(p)"
          />
        </div>
      </template>

      <EmptyState
        v-else
        :title="hasFilter ? '当前筛选条件下没有记录' : '还没有执行记录'"
        :description="
          hasFilter
            ? '换一个平台或结果再试试，或者重置筛选条件。'
            : '手动触发一次签到，或等待定时任务执行后，这里会记录每次结果。'
        "
      >
        <el-button v-if="hasFilter" @click="resetFilters">重置筛选</el-button>
      </EmptyState>
    </section>
  </div>
</template>

<style scoped>
.alert {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-3);
  margin: 0 var(--sp-5) var(--sp-4);
  padding: var(--sp-3) var(--sp-4);
  border: 1px solid var(--c-bad-border);
  border-left: 3px solid var(--c-bad);
  border-radius: var(--r-sm);
  background: var(--c-bad-soft);
  color: var(--c-bad);
  font-size: var(--fs-sm);
}

.filters {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  gap: var(--sp-3);
  padding: var(--sp-4) var(--sp-5);
  border-bottom: 1px solid var(--c-border);
}

.filter {
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
  width: 168px;
}

.filter-label {
  font-size: var(--fs-xs);
  color: var(--c-ink-3);
}

.filter-actions {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-2);
  margin-left: auto;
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
  min-width: 760px;
}

.time {
  font-size: var(--fs-xs);
  color: var(--c-ink-2);
}

.message {
  color: var(--c-ink-2);
}

.pager {
  display: flex;
  justify-content: flex-end;
  padding: var(--sp-3) var(--sp-5);
  border-top: 1px solid var(--c-border);
}

@media (max-width: 720px) {
  .filters {
    padding: var(--sp-3) var(--sp-4);
  }

  .filter {
    width: 100%;
  }

  .filter-actions {
    width: 100%;
    margin-left: 0;
  }

  .filter-actions :deep(.el-button) {
    flex: 1;
  }

  .pager {
    justify-content: center;
    padding: var(--sp-3);
  }

  .alert {
    margin-inline: var(--sp-4);
  }
}
</style>
