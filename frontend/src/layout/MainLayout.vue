<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  ArrowDown,
  DataAnalysis,
  Document,
  Fold,
  Grid,
  Key,
  Menu as MenuIcon,
  Stamp,
  SwitchButton,
  User,
} from '@element-plus/icons-vue'

import { useAuth } from '../stores/auth'
import ThemeToggle from '../components/ThemeToggle.vue'

interface NavItem {
  path: string
  label: string
  icon: typeof DataAnalysis
}

const navItems: NavItem[] = [
  { path: '/dashboard', label: '概览', icon: DataAnalysis },
  { path: '/accounts', label: '账户', icon: User },
  { path: '/logs', label: '记录', icon: Document },
  { path: '/plugins', label: '平台', icon: Grid },
]

const auth = useAuth()
const route = useRoute()
const router = useRouter()

/** 侧栏折叠状态，仅桌面端生效；刷新后保持用户选择。 */
const COLLAPSE_KEY = 'punchcard.sidebar.collapsed'
const collapsed = ref(readCollapsed())
/** 移动端抽屉开关。 */
const drawerOpen = ref(false)
/** 视口是否窄于 900px：窄屏改为抽屉导航。 */
const isNarrow = ref(false)

const currentTitle = computed(() => route.meta.title ?? 'PunchCard')
const username = computed(() => auth.user.value?.username ?? '')

function readCollapsed(): boolean {
  try {
    return window.localStorage.getItem(COLLAPSE_KEY) === '1'
  } catch {
    return false
  }
}

function toggleCollapsed(): void {
  collapsed.value = !collapsed.value
  try {
    window.localStorage.setItem(COLLAPSE_KEY, collapsed.value ? '1' : '0')
  } catch {
    // 隐私模式下 localStorage 不可写：折叠仍在本会话内生效
  }
}

const syncViewport = (): void => {
  isNarrow.value = window.innerWidth < 900
  if (!isNarrow.value) drawerOpen.value = false
}

// 当前页链接不会触发路由变化；窄屏下仍需收起导航，让内容恢复可见。
function closeCurrentNav(event: MouseEvent, path: string): void {
  if (
    isNarrow.value && route.path === path && event.button === 0
    && !event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey
  ) {
    drawerOpen.value = false
  }
}

/** 内容区滚动容器。窗口不再滚动，所以路由切换要手动回到顶部。 */
const mainEl = ref<HTMLElement | null>(null)

// 路由切换后自动收起抽屉，并把内容区滚回顶部
watch(
  () => route.fullPath,
  () => {
    drawerOpen.value = false
    // 等新页面渲染完再复位，否则会被旧内容的高度影响
    void nextTick(() => {
      mainEl.value?.scrollTo({ top: 0 })
    })
  },
)

/** 抽屉打开时锁住页面滚动，并支持 Esc 关闭。 */
const onKeydown = (event: KeyboardEvent): void => {
  if (event.key === 'Escape' && drawerOpen.value) drawerOpen.value = false
}

const menuBtn = ref<HTMLButtonElement | null>(null)
const sidebarEl = ref<HTMLElement | null>(null)

watch(drawerOpen, async (open) => {
  document.body.style.overflow = open && isNarrow.value ? 'hidden' : ''

  if (open) {
    // 打开后把焦点送进抽屉，键盘用户不必再从头 Tab 一遍
    await nextTick()
    sidebarEl.value?.querySelector<HTMLElement>('.nav-item')?.focus()
    return
  }

  // 关闭后把焦点交还给触发按钮：否则焦点会留在已隐藏的侧栏里，
  // 键盘用户下一次 Tab 会从文档开头重新开始。
  if (!isNarrow.value) return
  const active = document.activeElement
  if (active instanceof Node && sidebarEl.value?.contains(active)) menuBtn.value?.focus()
})

