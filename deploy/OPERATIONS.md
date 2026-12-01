# Linux 维护

以下以 root 在 Bash 中执行，按默认 `/opt/punchcard` 路径。新装见 [DEPLOY.md](DEPLOY.md)。已有自定义 `PUNCHCARD_DATA_DIR`、`PUNCHCARD_DATABASE_URL`（绝对路径的 SQLite URL）、`PUNCHCARD_SECRET_KEY` 时，维护工具需使用同一配置，并调整 systemd 的可写/只读路径。原监听地址和端口保持不变。

## 工具与在线备份

`SRC` 是解包后的新版目录，先安装维护工具；原虚拟环境及其上级程序目录需由 root 管理。备份无需停止服务。

```sh
SRC=/path/to/PunchCard
ROOT=/opt/punchcard
PY="$ROOT/backend/.venv/bin/python"
chown root:punchcard "$ROOT" "$ROOT/backend"
chmod 750 "$ROOT" "$ROOT/backend"
chown -R root:punchcard "$ROOT/backend/.venv"
chmod -R g+rX,go-w "$ROOT/backend/.venv"
install -d -o root -g root -m 755 "$ROOT/deploy"
install -d -o root -g root -m 700 /var/backups/punchcard
install -m 755 "$SRC/deploy/"{backup,release,healthcheck}.py "$ROOT/deploy/"
install -m 644 "$SRC/deploy/bundled-baseline.json" "$ROOT/deploy/"
"$PY" "$ROOT/deploy/backup.py" create
# 将路径替换为上一步输出的快照
SNAP=/var/backups/punchcard/punchcard-YYYYMMDDTHHMMSSZ-xxxxxxxx
"$PY" "$ROOT/deploy/backup.py" verify "$SNAP"
```

快照含 SQLite 一致性副本（含已提交 WAL）、对应的 `secret.key`、全部插件、SHA256 清单；验证数据库和所有账户凭证。`create --retain 14` 保留最近 14 份已验证备份，默认不清理。环境未提供密钥时，`--key-file` 可指定原密钥文件。备份期间保持插件及密钥不变，并定期异盘保存。

## 升级与回退

代码与数据分离：`releases/<版本>` 内含独立 venv、前端 dist 和随附插件；`current` 指向运行版本；`backend/data` 不移动。构建产物可直接使用发布包，或在开发机的 `frontend/` 执行 `npm ci && npm run build`。

```sh
VER=2026-11-r1
"$PY" "$ROOT/deploy/release.py" prepare "$SRC" --name "$VER"
NEWPY="$ROOT/releases/$VER/backend/.venv/bin/python"
"$NEWPY" -m playwright install-deps chromium
PLAYWRIGHT_BROWSERS_PATH="$ROOT/.cache/ms-playwright" PLAYWRIGHT_SKIP_BROWSER_GC=1 \
  "$NEWPY" -m playwright install chromium
systemctl stop punchcard
"$PY" "$ROOT/deploy/release.py" activate "$VER" --update-bundled
```

`prepare` 不使用正式数据，可在服务运行时执行，支持 `--wheel-dir /path/to/wheels` 离线安装依赖。`activate` 在停服后备份、模拟 DB 迁移、更新插件并原子切换 `current`；启动新版才迁移正式数据库。`--update-bundled` 新增缺失的随附插件，只替换哈希匹配上一发行版或已知基线的插件；定制插件需手动合并。不加此选项则保留插件原状。不再使用的旧平台可先备份，再停服移出其插件目录；此操作保留原账户和历史记录。

首次切换（新版支持就绪通知，旧版不支持）：

```sh
chown punchcard:punchcard "$ROOT/backend/data"
chmod 700 "$ROOT/backend/data"
chown -R root:punchcard "$ROOT/backend/data/plugins"
chmod -R g+rX,go-w "$ROOT/backend/data/plugins"
install -d /etc/systemd/system/punchcard.service.d
install -m 644 "$SRC/deploy/punchcard-hardening.conf" /etc/systemd/system/punchcard.service.d/10-hardening.conf
install -m 644 "$SRC/deploy/punchcard-release.conf" /etc/systemd/system/punchcard.service.d/20-release.conf
systemctl daemon-reload
```

