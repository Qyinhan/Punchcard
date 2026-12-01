<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import PlatformAvatar from './PlatformAvatar.vue'
import {
  readAccountProfile,
  readAccountFollowings,
  type AccountProfileData,
  type FollowingList,
} from '../api/account-profile'
import { experienceProgress, formatMetric, parseTargetUids } from '../utils/account-profile'
import { errorMessage } from '../utils/confirm'

const props = withDefaults(defineProps<{
  accountId: number
  profileSupported?: boolean
  followingSupported?: boolean
  disabled?: boolean
  targetStrategy?: unknown
  targetUids?: unknown
  coinCount?: unknown
}>(), {
  profileSupported: false,
  followingSupported: false,
  disabled: false,
})

const emit = defineEmits<{ (event: 'update:targetUids', value: string): void }>()

const profile = ref<AccountProfileData | null>(null)
const followingList = ref<FollowingList | null>(null)
const busy = ref<'profile' | 'followings' | null>(null)
const profileError = ref('')
const followingError = ref('')
let controller: AbortController | null = null

// One platform read at a time; no overlapping same-account jobs.
async function read(kind: 'profile' | 'followings') {
  if (props.disabled || busy.value) return
  const active = new AbortController()
  controller = active
  const account = props.accountId
  busy.value = kind
  const error = kind === 'profile' ? profileError : followingError
  error.value = ''
  try {
    if (kind === 'profile') {
      const data = await readAccountProfile(account, active.signal)
      if (!active.signal.aborted && account === props.accountId) profile.value = data
    } else {
      const data = await readAccountFollowings(account, active.signal)
      if (!active.signal.aborted && account === props.accountId) {
        followingList.value = data
        page.value = 1
      }
    }
  } catch (cause) {
    if (!active.signal.aborted && account === props.accountId) {
      error.value = errorMessage(cause, '读取失败，请稍后重试')
    }
  } finally {
    if (controller === active) {
      controller = null
      busy.value = null
    }
  }
}

const progress = computed(() => profile.value
  ? experienceProgress(profile.value.current_exp, profile.value.current_min_exp, profile.value.next_exp)
  : null)

function vipDate(value: string | null): string {
  if (!value) return ''
  const date = new Date(value)
  return Number.isFinite(date.getTime())
    ? new Intl.DateTimeFormat('zh-CN', { year: 'numeric', month: '2-digit', day: '2-digit' }).format(date)
    : ''
}

function taskText(value: boolean | null | undefined): string {
  return value === true ? '已完成' : value === false ? '未完成' : '未知'
}

function taskType(value: boolean | null | undefined): 'success' | 'info' | 'warning' {
  return value === true ? 'success' : value === false ? 'warning' : 'info'
}

const dailyTasks = computed(() => [
  { label: '每日登录', value: profile.value?.daily_tasks?.login },
  { label: '观看视频', value: profile.value?.daily_tasks?.watch },
  { label: '分享视频', value: profile.value?.daily_tasks?.share },
])

// Locally paginated/searchable list to avoid rendering hundreds of avatar requests.
const query = ref('')
const page = ref(1)
const PAGE_SIZE = 24
const followings = computed(() => followingList.value?.followings || [])
const filtered = computed(() => {
  const keyword = query.value.trim().toLowerCase()
  return keyword
    ? followings.value.filter((item) => item.name.toLowerCase().includes(keyword) || item.uid.includes(keyword))
    : followings.value
})
const pages = computed(() => Math.max(1, Math.ceil(filtered.value.length / PAGE_SIZE)))
const visibleFollowings = computed(() => filtered.value.slice((page.value - 1) * PAGE_SIZE, page.value * PAGE_SIZE))
watch(query, () => { page.value = 1 })
watch(pages, (value) => { page.value = Math.min(page.value, value) })

const canSelect = computed(() => props.targetStrategy === 'uids')
const coinOff = computed(() => props.coinCount === 0 || props.coinCount === '0')
const chosen = ref(new Set<string>())
watch(() => props.targetUids, (value) => {
  chosen.value = new Set(parseTargetUids(value))
}, { immediate: true, deep: true })

const selectedCount = computed(() => chosen.value.size)
const unlistedCount = computed(() => {
  const listed = new Set(followings.value.map((item) => item.uid))
  return [...chosen.value].filter((uid) => !listed.has(uid)).length
})
const changed = computed(() => {
  const saved = new Set(parseTargetUids(props.targetUids))
  return saved.size !== selectedCount.value || [...chosen.value].some((uid) => !saved.has(uid))
})
function toggle(uid: string, checked: boolean) {
  if (!canSelect.value || props.disabled) return
  const next = new Set(chosen.value)
  if (checked) next.add(uid)
  else next.delete(uid)
  chosen.value = next
}

