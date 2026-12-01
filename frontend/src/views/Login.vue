<script setup lang="ts">
import { computed, nextTick, onMounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, type FormInstance, type FormRules } from 'element-plus'
import { Stamp } from '@element-plus/icons-vue'

import ThemeToggle from '../components/ThemeToggle.vue'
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
    <header class="auth-header">
      <div class="auth-brand">
        <span class="brand-mark" aria-hidden="true">
          <el-icon :size="18"><Stamp /></el-icon>
        </span>
        <span class="brand-name">PunchCard</span>
      </div>
      <ThemeToggle />
    </header>

    <main class="auth-main">
      <div class="auth-card">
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
    <footer class="auth-footer">PunchCard · 自动化任务管理</footer>
  </div>
</template>

<style scoped>
.auth {
  display: flex;
  flex-direction: column;
  min-height: 100vh;
  min-height: 100dvh;
  background: var(--c-bg);
}

.auth-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  min-height: var(--layout-topbar);
  padding: var(--sp-2) var(--layout-gutter);
  border-bottom: 1px solid var(--c-border);
  background: var(--c-surface);
}

.auth-brand {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
}

.brand-mark {
  display: grid;
  place-items: center;
  width: 32px;
  height: 32px;
  border-radius: var(--r-md);
  background: var(--c-brand);
  color: var(--c-on-brand);
}

.brand-name {
  font-size: var(--fs-md);
  font-weight: 650;
  color: var(--c-ink);
  letter-spacing: -0.01em;
}

.auth-main {
  flex: 1;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: var(--sp-10) var(--sp-4);
}

.auth-card {
  width: 100%;
  max-width: 400px;
  padding: var(--sp-8);
  border: 1px solid var(--c-border);
  border-radius: var(--r-lg);
  background: var(--c-surface);
}

.auth-title {
  font-size: var(--fs-2xl);
  font-weight: 650;
  letter-spacing: -0.025em;
}

.auth-desc {
  margin: var(--sp-2) 0 var(--sp-6);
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
  min-height: 40px;
  margin-top: var(--sp-2);
}

.auth-footer {
  padding: var(--sp-4) var(--sp-3);
  color: var(--c-ink-3);
  text-align: center;
  font-size: var(--fs-xs);
}

@media (pointer: coarse) {
  .submit {
    min-height: 44px;
  }
}

@media (max-width: 480px) {
  .auth-main {
    padding: var(--sp-6) var(--sp-4);
  }
  .auth-card {
    padding: var(--sp-6);
  }
}
</style>
