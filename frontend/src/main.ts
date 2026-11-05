import { createApp } from 'vue'

import ElementPlus from 'element-plus'
import zhCn from 'element-plus/es/locale/lang/zh-cn'

import 'element-plus/dist/index.css'
/* Element Plus 官方暗色变量，作用于 html.dark；必须在本项目令牌之前，
   这样 element.css 里映射到 --c-* 的覆盖才能生效。 */
import 'element-plus/theme-chalk/dark/css-vars.css'
import './styles/tokens.css'
import './styles/element.css'
import './styles/base.css'

import App from './App.vue'
import router from './router'
import { initTheme } from './composables/useTheme'
import { useAuth } from './stores/auth'

/**
 * 应用入口。
 *
 * 顺序有意为之：
 * 1. initTheme() 先跑，把偏好与生效主题写进 <html>，并注册自动切换的定时器；
 * 2. 再拉登录态，避免首屏闪现「未登录」布局；
 * 3. 最后挂载，此时路由守卫的首次判断命中的已是初始化好的状态。
 *
 * index.html 里的内联脚本已在样式加载前设好 html.dark（防闪白），
 * initTheme() 负责补齐响应式状态与监听器，两者规则一致。
 */
async function bootstrap(): Promise<void> {
  initTheme()
  await useAuth().init()

  createApp(App).use(router).use(ElementPlus, { locale: zhCn }).mount('#app')
}

void bootstrap()
