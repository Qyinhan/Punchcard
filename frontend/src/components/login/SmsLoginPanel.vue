<script setup lang="ts">
import type { ComponentPublicInstance } from 'vue'

import type { GeetestParams, LoginStage } from '../../types'

/**
 * 极验 + 短信登录面板。
 *
 * 极验容器由外部 composable 持有 ref，这里只负责把 DOM 挂上去，
 * 因为验证通过后的回调需要调用 composable 内的接口。
 */
interface Props {
  stage: LoginStage
  busy: boolean
  hint: string
  geetestParams: GeetestParams | null
  /** 把极验挂载容器交回给外部 composable（它负责注入 SDK 与回调）。 */
  registerContainer: (el: HTMLElement | null) => void
}

const props = defineProps<Props>()

const code = defineModel<string>('smsCode', { default: '' })

defineEmits<{
  send: []
  cancel: []
  'submit-code': []
}>()

const setContainerRef = (el: Element | ComponentPublicInstance | null): void => {
  props.registerContainer(el instanceof HTMLElement ? el : null)
}
</script>

<template>
  <div class="sms-login">
    <div class="sms-head">
      <span class="sms-title">短信验证</span>
      <p class="sms-tip">向填写的手机号发送验证码，验证后自动保存登录凭证。</p>
    </div>
    <div v-if="stage === 'captcha' && geetestParams" class="captcha-block">
      <p class="captcha-tip" role="status">请完成下方滑块验证，验证通过后自动发送短信</p>
      <div :ref="setContainerRef" class="geetest-container"></div>
    </div>

    <div class="sms-actions">
      <el-button
        type="primary"
        :loading="busy && stage === 'initializing'"
        @click="$emit('send')"
      >
        {{ stage === 'code' ? '重新获取验证码' : '获取验证码' }}
      </el-button>
      <el-button v-if="stage" @click="$emit('cancel')">取消登录</el-button>
    </div>

    <p v-if="stage === 'success'" class="hint success-hint" role="status">凭证已保存，可继续配置账户。</p>
    <p v-else-if="hint" class="hint" role="status">{{ hint }}</p>

    <div v-if="stage === 'code'" class="code-row">
      <label class="code-label" for="sms-login-code">短信验证码</label>
      <el-input
        id="sms-login-code"
        v-model="code"
        name="one-time-code"
        placeholder="输入收到的验证码…"
        maxlength="6"
        inputmode="numeric"
        autocomplete="one-time-code"
        spellcheck="false"
      />
      <el-button type="primary" :loading="busy" @click="$emit('submit-code')">确认登录</el-button>
    </div>
  </div>
</template>

<style scoped>
.sms-login {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
}

.sms-head {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.sms-title {
  color: var(--c-ink);
  font-size: var(--fs-sm);
  font-weight: 600;
}

.sms-tip {
  color: var(--c-ink-3);
  font-size: var(--fs-xs);
}

.captcha-block {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}

.captcha-tip {
  font-size: var(--fs-xs);
  color: var(--c-ink-3);
}

.geetest-container {
  width: 100%;
  max-width: 360px;
  min-height: 44px;
  overflow-x: auto;
}

.sms-actions {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-2);
}

.hint {
  font-size: var(--fs-xs);
  padding: var(--sp-2) var(--sp-3);
  color: var(--c-ink-2);
  background: var(--c-surface-2);
  border: 1px solid var(--c-border);
  border-radius: var(--r-md);
  line-height: var(--lh-base);
  overflow-wrap: anywhere;
}

.success-hint {
  color: var(--c-ok);
  background: var(--c-ok-soft);
  border-color: var(--c-ok-border);
}

.code-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
  padding-top: var(--sp-3);
  border-top: 1px solid var(--c-border);
}

.code-label {
  font-size: var(--fs-sm);
  font-weight: 500;
  color: var(--c-ink-2);
}

.code-row :deep(.el-input) {
  width: 200px;
  max-width: 100%;
}

.sms-actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

@media (max-width: 480px) {
  .code-label {
    width: 100%;
  }

  .code-row :deep(.el-input) {
    flex: 1;
    min-width: 120px;
  }
}
</style>
