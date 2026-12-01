# Web 前端

Vue 3、TypeScript strict、Vite 8、Element Plus。以下命令在 `frontend/` 运行（推荐 Node.js 22.12+）。

- `npm ci`：安装锁定依赖。
- `npm run dev`：本地开发（5173，`/api` 代理至 127.0.0.1:8000）。
- `npm run build`：类型检查并生成 `dist/`，由 FastAPI 托管。
- `npm run typecheck`：仅检查类型；`node --experimental-strip-types --test tests/*.test.mjs`：前端单测。

## 修改入口

- `src/views/` 页面、`src/layout/MainLayout.vue` 导航、`src/router/` 路由、`src/components/` 共享组件。
- `src/api/` 统一 Axios 请求及登录会话，`src/types/index.ts` 对齐后端契约。
- `src/composables/useLoginSession.ts` 登录流程、`src/utils/jobs.ts` 任务轮询；按实际结果显示状态。
- 插件字段驱动平台表单；敏感凭证留空保留旧值，`extra_config` 保存普通配置。
- 极简 SaaS 双主题：黑白灰、细边框、小圆角、语义状态色。使用 `src/styles/tokens.css`、`element.css`、`base.css`，兼顾手机布局。
- `index.html` 内联主题初始化与 `src/composables/useTheme.ts` 保持一致；脚本变更时同步 `../backend/app/main.py` 的 CSP `_THEME_HASH`。

部署见 [项目说明](../README.md) 和 [运维手册](../deploy/OPERATIONS.md)。
