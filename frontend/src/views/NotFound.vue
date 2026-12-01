<script setup lang="ts">
import { ArrowLeft } from '@element-plus/icons-vue'
import { useRouter } from 'vue-router'

const router = useRouter()
</script>

<template>
  <div class="not-found">
    <section class="card error-card" aria-labelledby="not-found-title">
      <p class="code mono">404</p>
      <h1 id="not-found-title" class="title">这个页面不存在</h1>
      <p class="desc">链接可能已失效，或者你输入了错误的地址。</p>
      <div class="actions">
        <el-button type="primary" :icon="ArrowLeft" @click="router.push('/dashboard')">
          返回概览
        </el-button>
      </div>
    </section>
  </div>
</template>

<style scoped>
.not-found {
  display: grid;
  place-items: center;
  min-height: 60vh;
  padding: var(--sp-4);
}

.error-card {
  display: grid;
  gap: var(--sp-3);
  width: min(100%, 416px);
  padding: var(--sp-6);
}

.code {
  justify-self: start;
  padding: var(--sp-1) var(--sp-2);
  border: 1px solid var(--c-border);
  border-radius: var(--r-sm);
  background: var(--c-surface-2);
  font-size: var(--fs-sm);
  font-weight: 500;
  color: var(--c-ink-3);
}

.title {
  font-size: var(--fs-xl);
}

.desc {
  max-width: 40ch;
  font-size: var(--fs-sm);
  color: var(--c-ink-3);
}

.actions {
  margin-top: var(--sp-2);
}

@media (max-width: 480px) {
  .error-card {
    padding: var(--sp-4);
  }
}
</style>
