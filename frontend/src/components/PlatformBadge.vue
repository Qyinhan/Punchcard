<script setup lang="ts">
import { computed } from 'vue'

import { platformColor, platformName, platformShort } from '../utils/format'
import type { Plugin } from '../types'

/**
 * 平台标识：色块首字 + 名称。
 *
 * 首字色块用于快速扫读区分平台，名称始终以文本呈现，
 * 不让颜色成为唯一的区分手段。
 */
interface Props {
  platform: string
  plugins: readonly Plugin[]
  /** 是否显示平台名；关闭时只显示色块（表格窄列场景）。 */
  showName?: boolean
  size?: 'sm' | 'md'
}

const props = withDefaults(defineProps<Props>(), { showName: true, size: 'md' })

const name = computed(() => platformName(props.plugins, props.platform))
const short = computed(() => platformShort(props.plugins, props.platform))
const color = computed(() => platformColor(props.plugins, props.platform))
</script>

<template>
  <span class="platform" :class="size">
    <span class="platform-mark" :style="{ '--platform-accent': color }" aria-hidden="true">{{ short }}</span>
    <span v-if="showName" class="platform-name">{{ name }}</span>
  </span>
</template>

<style scoped>
.platform {
  display: inline-flex;
  align-items: center;
  gap: var(--sp-2);
  min-width: 0;
}

.platform-mark {
  display: grid;
  place-items: center;
  flex: none;
  width: 24px;
  height: 24px;
  border-radius: var(--r-sm);
  /* 平台色仅用于小面积底色；文字一直使用高对比中性色。 */
  background: var(--c-surface-3);
  background: color-mix(in srgb, var(--platform-accent) 17%, var(--c-surface));
  color: var(--c-ink);
  border: 1px solid var(--c-border);
  font-size: 11px;
  font-weight: 600;
  line-height: 1;
}

.sm .platform-mark {
  width: 20px;
  height: 20px;
  font-size: 11px;
}

.platform-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--c-ink-2);
  font-size: var(--fs-sm);
}
</style>
