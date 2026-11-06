# PunchCard

**PunchCard** 是一个自托管的多平台自动签到系统。通过 Web 后台管理平台账户、登录凭证、执行时间与运行日志，具体平台操作由独立插件实现。

## 主要功能

- **账户管理**：维护多个平台账户及各自的登录凭证；凭证、每日执行时间与目标好友都在账户页一处配置。
- **自动执行**：按设定的每日时间自动执行；到点后一段时间内（默认 6 小时）仍会补执行，超出窗口只记录跳过原因。也支持手动触发。
- **平台插件**：平台特有的登录、签到和扩展操作以本地插件目录的形式独立实现，降低主框架与平台耦合。
- **执行记录**：查看运行结果及故障日志，状态区分成功、部分完成、失败、跳过与状态未知；错误信息在服务端脱敏后才返回。
- **凭证加密**：使用 Fernet 加密保存敏感数据，标记为敏感的凭证字段不会被 API 返回。

原有文档所列随附插件：

| 平台 | 功能 |
| --- | --- |
| 抖音 `douyin` | 扫码登录、同步好友、按计划执行续火花操作 |
| B 站 `bilibili` | 短信验证码或 SESSDATA 登录，调用导航接口执行每日任务 |

> 实际可用平台以 `backend/data/plugins/` 和后台「平台插件」列表为准。第三方接口可能变化，任务执行成功不必然等于平台发放奖励。请遵守对应平台规则。

## 技术栈

- 后端：Python 3.10+、FastAPI、SQLAlchemy 2.x、SQLite、APScheduler、Playwright。
- 前端：Vue 3（Composition API + `<script setup>`）+ TypeScript（strict）、Vite、Element Plus、Vue Router、Axios。
- 安全：会话鉴权、Fernet 凭证加密。

## 快速开始

前提：已安装 Python 3.10+、Node.js `^20.19.0` 或 `>=22.12.0`（当前 Vite 8 的要求）与 npm。命令从**项目根目录**开始执行。

### 1. 启动后端

Windows（PowerShell）：

```powershell
cd backend
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m playwright install chromium
.\.venv\Scripts\python.exe run.py
```

Linux / macOS：

```bash
cd backend
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m playwright install chromium
.venv/bin/python run.py
```

默认后端地址：`http://127.0.0.1:8000`。Chromium 供需要浏览器自动化的平台插件使用。

### 2. 启动前端（开发模式）

另开一个终端，在项目根目录执行：

```bash
cd frontend
npm install
npm run dev
```

默认开发地址：`http://127.0.0.1:5173`。Vite 开发服务器通过代理将 `/api` 请求转发给后端。首次进入按页面提示创建管理员账户。

### 3. 开始使用

1. 登录后台，检查「平台插件」是否已加载所需平台。
2. 新增平台账户并完成对应的凭证配置或登录流程。
3. 设置计划执行时间，或先手动触发一次验证。
4. 在日志/记录页面确认结果；失败时查看错误详情与服务日志。

## 生产部署（Ubuntu / Debian）

以下以 `/opt/punchcard` 为安装目录，建议使用非 root 专用账户，并在可信反向代理后启用 HTTPS。

```bash
# 安装基础依赖；发行版自带 Node.js 可能过旧，必须检查 node -v 是否符合 Vite 要求
sudo apt update
sudo apt install -y python3 python3-venv nodejs npm

# 后端
cd /opt/punchcard/backend
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m playwright install chromium

# 如浏览器缺少系统依赖：
# sudo .venv/bin/python -m playwright install-deps chromium

# 构建前端
cd /opt/punchcard/frontend
npm install
npm run build
```

构建产物为 `frontend/dist/`，按照项目现有配置由后端托管。正式部署前检查 `deploy/punchcard.service` 中的 `User`、`WorkingDirectory`、`ExecStart`、环境变量和工作目录权限，确保适配本机。

```bash
cd /opt/punchcard
sudo cp deploy/punchcard.service /etc/systemd/system/punchcard.service
sudo systemctl daemon-reload
sudo systemctl enable --now punchcard
sudo systemctl status punchcard
journalctl -u punchcard -n 100 --no-pager
```

**生产注意**：关闭 `PUNCHCARD_RELOAD`，不要启动多个执行相同任务的调度器进程。尽量不用 root 运行 Chromium；`PUNCHCARD_CHROME_NO_SANDBOX=1` 仅作为特殊环境的应急配置，会降低安全隔离。

