<script setup lang="ts">
import { Box } from '@element-plus/icons-vue'

/**
 * 空状态。
 *
 * 与 Element Plus 的 el-empty 不同，这里强制提供「下一步该做什么」的出口，
 * 避免出现只有一句「暂无数据」的死胡同。
 */
interface Props {
  title: string
  description?: string
  /** 图标尺寸，列表内嵌时用小号。 */
  compact?: boolean
}

withDefaults(defineProps<Props>(), { description: '', compact: false })
</script>

<template>
  <div class="empty-state" :class="{ compact }">
    <span class="empty-icon" aria-hidden="true">
      <el-icon :size="compact ? 18 : 22"><Box /></el-icon>
    </span>
    <p class="empty-title">{{ title }}</p>
    <p v-if="description" class="empty-desc">{{ description }}</p>
    <div v-if="$slots.default" class="empty-actions">
      <slot />
    </div>
  </div>
</template>

<style scoped>
.empty-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: var(--sp-2);
  padding: var(--sp-8) var(--sp-4);
  text-align: center;
}

.empty-state.compact {
  padding: var(--sp-6) var(--sp-4);
}

.empty-icon {
  display: grid;
  place-items: center;
  width: 40px;
  height: 40px;
  margin-bottom: var(--sp-2);
  border-radius: var(--r-md);
  border: 1px solid var(--c-border);
  background: var(--c-surface-2);
  color: var(--c-ink-3);
}

.compact .empty-icon {
  width: 34px;
  height: 34px;
}

.empty-title {
  font-size: var(--fs-base);
  font-weight: 600;
  color: var(--c-ink);
}

.empty-desc {
  max-width: 46ch;
  font-size: var(--fs-sm);
  color: var(--c-ink-3);
}

.empty-actions {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-2);
  margin-top: var(--sp-2);
}
</style>