function applyTargets() {
  if (!canSelect.value || props.disabled) return
  // Keep manual UIDs not present in a partial followings response. Only the
  // parent edit form's explicit save persists these settings.
  emit('update:targetUids', [...chosen.value].join(', '))
}

function reset() {
  controller?.abort()
  controller = null
  busy.value = null
  profile.value = null
  followingList.value = null
  profileError.value = ''
  followingError.value = ''
  query.value = ''
  page.value = 1
  chosen.value = new Set(parseTargetUids(props.targetUids))
}

watch(() => props.accountId, reset)
watch(() => props.disabled, (disabled) => {
  if (disabled) reset()
})
onBeforeUnmount(() => controller?.abort())
</script>

<template>
  <section class="profile-section">
    <div v-if="profileSupported" class="profile-panel">
      <div class="profile-header">
        <div>
          <h4>账户资料</h4>
          <p>使用已保存凭证查询；不修改平台资料。</p>
        </div>
        <el-button
          size="small"
          :loading="busy === 'profile'"
          :disabled="disabled || !!busy"
          @click="read('profile')"
        >
          {{ profile ? '刷新资料' : '读取资料' }}
        </el-button>
      </div>
      <p v-if="profileError" class="profile-error" role="alert">{{ profileError }}</p>
      <p v-if="!profile" class="profile-muted">
        {{ disabled ? '请先保存账户并完成登录。' : busy === 'profile' ? '正在查询账户资料…' : '尚未读取账户资料。' }}
      </p>
      <template v-else>
        <div class="profile-identity">
          <PlatformAvatar :url="profile.avatar" :name="profile.nickname" class="profile-large-avatar" />
          <div class="profile-name">
            <div class="profile-nickname">
              <strong>{{ profile.nickname || '未知用户' }}</strong>
              <el-tag v-if="profile.level !== null" size="small" effect="plain">LV{{ profile.level }}</el-tag>
            </div>
            <small>UID {{ profile.uid }}</small>
          </div>
        </div>

        <div class="profile-exp">
          <div class="profile-exp-head">
            <span>当前经验 {{ formatMetric(profile.current_exp) }}</span>
            <span>下一级 {{ formatMetric(profile.next_exp) }}</span>
          </div>
          <el-progress
            v-if="progress !== null"
            :percentage="progress"
            :stroke-width="6"
            :show-text="false"
            aria-label="当前等级经验进度"
          />
          <p>
            距下一级 {{ formatMetric(profile.remaining_exp) }} EXP ·
            <template v-if="profile.estimated_days !== null">
              预计 {{ formatMetric(profile.estimated_days) }} 天
            </template>
            <template v-else>暂无升级预测</template>
          </p>
          <p>按已保存配置预计每日 {{ formatMetric(profile.daily_exp) }} EXP，非实际到账承诺。</p>
        </div>
        <dl class="profile-stat-grid">
          <div><dt>硬币</dt><dd>{{ formatMetric(profile.coins) }}</dd></div>
          <div><dt>B 币</dt><dd>{{ formatMetric(profile.bcoin) }}</dd></div>
          <div><dt>大会员</dt><dd>{{ profile.vip_status === true ? '有效' : profile.vip_status === false ? '未开通' : '未知' }}</dd></div>
        </dl>
        <p v-if="profile.vip_status && vipDate(profile.vip_due_at)" class="profile-muted">大会员到期：{{ vipDate(profile.vip_due_at) }}</p>
        <div class="daily-tasks">
          <h5>今日任务</h5>
          <div class="daily-task-list">
            <div v-for="item in dailyTasks" :key="item.label">
              <span>{{ item.label }}</span>
              <el-tag size="small" :type="taskType(item.value)" effect="plain">{{ taskText(item.value) }}</el-tag>
            </div>
          </div>
          <p class="profile-muted">
            今日投币 {{ formatMetric(profile.daily_tasks?.coin_count) }} 枚
            （{{ formatMetric(profile.daily_tasks?.coin_exp) }} EXP） ·
            今日任务经验 {{ formatMetric(profile.daily_tasks?.daily_exp) }} EXP
          </p>
          <p class="profile-muted">任务状态来自平台接口，未返回时显示未知；不代表经验已经到账。</p>
        </div>
      </template>
    </div>

    <div v-if="followingSupported" class="profile-panel following-panel">
      <div class="profile-header">
        <div>
          <h4>关注列表</h4>
          <p v-if="canSelect">从已关注用户中选择目标 UID，不会自动关注或取关。</p>
          <p v-else>查询已关注用户。选择目标策略为「指定 UID」时可将用户应用到目标。</p>
        </div>
        <el-button
          size="small"
          :loading="busy === 'followings'"
          :disabled="disabled || !!busy"
          @click="read('followings')"
        >
          {{ followingList ? '刷新列表' : '读取关注' }}
        </el-button>
      </div>
      <p class="profile-muted">{{ coinOff ? '当前投币数量为 0，投币任务关闭。' : '投币数量设为 0 即关闭投币任务。' }}</p>
      <p v-if="followingError" class="profile-error" role="alert">{{ followingError }}</p>
      <template v-if="followingList">
        <div class="following-summary">
          已读取 {{ followings.length }} 个
          <template v-if="followingList.total !== null"> / 共 {{ followingList.total }} 个</template>
          <el-tag v-if="followingList.truncated" size="small" type="warning" effect="plain">仅展示部分</el-tag>
        </div>
        <el-input v-model="query" placeholder="按昵称或 UID 搜索" clearable size="small" aria-label="搜索关注用户" />
        <div v-if="!visibleFollowings.length" class="profile-muted following-empty">
          {{ followings.length ? '没有匹配的用户。' : '当前未获取到关注用户。' }}
        </div>
        <ul v-else class="following-list">
          <li v-for="item in visibleFollowings" :key="item.uid" class="following-row">
            <input
              v-if="canSelect"
              type="checkbox"
              :checked="chosen.has(item.uid)"
              :disabled="disabled"
              :aria-label="`选择 ${item.name}（UID ${item.uid}）`"
              @change="toggle(item.uid, ($event.target as HTMLInputElement).checked)"
            />
            <PlatformAvatar :url="item.avatar" :name="item.name" />
            <div class="following-identity">
              <span>{{ item.name || '未命名' }}</span>
              <small>UID {{ item.uid }}</small>
            </div>
          </li>
        </ul>
        <div v-if="pages > 1" class="following-pagination">
          <el-button size="small" :disabled="page <= 1" @click="page -= 1">上一页</el-button>
          <span>{{ page }} / {{ pages }}</span>
          <el-button size="small" :disabled="page >= pages" @click="page += 1">下一页</el-button>
        </div>
        <template v-if="canSelect">
          <div class="following-footer">
            <span>已选 {{ selectedCount }} 个<template v-if="unlistedCount">（保留 {{ unlistedCount }} 个列表外 UID）</template></span>
            <el-button
              type="primary"
              size="small"
              :disabled="disabled || !changed"
              @click="applyTargets"
            >应用所选 UID</el-button>
          </div>
          <p class="profile-muted">应用后更新本次编辑的 UID 字段，仍需点击账户「保存」才会生效。</p>
        </template>
      </template>
      <p v-else class="profile-muted">{{ disabled ? '请先保存账户并完成登录。' : '尚未读取关注列表。' }}</p>
    </div>
  </section>