## 环境变量

| 名称 | 默认值 | 用途 |
| --- | --- | --- |
| `PUNCHCARD_HOST` | `127.0.0.1` | 服务监听地址 |
| `PUNCHCARD_PORT` | `8000` | 服务监听端口 |
| `PUNCHCARD_TZ` | `Asia/Shanghai` | 定时任务时区 |
| `PUNCHCARD_DATA_DIR` | `backend/data` | 数据目录（数据库、密钥、插件）。主要用于把测试/临时实例隔离到别处 |
| `PUNCHCARD_DATABASE_URL` | `sqlite:///data/punchcard.db` | 数据库连接串 |
| `PUNCHCARD_SECRET_KEY` | 未提供时使用本地密钥文件 | Fernet 主密钥，必须和已有加密凭证匹配 |
| `PUNCHCARD_CATCH_UP_MINUTES` | `360` | 错过计划时间后的补执行窗口（分钟），超出只记录跳过 |
| `PUNCHCARD_RUN_LEASE_SECONDS` | `900` | 单次执行的锁租约；超时视为执行者已崩溃，可被接管 |
| `PUNCHCARD_MAX_CONCURRENT_RUNS` | `2` | 同时执行的外部任务上限（浏览器/HTTP 都是资源密集型） |
| `PUNCHCARD_RELOAD` | 关闭 | 开发热重载；生产严禁启用 |
| `PUNCHCARD_CHROME_NO_SANDBOX` | 关闭 | 特殊 root 环境的 Chromium 配置，有安全风险 |
| `PUNCHCARD_TRUSTED_PROXY` | 关闭 | 仅可信反向代理环境中使用 |
| `PUNCHCARD_TRUSTED_PROXY_IPS` | 空（默认只信任回环地址） | 信任 `X-Forwarded-For` 的直连反向代理 IP，多个 IP 用英文逗号分隔 |
| `PUNCHCARD_COOKIE_SECURE` | 关闭 | 配置 Cookie 安全标记，HTTPS 部署建议开启 |
| `PUNCHCARD_DEBUG_LOGIN` | 关闭 | 登录调试输出；生产保持关闭 |

实际默认值、HTTPS 自动行为及受支持配置以 `backend/app/core/config.py` 等代码为准。

### 备份和恢复

- `backend/data/punchcard.db` 与其**对应的加密主密钥**必须一并保管。默认密钥文件位于 `backend/data/secret.key`；如果密钥通过 `PUNCHCARD_SECRET_KEY` 提供，需单独安全备份其值。
- 如果直接复制 SQLite 文件，建议先停服务；在线备份必须采用 SQLite 一致性备份机制，不能忽略 WAL 数据。
- **不要因解密失败而删除或重新生成 `secret.key`**，这可能导致现有凭证无法恢复。
- `backend/data/`、真实 Cookie、Token、数据库和调试文件均应视为敏感数据，不能公开提交到 Git 仓库。若曾将这些文件打包或分享，应确认分享范围并视情况轮换已暴露的凭证。
- 登录调试截图与 HTML 默认不再落盘；仅在显式设置 `PUNCHCARD_DEBUG_LOGIN=1` 时生成。诊断文件可能包含二维码、手机号或验证信息，使用完应妥善清理。

## 编写平台插件

在 `backend/data/plugins/` 下建立目录（例如 `example/`），并创建 `plugin.py`：

```python
from app.plugins.base import BasePlugin, CheckinResult, FieldSpec


class ExamplePlugin(BasePlugin):
    platform = "example"          # 稳定唯一标识，存库用；不要因展示名变化而修改
    name = "示例平台"
    description = "一句话说明这个平台做什么"
    accent_color = "#3b5bdb"      # 可选：界面强调色，留空则按标识自动生成

    credential_fields = [
        FieldSpec(key="token", label="访问令牌", type="textarea", sensitive=True),
    ]
    # 可选：非敏感的平台配置，前端会按 type 渲染控件并随账户保存
    config_fields = [
        FieldSpec(
            key="mode",
            label="执行模式",
            type="select",
            required=False,
            sensitive=False,
            default="default",
            options=[{"label": "默认", "value": "default"}],
        ),
    ]
    login_supported = False
    friends_supported = False
    default_schedule_time = "08:00"

    def checkin(self, credentials: dict, extra: dict) -> CheckinResult:
        # 这里只展示接口，不包含真实平台请求。
        # credentials 是解密后的凭证，extra 是账户的配置（含 config_fields 的值）。
        return CheckinResult(success=False, message="尚未实现")


plugin = ExamplePlugin()
```

