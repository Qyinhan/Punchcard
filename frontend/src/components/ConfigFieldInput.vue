<script setup lang="ts">
import { computed } from 'vue'

import type { FieldSpec } from '../types'

/**
 * 插件声明的配置字段控件。
 *
 * 只按字段类型渲染通用控件（文本 / 数字 / 开关 / 单选 / 多选），不为任何平台写
 * 专用表单；值类型在组件内部收窄，`Accounts.vue` 只负责收集与提交。
 */
interface Props {
  field: FieldSpec
  modelValue: unknown
  disabled?: boolean
}

const props = withDefaults(defineProps<Props>(), { disabled: false })
const emit = defineEmits<{ (event: 'update:modelValue', value: unknown): void }>()

const asText = computed(() => {
  const value = props.modelValue
  if (typeof value === 'string') return value
  return value === null || value === undefined ? '' : String(value)
})

const asNumber = computed(() => {
  const value = props.modelValue
  if (typeof value === 'number' && Number.isFinite(value)) return value
  const parsed = Number(value)
  return Number.isFinite(parsed) ? parsed : 0
})

const asBoolean = computed(() => Boolean(props.modelValue))

const asSingle = computed<string | number>(() => {
  const value = props.modelValue
  return typeof value === 'number' ? value : String(value ?? '')
})

const asList = computed<(string | number)[]>(() =>
  Array.isArray(props.modelValue) ? (props.modelValue as (string | number)[]) : [],
)

const asTextarea = computed(() => props.field.type === 'textarea')
</script>

<template>
  <el-switch
    v-if="field.type === 'switch'"
    :model-value="asBoolean"
    :aria-label="field.label"
    :disabled="disabled"
    @update:model-value="(value: boolean | string | number) => emit('update:modelValue', Boolean(value))"
  />
  <el-input-number
    v-else-if="field.type === 'number'"
    :model-value="asNumber"
    :aria-label="field.label"
    :disabled="disabled"
    controls-position="right"
    style="width: 160px; max-width: 100%"
    @update:model-value="(value: number | undefined) => emit('update:modelValue', value ?? 0)"
  />
  <el-select
    v-else-if="field.type === 'select'"
    :model-value="asSingle"
    :aria-label="field.label"
    :disabled="disabled"
    :placeholder="field.placeholder || '请选择…'"
    style="width: 100%"
    @update:model-value="(value: string | number) => emit('update:modelValue', value)"
  >
    <el-option
      v-for="option in field.options ?? []"
      :key="String(option.value)"
      :label="option.label"
      :value="option.value"
    />
  </el-select>
  <el-select
    v-else-if="field.type === 'multiselect'"
    :model-value="asList"
    :aria-label="field.label"
    :disabled="disabled"
    multiple
    filterable
    collapse-tags
    collapse-tags-tooltip
    :placeholder="field.placeholder || '请选择…'"
    style="width: 100%"
    @update:model-value="(value: unknown) => emit('update:modelValue', value)"
  >
    <el-option
      v-for="option in field.options ?? []"
      :key="String(option.value)"
      :label="option.label"
      :value="option.value"
    />
  </el-select>
  <el-input
    v-else
    :model-value="asText"
    :aria-label="field.label"
    :type="asTextarea ? 'textarea' : 'text'"
    :rows="asTextarea ? 2 : undefined"
    :disabled="disabled"
    :placeholder="field.placeholder"
    :name="field.key"
    autocomplete="off"
    spellcheck="false"
    @update:model-value="(value: string) => emit('update:modelValue', value)"
  />
</template>
