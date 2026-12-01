<script setup lang="ts">
/**
 * 页面标题区。
 *
 * 统一各页的标题 / 说明 / 右侧操作排布，避免每个视图各写一套 padding 与字号。
 * 标题用 h1：每页只有一个，读屏与「跳转到主要内容」都会先落在这里。
 */
interface Props {
  title: string
  description?: string
}

defineProps<Props>()
</script>

<template>
  <header class="page-header">
    <div class="page-header-text">
      <h1 class="page-header-title">{{ title }}</h1>
      <p v-if="description" class="page-header-desc">{{ description }}</p>
    </div>
    <div v-if="$slots.actions" class="page-header-actions">
      <slot name="actions" />
    </div>
  </header>
</template>

<style scoped>
.page-header {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-3);
}

.page-header-text {
  min-width: 0;
}

.page-header-title {
  font-size: var(--fs-2xl);
  font-weight: 650;
  letter-spacing: -0.02em;
  /* 避免标题末行只剩一两个字 */
  text-wrap: balance;
}

.page-header-desc {
  margin-top: var(--sp-1);
  max-width: 60ch;
  font-size: var(--fs-sm);
  color: var(--c-ink-3);
}

.page-header-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
}

.page-header-actions :deep(.el-button) {
  margin-left: 0;
}

@media (max-width: 640px) {
  .page-header-actions {
    width: 100%;
  }

  .page-header-actions :deep(.el-button) {
    flex: 0 1 auto;
  }
}
</style>