const handleLogout = async (all = false): Promise<void> => {
  try {
    if (all) {
      try {
        await ElMessageBox.confirm('将注销所有设备上的后台登录会话，确认继续？', '退出所有设备', { type: 'warning' })
      } catch {
        return
      }
      await auth.logoutAll()
    } else {
      await auth.logout()
    }
    await router.push({ name: 'login' })
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '退出登录失败')
  }
}

const passwordDialog = ref(false)
const currentPassword = ref('')
const newPassword = ref('')
const confirmPassword = ref('')
const changingPassword = ref(false)

function clearPasswordForm(): void {
  currentPassword.value = ''
  newPassword.value = ''
  confirmPassword.value = ''
}

async function handlePasswordChange(): Promise<void> {
  if (
    !currentPassword.value || newPassword.value.length < 8 || newPassword.value.length > 128
    || newPassword.value !== confirmPassword.value
  ) {
    ElMessage.warning('请输入当前密码和一致的 8～128 字符新密码')
    return
  }
  if (changingPassword.value) return
  changingPassword.value = true
  try {
    await auth.changePassword(currentPassword.value, newPassword.value)
    passwordDialog.value = false
    clearPasswordForm()
    ElMessage.success('密码已修改，请重新登录')
    await router.push({ name: 'login' })
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '密码修改失败')
  } finally {
    changingPassword.value = false
  }
}

onMounted(() => {
  syncViewport()
  window.addEventListener('resize', syncViewport, { passive: true })
  window.addEventListener('keydown', onKeydown)
})

onBeforeUnmount(() => {
  window.removeEventListener('resize', syncViewport)
  window.removeEventListener('keydown', onKeydown)
  document.body.style.overflow = ''
})
</script>

