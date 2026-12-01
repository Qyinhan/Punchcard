"""B 站主站每日经验任务：先读取今日进度，按显式配置执行并核验到账。"""

import math
import re

from app.plugins.base import CheckinResult, FieldSpec

from .http_client import BiliClient, BiliError

DAILY_FIELDS = [
    FieldSpec("watch_enabled", "每日观看视频", type="switch", required=False,
              sensitive=False, default=False, hint="实际打开公开视频播放，并核验每日任务。"),
    FieldSpec("share_enabled", "每日站内分享任务", type="switch", required=False,
              sensitive=False, default=False, hint="仅调用站内分享任务接口，不发送给第三方。"),
    FieldSpec("coin_count", "每日投币数量", type="number", required=False, sensitive=False,
              default=0, hint="0 为关闭；每日目标为 0–5 个硬币，计入今日已完成数量。"),
    FieldSpec("target_strategy", "视频来源", type="select", required=False, sensitive=False,
              default="followings", options=[
                  {"label": "我的关注", "value": "followings"},
                  {"label": "热门视频", "value": "popular"},
                  {"label": "指定 UP 主 UID", "value": "uids"},
                  {"label": "指定视频 BV 号", "value": "bvs"},
              ]),
    FieldSpec("target_uids", "指定 UP 主 UID", type="textarea", required=False,
              sensitive=False, default="", hint="用逗号、空格或换行分隔，最多 20 个。"),
    FieldSpec("target_bvs", "指定视频 BV 号", type="textarea", required=False,
              sensitive=False, default="", hint="用逗号、空格或换行分隔，最多 20 个。"),
]
_UID = re.compile(r"[1-9][0-9]{0,18}")
_BV = re.compile(r"BV[0-9A-Za-z]{10}")
_MAX_FOLLOWING_PAGES = 10
_MAX_CANDIDATES = 20


def _uid(value) -> str:
    value = str(value) if type(value) in {int, str} else ""
    return value if _UID.fullmatch(value) and int(value) < 2**63 else ""


def _integer(value, low=0, high=2**63 - 1):
    if type(value) is int and low <= value <= high:
        return value
    return None


def _number(value):
    if type(value) in {float, int} and 0 <= value <= 2**53 and math.isfinite(value):
        return value
    return None


def _tokens(value, label, validator):
    if isinstance(value, str) and len(value) <= 4096:
        values = re.split(r"[\s,，]+", value.strip()) if value.strip() else []
    elif isinstance(value, list):
        values = value
    else:
        raise ValueError(f"{label}格式无效")
    if len(values) > 20:
        raise ValueError(f"{label}最多允许20项")
    out = []
    for item in values:
        normalized = validator(item)
        if not normalized:
            raise ValueError(f"{label}格式无效")
        if normalized not in out:
            out.append(normalized)
    return ",".join(out)


def validate_daily_config(config: dict) -> dict:
    """规范化任务配置；明确指定目标时不允许空目标或回落到其他来源。"""
    result = {field.key: config.get(field.key, field.default) for field in DAILY_FIELDS}
    for key in ("watch_enabled", "share_enabled"):
        value = result[key]
        if type(value) is not bool:
            raise ValueError("观看和分享须为开关值")
    if _integer(result["coin_count"], 0, 5) is None:
        raise ValueError("每日投币数量必须是0至5的整数")
    if result["target_strategy"] not in ("followings", "popular", "uids", "bvs"):
        raise ValueError("视频来源无效")
    result["target_uids"] = _tokens(result["target_uids"], "UID", _uid)
    result["target_bvs"] = _tokens(
        result["target_bvs"], "BV号",
        lambda item: item if isinstance(item, str) and _BV.fullmatch(item) else "",
    )
    if result["watch_enabled"] or result["share_enabled"] or result["coin_count"]:
        strategy = result["target_strategy"]
        if strategy in {"uids", "bvs"} and not result["target_" + strategy]:
            raise ValueError("指定来源须填写至少一个目标")
    return result


