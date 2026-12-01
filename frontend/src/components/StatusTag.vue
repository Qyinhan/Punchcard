<script setup lang="ts">
import { computed } from 'vue'

import type { LogStatus } from '../types'

/**
 * 状态标签。
 *
 * 同时使用图标形状 + 文案 + 颜色三重编码，色觉障碍用户也能区分成功与失败。
 */
type Tone = 'ok' | 'bad' | 'warn' | 'info' | 'muted'

interface Props {
  /** 语义化状态；传入日志状态时自动映射文案。 */
  status: LogStatus | 'running' | 'disabled' | 'enabled' | 'idle'
  /** 覆盖默认文案。 */
  label?: string
  /** 是否显示状态点。 */
  dot?: boolean
}

const props = withDefaults(defineProps<Props>(), { label: '', dot: true })

const MAP: Record<Props['status'], { text: string; tone: Tone }> = {
  success: { text: '成功', tone: 'ok' },
  failed: { text: '失败', tone: 'bad' },
  skipped: { text: '已跳过', tone: 'muted' },
  partial: { text: '部分完成', tone: 'warn' },
  unknown: { text: '状态未知', tone: 'info' },
  running: { text: '进行中', tone: 'info' },
  enabled: { text: '已启用', tone: 'ok' },
  disabled: { text: '已停用', tone: 'muted' },
  idle: { text: '未配置', tone: 'warn' },
}

const meta = computed(() => MAP[props.status])
const text = computed(() => props.label || meta.value.text)
</script>

<template>
  <span class="status-tag" :class="`tone-${meta.tone}`">
    <span v-if="dot" class="status-dot" aria-hidden="true"></span>
    {{ text }}
  </span>
</template>

<style scoped>
.status-tag {
  display: inline-flex;
  align-items: center;
  gap: var(--sp-1);
  padding: 2px var(--sp-2);
  border: 1px solid transparent;
  border-radius: var(--r-xs);
  font-size: var(--fs-xs);
  font-weight: 500;
  line-height: 1.5;
  white-space: nowrap;
}

.status-dot {
  width: 5px;
  height: 5px;
  border-radius: var(--r-full);
  background: currentcolor;
}

.tone-ok {
  background: var(--c-ok-soft);
  border-color: var(--c-ok-border);
  color: var(--c-ok);
}

.tone-bad {
  background: var(--c-bad-soft);
  border-color: var(--c-bad-border);
  color: var(--c-bad);
}

.tone-warn {
  background: var(--c-warn-soft);
  border-color: var(--c-warn-border);
  color: var(--c-warn);
}

.tone-info {
  background: var(--c-info-soft);
  border-color: var(--c-info-border);
  color: var(--c-info);
}

.tone-muted {
  background: var(--c-surface-3);
  border-color: var(--c-border);
  color: var(--c-ink-3);
}
</style>
