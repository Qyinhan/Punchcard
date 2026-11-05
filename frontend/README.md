# frontend

PunchCard 的 Web 前端：Vue 3 + TypeScript + Vite + Element Plus。

- 开发模式：`npm run dev`（默认 `http://127.0.0.1:5173`，`/api` 已代理到后端 `8000`）
- 生产构建：`npm run build`（先 `vue-tsc --noEmit` 做类型检查，再产出 `dist/`，由后端 `app/main.py` 直接托管）
- 仅构建不检查类型：`npm run build:only`；单独类型检查：`npm run typecheck`

## 目录约定

- `src/api/` — 统一 HTTP 层。`http.ts` 是唯一的 axios 实例（`/api` 前缀、`withCredentials`、401 跳转登录），
  其余文件按后端资源分组封装接口。**页面与组件不直接调用 axios/fetch**。
- `src/types/index.ts` — 与后端契约对应的类型定义，接口返回值都由此约束。
- `src/router/index.ts` — 路由表与登录守卫；`meta.title` 同时用于顶栏与 `document.title`。
- `src/layout/MainLayout.vue` — 侧栏 + 顶栏骨架（窄屏自动切抽屉导航）。
- `src/views/` — 概览 / 账户（含每日时间与目标好友）/ 平台 / 执行记录 / 登录 / 404。
  `/schedules` 是历史路由，已重定向到 `/accounts`。
- `src/components/` — 跨页面复用组件（页头、空状态、状态标签、平台徽标、登录面板、插件配置控件）。
- `src/composables/` — 组合式逻辑，如 `useLoginSession`（扫码/短信登录状态机）。
- `src/styles/` — `tokens.css` 设计变量、`element.css` Element Plus 变量映射、`base.css` 重置与通用类。
- `src/utils/` — 时间/耗时格式化、平台配色（优先取插件元数据）、二次确认与错误信息提取、后台任务轮询（`jobs.ts`）。

## 约定

- 凭证字段：`sensitive=True` 的值不会回传，编辑时留空表示「不修改」，只有填写的字段才会提交。
- 配置字段：由插件 `config_fields` 声明，按类型渲染通用控件（文本 / 数字 / 开关 / 单选 / 多选）；
  明文存入 `extra_config`，不使用敏感字段。
- 平台状态：账户上的 `plugin_state` 为 `missing` / `error` / `disabled` 时关闭签到与平台相关编辑，
  并显示恢复指引；平台页会列出已移除插件留下的平台记录与账户数。
- 已保存凭证无法解密时，后端拒绝合并更新；界面会提示并只允许「整体覆盖凭证」。
- 敏感信息不写入 `localStorage`；会话依赖后端下发的 HttpOnly Cookie。
- 耗时操作（手动签到、同步好友）走后端后台任务：请求返回 `job_id`，页面轮询真实结果，
  不把「请求已发出」当成成功；任务丢失（服务重启）显示「状态未知」。
