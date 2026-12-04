"""B站适配器（一等公民）。

对齐 v0.5.0 §5.2：
| 平台 | 路径 | 可得内容 | 兜底 |
| B站 | bilibili-api + 用户 cookie（含 AI 字幕获取） | 标题、简介、UP 主字幕/AI 字幕、封面 |
|      | 无字幕→ASR；接口失效→yt-dlp→手动粘贴 |

实现策略（不引入 bilibili-api 第三方依赖，直接走公开 web API，降低安装摩擦）：
1. 展开 b23.tv 短链 → 拿 BV 号；
2. `view` 接口拿标题/简介/cid；
3. `player/wbi/v2` 或 `x/player/v2` 接口拿字幕列表（含 AI 字幕）；
4. 字幕 URL 拿正文；
5. 无字幕 → 交给 yt-dlp 抽音频 → ASR 管线（needs_asr=True）。
"""

from __future__ import annotations

import re
import time
from typing import Any

import httpx

from app.adapters.base import Adapter, ExtractResult, register
from app.core.http import make_client
from app.core.parser import bvid_length_hint, extract_bvid

BILI_API = "https://api.bilibili.com"
BILI_WEB = "https://www.bilibili.com"

_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
)


@register
class BilibiliAdapter(Adapter):
    name = "bilibili"
    label = "B站"
    support_level = "full"
    supports_audio = True
    supports_subtitle = True

    def __init__(self, cookie: str | None = None, timeout: int = 20) -> None:
        super().__init__(cookie=cookie, timeout=timeout)
        self._client: httpx.Client | None = None

    # -- HTTP -------------------------------------------------------------
    def _headers(self) -> dict[str, str]:
        headers = {
            "User-Agent": _UA,
            "Referer": f"{BILI_WEB}/",
            "Accept": "application/json, text/plain, */*",
        }
        if self.cookie:
            headers["Cookie"] = self.cookie
        return headers

    @property
    def client(self) -> httpx.Client:
        if self._client is None:
            self._client = make_client(
                BILI_WEB,
                timeout=self.timeout,
                headers=self._headers(),
            )
        return self._client

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None

    # -- 短链展开 ---------------------------------------------------------
    def expand(self, url: str) -> str:
        if "b23.tv" not in url:
            return url
        try:
            resp = self.client.get(url)
            final = str(resp.url)
            bvid = extract_bvid(final)
            if bvid:
                return f"{BILI_WEB}/video/{bvid}"
            return final
        except Exception:
            return url

    # -- 主流程 -----------------------------------------------------------
    def extract(self, url: str) -> ExtractResult:
        try:
            url = self.expand(url)
            bvid = extract_bvid(url)
            if not bvid:
                return ExtractResult(
                    ok=False,
                    extractor="bilibili_api",
                    error="无法从链接中解析 BV 号（链接里没有 BV 开头的那串）",
                )

            # BV 号位数不对 → 明确告诉用户「链接可能被截断」
            hint = bvid_length_hint(bvid)

            view = self._get_json(f"{BILI_API}/x/web-interface/view?bvid={bvid}")
            if not view or view.get("code") != 0:
                msg = (view or {}).get("message") or "B站 view 接口无响应"
                if hint:
                    return ExtractResult(
                        ok=False, extractor="bilibili_api", error=f"{hint}（{msg}）"
                    )
                return ExtractResult(
                    ok=False, extractor="bilibili_api", error=f"{msg}（可能需要 cookie）"
                )

            data = view.get("data") or {}
            title = str(data.get("title") or "").strip()
            desc = str(data.get("desc") or "").strip()
            cid = data.get("cid")
            owner = (data.get("owner") or {}).get("name") or ""
            duration = int(data.get("duration") or 0)

            subtitle_text = ""
            subtitle_type = ""
            if cid:
                subtitle_text, subtitle_type = self._fetch_subtitle(bvid, cid)
                # v71o（2026-11-30）：字幕明显偏少时**重试一次**。
                #
                # ## 实测到的现象
                #
                # 同一个视频（BV1WViiyqEAQ）在多次采集中，字幕接口分别返回：
                #     0 / 98 / 374 / 377 / 2592 / 3813  字
                # 同一账号、同一 Cookie、同一视频，差一个数量级。
                # `BV1Sbx46tEJH` 出现过 35 字和 48 字。
                #
                # 377 字那次相对 12.7 分钟的视频只有 29 字/分钟（正常口播 250+），
                # 实际漏了 85% —— 但 `is_placeholder_text` 判不出来（它只挡纯占位）。
                #
                # ## 为什么只重试一次
                #
                # 字幕抓取是两次轻量 GET（player/v2 + 字幕文件），重试成本很低。
                # 但如果视频**真的**没有/只有零星字幕，重试只是白等。
                # 一次是"吸取偶发抖动"和"不折磨服务器"之间的平衡点。
                #
                # ## 什么时候判定"偏少"
                #
                # 复用 `incomplete_reason` 的同一套比例判据（字数/时长），不是
                # 拍一个绝对字数 —— 5 分钟视频 400 字正常，60 分钟视频 400 字就是残缺。
                # 拿不到时长时不判（宁可少重试一次，也不误判）。
                if subtitle_text and self._subtitle_looks_thin(subtitle_text, duration):
                    retry_text, retry_type = self._fetch_subtitle(bvid, cid)
                    if len(retry_text) > len(subtitle_text):
                        import logging as _l2

                        _l2.getLogger(__name__).warning(
                            "bilibili 字幕偏少已重试：BV %s 从 %s 字提升到 %s 字"
                            "（时长 %ss）",
                            bvid,
                            len(subtitle_text),
                            len(retry_text),
                            duration,
                        )
                        subtitle_text = retry_text
                        subtitle_type = retry_type or subtitle_type

            # v70：**区分「真没字幕」和「没登录拿不到字幕」**。
            #
            # 这是用户报「拉取字幕功能感觉有异常，或者根本没用上，每次都是
            # 语音转写」的真正原因：匿名请求 x/player/v2 时，B 站返回的
            # subtitles 恒为空数组（不管视频有没有字幕），于是这里会写
            # "本视频未提供字幕" —— 用户看到这句会以为视频真的没字幕，
            # 实际上是自己的登录态没配。
            #
            # 有 Cookie 还是空 → 真没字幕；没 Cookie 空 → 提示去配登录态。
            logged_in = bool(getattr(self, "cookie", None))

            body_parts: list[str] = []
            if owner:
                body_parts.append(f"UP主：{owner}")
            if desc:
                body_parts.append(f"简介：{desc}")
            if subtitle_text:
                body_parts.append(subtitle_text)
            elif desc and logged_in:
                body_parts.append("（本视频确实没有字幕，正文仅为简介）")
            elif desc:
                body_parts.append(
                    "（未获取到字幕：B 站要求登录态才返回字幕列表。"
                    "可在「设置 → 常规设置 → 登录态 Cookie」里配置，"
                    "或改用语音转写）"
                )

            # v70az：把"字幕取到没有、为什么"打进日志。
            #
            # 用户报「B 站字幕模块到底实现了吗，怎么都是转写」时，
            # 日志里**一条字幕相关记录都没有** —— 只能靠逐条查库、比对
            # extractor 字段才推出来"5 条全是 ASR"。这个空白让诊断多花了
            # 好几轮。现在每次提取都留一行，以后一眼就能看出原因。
            import logging as _logging

            _log = _logging.getLogger(__name__)
            _subtitle_log_level = subtitle_log_level(bool(subtitle_text), logged_in)
            # 日志级别按"这件事可不可疑"分，不是一律 info。
            #
            # ## 为什么要分级（运维实测数据）
            #
            # 同一条视频（BV1WViiYqEAQ）连续四次采集，字幕字数：
            #     12:37 → 0 字（走转写）
            #     13:03 → 377 字（用字幕）
            #     15:17 → 2592 字（用字幕）
            #     16:34 → 0 字（走转写）← 就是 item 7
            #
            # **B 站字幕接口本身在抖。** 而"取到 0 字就降级转写"这条路径
            # 会一路走到 CPU 转写；转写再撞上队列问题，最终落成
            # 「有 13 分钟正常语音（mean_volume -18.6dB）却只剩 63 字简介、
            #   状态 extract_failed」。
            #
            # 已配登录态还取 0 字 = 接口异常，必须能事后统计（WARNING 可被
            # 告警规则捞出来）；没配登录态取 0 字 = 预期行为（INFO 就够，
            # 否则每个匿名用户都会刷一堆警告）。
            _log.log(
                _subtitle_log_level,
                "bilibili 字幕：%s 字幕=%d 字 类型=%s 登录态=%s 简介=%d 字 → %s%s",
                bvid,
                len(subtitle_text),
                subtitle_type or "无",
                "已配置" if logged_in else "未配置",
                len(desc or ""),
                "用字幕" if subtitle_text else "走转写",
                # 这半句只在可疑时出现，方便直接 grep 出"降级率"
                _SUBTITLE_ANOMALY_SUFFIX
                if (not subtitle_text and logged_in)
                else "",
            )

            text = "\n\n".join(body_parts)

            if not subtitle_text:
                # 无字幕 → 走 ASR 路径（yt-dlp 抽音频）
                return ExtractResult(
                    ok=True,
                    title=title,
                    text=text,
                    extractor="bilibili_api",
                    asr=False,
                    needs_asr=True,
                    extra={
                        "bvid": bvid,
                        "cid": cid,
                        "duration": duration,
                        "owner": owner,
                        "has_subtitle": False,
                    },
                )

            return ExtractResult(
                ok=True,
                title=title,
                text=text,
                extractor="bilibili_api",
                asr=False,
                extra={
                    "bvid": bvid,
                    "cid": cid,
                    "duration": duration,
                    "owner": owner,
                    "has_subtitle": True,
                    "subtitle_type": subtitle_type,
                },
            )
        except httpx.HTTPError as exc:
            return ExtractResult(
                ok=False, extractor="bilibili_api", error=f"网络错误：{exc}"
            )
        except Exception as exc:  # noqa: BLE001
            return ExtractResult(
                ok=False, extractor="bilibili_api", error=f"抓取异常：{exc}"
            )

    # -- 字幕 -------------------------------------------------------------
    def _get_json(self, url: str, retries: int = 2) -> dict[str, Any] | None:
        for attempt in range(retries + 1):
            try:
                resp = self.client.get(url)
                if resp.status_code >= 500 and attempt < retries:
                    time.sleep(1.0 + attempt)
                    continue
                resp.raise_for_status()
                return resp.json()
            except Exception:
                if attempt < retries:
                    time.sleep(1.0 + attempt)
                    continue
                return None
        return None

    def _subtitle_looks_thin(self, text: str, duration_s: int) -> bool:
        """字幕是不是"明显偏少"，值得再抓一次（v71o）。

        ## 判据复用 `incomplete_reason`，不另立一套

        采集链路后面用 `inbox_doc.incomplete_reason()` 判断"内容是否不完整"，
        口径是 `字数 / 时长分钟 < 60`。这里如果自己拍一个绝对字数（比如
        "少于 500 字就重试"），两条判据会漂移：重试不触发，但后面又标
        "不完整"，用户看到提示却不知道为什么没自动修。

        ## 为什么重试线比提示线更宽松（60 → 120）

        `incomplete_reason` 的 60 字/分钟是"该不该提醒用户"的线，
        已经比较敏感。用它当重试线会导致：377 字 + 12.7 分钟（29 字/分钟）
        会重试，但 800 字 + 12.7 分钟（63 字/分钟）**刚好过线不重试**，
        而它其实也偏少（正常 250+）。

        所以重试用 2 倍余量（120 字/分钟）：只在"离正常差得远"时才多抓一次，
        避免每条视频都重试一遍拖慢采集。

        拿不到时长（`duration_s <= 0`）时不判 —— 宁可不重试，也不误判。
        """
        body = (text or "").strip()
        dur = int(duration_s or 0)
        if not body or dur <= 0:
            return False
        minutes = dur / 60.0
        if minutes <= 0:
            return False
        cpm = len(body) / minutes
        return cpm < 120

    def _fetch_subtitle(self, bvid: str, cid: int) -> tuple[str, str]:
        """取字幕正文。返回 (正文, 类型)。"""
        payload = self._get_json(
            f"{BILI_API}/x/player/v2?bvid={bvid}&cid={cid}"
        )
        if not payload or payload.get("code") != 0:
            return "", ""

        data = payload.get("data") or {}
        subtitle = data.get("subtitle") or {}
        subtitle_list = subtitle.get("subtitles") or []

        for item in subtitle_list:
            subtitle_url = str(item.get("subtitle_url") or "")
            if not subtitle_url:
                continue
            if subtitle_url.startswith("//"):
                subtitle_url = "https:" + subtitle_url
            lan = str(item.get("lan") or "")
            lan_doc = str(item.get("lan_doc") or "")
            body = self._download_subtitle(subtitle_url)
            if body:
                kind = "ai" if lan.startswith("ai") or "自动" in lan_doc else "up"
                return body, kind
        return "", ""

    def _download_subtitle(self, url: str) -> str:
        try:
            resp = self.client.get(url)
            resp.raise_for_status()
            payload = resp.json()
        except Exception:
            return ""

        body = payload.get("body") or []
        lines: list[str] = []
        for entry in body:
            content = str(entry.get("content") or "").strip()
            if content:
                lines.append(content)
        text = "\n".join(lines)
        # v70ba：**字幕质量校验**（用户 2026-11-27 报「原文显示的对不上」）。
        #
        # 实测三条 B 站视频（纯音乐类）的字幕，正文长这样：
        #
        #     UP主：达尔文散人
        #     简介：大道至简，悟者大成。
        #     ♪ 音乐 ♪   （重复十几次）
        #
        # B 站 AI 字幕对没有口播的视频会输出一串 `♪ 音乐 ♪`，而程序
        # **只要非空就当成有效字幕**，于是不走 ASR，三条不同视频的正文
        # 几乎一模一样。用户看到的是"原文显示的对不上"——三条内容真的都是
        # 音乐符号。
        #
        # 判据：去掉音乐符号/标点/空白后有效字数太少 → 视为没字幕，交给 ASR。
        # 宁可多转写一次，也不要给用户一份"音乐符号合集"。
        return "" if _subtitle_is_noise(text) else text