def _flag(data: dict, *keys):
    # 兼容历史字段名；缺失或冲突不能假定任务未完成。
    values = []
    for key in keys:
        value = data.get(key)
        if type(value) is bool or type(value) is int and value in (0, 1):
            values.append(bool(value))
    return values[0] if values and all(value == values[0] for value in values) else None


def _progress(client: BiliClient) -> dict:
    rewards = client.get_json("/x/member/web/exp/reward")
    if not isinstance(rewards, dict):
        raise BiliError("每日任务状态返回格式异常")
    raw_exp = client.get_json("/x/web-interface/coin/today/exp")
    exp = _integer(raw_exp, 0, 50)
    if exp is None or exp % 10:
        exp = None
    return {
        "login": _flag(rewards, "login"),
        "watch": _flag(rewards, "watch", "watch_av"),
        "share": _flag(rewards, "share", "share_av"),
        "coin_exp": exp,
        "coin_count": exp // 10 if exp is not None else None,
    }


def query_daily_status(credentials: dict, *, client=None, nav=None) -> dict:
    """读取当前会话身份和今日任务进度；缺失字段保持未知。"""
    if client is None:
        with BiliClient(credentials) as session:
            return query_daily_status(credentials, client=session)
    nav = client.nav() if nav is None else nav
    result = _progress(client)
    result["uid"] = _uid(nav.get("mid"))
    result["coin_balance"] = _number(nav.get("money"))
    values = [result[k] for k in ("login", "watch", "share")]
    result["daily_exp"] = (
        sum((5 if values[0] else 0, 5 if values[1] else 0, 5 if values[2] else 0,
             result["coin_exp"]))
        if all(v is not None for v in values) and result["coin_exp"] is not None
        else None
    )
    return result


def _following_list(client: BiliClient, uid: str) -> dict:
    if not uid:
        raise BiliError("未确认当前账号 UID")
    found = {}
    total = None
    for page in range(1, _MAX_FOLLOWING_PAGES + 1):
        data = client.get_json(
            "/x/relation/followings",
            params={"vmid": uid, "pn": page, "ps": 50},
        )
        if not isinstance(data, dict):
            raise BiliError("关注列表返回格式异常")
        total = _integer(data.get("total"))
        items = data.get("list")
        if items is None and total == 0:
            items = []
        if not isinstance(items, list):
            raise BiliError("关注列表返回格式异常")
        if len(items) > 50:
            raise BiliError("关注列表超过分页上限")
        before = len(found)
        for item in items:
            if not isinstance(item, dict):
                continue
            mid = _uid(item.get("mid"))
            if not mid or mid in found:
                continue
            name = item.get("uname")
            avatar = item.get("face")
            found[mid] = {
                "uid": mid,
                "name": name[:120] if isinstance(name, str) else mid,
                "avatar": avatar if isinstance(avatar, str) and len(avatar) <= 500
                and re.fullmatch(r"https://[a-zA-Z0-9.-]+\.hdslb\.com/[^\s]+", avatar)
                else None,
            }
        if not items or len(items) < 50 or len(found) == before or (
            total is not None and len(found) >= total
        ):
            break
    return {
        "followings": list(found.values()),
        "total": total,
        "truncated": (total is not None and total > len(found)) or
                     (total is None and len(items) == 50),
    }


def get_followings(credentials: dict) -> dict:
    """只读取已登录账号自己的关注，禁止客户端指定其他账号。"""
    with BiliClient(credentials) as client:
        return _following_list(client, _uid(client.nav().get("mid")))


def list_followings(credentials: dict) -> list[dict]:
    return get_followings(credentials)["followings"]


