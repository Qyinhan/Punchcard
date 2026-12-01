import { nextTick, ref, type Ref } from 'vue'
import { ElMessage } from 'element-plus'

import {
  loginCancel,
  loginCaptcha,
  loginCode,
  loginStart,
  loginStatus,
  qrLogin,
} from '../api/accounts'
import { errorMessage } from '../utils/confirm'
import type { GeetestParams, LoginMode, LoginSessionState, LoginStage } from '../types'

/** 轮询间隔（毫秒）。登录各阶段都由后端异步推进，只能轮询。 */
const POLL_INTERVAL_MS = 1500

/** 最大轮询次数（约 3 分钟），超时后主动中止，避免无限轮询。 */
const MAX_POLL_TIMES = 120

/** 极验官方 SDK 地址。 */
const GEETEST_SDK_URL = 'https://static.geetest.com/static/js/gt.0.4.9.js'

export interface UseLoginSessionOptions {
  /** 确保账户已落库并返回账户 ID；返回 null 表示中止本次操作。 */
  getAccountId: () => Promise<number | null>
  /** 登录成功后的回调（如刷新账户列表）。 */
  onSuccess?: () => void
  /** 恢复已有会话时同步实际登录方式。 */
  onMode?: (mode: LoginMode) => void
}

/**
 * 交互式登录会话状态机（平台无关）。
 *
 * 前端不感知具体平台，只消费后端登录会话返回的 stage：
 * `initializing | qr | captcha | code | device_confirm | success | failed`。
 * 各阶段的交互数据（二维码、极验参数、是否已发送短信）也由后端驱动。
 */
