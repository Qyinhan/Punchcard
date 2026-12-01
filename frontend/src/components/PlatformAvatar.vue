<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { safeAvatarUrl } from '../utils/account-profile'

const props = defineProps<{ url?: string | null; name?: string }>()
const source = computed(() => safeAvatarUrl(props.url))
const failed = ref(false)
watch(source, () => { failed.value = false })
const initial = computed(() => Array.from(props.name?.trim() || '?')[0])
</script>

<template>
  <span class="platform-avatar" aria-hidden="true">
    <img
      v-if="source && !failed"
      :src="source"
      alt=""
      loading="lazy"
      decoding="async"
      referrerpolicy="no-referrer"
      @error="failed = true"
    />
    <span v-else>{{ initial }}</span>
  </span>
</template>

<style scoped>
.platform-avatar {
  display: inline-flex;
  flex: 0 0 auto;
  width: 34px;
  height: 34px;
  justify-content: center;
  align-items: center;
  overflow: hidden;
  background: var(--c-surface-3);
  color: var(--c-ink-2);
  border: 1px solid var(--c-border);
  border-radius: var(--r-full);
  font-weight: 600;
}
.platform-avatar img {
  width: 100%;
  height: 100%;
  object-fit: cover;
}
</style>
