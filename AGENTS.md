# AGENTS.md

PunchCard：个人自托管、多平台签到。Python/FastAPI + SQLite + Vue 3/TypeScript。以当前源码为准。

## 工作方式

- 任务明确就直接完成；只定位相关文件、调用链和测试，文档按需读取。
- 简单修改一次做完；复杂且独立的任务可并行，主 Agent 统一接口和验证。
- 沿用现有结构与依赖，优先复用、简化；不额外编写计划、总结文件或无关功能。
- 常规编辑、依赖安装和本地验证自行处理；缺少关键需求或涉及生产不可逆操作时再确认。
- 代码与文档保持一致；中文简洁交付，说明修改、验证和实际未完成事项。

## 项目约定

- 后端核心在 `backend/app/`，平台实现放 `backend/data/plugins/<platform>/`，遵循 `BasePlugin`。平台 ID 稳定，通用 API 和表单由插件元数据驱动。API 契约变化同步 schemas、前端 types 与相关测试。
- 保留账户 ID、旧凭证和数据库兼容；凭证未提交的字段保留旧值，普通配置放 `extra_config`，密钥与数据库配套。日志不记录明文凭证。
- DB Session 按请求或任务独立使用，事务保持简短；统一通过 `core/config.py` 获取配置和时区。
- 同账户任务互斥，每日状态独立于日志；成功、部分成功、未知结果不自动重复执行。登录成功以凭证已经保存为准，界面展示实际状态。
- 前端使用现有 API 层、严格类型和统一的黑白灰双主题 tokens；兼顾手机布局及加载、空、错误状态。
- UTF-8/LF；Python 4 空格，Vue/TS 2 空格；注释说明必要的原因。

## 验证

- 后端：在 `backend/` 用 `python -m pytest tests/test_accounts.py` 等相关测试（项目虚拟环境、临时数据和模拟平台）；跨模块修改再扩大范围。
- 前端：在 `frontend/` 用 `npm run build`（含类型检查）；逻辑改动按需运行对应单测，视觉改动查看相关页面。
- 文档：核对涉及的路径、命令和配置即可。完成相关验证后结束，不重复跑相同检查。

## 按需文档

- [README.md](README.md)：功能、启动、配置、平台开发。
- [frontend/README.md](frontend/README.md)：前端入口和主题。
- [deploy/DEPLOY.md](deploy/DEPLOY.md)：安装部署；[OPERATIONS.md](deploy/OPERATIONS.md)：备份、更新、排障。
