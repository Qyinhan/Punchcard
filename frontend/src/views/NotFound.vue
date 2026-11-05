<script setup lang="ts">
import { ArrowLeft } from '@element-plus/icons-vue'
import { useRouter } from 'vue-router'

const router = useRouter()
</script>

<template>
  <div class="not-found">
    <p class="code mono">404</p>
    <h1 class="title">这个页面不存在</h1>
    <p class="desc">链接可能已失效，或者你输入了错误的地址。</p>
    <div class="actions">
      <el-button type="primary" :icon="ArrowLeft" @click="router.push('/dashboard')">
        返回概览
      </el-button>
    </div>
  </div>
</template>

<style scoped>
.not-found {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: var(--sp-2);
  min-height: 60vh;
  text-align: center;
}

.code {
  font-size: var(--fs-3xl);
  font-weight: 600;
  color: var(--c-ink-3);
  letter-spacing: 0.08em;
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
  margin-top: var(--sp-3);
}
</style>
