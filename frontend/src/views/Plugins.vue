<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { Refresh } from '@element-plus/icons-vue'

import EmptyState from '../components/EmptyState.vue'
import PageHeader from '../components/PageHeader.vue'
import StatusTag from '../components/StatusTag.vue'
import { getPluginDiagnostics, getPlugins, reloadPlugins, updatePlugin } from '../api/plugins'
import { errorMessage } from '../utils/confirm'
import type { OrphanPlugin, Plugin, PluginLoadError } from '../types'

const plugins = ref<Plugin[]>([])
const loadErrors = ref<PluginLoadError[]>([])
/** 数据库有记录、但当前没有加载到插件代码的平台（数据保留、不可执行）。 */
const orphans = ref<OrphanPlugin[]>([])
const pluginsDir = ref('')
const loading = ref(true)
const loadError = ref('')
/** 正在切换启用状态的平台。 */
const togglingPlatform = ref<string | null>(null)
const reloading = ref(false)

const enabledCount = computed(() => plugins.value.filter((p) => p.enabled).length)

/** 登录方式的中文说明，避免界面出现 `geetest_sms` 这样的内部标识。 */
const loginLabel = (plugin: Plugin): string => {
  if (!plugin.login_supported) return '不支持'
  if (plugin.login_mode === 'qr') return '扫码登录'
  if (plugin.login_mode === 'geetest_sms') return '短信验证码登录'
  return '支持'
}

const load = async (): Promise<void> => {
  loading.value = true
  loadError.value = ''
  try {
    const [list, diagnostics] = await Promise.all([getPlugins(), getPluginDiagnostics()])
    plugins.value = list
    loadErrors.value = diagnostics.load_errors
    orphans.value = diagnostics.orphans
    pluginsDir.value = diagnostics.plugins_dir
  } catch (error) {
    loadError.value = errorMessage(error, '加载平台插件失败')
  } finally {
    loading.value = false
  }
}

const toggle = async (plugin: Plugin, enabled: boolean): Promise<void> => {
  togglingPlatform.value = plugin.platform
  try {
    const updated = await updatePlugin(plugin.platform, enabled)
    plugin.enabled = updated.enabled
    ElMessage.success(enabled ? `已启用「${plugin.name}」` : `已停用「${plugin.name}」`)
  } catch (error) {
    plugin.enabled = !enabled
    ElMessage.error(errorMessage(error, '操作失败'))
  } finally {
    togglingPlatform.value = null
  }
}

const reload = async (): Promise<void> => {
  reloading.value = true
  try {
    const result = await reloadPlugins()
    loadErrors.value = result.load_errors
    await load()
    if (result.load_errors.length > 0) {
      ElMessage.warning('已重新扫描，但有插件加载失败，请查看下方提示')
    } else {
      ElMessage.success('已重新扫描插件目录')
    }
  } catch (error) {
    ElMessage.error(errorMessage(error, '重新加载失败'))
  } finally {
    reloading.value = false
  }
}

onMounted(load)
</script>

