<script setup lang="ts">
/**
 * 主题切换入口。
 * 三态（浅色 / 深色 / 自动）用下拉菜单承载，比「点一下转一圈」的循环按钮
 * 更容易看懂当前处于哪种模式：菜单项带勾选，按钮图标反映当前模式。
 */
import { computed } from 'vue'
import { Check, Monitor, Moon, Sunny } from '@element-plus/icons-vue'

import { useTheme, type ThemeMode } from '../composables/useTheme'

const { mode, setThemeMode } = useTheme()

interface Option {
  value: ThemeMode
  label: string
  /** 一句话说明该模式的行为，避免用户猜「自动」是什么意思。 */
  hint: string
  icon: typeof Sunny
}

const options: Option[] = [
  { value: 'auto', label: '自动', hint: '白天浅色，夜间深色', icon: Monitor },
  { value: 'light', label: '浅色', hint: '始终使用浅色主题', icon: Sunny },
  { value: 'dark', label: '深色', hint: '始终使用深色主题', icon: Moon },
]

const current = computed<Option>(
  () => options.find((item) => item.value === mode.value) ?? options[0]!,
)

/** 按钮的无障碍名称要说明「当前是什么」和「点开能做什么」。 */
const buttonLabel = computed(() => `主题：${current.value.label}（点击切换）`)

function select(value: ThemeMode): void {
  setThemeMode(value)
}
</script>

<template>
  <el-dropdown trigger="click" placement="bottom-end" :hide-on-click="true">
    <button type="button" class="theme-btn" :aria-label="buttonLabel" :title="buttonLabel">
      <el-icon :size="18">
        <component :is="current.icon" />
      </el-icon>
    </button>
    <template #dropdown>
      <el-dropdown-menu>
        <el-dropdown-item
          v-for="option in options"
          :key="option.value"
          :class="{ 'is-current': option.value === mode }"
          @click="select(option.value)"
        >
          <span class="opt">
            <el-icon :size="15" class="opt-icon"><component :is="option.icon" /></el-icon>
            <span class="opt-text">
              <span class="opt-label">{{ option.label }}</span>
              <span class="opt-hint">{{ option.hint }}</span>
            </span>
            <el-icon v-if="option.value === mode" :size="14" class="opt-check">
              <Check />
            </el-icon>
          </span>
        </el-dropdown-item>
      </el-dropdown-menu>
    </template>
  </el-dropdown>
</template>

<style scoped>
/*
 * 不能复用 MainLayout 里的 .icon-btn：scoped 样式带 data 属性，跨组件不生效。
 * 这里自持一份，保持与顶栏其他图标按钮完全一致的外观与尺寸。
 */
.theme-btn {
  display: grid;
  place-items: center;
  width: 36px;
  height: 36px;
  padding: 0;
  border: 1px solid var(--c-border);
  border-radius: var(--r-md);
  background: var(--c-surface);
  color: var(--c-ink-2);
  cursor: pointer;
  transition: background var(--dur-fast) var(--ease-out), color var(--dur-fast) var(--ease-out);
}

.theme-btn:hover {
  background: var(--c-surface-3);
  color: var(--c-ink);
}

.theme-btn:focus-visible {
  outline: 2px solid var(--c-brand);
  outline-offset: 2px;
}

/* 触屏下与顶栏其他按钮一起抬到 44px */
@media (pointer: coarse) {
  .theme-btn {
    width: 44px;
    height: 44px;
  }
}

.opt {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  min-width: 190px;
  padding-block: var(--sp-1);
}

.opt-icon {
  flex: none;
  color: var(--c-ink-3);
}

.opt-text {
  display: flex;
  flex-direction: column;
  line-height: 1.35;
}

.opt-label {
  font-size: var(--fs-base);
  color: var(--c-ink-2);
}

.opt-hint {
  font-size: var(--fs-xs);
  color: var(--c-ink-3);
}

.opt-check {
  margin-left: auto;
  flex: none;
  color: var(--c-brand);
}

/* 当前项加粗标签，不只用勾选图标传达选中状态 */
:deep(.el-dropdown-menu__item.is-current) .opt-label {
  font-weight: 600;
  color: var(--c-brand);
}

:deep(.el-dropdown-menu__item.is-current) .opt-icon {
  color: var(--c-brand);
}
</style>