def _candidates(client, config, own_uid):
    strategy = config["target_strategy"]
    if strategy == "bvs":
        for bv in config["target_bvs"].split(","):
            yield bv, None
        return
    if strategy == "popular":
        data = client.get_json("/x/web-interface/popular", params={"pn": 1, "ps": 20})
        if not isinstance(data, dict) or not isinstance(data.get("list"), list):
            raise BiliError("热门视频列表返回格式异常")
        for item in data["list"][:_MAX_CANDIDATES]:
            if isinstance(item, dict):
                yield item.get("bvid"), None
        return
    if strategy == "followings":
        uids = [item["uid"] for item in
                _following_list(client, own_uid)["followings"][:_MAX_CANDIDATES]]
    else:
        uids = config["target_uids"].split(",")
    # 使用 nav 的公开 WBI 签名参数，不生成设备指纹或额外身份；风控直接停止。
    for uid in uids:
        data = client.get_wbi_json(
            "/x/space/wbi/arc/search", params={"mid": uid, "pn": 1, "ps": 5}
        )
        entries = data.get("list") if isinstance(data, dict) else None
        videos = entries.get("vlist") if isinstance(entries, dict) else None
        if not isinstance(videos, list):
            raise BiliError("UP 主视频列表返回格式异常")
        for item in videos[:5]:
            if isinstance(item, dict):
                yield item.get("bvid"), uid


def _videos(client, config, own_uid):
    seen = set()
    for bvid, expected_owner in _candidates(client, config, own_uid):
        if not isinstance(bvid, str) or not _BV.fullmatch(bvid) or bvid in seen:
            continue
        if len(seen) >= _MAX_CANDIDATES:
            break
        seen.add(bvid)
        data = client.get_json("/x/web-interface/view", params={"bvid": bvid})
        if not isinstance(data, dict) or data.get("bvid") != bvid:
            continue
        owner = data.get("owner")
        uid = _uid(owner.get("mid")) if isinstance(owner, dict) else ""
        aid = _integer(data.get("aid"), 1)
        if not aid or not uid or (expected_owner is not None and uid != expected_owner):
            continue
        rights = data.get("rights")
        if (isinstance(rights, dict) and
                any(rights.get(k) for k in ("pay", "ugc_pay", "is_cooperation_pay"))):
            continue
        yield {"bvid": bvid, "aid": aid, "uid": uid}


def _result(outcomes):
    statuses = {item["status"] for item in outcomes}
    status = ("unknown" if "unknown" in statuses else
              "partial" if {"success", "failed"} <= statuses else
              "failed" if "failed" in statuses else "success")
    counts = {key: sum(t["status"] == key for t in outcomes)
              for key in ("success", "failed", "unknown")}
    message = "每日任务：成功 {success} 项，失败 {failed} 项，未知 {unknown} 项".format(**counts)
    return CheckinResult(
        status == "success", message, status=status, extra={"targets": outcomes}
    )