</template>

<style scoped>
.profile-section {
  display: grid;
  gap: var(--sp-3);
}

.profile-panel {
  min-width: 0;
  border: 1px solid var(--c-border);
  border-radius: var(--r-md);
  background: var(--c-surface);
  overflow: hidden;
  padding: var(--sp-4);
}

.profile-header,
.profile-identity,
.profile-nickname,
.profile-exp-head,
.following-summary,
.following-pagination,
.following-footer {
  display: flex;
  gap: var(--sp-2);
  align-items: center;
  flex-wrap: wrap;
}

.profile-header,
.profile-exp-head,
.following-footer {
  justify-content: space-between;
}

.profile-header {
  align-items: flex-start;
  padding-bottom: var(--sp-3);
}

.profile-header > div {
  flex: 1;
  min-width: 135px;
}

.profile-header h4,
.daily-tasks h5 {
  color: var(--c-ink);
  margin: 0;
  font-size: var(--fs-base);
  font-weight: 600;
}

.profile-header p,
.profile-muted,
.profile-exp p {
  margin: var(--sp-1) 0 0;
  color: var(--c-ink-3);
  font-size: var(--fs-xs);
  line-height: var(--lh-base);
  overflow-wrap: anywhere;
}

.profile-error {
  padding: var(--sp-2) var(--sp-3);
  border: 1px solid var(--c-bad-border);
  border-radius: var(--r-md);
  background: var(--c-bad-soft);
  font-size: var(--fs-sm);
  color: var(--c-bad);
  margin: var(--sp-2) 0;
  overflow-wrap: anywhere;
}