<template>
  <div class="page">
    <PageHeader
      title="平台"
      description="管理已接入的平台及其状态。"
    >
      <template #actions>
        <el-button :icon="Refresh" :loading="reloading" @click="reload">重新扫描</el-button>
      </template>
    </PageHeader>

    <div v-if="loadError" class="alert" role="alert">
      <span>{{ loadError }}</span>
      <el-button size="small" @click="load">重试</el-button>
    </div>

    <div v-if="loadErrors.length" class="alert warn" role="alert">
      <div class="alert-body">
        <strong>{{ loadErrors.length }} 个插件目录加载失败</strong>
        <ul class="error-list">
          <li v-for="item in loadErrors" :key="item.path">
            <span class="mono">{{ item.path }}</span> — {{ item.error }}
          </li>
        </ul>
        <p class="alert-note">
          请检查插件文件，修复后重新扫描。其他平台不受影响。
        </p>
      </div>
    </div>

    <section v-if="orphans.length" class="card missing" aria-labelledby="orphan-title">
      <div class="card-head">
        <h2 id="orphan-title" class="card-title">未加载平台</h2>
        <span class="card-sub">{{ orphans.length }} 个平台仍有账户数据</span>
      </div>
      <div class="orphan-body">
        <p class="orphan-note">
          对应任务已暂停，账户与历史记录均已保留。恢复插件后可重新扫描。
        </p>
        <ul class="orphan-list">
          <li v-for="item in orphans" :key="item.platform" class="orphan-item">
            <span class="orphan-name">{{ item.name }}</span>
            <span class="mono orphan-key">{{ item.platform }}</span>
            <span class="orphan-count">{{ item.account_count }} 个账户</span>
          </li>
        </ul>
      </div>
    </section>

    <section class="card" aria-labelledby="plugin-list-title">
      <div class="card-head">
        <h2 id="plugin-list-title" class="card-title">已接入平台</h2>
        <span class="card-sub">{{ plugins.length }} 个 · 启用 {{ enabledCount }} 个</span>
      </div>

      <div v-if="loading" class="loading-block" role="status">正在加载平台插件…</div>

      <div v-else-if="plugins.length" class="grid">
        <article
          v-for="plugin in plugins"
          :key="plugin.platform"
          class="plugin"
          :class="{ off: !plugin.enabled || plugin.state === 'error' }"
        >
          <header class="plugin-head">
            <div class="plugin-title">
              <span class="plugin-mark" aria-hidden="true">{{ plugin.name.slice(0, 1) }}</span>
              <div class="plugin-names">
                <h3 class="plugin-name">{{ plugin.name }}</h3>
                <span class="plugin-key mono">{{ plugin.platform }}</span>
              </div>
            </div>
            <el-switch
              :model-value="plugin.enabled"
              :loading="togglingPlatform === plugin.platform"
              :aria-label="`启用 ${plugin.name}`"
              @update:model-value="(v: boolean | string | number) => toggle(plugin, Boolean(v))"
            />
          </header>

          <p class="plugin-desc">{{ plugin.description || '暂无描述' }}</p>

          <p v-if="plugin.state === 'error'" class="plugin-error">
            <strong>加载失败</strong>：{{ plugin.error || '请检查插件文件' }}。修复后重新扫描。
          </p>

          <dl class="plugin-facts">
            <div>
              <dt>默认时间</dt>
              <dd class="mono">{{ plugin.default_schedule_time }}</dd>
            </div>
            <div>
              <dt>登录方式</dt>
              <dd>{{ loginLabel(plugin) }}</dd>
            </div>
            <div>
              <dt>好友同步</dt>
              <dd>{{ plugin.friends_supported ? '支持' : '不支持' }}</dd>
            </div>
          </dl>

          <footer class="plugin-foot">
            <StatusTag
              :status="plugin.state === 'error' ? 'failed' : plugin.enabled ? 'enabled' : 'disabled'"
              :label="plugin.state === 'error' ? '加载失败' : undefined"
            />
            <span class="plugin-fields">
              {{ plugin.credential_fields.length }} 个凭证字段
            </span>
          </footer>
        </article>
      </div>

      <EmptyState
        v-else
        title="暂无平台"
        description="部署插件后重新扫描。"
      >
        <el-button :icon="Refresh" :loading="reloading" @click="reload">重新扫描</el-button>
      </EmptyState>
    </section>

    <section class="card deploy" aria-label="添加平台">
      <details class="deploy-details">
        <summary>添加平台 <span>部署说明</span></summary>
        <ol class="deploy-steps">
          <li>在 <code class="mono">{{ pluginsDir || 'backend/data/plugins' }}</code> 下创建平台目录。</li>
          <li>添加实现 <code class="mono">BasePlugin</code> 的 <code class="mono">plugin.py</code>。</li>
          <li>重新扫描或重启服务。</li>
        </ol>
        <p class="deploy-note">插件具有后端进程权限，仅部署可信代码。网页安装已禁用。</p>
      </details>
    </section>
  </div>
</template>

<style scoped>
.alert {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--sp-3);
  padding: var(--sp-3) var(--sp-4);
  border: 1px solid var(--c-bad-border);
  border-left: 3px solid var(--c-bad);
  border-radius: var(--r-sm);
  background: var(--c-bad-soft);
  color: var(--c-bad);
  font-size: var(--fs-sm);
  line-height: 1.6;
}

.alert.warn {
  border-color: var(--c-warn-border);
  border-left-color: var(--c-warn);
  background: var(--c-warn-soft);
  color: var(--c-ink-2);
}

.alert-body {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}

.error-list {
  margin: 0;
  padding-left: var(--sp-5);
  font-size: var(--fs-xs);
}

.alert-note {
  font-size: var(--fs-xs);
  color: var(--c-ink-3);
}

.loading-block {
  padding: var(--sp-10);
  text-align: center;
  font-size: var(--fs-sm);
  color: var(--c-ink-3);
}

.grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(300px, 1fr));
  gap: var(--sp-4);
  padding: var(--sp-4) var(--sp-5) var(--sp-5);
}

