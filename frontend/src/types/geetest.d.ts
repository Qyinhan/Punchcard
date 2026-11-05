// 极验（Geetest）官方脚本 gt.0.4.9.js 的最小类型声明。
// 脚本由 useLoginSession 在需要时动态注入，因此只在 window 上声明入口函数。

interface GeetestValidateResult {
  geetest_challenge: string
  geetest_validate: string
  geetest_seccode: string
}

interface GeetestInstance {
  appendTo(target: HTMLElement | string): void
  onSuccess(callback: () => void): void
  getValidate(): GeetestValidateResult | false
  destroy(): void
}

interface GeetestInitOptions {
  gt: string
  challenge: string
  offline?: boolean
  new_captcha?: boolean
  product?: 'float' | 'embed' | 'popup' | 'custom' | 'bind'
  width?: string
}

interface Window {
  initGeetest?: (
    options: GeetestInitOptions,
    callback: (captcha: GeetestInstance) => void,
  ) => void
}
