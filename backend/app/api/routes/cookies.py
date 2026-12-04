"""登录态 Cookie 的读写 API（v70）。

**为什么加这个**（用户 2026-11-22）：
    「常规设置加个配置 cookie 的，解决拿不到字幕的问题，最好方便点，
      例如能扫码导入的」。

背景：B 站匿名访问 `x/player/v2` 拿到的 `subtitles` 永远是空数组 ——
字幕（含 UP 主上传的和 AI 生成的那份）**要登录才返回**。所以之前
所有 B 站视频都走了 ASR 语音转写（A 层 md 里 `extractor: ytdlp_asr`），
用户看到的"每次都是语音转写"其实是这个原因，不是策略开关坏了。

存储：仍走 `save_secret` / `read_secret`（Windows 下 DPAPI 加密，
与 config.toml 分开）。采集 worker 的 `_read_cookie` 已经会优先读它，
所以这里只要把写入口补上，下一条采集立刻带登录态。

两条录入路径：
    · 粘贴（桌面最快，一行 Cookie 直接存）
    · **扫码登录**（v70 第二版，参考 video-to-note 的做法）：
      起一个独立 profile 的浏览器窗口 → 里面就是平台登录页（带二维码）→
      用户手机扫 → CDP 直接取回 cookie。**用户不用复制任何东西。**
      实现见 `app/services/login_service.py`。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

router = APIRouter(prefix="/api/settings/cookies", tags=["settings"])

# 支持配置登录态的平台（与 workers/pipeline._read_cookie 分支一致）
#
# 显式标注 dict[str, dict[str, Any]]：否则 mypy 会把嵌套的元组/字符串
# 推断成 Sequence[str]，`meta["secret"]` 就变成 Sequence 而不是 str，
# 传给 read_secret/save_secret 全是类型错误。
PLATFORMS: dict[str, dict[str, Any]] = {
    "bilibili": {
        "label": "B 站",
        "secret": "bilibili_cookie",
        "hint": "登录 bilibili.com → F12 → Network → 任意请求 → 复制 Request Headers 里的 Cookie 整行",
        "must": ("SESSDATA",),
        "optional": ("bili_jct", "DedeUserID", "buvid3"),
    },
    "douyin": {
        "label": "抖音",
        "secret": "douyin_cookie",
        "hint": "登录 douyin.com → F12 → Network → 复制 Cookie 整行（需含 sessionid）",
        "must": ("sessionid",),
        "optional": ("ttwid", "odin_tt", "msToken"),
    },
    "kuaishou": {
        "label": "快手",
        "secret": "kuaishou_cookie",
        "hint": "登录 kuaishou.com → F12 → Network → 复制 Cookie 整行（需含 kuaishou.web.cp.api_st）",
        "must": ("kuaishou.web.cp.api_st",),
        "optional": ("did", "kuaishou.web.cp.api_ph"),
    },
    "xiaohongshu": {
        "label": "小红书",
        "secret": "xiaohongshu_cookie",
        "hint": "登录 xiaohongshu.com → F12 → Network → 复制 Cookie 整行（需含 web_session）",
        "must": ("web_session",),
        "optional": ("a1", "webId", "gid"),
    },
}


class CookieIn(BaseModel):
    platform: str
    cookie: str = ""


class ScanStartIn(BaseModel):
    platform: str
    # True = 换账号：连浏览器 profile 一起清掉，强制重扫
    force: bool = False


def _meta(platform: str) -> dict[str, Any]:
    meta = PLATFORMS.get(platform)
    if meta is None:
        raise HTTPException(status_code=400, detail=f"不支持配置 {platform} 的登录态")
    return meta


def _mask(value: str) -> str:
    """脱敏展示：只留前后各 4 字符，中间打点。

    界面要能确认"存进去了"，但绝不能把完整 Cookie 显示在屏幕上
    （截图/投屏/旁边有人时就泄露了）。
    """
    v = (value or "").strip()
    if not v:
        return ""
    if len(v) <= 12:
        return "•" * len(v)
    return f"{v[:4]}…{v[-4:]}（{len(v)} 字符）"


def _check(value: str, meta: dict[str, Any]) -> tuple[bool, str]:
    """粗校验：必须含关键字段，否则这个 Cookie 对抓取毫无用处。"""
    v = value or ""
    if not v.strip():
        return False, "Cookie 是空的"
    if "\n" in v.strip() and "=" not in v.split("\n")[0]:
        return False, "看起来不是 Cookie（换行太多，请只复制 Cookie 那一行）"
    missing = [k for k in meta["must"] if k not in v]
    if missing:
        return False, (
            f"缺少关键字段 {', '.join(missing)} —— "
            "这条 Cookie 大概率是未登录状态，粘上去也拿不到字幕"
        )
    return True, ""


# ---------------------------------------------------------------- 接口
async def _probe_bilibili(raw: str) -> bool | None:
    """B站 cookie 是否仍有效（v70z）。

    `configured` 只看"字符串非空"是不够的 —— 用户 2026-11-24 报
    「登陆了也没用」：实测他的 SESSDATA 时间上没过期（2027-05-08），
    但 B站服务端返回 `code=-101 账号未登录`（说明在别处退出过，
    cookie 被作废）。界面照样显示「已配置」，用户完全不知道已经失效。

    这里真打一次 nav 接口问"我还登录着吗"。返回：
      · True  = 有效
      · False = 明确失效
      · None  = 探测不了（网络不通/平台没实现），此时不要吓用户
    """
    try:
        import httpx

        async with httpx.AsyncClient(timeout=8) as cli:
            r = await cli.get(
                "https://api.bilibili.com/x/web-interface/nav",
                headers={"Cookie": raw, "User-Agent": "Mozilla/5.0"},
            )
            if r.status_code != 200:
                return None
            d = r.json()
            return bool((d.get("data") or {}).get("isLogin"))
    except Exception:  # noqa: BLE001 - 探测失败不该影响列表
        return None


@router.get("")
async def list_cookies() -> dict[str, Any]:
    """各平台登录态状态（**只回脱敏后的摘要**，不回原文）。"""
    from app.core.config import read_secret

    out = []
    for key, meta in PLATFORMS.items():
        raw = ""
        try:
            raw = read_secret(meta["secret"]) or ""
        except Exception:  # noqa: BLE001 - 读不到就当没配
            raw = ""
        configured = bool(raw.strip())
        # v70z：对支持的平台真探一次有效性（只探 bilibili，其他平台
        # 要么需要签名要么会风控，探测反而制造误报）。
        valid: bool | None = None
        if configured and key == "bilibili":
            valid = await _probe_bilibili(raw)
        out.append(
            {
                "platform": key,
                "label": meta["label"],
                "hint": meta["hint"],
                "configured": configured,
                # valid: True 有效 / False 已失效 / None 没探测或探测不了
                "valid": valid,
                "preview": _mask(raw),
                "chars": len(raw.strip()),
            }
        )
    return {"ok": True, "items": out}


@router.put("")
async def save_cookie(req: CookieIn) -> dict[str, Any]:
    """保存某个平台的登录态。空字符串 = 清除。"""
    from app.core.config import save_secret

    meta = _meta(req.platform)
    value = (req.cookie or "").strip()
    if not value:
        save_secret(meta["secret"], "")
        return {"ok": True, "configured": False, "preview": "", "warning": ""}

    ok, warning = _check(value, meta)
    # 校验不过**也允许保存**，但要把原因带回去：用户的 Cookie 有各自的
    # 字段组合（B 站海外版、企业号等），硬拦会让人没法用。
    save_secret(meta["secret"], value)
    return {
        "ok": True,
        "configured": True,
        "preview": _mask(value),
        "warning": "" if ok else warning,
    }


@router.delete("/{platform}")
async def clear_cookie(platform: str) -> dict[str, Any]:
    from app.core.config import save_secret

    meta = _meta(platform)
    save_secret(meta["secret"], "")
    return {"ok": True, "configured": False}


# ---------------------------------------------------------------- 扫码登录
#
# **v70 第二版（用户指定参考 video-to-note 的源码）**
#
# 第一版是「后端画一张二维码 → 手机扫码 → 手机上粘 Cookie」，用户指出应参考
# `video-to-note-1.4.8/backend/bili_login.py`。读过之后改成更好的路：
#
#   起一个**独立 profile 的浏览器窗口** → 窗口里就是平台登录页（带二维码）→
#   用户手机扫一下 → 程序通过 CDP 的 `Storage.getCookies` **直接取回明文 Cookie**
#
# 全程不用复制粘贴任何东西 —— 这才叫"扫个码就配好了"。
#
# 为什么不能读日常浏览器的 cookie：文件被浏览器独占锁住，且 Chrome 127+ 起
# cookie 是 app-bound 加密，脱离浏览器进程解不开。所以只能"自己起一个、
# 自己去问它要"。实现与全部踩坑记录见 `app/services/login_service.py`。


@router.post("/scan/start")
async def scan_start(req: ScanStartIn) -> dict[str, Any]:
    """打开扫码登录窗口（独立浏览器）。"""
    from app.services.login_service import get_login_manager

    _meta(req.platform)
    return await get_login_manager().start(req.platform, force=req.force)


@router.get("/scan/status")
async def scan_status() -> dict[str, Any]:
    """轮询扫码结果（前端每 1.5 秒问一次）。

    拿到 cookie 后后端已经**顺手存进 secrets.json**，所以前端看到
    `state == "ready"` 直接刷新列表即可，不需要再调保存接口。
    """
    from app.services.login_service import get_login_manager

    return await get_login_manager().status()


@router.post("/scan/cancel")
async def scan_cancel() -> dict[str, Any]:
    """取消扫码（关掉浏览器窗口）。"""
    from app.services.login_service import get_login_manager

    return await get_login_manager().cancel()