支持的字段类型：凭证用 `text` / `password` / `textarea` / `number`；配置额外支持
`switch` / `select` / `multiselect`（后两者需声明 `options`）。**配置字段以明文存进
`extra_config`，不允许声明 `sensitive=True`**——密码、Cookie、令牌等秘密必须放在
`credential_fields`。字段元信息会被序列化给前端，所以类型与默认值必须可 JSON 序列化。

放入目录后会在下次扫描时被发现：可在后台「平台」页点「重新扫描」，或重启后端服务。
新增普通平台不需要修改 API 路由、调度器、账户模型或前端页面。

**插件安全提示**：插件中的 Python 代码会以与后端进程相同的权限执行。请只部署来源可信、内容经过检查的插件。系统不提供网页上传安装插件的能力，安装必须由具备服务器文件权限的管理员完成。

**停用 / 移走 / 加载失败时**：

- **停用**平台后不再启动新的自动任务，其他平台不受影响；账户、凭证与历史记录保留。
- **移走插件目录**后系统仍能启动，相关账户标记为「插件缺失」，手动执行与自动调度都会
  被拒绝（fail closed），但账户数据不会被删除；「平台」页会列出这些残留平台及其账户数。
- **插件文件损坏**导致加载失败时，该平台标记为「加载失败」并同样停止执行；其他插件继续
  工作。已加载插件的启停记录不会被清除。
- 恢复方式相同：把兼容插件放回目录后点「重新扫描」，对应账户会自动恢复可执行状态。


## 项目目录

```text
backend/
  app/
    api/             REST 接口
    core/            配置、认证、加密、数据库、调度、后台任务
    models/          SQLAlchemy ORM 模型
    schemas/         Pydantic 数据契约
    plugins/         插件协议与注册表
    services/        凭证解密与登录会话等可复用服务
  data/
    plugins/         平台插件（放入目录后重新扫描生效）
    punchcard.db     SQLite 数据库（运行时生成）
    secret.key       Fernet 主密钥（运行时生成）
  tests/             隔离环境下的 pytest 回归测试
  pytest.ini         pytest 配置
  requirements.txt   运行时依赖
  requirements-dev.txt 开发/测试依赖
  run.py             后端启动入口
frontend/
  src/               前端源码（Vue 3 + TypeScript）
  dist/              构建产物
  package.json       前端依赖与脚本
deploy/
  punchcard.service  systemd 模板
AGENTS.md            AI 编程规则
README.md            用户使用和部署说明
```

## 验证与排障

- **前端检查**：在 `frontend/` 运行 `npm run typecheck` 与 `npm run build`，再打开页面确认交互是否可用。
- **后端测试**：在 `backend/` 安装开发依赖后运行：

  ```bash
  .venv/bin/python -m pip install -r requirements-dev.txt   # Windows: .\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
  .venv/bin/python -m pytest
  ```

  测试会自动把数据目录、SQLite 数据库、Fernet 密钥和插件目录切换到仓库内的临时目录
  （`backend/.pytest-tmp/`），用例启动前会校验路径，绝不会写入真实的 `backend/data`。
- **浏览器启动失败**：确认已运行 `playwright install chromium`；Linux 还需检查系统依赖。
- **重复执行任务**：确认没有启用热重载或运行多个调度器进程；同一账户的执行由进程内锁与数据库租约双重保护。
- **凭证无法解密**：检查数据库是否与原密钥匹配，不要覆盖旧密钥。此时账户页会显示「无法解密」，修改凭证会被拒绝，需显式选择整体覆盖。
- **插件加载失败**：检查插件目录、入口文件、Python 依赖和后端日志；后台「平台」页会给出失败原因。


## AI 开发

使用 AI 编程助手修改项目时，先读取仓库根目录的 [AGENTS.md](AGENTS.md)。它定义了安全边界、插件架构、任务执行方式和验收要求；README 不应重复这些开发约束。

## License

MIT（以仓库实际许可证文件为准）。