<template>
  <div class="shell" :class="{ 'is-collapsed': collapsed && !isNarrow }">
    <a class="skip-link" href="#main-content">跳到主要内容</a>

    <!-- 窄屏抽屉遮罩：用 button 承载点击关闭，键盘也能操作 -->
    <button
      v-if="isNarrow && drawerOpen"
      type="button"
      class="scrim"
      aria-label="关闭导航菜单"
      @click="drawerOpen = false"
    ></button>

    <aside
      ref="sidebarEl"
      class="sidebar"
      :class="{ 'is-open': drawerOpen, 'is-narrow': isNarrow }"
      :inert="isNarrow && !drawerOpen"
      :aria-hidden="isNarrow && !drawerOpen ? 'true' : undefined"
    >
      <div class="brand">
        <span class="brand-mark" aria-hidden="true">
          <el-icon :size="18"><Stamp /></el-icon>
        </span>
        <span class="brand-text">
          <span class="brand-name">PunchCard</span>
          <span class="brand-sub">任务管理</span>
        </span>
      </div>

      <nav class="nav" aria-label="主导航">
        <span class="nav-heading" aria-hidden="true">工作区</span>
        <router-link
          v-for="item in navItems"
          :key="item.path"
          :to="item.path"
          class="nav-item"
          :class="{ active: route.path === item.path }"
          :title="collapsed && !isNarrow ? item.label : undefined"
          :aria-label="item.label"
          @click="closeCurrentNav($event, item.path)"
        >
          <el-icon :size="17" class="nav-icon"><component :is="item.icon" /></el-icon>
          <span class="nav-text">
            <span class="nav-label">{{ item.label }}</span>
          </span>
        </router-link>
      </nav>

      <div class="side-foot">
        <button
          v-if="!isNarrow"
          type="button"
          class="collapse-btn"
          :aria-pressed="collapsed"
          :aria-label="collapsed ? '展开侧栏' : '收起侧栏'"
          :title="collapsed ? '展开侧栏' : '收起侧栏'"
          @click="toggleCollapsed"
        >
          <el-icon :size="15"><Fold /></el-icon>
          <span>{{ collapsed ? '展开侧栏' : '收起侧栏' }}</span>
        </button>
      </div>
    </aside>

    <div class="body">
      <header class="topbar">
        <button
          v-if="isNarrow"
          ref="menuBtn"
          type="button"
          class="icon-btn"
          aria-label="打开导航菜单"
          :aria-expanded="drawerOpen"
          @click="drawerOpen = true"
        >
          <el-icon :size="19"><MenuIcon /></el-icon>
        </button>

        <div class="breadcrumbs" aria-label="当前位置">
          <span>工作台</span>
          <span class="breadcrumb-separator" aria-hidden="true">/</span>
          <strong>{{ currentTitle }}</strong>
        </div>

        <div class="topbar-right">
          <ThemeToggle />
          <el-dropdown trigger="click" placement="bottom-end">
            <button type="button" class="user-btn" :aria-label="`账户菜单：${username || '未登录'}`">
              <span class="user-avatar" aria-hidden="true">{{ username.slice(0, 1).toUpperCase() || 'A' }}</span>
              <span class="user-name">{{ username || '未登录' }}</span>
              <el-icon :size="12" class="user-caret"><ArrowDown /></el-icon>
            </button>
            <template #dropdown>
              <el-dropdown-menu>
                <el-dropdown-item :icon="Key" @click="passwordDialog = true">修改密码</el-dropdown-item>
                <el-dropdown-item @click="handleLogout(true)">退出所有设备</el-dropdown-item>
                <el-dropdown-item :icon="SwitchButton" divided @click="handleLogout()">
                  退出登录
                </el-dropdown-item>
              </el-dropdown-menu>
            </template>
          </el-dropdown>
        </div>
      </header>

      <main id="main-content" ref="mainEl" class="main" tabindex="-1">
        <router-view v-slot="{ Component }">
          <transition name="route-fade" mode="out-in">
            <component :is="Component" />
          </transition>
        </router-view>
      </main>
    </div>
    <el-dialog
      v-model="passwordDialog"
      title="修改管理员密码"
      width="min(420px, calc(100vw - 32px))"
      :close-on-click-modal="!changingPassword"
      :close-on-press-escape="!changingPassword"
      :show-close="!changingPassword"
      @closed="clearPasswordForm"
    >
      <el-form label-position="top" @submit.prevent="handlePasswordChange">
        <el-form-item label="当前密码">
          <el-input v-model="currentPassword" type="password" autocomplete="current-password" show-password maxlength="128" />
        </el-form-item>
        <el-form-item label="新密码">
          <el-input v-model="newPassword" type="password" autocomplete="new-password" show-password maxlength="128" />
        </el-form-item>
        <el-form-item label="确认新密码">
          <el-input v-model="confirmPassword" type="password" autocomplete="new-password" show-password maxlength="128" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button :disabled="changingPassword" @click="passwordDialog = false">取消</el-button>
        <el-button type="primary" :loading="changingPassword" @click="handlePasswordChange">确认修改</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.shell {
  display: flex;
  /*
   * 固定满屏高、让 .main 内部滚动。
   * 若用 min-height: 100vh，滚动的是整个文档，侧栏会跟着页面一起滚走；
   * 用 height + 子项各自滚动，侧栏才能始终充满屏幕。
   * 用 100dvh 兼容移动端地址栏收起，旧浏览器回退到 100vh。
   */
  height: 100vh;
  height: 100dvh;
  overflow: hidden;
}

/* ============================== 侧栏 ============================== */

.sidebar {
  display: flex;
  flex-direction: column;
  flex: none;
  width: var(--layout-sidebar);
  height: 100%;
  /* 侧栏自身不滚动，只有菜单区 .nav 滚动 */
  overflow: hidden;
  padding: var(--sp-4) var(--sp-3) var(--sp-3);
  background: var(--c-side);
  border-right: 1px solid var(--c-side-border);
  transition: width var(--dur-base) var(--ease-out);
}

.is-collapsed .sidebar {
  width: var(--layout-sidebar-collapsed);
  padding-inline: var(--sp-2);
}