#: 字幕里无意义的填充词（B 站 AI 字幕对无口播视频会大量输出）。
_SUBTITLE_NOISE = re.compile(
    r"(♪|♫|♬|音乐|music|"
    r"字幕由.{0,12}提供|"
    r"请不吝点赞.{0,10}|"
    r"感谢观看|"
    r"^\W*$)",
    re.IGNORECASE,
)


def _subtitle_is_noise(text: str) -> bool:
    """字幕是否只是"音乐符号 + 填充词"，没有实际口播内容（v70ba）。

    ## 为什么必须有这个判断

    用户 2026-11-27 报「原文显示的对不上」：三条不同视频的正文一模一样，
    都是

        UP主：达尔文散人
        简介：大道至简，悟者大成。
        ♪ 音乐 ♪   × 13

    B 站对**没有口播**的视频（纯音乐/纯画面）也会给一份 AI 字幕，
    内容就是重复的音乐符号。程序把它当有效字幕 → 不走 ASR →
    正文等于空的，还三条撞在一起。

    ## 判据

    把音乐符号、常见填充词、标点、空白都去掉，看**剩下的有效字数**。
    低于 30 字就认为没有实际内容。

    为什么是 30：正常口播视频 1 分钟也有 150+ 字；
    纯音乐视频去掉符号后基本剩 0~10 字。中间空档很大，阈值不敏感。
    """
    if not text:
        return True
    cleaned = _SUBTITLE_NOISE.sub("", text)
    # 去掉所有标点与空白，只留下"有信息量"的字符
    meaningful = re.sub(r"[\s\W_]+", "", cleaned, flags=re.UNICODE)
    return len(meaningful) < 30


