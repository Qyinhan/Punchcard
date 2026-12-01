#!/usr/bin/env python3
"""Local readiness probe; intentionally never changes or restarts the service."""

import json
import os
import sys
import urllib.request

port = os.getenv("PUNCHCARD_PORT", "8000")
url = os.getenv("PUNCHCARD_HEALTH_URL", f"http://127.0.0.1:{port}/api/health")

try:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=5) as response:
        payload = json.loads(response.read(4096))
        if response.status != 200 or payload.get("status") != "ok" or payload.get("app") != "PunchCard":
            raise OSError
except Exception as exc:
    print(f"PunchCard 本地健康检查失败：{type(exc).__name__}；请检查服务日志。", file=sys.stderr)
    raise SystemExit(1)