.plugin {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
  padding: var(--sp-4);
  border: 1px solid var(--c-border);
  border-radius: var(--r-lg);
  background: var(--c-surface);
  transition:
    border-color var(--dur-fast) var(--ease-out),
    box-shadow var(--dur-fast) var(--ease-out),
    transform var(--dur-fast) var(--ease-out);
}

.plugin:hover {
  border-color: var(--c-brand-border);
  box-shadow: var(--sh-sm);
  transform: translateY(-1px);
}

.plugin.off {
  background: var(--c-surface-2);
}

.plugin-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--sp-3);
}

.plugin-title {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  min-width: 0;
}

.plugin-mark {
  display: grid;
  place-items: center;
  flex: none;
  width: 32px;
  height: 32px;
  border-radius: var(--r-md);
  background: var(--c-brand-soft);
  color: var(--c-brand);
  font-size: var(--fs-sm);
  font-weight: 600;
}

.plugin-names {
  display: flex;
  flex-direction: column;
  min-width: 0;
}

.plugin-name {
  font-size: var(--fs-base);
  font-weight: 600;
}

.plugin-key {
  font-size: var(--fs-xs);
  color: var(--c-ink-3);
}

.plugin-desc {
  font-size: var(--fs-sm);
  color: var(--c-ink-2);
  line-height: 1.6;
}

.plugin-facts {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: var(--sp-2);
  margin: 0;
  padding: var(--sp-3) 0;
  border-top: 1px solid var(--c-border);
  border-bottom: 1px solid var(--c-border);
}

.plugin-facts dt {
  font-size: 11px;
  color: var(--c-ink-3);
}

.plugin-facts dd {
  margin: 0;
  font-size: var(--fs-sm);
  color: var(--c-ink-2);
}

.plugin-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
  margin-top: auto;
}

.plugin-fields {
  font-size: var(--fs-xs);
  color: var(--c-ink-3);
}

.plugin-error {
  padding: var(--sp-2) var(--sp-3);
  border-left: 3px solid var(--c-bad);
  border-radius: var(--r-xs);
  background: var(--c-bad-soft);
  color: var(--c-ink-2);
  font-size: var(--fs-xs);
  line-height: 1.6;
}

/* ---------- 已移除平台的残留记录 ---------- */

.card.missing {
  border-color: var(--c-warn-border);
}

.orphan-body {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  padding: var(--sp-3) var(--sp-5) var(--sp-4);
}

.orphan-note {
  font-size: var(--fs-sm);
  line-height: 1.6;
  color: var(--c-ink-2);
}

.orphan-list {
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
  margin: 0;
  padding: 0;
  list-style: none;
}

.orphan-item {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
  padding: var(--sp-2) var(--sp-3);
  border: 1px solid var(--c-border);
  border-radius: var(--r-sm);
  background: var(--c-surface-2);
  font-size: var(--fs-sm);
}

.orphan-name {
  font-weight: 500;
  color: var(--c-ink);
}

.orphan-key {
  font-size: var(--fs-xs);
  color: var(--c-ink-3);
}

.orphan-count {
  margin-left: auto;
  font-size: var(--fs-xs);
  color: var(--c-warn);
}

/* ---------- 部署说明 ---------- */

.deploy {
  padding: var(--sp-4) var(--sp-5);
}

.deploy-details summary {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  color: var(--c-ink);
  font-weight: 600;
  cursor: pointer;
  list-style-position: inside;
}

.deploy-details summary span {
  margin-left: auto;
  color: var(--c-ink-3);
  font-size: var(--fs-xs);
  font-weight: 400;
}

.deploy-details summary::after {
  content: '';
  width: 7px;
  height: 7px;
  border: solid var(--c-ink-3);
  border-width: 0 1.5px 1.5px 0;
  transform: rotate(45deg);
  transition: transform var(--dur-fast) var(--ease-out);
}

.deploy-details[open] summary::after { transform: rotate(225deg); }

.deploy-details summary:hover { color: var(--c-brand); }

.deploy-steps {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  margin: var(--sp-3) 0;
  padding-left: var(--sp-5);
  font-size: var(--fs-sm);
  color: var(--c-ink-2);
  line-height: 1.7;
}

.deploy-steps code {
  padding: 1px 5px;
  border: 1px solid var(--c-border);
  border-radius: var(--r-xs);
  background: var(--c-surface-2);
  font-size: var(--fs-xs);
  overflow-wrap: anywhere;
}

.deploy-note {
  font-size: var(--fs-xs);
  color: var(--c-ink-3);
  line-height: 1.6;
}

@media (max-width: 640px) {
  .grid {
    grid-template-columns: minmax(0, 1fr);
    padding: var(--sp-3) var(--sp-4) var(--sp-4);
  }
}
</style>