#: "已配登录态却取到 0 字" 时的日志文案后缀。
#: 抽成常量是为了测试能直接断言它（也避免两处写不一致）。
_SUBTITLE_ANOMALY_SUFFIX = "（异常：已配登录态仍取到 0 字，接口可能抖动，值得重试）"


def subtitle_log_level(has_subtitle: bool, logged_in: bool) -> int:
    """字幕降级的日志级别：按"这件事可不可疑"分，不是一律 INFO。

    ## 为什么需要分级（运维在用户真实日志里查出来的）

    同一条视频（`BV1WViiyqEAQ`）连续四次采集的字幕字数：

        12:37 → 0 字（走转写）
        13:03 → 377 字（用字幕）
        15:17 → 2592 字（用字幕）
        16:34 → 0 字（走转写）   ← 卡死 4.5 小时的 item 7

    **同一视频、同一台机器、0 → 377 → 2592 → 0。B 站字幕接口本身在抖。**

    取 0 字就降级转写，这条路会走到 CPU 转写；而所有降级都记 INFO 的话，
    "接口抖动导致的降级"和"匿名用户本来就取不到字幕"在日志里长得一模一样，
    事后**统计不出降级率**，也就没法判断这是偶发还是普遍。

    ## 判据

    · 已配登录态 + 取到 0 字 → **WARNING**（接口异常，重试一次可能就好）
    · 没配登录态 + 取到 0 字 → INFO（B 站对匿名请求恒定返回空，预期行为）
    · 取到字幕 → INFO

    没配登录态那支不能记 WARNING：每个匿名用户每条视频都会命中，
    真异常会被淹掉。
    """
    import logging

    if not has_subtitle and logged_in:
        return logging.WARNING
    return logging.INFO


def parse_cookie_file(path: str) -> str | None:
    """读取 Netscape 格式或纯文本 cookie 文件。"""
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            raw = fh.read()
    except OSError:
        return None
    if not raw.strip():
        return None

    if "\t" in raw and "SESSDATA" in raw:
        pairs: list[str] = []
        for line in raw.splitlines():
            if not line.strip() or line.startswith("#"):
                continue
            cols = line.split("\t")
            if len(cols) >= 7:
                pairs.append(f"{cols[5]}={cols[6]}")
        return "; ".join(pairs) if pairs else None

    if "SESSDATA" in raw and "=" in raw:
        return raw.strip().replace("\n", "; ")
    return None
