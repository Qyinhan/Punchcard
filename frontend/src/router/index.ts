import { createRouter, createWebHistory, type RouteRecordRaw } from 'vue-router'

import MainLayout from '../layout/MainLayout.vue'
import { useAuth } from '../stores/auth'

/** 路由 meta 的类型声明，避免在守卫里用字符串索引取值。 */
declare module 'vue-router' {
  interface RouteMeta {
    /** 页面标题，用于顶栏与 document.title。 */
    title?: string
    /** 是否无需登录即可访问。 */
    public?: boolean
  }
}

const routes: RouteRecordRaw[] = [
  {
    path: '/login',
    name: 'login',
    component: () => import('../views/Login.vue'),
    meta: { title: '登录', public: true },
  },
  {
    path: '/',
    component: MainLayout,
    redirect: '/dashboard',
    children: [
      {
        path: 'dashboard',
        name: 'dashboard',
        component: () => import('../views/Dashboard.vue'),
        meta: { title: '概览' },
      },
      {
        path: 'accounts',
        name: 'accounts',
        component: () => import('../views/Accounts.vue'),
        meta: { title: '账户' },
      },
      // 旧的「任务设置」页已并入账户页；保留重定向，避免书签/旧链接 404
      {
        path: 'schedules',
        redirect: { name: 'accounts' },
      },
      {
        path: 'plugins',
        name: 'plugins',
        component: () => import('../views/Plugins.vue'),
        meta: { title: '平台' },
      },
      {
        path: 'logs',
        name: 'logs',
        component: () => import('../views/Logs.vue'),
        meta: { title: '执行记录' },
      },
    ],
  },
  {
    path: '/:pathMatch(.*)*',
    name: 'not-found',
    component: () => import('../views/NotFound.vue'),
    meta: { title: '页面不存在' },
  },
]

const router = createRouter({
  history: createWebHistory(),
  routes,
  /*
   * 主框架的滚动容器是 MainLayout 里的 .main，而不是窗口，
   * 因此这里不再返回滚动位置；路由切换时的滚动复位由 MainLayout 处理。
   */
})

router.beforeEach(async (to) => {
  const auth = useAuth()
  await auth.init()

  // 已登录用户不必再看登录页
  if (to.meta.public) {
    if (auth.isAuthenticated.value && to.name === 'login') return { name: 'dashboard' }
    return true
  }

  if (!auth.isAuthenticated.value) {
    return { name: 'login', query: to.fullPath === '/' ? undefined : { redirect: to.fullPath } }
  }

  return true
})

router.afterEach((to) => {
  const title = to.meta.title
  document.title = title ? `${title} · PunchCard` : 'PunchCard'
})

export default router
