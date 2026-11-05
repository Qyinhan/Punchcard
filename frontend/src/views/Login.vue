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
      <p class="aside-title">多平台自动签到，一个后台管完</p>
      <p class="aside-desc">
        为抖音、哔哩哔哩等平台集中配置账户凭证与每日签到时间，定时自动执行，失败可查日志。
      </p>
      <ul class="aside-list">
        <li><span class="aside-dot" aria-hidden="true"></span>凭证加密存储，敏感字段不回显</li>
        <li><span class="aside-dot" aria-hidden="true"></span>签到时间支持随机浮动，降低风控风险</li>
        <li><span class="aside-dot" aria-hidden="true"></span>扫码 / 短信登录，Cookie 自动续期</li>
      </ul>
    </div>

    <main class="auth-main">
      <div class="auth-card">
        <h1 class="auth-title">{{ isSetup ? '初始化系统' : '登录后台' }}</h1>
        <p class="auth-desc">
          {{
            isSetup
              ? '首次部署：创建一个管理员账户，之后用它登录。'
              : '使用管理员账户登录，会话保存在 HttpOnly Cookie 中。'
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
              placeholder="例如：admin"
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
              :placeholder="isSetup ? '至少 8 位' : '输入登录密码'"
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

/* ---------- 左侧说明区：纯色 + 细网格，不使用装饰性渐变 ---------- */

.auth-aside {
  display: flex;
  flex-direction: column;
  justify-content: center;
  gap: var(--sp-4);
  padding: var(--sp-12) var(--sp-10);
  /*
   * 复用侧栏令牌：登录页左栏与主框架侧栏是同一块「深靛蓝区域」，
   * 共用令牌后两套主题下的观感自动保持一致。
   */
  background: var(--c-side);
  color: var(--c-side-ink);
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
  background: var(--c-side-accent);
  color: var(--c-side);
  font-weight: 700;
}

.aside-name {
  font-size: var(--fs-lg);
  font-weight: 600;
  color: var(--c-side-ink);
  letter-spacing: -0.01em;
}

.aside-title {
  max-width: 22ch;
  font-size: var(--fs-3xl);
  font-weight: 600;
  line-height: 1.25;
  letter-spacing: -0.02em;
  color: var(--c-side-ink);
  text-wrap: balance;
}

.aside-desc {
  max-width: 42ch;
  font-size: var(--fs-base);
  line-height: 1.7;
  color: var(--c-side-ink-2);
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
  color: var(--c-side-ink);
}

.aside-dot {
  flex: none;
  width: 6px;
  height: 6px;
  margin-top: 7px;
  border-radius: var(--r-full);
  background: var(--c-side-accent);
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
  max-width: 380px;
}

.auth-title {
  font-size: var(--fs-2xl);
  letter-spacing: -0.02em;
}

.auth-desc {
  margin: var(--sp-2) 0 var(--sp-5);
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
}
</style>
