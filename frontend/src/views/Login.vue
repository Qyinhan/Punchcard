<script setup lang="ts">
import { computed, nextTick, onMounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, type FormInstance, type FormRules } from 'element-plus'

import { useAuth } from '../stores/auth'
import { errorMessage } from '../utils/confirm'

const auth = useAuth()
const router = useRouter()
const route = useRoute()

const formRef = ref<FormInstance>()
const loading = ref(false)
/** 后端返回的错误：渲染成可聚焦的错误区，而不是只弹一条会消失的 toast。 */
const submitError = ref('')
const errorBox = ref<HTMLElement>()

const form = reactive({
  username: '',
  password: '',
  confirm: '',
})

const isSetup = computed(() => auth.setupRequired.value)

const rules = computed<FormRules<typeof form>>(() => ({
  username: [
    { required: true, message: '请填写用户名', trigger: 'blur' },
    { max: 64, message: '用户名不超过 64 个字符', trigger: 'blur' },
  ],
  password: [
    { required: true, message: '请填写密码', trigger: 'blur' },
    ...(isSetup.value
      ? [
          { min: 8, message: '密码至少 8 位', trigger: 'blur' },
          { max: 128, message: '密码不超过 128 个字符', trigger: 'blur' },
        ]
      : []),
  ],
  confirm: isSetup.value
    ? [
        { required: true, message: '请再次输入密码', trigger: 'blur' },
        {
          validator: (_rule: unknown, value: string, callback: (error?: Error) => void) => {
            if (value !== form.password) callback(new Error('两次输入的密码不一致'))
            else callback()
          },
          trigger: 'blur',
        },
      ]
    : [],
}))

/** 聚焦错误区，让键盘与读屏用户立刻获知失败原因。 */
const focusError = async (): Promise<void> => {
  await nextTick()
  errorBox.value?.focus()
}

const submit = async (): Promise<void> => {
  submitError.value = ''
  const valid = await formRef.value?.validate().catch(() => false)
  if (!valid) return

  loading.value = true
  try {
    if (isSetup.value) {
      await auth.setup(form.username.trim(), form.password)
      ElMessage.success('管理员已创建')
    } else {
      await auth.login(form.username.trim(), form.password)
      ElMessage.success('登录成功')
    }
    const redirect = typeof route.query.redirect === 'string' ? route.query.redirect : '/'
    await router.replace(redirect)
  } catch (error) {
    submitError.value = errorMessage(error, '登录失败，请稍后重试')
    await focusError()
  } finally {
    loading.value = false
  }
}

onMounted(async () => {
  if (!auth.initialized.value) await auth.init()
})
</script>

<template>
  <div class="auth">
    <div class="auth-aside">
      <div class="aside-brand">
        <span class="aside-mark" aria-hidden="true">P</span>
        <span class="aside-name">PunchCard</span>
      </div>
      <p class="aside-title">每天的任务，
        交给自动化。</p>
      <p class="aside-desc">
        统一管理账号、执行计划与运行记录。
      </p>
      <ul class="aside-list">
        <li><span class="aside-dot" aria-hidden="true"></span>多平台集中管理</li>
        <li><span class="aside-dot" aria-hidden="true"></span>定时与手动执行</li>
        <li><span class="aside-dot" aria-hidden="true"></span>敏感凭证加密存储</li>
      </ul>
    </div>

    <main class="auth-main">
      <div class="auth-card">
        <p class="auth-eyebrow">PUNCHCARD / CONSOLE</p>
        <h1 class="auth-title">{{ isSetup ? '创建管理员' : '欢迎回来' }}</h1>
        <p class="auth-desc">
          {{
            isSetup
              ? '设置管理员账户，完成首次配置。'
              : '登录以管理你的自动任务。'
          }}
        </p>

        <div
          v-if="submitError"
          ref="errorBox"
          class="error-box"
          role="alert"
          tabindex="-1"
        >
          {{ submitError }}
        </div>

        <el-form
          ref="formRef"
          :model="form"
          :rules="rules"
          label-position="top"
          size="large"
          @submit.prevent="submit"
        >
          <el-form-item label="用户名" prop="username">
            <el-input
              v-model="form.username"
              name="username"
              autocomplete="username"
              autocapitalize="off"
              spellcheck="false"
              placeholder="输入用户名"
              :disabled="loading"
            />
          </el-form-item>

          <el-form-item label="密码" prop="password">
            <el-input
              v-model="form.password"
              type="password"
              name="password"
              show-password
              :autocomplete="isSetup ? 'new-password' : 'current-password'"
              :placeholder="isSetup ? '至少 8 位' : '输入密码'"
              :disabled="loading"
              @keyup.enter="submit"
            />
          </el-form-item>

          <el-form-item v-if="isSetup" label="确认密码" prop="confirm">
            <el-input
              v-model="form.confirm"
              type="password"
              name="confirm-password"
              show-password
              autocomplete="new-password"
              placeholder="再次输入密码"
              :disabled="loading"
              @keyup.enter="submit"
            />
          </el-form-item>

          <el-button type="primary" class="submit" :loading="loading" native-type="submit">
            {{ isSetup ? '创建并进入' : '登录' }}
          </el-button>
        </el-form>
      </div>
    </main>
  </div>
