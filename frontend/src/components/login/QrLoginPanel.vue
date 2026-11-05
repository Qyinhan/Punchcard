<script setup lang="ts">
import { Loading } from '@element-plus/icons-vue'

import type { LoginStage } from '../../types'

/**
 * 扫码登录面板。
 *
 * 只负责展示二维码与操作按钮，会话状态由 useLoginSession 驱动；
 * 二维码以 base64 data URL 形式由后端返回。
 */
interface Props {
  stage: LoginStage
  busy: boolean
  hint: string
  qrImage: string
}

withDefaults(defineProps<Props>(), { qrImage: '' })

const code = defineModel<string>('smsCode', { default: '' })

defineEmits<{
  refresh: []
  cancel: []
  'submit-code': []
}>()
</script>

<template>
  <div class="qr-login">
    <div class="qr-head">
      <span class="qr-title">扫码登录</span>
      <span class="qr-tip">用手机客户端扫码，登录成功后自动保存 Cookie</span>
    </div>

    <div class="qr-body">
      <div class="qr-frame">
        <img
          v-if="stage === 'qr' && qrImage"
          :src="qrImage"
          class="qr-img"
          width="148"
          height="148"
          alt="登录二维码，请用手机客户端扫描"
        />
        <div v-else class="qr-placeholder">
          <el-icon class="spin" :size="26"><Loading /></el-icon>
          <span>{{ stage === 'qr' ? '二维码生成中…' : '尚未获取二维码' }}</span>
        </div>
      </div>

      <div class="qr-actions">
        <el-button
          v-if="stage !== 'code'"
          type="primary"
          :loading="busy && stage === 'initializing'"
          @click="$emit('refresh')"
        >
          {{ stage === 'qr' ? '刷新二维码' : '获取登录二维码' }}
        </el-button>
        <el-button v-if="stage" @click="$emit('cancel')">取消</el-button>
      </div>
    </div>

    <p v-if="hint" class="hint" role="status">{{ hint }}</p>

    <div v-if="stage === 'code'" class="code-row">
      <label class="code-label" for="qr-sms-code">短信验证码</label>
      <el-input
        id="qr-sms-code"
        v-model="code"
        name="one-time-code"
        placeholder="输入手机上收到的验证码…"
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
.qr-login {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
}

.qr-head {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.qr-title {
  font-size: var(--fs-sm);
  font-weight: 600;
  color: var(--c-ink);
}

.qr-tip {
  font-size: var(--fs-xs);
  color: var(--c-ink-3);
}

.qr-body {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-4);
}

.qr-frame {
  display: grid;
  place-items: center;
  width: 148px;
  height: 148px;
  padding: var(--sp-2);
  border: 1px solid var(--c-border);
  border-radius: var(--r-md);
  background: var(--c-surface);
}

.qr-img {
  width: 100%;
  height: 100%;
  object-fit: contain;
}

.qr-placeholder {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: var(--sp-2);
  font-size: var(--fs-xs);
  color: var(--c-ink-3);
  text-align: center;
}

.spin {
  animation: spin 1s linear infinite;
}

@keyframes spin {
  to {
    transform: rotate(360deg);
  }
}

@media (prefers-reduced-motion: reduce) {
  .spin {
    animation: none;
  }
}

.qr-actions {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-2);
}

.hint {
  font-size: var(--fs-xs);
  color: var(--c-brand);
  line-height: 1.5;
}

.code-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
  padding-top: var(--sp-3);
  border-top: 1px dashed var(--c-border);
}

.code-label {
  font-size: var(--fs-sm);
  font-weight: 500;
  color: var(--c-ink-2);
}

.code-row :deep(.el-input) {
  width: 200px;
}
</style>
