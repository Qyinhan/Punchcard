# PunchCard

个人自托管的多平台每日签到后台。Vue 3 + TypeScript + Element Plus 管理界面，FastAPI + SQLAlchemy + SQLite + APScheduler 后端，无需 Redis 或独立数据库。

## 功能

| 平台 | 登录 / 凭证 | 自动任务 |
| --- | --- | --- |
| 抖音 | 浏览器扫码 / Cookie | 好友会话同步、每日续火花（HTTP/Protobuf） |
| 哔哩哔哩 | 扫码、短信、完整 Cookie / SESSDATA | 每日登录、观看、分享、投币、凭证续期；账户资料与关注列表查询 |

- 账户管理、平台启停、计划时间、手动执行、每日概览、历史记录。
- 极简 SaaS UI，浅色、深色和自动主题，适配桌面与手机。
- 抖音扫码登录仍使用 Chromium；好友同步与续火花通过 HTTP/Protobuf 执行，不再模拟浏览器点击。目标保存为对方的数字 UID（唯一用户标识），每次执行按当前登录账户解析对应的私信会话 ID、short_id 和 ticket。升级后原有昵称目标需重新同步并选择、保存一次，不会自动匹配同名用户。
- 抖音发送成功以服务端返回消息 ID 且历史查询确认该消息为准；不能确认时按未知处理，不自动重发或回退浏览器操作。本版使用模拟接口测试，实际平台兼容性及火花增长尚未用真实账户验证。私信协议非官方；随附表情 CDN 资源有效期至 2027-08-31（北京时间），过期需更新模板。
- B 站完整 Cookie 通常含 `SESSDATA`、`bili_jct` 等字段；续期需同会话的 `refresh_token`（浏览器 `ac_time_value`）。仅 SESSDATA 的旧账户可做每日登录；观看依赖 Chromium。
- B 站默认只开启每日登录；观看、分享按需开启，投币 0–5 枚/日，目标可选 UID、BV、关注或热门视频。关注列表最多读取 500 项；指定目标不可用时不改投其他 UP 主。账户资料提供等级与升级天数估算。

## 启动

Python 3.10+；Linux 生产依赖锁定 CPython 3.12/3.13。前端开发需要 Node.js 20.19+（20.x）或 22.12+。

在项目根目录执行（Linux/macOS）：

```bash
cd backend
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m playwright install chromium
.venv/bin/python run.py
```

Windows 使用 `py -3 -m venv .venv`，将 Python 路径替换为 `.\.venv\Scripts\python.exe`。

访问 http://127.0.0.1:8000，首次访问创建管理员。已有前端构建产物可直接运行。

前端开发另开终端：

```bash
cd frontend
npm ci
npm run dev
# 生产构建，包含 TypeScript 检查
npm run build
```

开发地址 http://127.0.0.1:5173，API 代理至 8000；生产由 FastAPI 托管 `frontend/dist`。

**Linux 部署**：[首次安装](deploy/DEPLOY.md) · [升级、备份与排障](deploy/OPERATIONS.md)。保留已有部署的监听配置，数据库和密钥一起迁移。

## 运行规则

- 同一数据目录单实例，自动、手动和好友同步共享队列，同账户互斥。
- 每分钟扫描任务，默认补执行窗口 6 小时；每日最多 3 次自动尝试，可恢复失败等待 5、10 分钟。成功、部分成功或结果未知不再自动重试。
- 每日状态与历史日志分离；删除记录不影响当天任务状态。停用账户或平台不会删除数据。
- 登录会话默认 10 分钟；凭证成功保存后才提示登录成功。
- `GET /api/health` 检查数据库、调度与数据磁盘，返回 200/503。

## 环境变量

变量以 `PUNCHCARD_` 开头，下表为后缀。完整定义见 `backend/app/core/config.py`，HTTP 相关限制见 `backend/app/main.py`。

| 后缀 | 默认值 / 用途 |
| --- | --- |
| `HOST` / `PORT` | 127.0.0.1 / 8000 |
| `TZ` | Asia/Shanghai |
| `DATA_DIR` / `DATABASE_URL` | backend/data / 该目录的 SQLite punchcard.db |
| `SECRET_KEY` | 读取 data/secret.key（已配置凭证与原密钥配套） |
| `CATCH_UP_MINUTES` | 360 |
| `RUN_LEASE_SECONDS` / `MAX_RUN_SECONDS` | 900 / 900；租约、运行健康监测 |
| `MAX_CONCURRENT_RUNS` | 2（最多 8） |
| `SESSION_DAYS` / `LOG_RETENTION_DAYS` | 7 / 0（历史全部保留） |
| `MAX_API_REQUESTS` / `MAX_BODY_BYTES` | 32 / 1048576 |
| `TRUSTED_PROXY` / `TRUSTED_PROXY_IPS` / `COOKIE_SECURE` | 默认关闭，按现有代理、HTTPS 配置调整 |
| `DEV_MODE` / `RELOAD` / `CHROME_NO_SANDBOX` / `DEBUG_LOGIN` | 默认 0 |

## 开发平台插件

在 `backend/data/plugins/example/plugin.py` 创建：

```python
from app.plugins.base import BasePlugin, CheckinResult, FieldSpec


class ExamplePlugin(BasePlugin):
    platform = "example"
    name = "示例平台"
    credential_fields = [
        FieldSpec(key="token", label="令牌", type="password", sensitive=True)
    ]
    default_schedule_time = "08:00"

    def checkin(self, credentials: dict, extra: dict) -> CheckinResult:
        return CheckinResult(False, "尚未实现")


plugin = ExamplePlugin()
```

- 目录与平台 ID 一致；安装后在平台页重新扫描或重启服务。
- 凭证与配置字段驱动通用表单；秘密使用凭证字段，普通配置使用 `extra_config`。
- 任务区分 success、failed、partial、unknown；扫码/SMS、账户资料、好友同步等可选接口参考 `backend/app/plugins/base.py` 和现有插件。

## 开发与测试

后端在 `backend/` 执行：

```bash
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m pytest
```

测试使用临时数据库、密钥和模拟平台。前端命令与源码入口见 [frontend/README.md](frontend/README.md)。

- `backend/app/`：API、数据库、调度、插件接口；`backend/data/plugins/`：随附插件。
- `frontend/src/`：界面；`deploy/`：Linux 工具。
- [AGENTS.md](AGENTS.md)：Agent 开发约定 · [MIT License](LICENSE)