.brand {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  padding: 0 var(--sp-1) var(--sp-6);
}

.brand-mark {
  display: grid;
  place-items: center;
  flex: none;
  width: 32px;
  height: 32px;
  border-radius: var(--r-md);
  background: var(--c-brand);
  color: var(--c-on-brand);
}

.brand-text {
  display: flex;
  flex-direction: column;
  min-width: 0;
}

.brand-name {
  font-size: var(--fs-md);
  font-weight: 650;
  letter-spacing: -0.01em;
  color: var(--c-side-ink);
  line-height: 1.2;
}

.brand-sub {
  font-size: var(--fs-xs);
  color: var(--c-side-ink-2);
  line-height: 1.4;
}

.nav {
  display: flex;
  flex: 1;
  flex-direction: column;
  gap: var(--sp-1);
  /* 菜单过长时在侧栏内滚动，滚到底不带动页面 */
  overflow-y: auto;
  overscroll-behavior: contain;
}

.nav-item {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  min-height: 36px;
  padding: var(--sp-2) var(--sp-3);
  border-radius: var(--r-sm);
  color: var(--c-side-ink-2);
  text-decoration: none;
  transition: background var(--dur-fast) var(--ease-out), color var(--dur-fast) var(--ease-out);
}

.nav-item:hover {
  background: var(--c-side-hover);
  color: var(--c-side-ink);
  text-decoration: none;
}

/* 用完整的中性选中底色和较粗标签建立当前位置，不额外添加装饰条。 */
.nav-item.active {
  background: var(--c-side-active);
  color: var(--c-side-ink);
}

.nav-icon {
  flex: none;
}

.nav-text {
  display: flex;
  flex-direction: column;
  min-width: 0;
  overflow: hidden;
}

.nav-label {
  font-size: var(--fs-sm);
  font-weight: 500;
  line-height: 1.3;
  white-space: nowrap;
}

.nav-item.active .nav-label {
  font-weight: 600;
}

.is-collapsed .nav-text,
.is-collapsed .brand-text {
  display: none;
}

.is-collapsed .nav-item {
  justify-content: center;
  padding-inline: 0;
}

.is-collapsed .brand {
  justify-content: center;
  padding-inline: 0;
}

.side-foot {
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
  padding-top: var(--sp-2);
  border-top: 1px solid var(--c-side-border);
}

.collapse-btn {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  min-height: 36px;
  padding: var(--sp-2) var(--sp-3);
  border: 0;
  border-radius: var(--r-sm);
  background: transparent;
  color: var(--c-side-ink-2);
  font-size: var(--fs-sm);
  cursor: pointer;
  text-align: left;
}

.collapse-btn:hover {
  background: var(--c-side-hover);
  color: var(--c-side-ink);
}

.is-collapsed .collapse-btn {
  justify-content: center;
}

.is-collapsed .collapse-btn span {
  display: none;
}

/* ============================== 右侧主体 ============================== */

.body {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-width: 0;
  /* 关键：让 .main 成为唯一的滚动容器，而不是整个文档 */
  height: 100%;
  overflow: hidden;
  background: var(--c-bg);
}

.topbar {
  /* 顶栏在 flex 布局里本就固定在顶部，无需 sticky（sticky 在滚动容器外会失效/抖动） */
  position: relative;
  z-index: var(--z-sticky);
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  height: var(--layout-topbar);
  flex: none;
  padding: 0 var(--layout-gutter);
  background: var(--c-surface);
  border-bottom: 1px solid var(--c-border);
}

.topbar-right {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  margin-left: auto;
  flex: none;
}

.icon-btn {
  display: grid;
  place-items: center;
  width: 36px;
  height: 36px;
  border: 1px solid transparent;
  border-radius: var(--r-sm);
  background: transparent;
  color: var(--c-ink-2);
  cursor: pointer;
}