export function useLoginSession({ getAccountId, onSuccess, onMode }: UseLoginSessionOptions) {
  const loginStage = ref<LoginStage>('')
  const loginBusy = ref(false)
  const loginHint = ref('')
  /** 已提交验证码、正在等登录结果：期间后端可能仍返回旧 stage，需持续轮询。 */
  const codePending = ref(false)
  const smsCode = ref('')
  const qrImage = ref('')
  const geetestParams = ref<GeetestParams | null>(null)
  const geetestContainerRef = ref<HTMLElement | null>(null)

  let geetestInstance: GeetestInstance | null = null
  let pollTimer: ReturnType<typeof setTimeout> | null = null
  let pollCount = 0
  // 每次重新发起或取消都换代，旧轮询与延迟 SDK 回调不得影响新会话。
  let generation = 0
  let activeAccountId: number | null = null
  let sessionId = ''

  /** 结束轮询并重置计数。 */
  const stopPolling = (): void => {
    if (pollTimer !== null) {
      clearTimeout(pollTimer)
      pollTimer = null
    }
  }

  const schedulePoll = (): void => {
    stopPolling()
    pollCount += 1
    if (pollCount > MAX_POLL_TIMES) {
      loginBusy.value = false
      loginStage.value = 'failed'
      loginHint.value = '登录超时，请重新发起登录'
      ElMessage.error('登录超时，请重新发起登录')
      if (activeAccountId !== null && sessionId) {
        void loginCancel(activeAccountId, sessionId).catch(() => {})
      }
      generation += 1
      sessionId = ''
      activeAccountId = null
      return
    }
    pollTimer = setTimeout(() => {
      void pollLogin()
    }, POLL_INTERVAL_MS)
  }

  /** 轮询登录会话状态，按 stage 渲染对应交互区（二维码 / 滑块 / 验证码 / 结果）。 */
  const pollLogin = async (): Promise<void> => {
    const accountId = activeAccountId
    const sid = sessionId
    const attempt = generation
    if (accountId === null || !sid) return

    try {
      const state = await loginStatus(accountId, sid)
      if (attempt !== generation || state.session_id !== sid) return

      await applyLoginState(state, attempt)
    } catch (error) {
      if (attempt !== generation) return
      codePending.value = false
      loginBusy.value = false
      const message = errorMessage(error)
      loginHint.value = message
      if (message.includes('无登录会话')) {
        loginStage.value = ''
        stopPolling()
      } else {
        schedulePoll()
      }
    }
  }

  const applyLoginState = async (state: LoginSessionState, attempt: number): Promise<void> => {
    if (attempt !== generation) return
    if (state.mode) onMode?.(state.mode)
    switch (state.stage) {
      case 'captcha': {
        loginStage.value = 'captcha'
        loginBusy.value = false
        if (state.geetest) {
          geetestParams.value = state.geetest
          loginHint.value = '请完成下方滑块验证'
          await nextTick()
          if (attempt === generation) loadGeetest(state.geetest, attempt)
        }
        break
      }

      case 'code': {
        if (codePending.value) {
          // 验证码已提交、后端仍在处理（可能持续几十秒）：继续等待。
          // 后端收到 code 命令后才切状态，期间轮询到的仍是旧的 device_code 状态，
          // 因此必须以本地 codePending 为准，避免界面退回验证码输入框。
          loginStage.value = 'initializing'
          loginBusy.value = true
          loginHint.value = '正在验证登录…'
          schedulePoll()
        } else if (state.device_code) {
          // 设备授权第二步：输入手机上收到的授权验证码
          loginStage.value = 'code'
          loginHint.value = '设备授权验证码已发送，请输入手机上收到的验证码'
          loginBusy.value = false
          smsCode.value = ''
        } else {
          loginStage.value = 'code'
          loginHint.value = state.sent ? '验证码已发送，请输入短信验证码' : '请输入短信验证码'
          loginBusy.value = false
        }
        break
      }

      case 'success': {
        // 后端先落库再宣告成功；saved=false 表示凭证仍在保存或保存失败，
        // 此时不能提示「登录成功」，否则用户会以为凭证已经可用。
        if (state.saved !== true) {
          codePending.value = false
          loginStage.value = 'initializing'
          loginBusy.value = true
          loginHint.value = state.error || '正在保存登录凭证…'
          schedulePoll()
          break
        }
        codePending.value = false
        loginStage.value = 'success'
        loginBusy.value = false
        loginHint.value = ''
        stopPolling()
        ElMessage.success('登录成功，凭证已保存')
        onSuccess?.()
        break
      }

      case 'failed': {
        codePending.value = false
        loginStage.value = 'failed'
        loginBusy.value = false
        loginHint.value = state.error || '登录失败'
        stopPolling()
        ElMessage.error(state.error || '登录失败')
        break
      }

      case 'qr': {
        // 扫码登录：展示二维码等待扫码；已扫码则提示去手机端确认
        loginStage.value = 'qr'
        loginBusy.value = true
        if (state.scanned) {
          loginHint.value = state.message || '二维码已扫描，请在手机客户端中完成确认登录…'
        } else {
          loginHint.value = '请用手机客户端扫码，扫码后确认登录'
          if (state.qr_image) qrImage.value = `data:image/png;base64,${state.qr_image}`
        }
        schedulePoll()
        break
      }

      case 'device_confirm': {
        // 新设备登录二次验证：需要用户在手机客户端确认
        codePending.value = false
        loginStage.value = 'device_confirm'
        loginBusy.value = true
        loginHint.value = state.message
          ? `请在手机客户端中确认登录（${state.message}）`
          : '请在手机客户端中确认登录，确认后将自动完成…'
        schedulePoll()
        break
      }

      default: {
        loginStage.value = 'initializing'
        schedulePoll()
      }
    }
  }

  /** 启动或刷新登录。若弹窗已关闭，取消迟到的启动结果。 */
  const beginLogin = async (mode: 'qr' | 'sms', phone = ''): Promise<void> => {
    const previousAccount = activeAccountId
    const previousSession = sessionId
    resetLoginOps()
    const attempt = generation
    // 刷新前按旧代 ID 精确取消；不会取消其他窗口刚启动的会话。
    if (previousAccount !== null && previousSession) {
      await loginCancel(previousAccount, previousSession).catch(() => {})
      if (attempt !== generation) return
    }
    const accountId = await getAccountId()
    if (!accountId || attempt !== generation) return
    loginBusy.value = true
    loginStage.value = 'initializing'
    loginHint.value = mode === 'qr' ? '正在获取登录二维码…' : '正在获取极验参数…'
    try {
      const result = mode === 'qr'
        ? await qrLogin(accountId)
        : await loginStart(accountId, phone)
      if (attempt !== generation) {
        await loginCancel(accountId, result.session_id).catch(() => {})
        return
      }
      activeAccountId = accountId
      sessionId = result.session_id
      schedulePoll()
    } catch (error) {
      if (attempt !== generation) return
      const message = errorMessage(error)
      // 页面刷新会丢失本地会话 ID；同一后台登录令牌可恢复已存在会话，
      // 但不能直接覆盖别的窗口或别的管理员令牌发起的登录。
      if (message.includes('已有登录会话进行中')) {
        try {
          const current = await loginStatus(accountId)
          if (attempt !== generation) return
          activeAccountId = accountId
          sessionId = current.session_id
          await applyLoginState(current, attempt)
          return
        } catch {
          if (attempt !== generation) return
        }
      }
      loginBusy.value = false
      loginStage.value = 'failed'
      loginHint.value = message
      ElMessage.error(loginHint.value)
    }
  }

  const doQrLogin = (): Promise<void> => beginLogin('qr')

  const doSmsLoginStart = async (phone: string): Promise<void> => {
    if (!phone) {
      ElMessage.warning('请先填写登录手机号')
      return
    }
    await beginLogin('sms', phone)
  }

  /** 提交短信 / 设备授权验证码。 */
  const doLoginCode = async (): Promise<void> => {
    if (!smsCode.value) {
      ElMessage.warning('请输入短信验证码')
      return
    }
    const accountId = activeAccountId
    const sid = sessionId
    const attempt = generation
    if (accountId === null || !sid || codePending.value) return
    codePending.value = true
    loginBusy.value = true
    loginStage.value = 'initializing'
    loginHint.value = '正在验证登录…'
    try {
      await loginCode(accountId, smsCode.value, sid)
      if (attempt === generation) schedulePoll()
    } catch (error) {
      if (attempt !== generation) return
      codePending.value = false
      loginBusy.value = false
      loginHint.value = errorMessage(error)
      ElMessage.error(loginHint.value)
      schedulePoll()
    }
  }

  /** 仅取消当前代会话；旧取消请求不能关闭新登录。 */
  const doLoginCancel = async (_id?: number | null): Promise<void> => {
    const accountId = activeAccountId
    const sid = sessionId
    resetLoginOps()
    if (accountId !== null && sid) await loginCancel(accountId, sid).catch(() => {})
  }

  /** 按需加载极验组件，首次使用时才注入官方脚本。 */
  const loadGeetest = (params: GeetestParams, attempt: number): void => {
    const mount = (): void => {
      const container = geetestContainerRef.value
      if (attempt !== generation || !container || !window.initGeetest) return
      window.initGeetest(
        {
          gt: params.gt,
          challenge: params.challenge,
          offline: false,
          new_captcha: true,
          product: 'bind',
          width: '100%',
        },
        (captcha) => {
          if (attempt !== generation) {
            captcha.destroy()
            return
          }
          geetestInstance = captcha
          captcha.appendTo(container)
          captcha.onSuccess(() => {
            if (attempt !== generation || loginBusy.value) return
            const result = captcha.getValidate()
            if (!result) {
              ElMessage.error('人机验证结果获取失败，请重试')
              return
            }
            loginBusy.value = true
            loginStage.value = 'initializing'
            loginHint.value = '正在发送短信验证码…'
            void (async () => {
              try {
                const accountId = activeAccountId
                const sid = sessionId
                if (accountId === null || !sid || attempt !== generation) return
                await loginCaptcha(accountId, {
                  validate: result.geetest_validate,
                  seccode: result.geetest_seccode,
                  challenge: result.geetest_challenge,
                  token: params.token,
                }, sid)
                if (attempt === generation) schedulePoll()
              } catch (error) {
                if (attempt !== generation) return
                loginBusy.value = false
                loginHint.value = ''
                ElMessage.error(errorMessage(error))
                schedulePoll()
              }
            })()
          })
        },
      )
    }

    if (window.initGeetest) {
      mount()
      return
    }

    const script = document.createElement('script')
    script.src = GEETEST_SDK_URL
    script.onload = mount
    // SDK 加载失败（如外网 CDN 不可达）时给出明确提示，避免按钮点了没反应
    script.onerror = () => {
      if (attempt !== generation) return
      loginBusy.value = false
      loginHint.value = ''
      ElMessage.error('极验 SDK 加载失败，请检查网络后重试')
    }
    document.head.appendChild(script)
  }

  /** 重置全部登录态与轮询计时器。 */
  const resetLoginOps = (): void => {
    generation += 1
    activeAccountId = null
    sessionId = ''
    stopPolling()
    pollCount = 0
    codePending.value = false
    loginStage.value = ''
    loginBusy.value = false
    loginHint.value = ''
    qrImage.value = ''
    geetestParams.value = null
    geetestContainerRef.value = null
    if (geetestInstance) {
      try {
        geetestInstance.destroy()
      } catch {
        // 忽略销毁异常
      }
      geetestInstance = null
    }
    smsCode.value = ''
  }

  /** 由 SmsLoginPanel 调用，把极验挂载容器登记进来。 */
  const registerGeetestContainer = (el: HTMLElement | null): void => {
    geetestContainerRef.value = el
  }

  return {
    loginStage: loginStage as Ref<LoginStage>,
    loginBusy,
    loginHint,
    smsCode,
    qrImage,
    geetestParams,
    registerGeetestContainer,
    doQrLogin,
    doSmsLoginStart,
    doLoginCode,
    doLoginCancel,
    resetLoginOps,
  }
}
