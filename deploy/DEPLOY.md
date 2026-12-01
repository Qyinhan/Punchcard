# Linux 部署

历史环境（2026-11-10）：Debian 13、Python 3.13.5、4 vCPU、3.9 GB 内存、40 GB 磁盘。服务名 `punchcard`，运行用户 `punchcard`，安装于 `/opt/punchcard`，原监听 `0.0.0.0:8000`。以下为本版安装流程，未在实际服务器执行；已有服务按 [升级与维护](OPERATIONS.md) 操作。

## 新装

以 root 在 Bash 中执行，`SRC` 替换为解压后的项目目录。推荐 Python 3.12/3.13；发布包已有 `frontend/dist`，服务器无需 Node.js。

```sh
SRC=/path/to/PunchCard
ROOT=/opt/punchcard
apt update && apt install -y python3 python3-venv curl
getent passwd punchcard || useradd -r -M -U -d "$ROOT" -s /usr/sbin/nologin punchcard
umask 022
install -d "$ROOT/backend" "$ROOT/frontend" "$ROOT/.cache" "$ROOT/deploy"
cp -R "$SRC/backend/app" "$ROOT/backend/"
install -m 644 "$SRC/backend/run.py" "$SRC/backend/requirements-linux.lock" "$ROOT/backend/"
cp -R "$SRC/frontend/dist" "$ROOT/frontend/"
install -d -m 700 -o punchcard -g punchcard "$ROOT/backend/data"
cp -R "$SRC/backend/data/plugins" "$ROOT/backend/data/"
chown -R root:punchcard "$ROOT/backend/data/plugins"
chmod -R g+rX,go-w "$ROOT/backend/data/plugins"
python3 -m venv "$ROOT/backend/.venv"
PY="$ROOT/backend/.venv/bin/python"
"$PY" -m pip install --only-binary=:all: -r "$ROOT/backend/requirements-linux.lock"
"$PY" -m pip check
"$PY" -m playwright install-deps chromium
PLAYWRIGHT_BROWSERS_PATH="$ROOT/.cache/ms-playwright" "$PY" -m playwright install chromium
install -m 755 "$SRC/deploy/"{backup,release,healthcheck}.py "$ROOT/deploy/"
install -m 644 "$SRC/deploy/bundled-baseline.json" "$ROOT/deploy/"
install -m 644 "$SRC/deploy/punchcard.service" /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now punchcard
curl -fsS http://127.0.0.1:8000/api/health
```

新安装默认监听 `127.0.0.1:8000`、时区 `Asia/Shanghai`。访问面板创建管理员。配置变量见 [README](../README.md)，可通过 `/etc/punchcard/punchcard.env`（权限 600）设置；已有服务器保留原监听配置。

## 数据与服务

- `backend/data/`：数据库、主密钥、插件目录，归 `punchcard` 使用；插件代码由 root 管理。
- `.cache/ms-playwright/`：预装与锁定 Playwright 版本匹配的 Chromium，用于抖音扫码登录及 B 站观看等浏览器功能；抖音好友同步与续火花通过 HTTP/Protobuf 执行，保存数字 UID 目标，运行时解析当前登录账户对应的会话，不再依赖界面点击。
- systemd 模板采用单进程、就绪通知、180 秒看门狗、故障重启、程序只读、data 可写（插件只读）；4 GB 主机默认内存上限 3 GB。
- `systemctl status punchcard`、`journalctl -u punchcard -n 100` 查看服务；备份、升级、恢复见 [OPERATIONS.md](OPERATIONS.md)。
