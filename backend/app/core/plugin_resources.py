"""插件共用的进程级资源上限；不随插件重新扫描而重建。"""

import threading

# 登录、同步和签到共享同一 Chromium 名额，避免热重载或登录与签到并发
# 产生多个浏览器进程。只有实际关闭浏览器的线程可以归还名额。
browser_guard = threading.BoundedSemaphore(1)