抖音升级注意：已知基线包含旧版原始插件，未定制时可用 `--update-bundled` 更新。新版保留扫码登录，故仍需 Chromium；好友同步及续火花改用 HTTP/Protobuf，不再模拟浏览器点击。目标保存为对方数字 UID，每次执行按当前登录账户解析对应的私信会话 ID、short_id 和 ticket。原昵称目标不会自动转换为 UID，请在面板重新同步好友，重选并保存目标后再恢复自动任务。新发送链路要求服务端消息 ID 和历史查询确认；实际平台尚未用真实账户验证，结果未知时不自动重发或回退旧浏览器流程。升级前建议停用抖音自动任务，确认配置和实际运行结果后再启用。

每次切换后启动并查看面板账户、插件、调度状态及扫码：

```sh
systemctl start punchcard
systemctl status punchcard
curl -fsS http://127.0.0.1:8000/api/health
```

回退到兼容当前数据库的已准备版本（先在面板禁用旧核心不支持的插件及其自动任务）：

```sh
OLDVER=2026-11-r0
systemctl stop punchcard
"$PY" "$ROOT/deploy/release.py" activate "$OLDVER" --update-bundled
systemctl start punchcard
```

首次从旧目录升级的回退还需移除 release drop-in，恢复旧 unit 的 `Type`/`WatchdogSec` 并 `systemctl daemon-reload`。数据库不支持自动降级；不兼容时使用对应快照恢复。

## 恢复快照

以下为默认数据路径示例。整个原 data 目录先另存，因此新 DB 不会混入旧 WAL/SHM；自定义路径或环境密钥按原配置同时处理。

```sh
"$PY" "$ROOT/deploy/backup.py" verify "$SNAP"
systemctl stop punchcard
D="$ROOT/backend/data"
mv "$D" "$D.before-$(date +%s)"
install -d -m 700 -o punchcard -g punchcard "$D"
install -m 600 -o punchcard -g punchcard "$SNAP/"{punchcard.db,secret.key} "$D/"
cp -a "$SNAP/plugins" "$D/"
chown -R root:punchcard "$D/plugins"
chmod -R g+rX,go-w "$D/plugins"
```

恢复匹配的代码版本，检查自定义环境密钥和外部平台已执行任务（历史回退可能造成重复执行），再启动服务并验证健康状态。其他插件运行时文件从另存目录按需恢复。

## 定时维护与排障

安装定时器（可选），每天 03:30 左右备份、每两分钟检查健康：

```sh
install -m 644 "$SRC/deploy/"punchcard-{backup,healthcheck}.{service,timer} /etc/systemd/system/
systemctl daemon-reload
systemctl start punchcard-backup.service
systemctl enable --now punchcard-backup.timer punchcard-healthcheck.timer
systemctl list-timers 'punchcard-*'
```

备份 unit 默认使用旧目录的 venv；版本化部署可将解释器改为 `current/backend/.venv/bin/python`。健康检查只记录失败，不自动重启，按实际端口设置 `PUNCHCARD_PORT` 或 `PUNCHCARD_HEALTH_URL`。

- `journalctl -u punchcard -n 200`、`journalctl -u punchcard-backup -n 50`、`journalctl -u punchcard-healthcheck -n 50` 查看日志。
- `/api/health` 检查数据库、调度和磁盘（严重不足 <128 MiB 等异常返回 503）；平台任务结果以面板日志为准。
- `df -h`、`journalctl --disk-usage` 检查空间；`PUNCHCARD_LOG_RETENTION_DAYS=0` 默认保留全部执行历史，设为正整数开启按日清理。