def run_daily(credentials: dict, extra: dict) -> CheckinResult:
    """执行已启用的每日任务；写入后未确认到账时停止，避免自动重复。"""
    try:
        config = validate_daily_config(extra)
    except ValueError as exc:
        return CheckinResult(False, str(exc), status="failed")

    tasks = ["每日登录"]
    if config["watch_enabled"]:
        tasks.append("观看视频")
    if config["share_enabled"]:
        tasks.append("站内分享")
    if config["coin_count"]:
        tasks.append("每日投币")
    outcomes = []

    def record(task, status, detail):
        outcomes.append({"target": task, "status": status, "detail": detail})

    def finish():
        done = {item["target"] for item in outcomes}
        for task in tasks:
            if task not in done:
                record(task, "failed", "此前步骤未确认，未执行本任务")
        return _result(outcomes)

    task = tasks[0]
    pending_mutation = False
    confirmed = 0
    try:
        with BiliClient(credentials) as client:
            nav = client.nav()
            # nav 可能已记录每日登录；进度查询失败时不得声称奖励到账。
            pending_mutation = True
            progress = _progress(client)
            pending_mutation = False
            if progress["login"] is not True:
                record(task, "unknown", "登录正常，但尚未确认每日登录奖励")
                return finish()
            record(task, "success", "已核验今日登录奖励状态")
            own_uid = _uid(nav.get("mid"))
            video_iter = iter(_videos(client, config, own_uid))
            video = None

            def get_video():
                nonlocal video
                if video is None:
                    video = next(video_iter, None)
                if video is None:
                    raise BiliError("指定来源没有可用公开视频")
                return video

            for key, label in (("watch", "观看视频"), ("share", "站内分享")):
                if not config[key + "_enabled"]:
                    continue
                task = label
                if progress[key] is True:
                    record(task, "success", "今日已完成")
                    continue
                if progress[key] is None:
                    record(task, "unknown", "无法读取今日完成状态，未执行")
                    return finish()
                selected = get_video()
                if key == "watch":
                    from .watch import play_video
                    # 真正播放；不伪造心跳、历史或观看进度。
                    try:
                        play_video(credentials, selected["bvid"], deadline=client.deadline)
                    except BiliError as exc:
                        if not exc.unknown or exc.blocked:
                            raise
                        # 页面已打开，浏览器失败也可能已记录观看；仅查询一次状态。
                        pending_mutation = True
                        progress = _progress(client)
                        pending_mutation = False
                        if progress["watch"] is not True:
                            record(task, "unknown", str(exc))
                            return finish()
                        record(task, "success", f"{selected['bvid']} 已核验今日奖励")
                        continue
                else:
                    client.post_json("/x/web-interface/share/add", data={"aid": selected["aid"]})
                pending_mutation = True
                progress = _progress(client)
                pending_mutation = False
                if progress[key] is not True:
                    record(task, "unknown", f"{selected['bvid']} 已操作，未确认今日奖励")
                    return finish()
                record(task, "success", f"{selected['bvid']} 已核验今日奖励")

            target = config["coin_count"]
            if not target:
                return finish()
            task = "每日投币"
            if progress["coin_count"] is None:
                record(task, "unknown", "今日投币经验未知，未执行")
                return finish()
            if progress["coin_count"] >= target:
                record(task, "success", "今日投币目标已完成")
                return finish()
            balance = _number(nav.get("money"))
            if balance is None or not own_uid:
                record(task, "failed", "无法确认当前余额或账号 UID，未执行")
                return finish()
            candidates = iter(_videos(client, config, own_uid)) if video is None else (
                item for item in _with_first(video, video_iter)
            )
            selected = None
            slots = 0
            while progress["coin_count"] < target:
                if balance < 1:
                    break
                if slots == 0:
                    selected = next(candidates, None)
                    if selected is None:
                        break
                    if selected["uid"] == own_uid:
                        continue
                    slots = 2
                baseline = progress["coin_exp"]
                try:
                    client.post_json("/x/web-interface/coin/add", data={
                        "aid": selected["aid"], "multiply": 1, "select_like": 0,
                    })
                except BiliError as exc:
                    if exc.code == 34005 and not exc.unknown and not exc.blocked:
                        # 该视频已达可投上限；明确拒绝才可换同来源的下一目标。
                        slots = 0
                        continue
                    if exc.code == -104 and not exc.unknown:
                        break
                    raise
                pending_mutation = True
                progress = _progress(client)
                pending_mutation = False
                if progress["coin_exp"] is None or progress["coin_exp"] < baseline + 10:
                    record(task, "unknown", f"本次确认 {confirmed} 个；{selected['bvid']} 新投币未核验")
                    return finish()
                confirmed += 1
                slots -= 1
                balance -= 1
            if progress["coin_count"] >= target:
                record(task, "success", f"今日目标已达到，本次确认投币 {confirmed} 个")
            else:
                # 已发生部分支出时由登录成功 + 投币失败形成 partial，禁止同日重试。
                record(task, "failed", f"余额不足或无可投视频，本次确认投币 {confirmed} 个")
    except BiliError as exc:
        detail = str(exc)
        if task == "每日投币":
            detail = f"本次确认投币 {confirmed} 个；{detail}"
        record(task, "unknown" if exc.unknown or pending_mutation else "failed", detail)
    return finish()


def _with_first(first, rest):
    yield first
    yield from rest