</template>

<style scoped>
.auth {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
  min-height: 100vh;
  min-height: 100dvh;
  background: var(--c-bg);
}

/* ---------- 登录品牌区 ---------- */

/* 装饰元素不遮挡登录内容。 */
.auth-aside::before {
  content: '';
  position: absolute;
  z-index: -1;
  width: 420px;
  height: 420px;
  top: -160px;
  right: -190px;
  border: 1px solid rgb(165 180 252 / 14%);
  border-radius: 50%;
  box-shadow: 0 0 0 95px rgb(165 180 252 / 3%), 0 0 0 190px rgb(165 180 252 / 2%);
}

.auth-aside {
  display: flex;
  flex-direction: column;
  justify-content: center;
  gap: var(--sp-4);
  padding: var(--sp-12) var(--sp-10);
  background: #151c31;
  color: #f4f6ff;
  position: relative;
  isolation: isolate;
  overflow: hidden;
}

.aside-brand {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  margin-bottom: var(--sp-4);
}

.aside-mark {
  display: grid;
  place-items: center;
  width: 34px;
  height: 34px;
  border-radius: var(--r-md);
  background: #a5b4fc;
  color: #151c31;
  font-weight: 700;
}

.aside-name {
  font-size: var(--fs-lg);
  font-weight: 600;
  color: #f4f6ff;
  letter-spacing: -0.01em;
}

.aside-title {
  max-width: 22ch;
  font-size: var(--fs-3xl);
  font-weight: 600;
  line-height: 1.25;
  letter-spacing: -0.02em;
  color: #f4f6ff;
  text-wrap: balance;
}

.aside-desc {
  max-width: 42ch;
  font-size: var(--fs-base);
  line-height: 1.7;
  color: #aebbd5;
}

.aside-list {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
  margin-top: var(--sp-4);
  font-size: var(--fs-sm);
}

.aside-list li {
  display: flex;
  align-items: flex-start;
  gap: var(--sp-3);
  color: #dce4f6;
}

.aside-dot {
  flex: none;
  width: 6px;
  height: 6px;
  margin-top: 7px;
  border-radius: var(--r-full);
  background: #a5b4fc;
}

/* ---------- 右侧表单区 ---------- */

.auth-main {
  display: flex;
  align-items: center;
  justify-content: center;
  padding: var(--sp-8) var(--sp-6);
}

.auth-card {
  width: 100%;
  max-width: 420px;
  padding: 36px;
  border: 1px solid var(--c-border);
  border-radius: 18px;
  background: var(--c-surface);
  box-shadow: 0 16px 48px -32px rgb(15 23 42 / 28%);
}

.auth-eyebrow {
  margin-bottom: 14px;
  color: var(--c-brand);
  font-size: 11px;
  font-weight: 750;
  letter-spacing: 0.12em;
}

.auth-title {
  font-size: 28px;
  font-weight: 750;
  letter-spacing: -0.035em;
}

.auth-desc {
  margin: 10px 0 26px;
  font-size: var(--fs-sm);
  color: var(--c-ink-3);
  line-height: 1.6;
}

.error-box {
  margin-bottom: var(--sp-4);
  padding: var(--sp-3);
  border: 1px solid var(--c-bad-border);
  border-left: 3px solid var(--c-bad);
  border-radius: var(--r-sm);
  background: var(--c-bad-soft);
  color: var(--c-bad);
  font-size: var(--fs-sm);
  line-height: 1.5;
}

.submit {
  width: 100%;
  margin-top: var(--sp-2);
}

@media (max-width: 900px) {
  .auth {
    grid-template-columns: minmax(0, 1fr);
  }

  /* 窄屏隐藏营销区，把首屏留给表单 */
  .auth-aside {
    display: none;
  }

  .auth-main {
    min-height: 100vh;
    min-height: 100dvh;
    padding: var(--sp-6) var(--sp-4);
  }

  .auth-card { padding: 28px 24px; }
}
</style>