.profile-identity {
  padding: var(--sp-3) 0;
  margin-top: var(--sp-1);
  border-top: 1px solid var(--c-border);
  gap: var(--sp-3);
}

.profile-large-avatar {
  width: 44px;
  height: 44px;
  font-size: var(--fs-lg);
}

.profile-name {
  min-width: 0;
  flex: 1;
}

.profile-name strong {
  overflow-wrap: anywhere;
  color: var(--c-ink);
  font-size: var(--fs-lg);
}

.profile-name small,
.following-identity small {
  display: block;
  color: var(--c-ink-3);
  font-size: var(--fs-xs);
  overflow-wrap: anywhere;
}

.profile-exp {
  padding: var(--sp-3);
  border-radius: var(--r-md);
  background: var(--c-surface-2);
  border: 1px solid var(--c-border);
}

.profile-exp-head {
  color: var(--c-ink-2);
  font-variant-numeric: tabular-nums;
  font-size: var(--fs-sm);
}

.profile-exp :deep(.el-progress) {
  margin-top: var(--sp-2);
}

.profile-stat-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  margin: var(--sp-3) 0 0;
  border: 1px solid var(--c-border);
  border-radius: var(--r-md);
  overflow: hidden;
}

.profile-stat-grid > div {
  min-width: 0;
  padding: var(--sp-3);
  border-right: 1px solid var(--c-border);
}

.profile-stat-grid > div:last-child {
  border-right: 0;
}

.profile-stat-grid dt {
  font-size: var(--fs-xs);
  color: var(--c-ink-3);
}

.profile-stat-grid dd {
  font-size: var(--fs-md);
  color: var(--c-ink);
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  margin: var(--sp-1) 0 0;
  overflow-wrap: anywhere;
}

.daily-tasks {
  margin-top: var(--sp-4);
  padding-top: var(--sp-3);
  border-top: 1px solid var(--c-border);
}

.daily-task-list {
  display: grid;
  margin-top: var(--sp-2);
  border: 1px solid var(--c-border);
  border-radius: var(--r-md);
  overflow: hidden;
}

.daily-task-list > div {
  display: flex;
  justify-content: space-between;
  gap: var(--sp-2);
  align-items: center;
  padding: var(--sp-2) var(--sp-3);
  border-bottom: 1px solid var(--c-border);
  color: var(--c-ink-2);
  font-size: var(--fs-sm);
}

.daily-task-list > div:last-child {
  border-bottom: 0;
}

.following-summary {
  font-size: var(--fs-sm);
  color: var(--c-ink-2);
  margin: var(--sp-3) 0 var(--sp-2);
}

.following-list {
  list-style: none;
  padding: 0;
  margin: var(--sp-2) 0 0;
  max-height: 260px;
  overflow-y: auto;
  border: 1px solid var(--c-border);
  border-radius: var(--r-md);
}

.following-row {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  padding: var(--sp-2) var(--sp-3);
  border-bottom: 1px solid var(--c-border);
}

.following-row:last-child {
  border-bottom: 0;
}

.following-row:has(input:checked) {
  background: var(--c-surface-2);
}

.following-row input {
  accent-color: var(--c-brand);
  width: 18px;
  height: 18px;
  flex: 0 0 auto;
}

.following-identity {
  min-width: 0;
  color: var(--c-ink);
  font-size: var(--fs-sm);
  overflow-wrap: anywhere;
}

.following-pagination {
  justify-content: center;
  color: var(--c-ink-2);
  font-size: var(--fs-xs);
  margin-top: var(--sp-3);
}

.following-footer {
  border-top: 1px solid var(--c-border);
  margin-top: var(--sp-3);
  padding-top: var(--sp-3);
  color: var(--c-ink-2);
  font-size: var(--fs-sm);
}

.following-pagination :deep(.el-button + .el-button) {
  margin-left: 0;
}

.following-empty {
  padding: var(--sp-3);
  text-align: center;
}

@media (max-width: 480px) {
  .profile-panel {
    padding: var(--sp-3);
  }

  .profile-header > div {
    min-width: 100%;
  }

  .profile-stat-grid > div {
    padding: var(--sp-2);
  }

  .following-row {
    gap: var(--sp-2);
    padding-inline: var(--sp-2);
  }
}

@media (pointer: coarse) {
  .following-row {
    min-height: 44px;
  }

  .following-row input {
    width: 22px;
    height: 22px;
  }
}
</style>