/* 触屏下 36px 偏小，抬到 44px 的可点面积 */
@media (pointer: coarse) {
  .icon-btn {
    width: 44px;
    height: 44px;
  }

  .user-btn,
  .collapse-btn,
  .nav-item {
    min-height: 44px;
  }
}

.icon-btn:hover {
  background: var(--c-surface-3);
}

.user-btn {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  padding: var(--sp-1) var(--sp-2) var(--sp-1) var(--sp-1);
  border: 1px solid transparent;
  border-radius: var(--r-sm);
  background: transparent;
  color: var(--c-ink-2);
  font-size: var(--fs-sm);
  cursor: pointer;
}

.user-btn:hover {
  background: var(--c-surface-3);
}

.user-avatar {
  display: grid;
  place-items: center;
  width: 26px;
  height: 26px;
  border-radius: var(--r-full);
  background: var(--c-surface-3);
  color: var(--c-ink);
  font-size: var(--fs-xs);
  font-weight: 700;
}

.user-name {
  max-width: 140px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-weight: 500;
}

.user-caret {
  color: var(--c-ink-3);
}

.main {
  flex: 1;
  /* 内容区自己滚动；侧栏与顶栏因此保持固定 */
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
  padding: var(--sp-6) var(--layout-gutter) var(--sp-10);
}

.main > :deep(*) {
  width: 100%;
  max-width: var(--layout-content-max);
  margin-inline: auto;
}

/* 跳过链接的落点：鼠标点击不显示焦点环，键盘聚焦时仍可见 */
.main:focus {
  outline: none;
}

.main:focus-visible {
  outline: 2px solid var(--c-brand);
  outline-offset: -2px;
}

/* 工作区与页面层级只承担定位，避免重复设置大标题。 */
.nav-heading {
  margin: 0 var(--sp-3) var(--sp-1);
  color: var(--c-side-ink-2);
  font-size: var(--fs-xs);
  font-weight: 500;
}

.is-collapsed .nav-heading {
  display: none;
}

.breadcrumbs {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  min-width: 0;
  color: var(--c-ink-3);
  font-size: var(--fs-sm);
}

.breadcrumbs strong {
  overflow: hidden;
  color: var(--c-ink);
  font-weight: 600;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.breadcrumb-separator {
  color: var(--c-ink-4);
}

/* ============================== 窄屏 ============================== */

.scrim {
  position: fixed;
  inset: 0;
  z-index: var(--z-drawer);
  border: 0;
  padding: 0;
  /* 深色主题下底色更暗，遮罩需要更重才能拉开层级 */
  background: rgb(0 0 0 / 50%);
  cursor: pointer;
}

.sidebar.is-narrow {
  position: fixed;
  inset-block: 0;
  left: 0;
  z-index: calc(var(--z-drawer) + 1);
  width: 228px;
  max-width: 86vw;
  box-shadow: var(--sh-lg);
  transform: translateX(-100%);
  transition: transform var(--dur-base) var(--ease-out);
  overscroll-behavior: contain;
}

/* 抽屉关闭时不该被 Tab 命中；inert 已覆盖现代浏览器，这里补一层兜底 */
.sidebar.is-narrow:not(.is-open) {
  visibility: hidden;
  /* 等滑出动画结束再隐藏，避免关闭时「瞬移」 */
  transition:
    transform var(--dur-base) var(--ease-out),
    visibility 0s linear var(--dur-base);
}

.sidebar.is-narrow.is-open {
  transform: translateX(0);
}

@media (max-width: 900px) {
  .main {
    padding-top: var(--sp-5);
  }
  .sidebar.is-narrow .nav-item {
    min-height: 44px;
  }
  .topbar {
    gap: var(--sp-2);
  }
}

@media (max-width: 480px) {
  .user-name,
  .breadcrumbs > span {
    display: none;
  }
  .topbar-right {
    gap: var(--sp-1);
  }
}
</style>
