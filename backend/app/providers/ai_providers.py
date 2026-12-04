"""AI Provider 层。

v34：**workbuddy 链路已整体移除**（原设计 v0.5.0 §6.1 的三链之一）。

为什么删：那条链靠调用 WorkBuddy 桌面版自带的 `codebuddy` CLI（`-p` 非交互），
本想"白借"桌面端已登录的授权来省 API key。但 CLI 在 SecondBrain 进程里
**读不到桌面端的认证文件**，永远返回 `auth_required` —— 挂着只会让用户
看到一条永远失败的链。连同 `cli_locator`（420 行 CLI 定位/登录脚本）一起删。

现存两条链：
| 链路 | 配置 | 角色 |
| openai_compat（主） | 任意 OpenAI 兼容端点（现配火山方舟豆包） | 默认 |
| ollama（备） | `http://127.0.0.1:11434/v1`，本地模型 | 自动降级 |

健康检查与超时：health prompt 30s；正式调用 180s。
自动降级触发：主链连续 ≥3 次失败 / 限流 429 / 额度耗尽 → 自动切 ollama 并 toast 告知；
恢复后手动切回（避免来回抖动）。
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from typing import Any, ClassVar, Protocol

import httpx

from app.core.config import AppConfig, get_config
from app.core.http import make_client
from app.providers.local_gate import LocalGateBusy


def chat_completions_url(base: str) -> str:
    """把用户填的 base_url 归一成完整的 chat/completions 地址。

    v71ai：用户按别的软件习惯填**完整端点**
    `https://ark.cn-beijing.volces.com/api/v3/chat/completions`，
    旧代码一律再拼 `/chat/completions` → 双份路径，探活报 400
    「Access denied」，而同一个 key 在别的软件里测试成功。
    运行链和两处探活共用这一份，避免改一处漏一处。
    """
    clean = (base or "").strip().rstrip("/")
    if clean.lower().endswith("/chat/completions"):
        return clean
    return f"{clean}/chat/completions"


class ProviderError(Exception):
    """Provider 调用失败。

    auth_required：认证类错误（主链本身健康，只是需要用户登录/配置密钥）。
    这类错误**不触发自动降级**——降级到一个同样没配置的备链只会更难排查。
    """

    def __init__(
        self,
        message: str,
        *,
        rate_limited: bool = False,
        quota: bool = False,
        auth_required: bool = False,
        busy: bool = False,
    ):
        super().__init__(message)
        self.rate_limited = rate_limited
        self.quota = quota
        self.auth_required = auth_required
        # v73：本地模型忙（拿不到串行锁）—— 不能触发 ollama 备用链，
        # 否则备链同样抢锁失败，还可能绕过 OOM 保护
        self.busy = busy


@dataclass
class ProviderHealth:
    ok: bool
    detail: str = ""
    latency_ms: int = 0
    model: str = ""


class Provider(Protocol):
    """Provider 协议。"""

    name: str

    def health(self) -> ProviderHealth: ...

    def complete(
        self, prompt: str, *, system: str = "", timeout: float | None = None
    ) -> str: ...


# --------------------------------------------------------------------------
# OpenAI 兼容端点（豆包 / ollama / 任意兼容服务）
# --------------------------------------------------------------------------

@dataclass
class OpenAICompatProvider:
    """OpenAI 兼容端点（Ollama 的 /v1 也走这个协议）。"""

    base_url: str
    model: str
    timeout: int = 300
    name: str = "ollama"
    api_key: str = ""
    # ollama 端点设为 "ollama"：/v1 不认 think 字段，思考开关必须走原生 /api/chat
    kind: str = "openai"
    # v71k：单次生成 token 上限（0 = 不传，端点默认）。ollama 原生 /api/chat
    # 不传它时没有生成上限，提取类任务会白烧几十秒（实测 3600 字素材 90~160s，
    # 而前端普通 POST 只有 30s 超时）。
    num_predict: int = 0
    # v71k：上下文窗口（0 = 不传，用模型自己的 num_ctx）。
    num_ctx: int = 0

    def health(self) -> ProviderHealth:
        if not self.base_url:
            return ProviderHealth(ok=False, detail="未配置 base_url", model=self.model)
        start = time.time()
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        try:
            with make_client(self.base_url, timeout=10) as client:
                resp = client.get(f"{self.base_url.rstrip('/')}/models", headers=headers)
                if resp.status_code >= 400:
                    detail = f"HTTP {resp.status_code}"
                    if resp.status_code in (401, 403):
                        detail += (
                            "（密钥无效或未配置——带密钥的端点必须设置 API Key）"
                            if self.api_key
                            else "（该端点需要 API Key，但当前未配置）"
                        )
                    return ProviderHealth(
                        ok=False,
                        detail=detail,
                        latency_ms=int((time.time() - start) * 1000),
                        model=self.model,
                    )
                return ProviderHealth(
                    ok=True,
                    detail="ok",
                    latency_ms=int((time.time() - start) * 1000),
                    model=self.model,
                )
        except Exception as exc:  # noqa: BLE001
            return ProviderHealth(
                ok=False,
                detail=str(exc)[:200],
                latency_ms=int((time.time() - start) * 1000),
                model=self.model,
            )

    def complete(
        self,
        prompt: str,
        *,
        system: str = "",
        timeout: float | None = None,
        think: bool | None = None,
        model: str | None = None,
        effort: str | None = None,
        max_tokens: int | None = None,
    ) -> str:
        if not self.base_url:
            raise ProviderError("未配置 base_url")
        messages: list[dict[str, str]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})

        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        used_model = (model or self.model).strip() or self.model

        # ollama 原生通道：/v1/chat/completions 会忽略 think 字段（Qwen3.5 默认
        # 思考，提取类任务白烧 2/3 时间）。think 显式给出时走 /api/chat。
        # ollama 不认分档，但有思考强度请求时按「关/低」映射成 think 布尔
        if self.kind == "ollama" and effort and think is None:
            think = str(effort).lower() not in ("off", "")

        if self.kind == "ollama" and think is not None:
            root = self.base_url.replace("/v1", "").rstrip("/")
            # v71k：把推理预算显式传给 ollama。不传 num_predict 时它**没有生成上限**，
            # 模型会一路写到自己停 —— 提取类任务（打标签/检索词）只要一个短 JSON，
            # 实测不限制时 3600 字素材要 90~160 秒，而前端普通 POST 30 秒就断了，
            # 用户看到的就是"本地模型异常/一直转圈"。
            #
            # max_tokens 显式传入时优先（= 调用方知道自己要多少字）；
            # 否则用 provider 的默认预算（build() 里按提取链填的 num_predict_extract）。
            budget = int(max_tokens) if max_tokens else int(self.num_predict or 0)
            options: dict[str, object] = {}
            if budget > 0:
                options["num_predict"] = budget
            if self.num_ctx and self.num_ctx > 0:
                options["num_ctx"] = int(self.num_ctx)
            native: dict[str, object] = {
                "model": used_model,
                "messages": messages,
                "stream": False,
                "think": think,
            }
            if options:
                native["options"] = options
            try:
                with make_client(root, timeout=timeout or self.timeout) as client:
                    resp = client.post(
                        f"{root}/api/chat",
                        json=native,
                        headers=headers,
                    )
            except httpx.HTTPError as exc:
                raise ProviderError(f"网络错误：{exc}") from exc
            if resp.status_code >= 400:
                raise ProviderError(f"HTTP {resp.status_code}: {resp.text[:300]}")
            try:
                reply_native = resp.json()
            except json.JSONDecodeError as exc:
                raise ProviderError(f"响应不是合法 JSON：{exc}") from exc
            message = reply_native.get("message") or {}
            content = str(message.get("content") or "").strip()
            if not content:
                # 区分「撞到 num_predict 上限」和「模型真的什么也没说」。
                # 前者是配置问题（预算给太小 + 思考吃光了 token），
                # 后者才是模型/服务问题 —— 混成一句「响应内容为空」时，
                # 用户只能看到"本地模型异常"，根本不知道是预算不够。
                # ollama 撞上限时 done_reason = "length"（实测 2026-11-29）。
                done_reason = str(reply_native.get("done_reason") or "")
                thinking = str(message.get("thinking") or "").strip()
                if done_reason == "length":
                    used = reply_native.get("eval_count")
                    raise ProviderError(
                        f"本地模型撞到生成长度上限（num_predict="
                        f"{self.num_predict}，已生成 {used} token）"
                        + (
                            "，思考过程占满了全部预算、正文一个字都没输出。"
                            "请把 ai.ollama.num_predict_extract 调大，"
                            "或关闭该链的思考开关（ai.ollama.think_extract=false）"
                            if thinking
                            else "，正文一个字都没输出。请调大 num_predict。"
                        )
                    )
                raise ProviderError("响应内容为空")
            return content

        payload: dict[str, object] = {
            "model": used_model,
            "messages": messages,
            "stream": False,
        }
        # v71k：/v1 协议侧的上限用 `max_tokens`（ollama 的兼容层也认它）。
        # 与原生通道的 num_predict 同一个来源，别让两条通道行为不一致。
        budget_v1 = int(max_tokens) if max_tokens else int(self.num_predict or 0)
        if budget_v1 > 0:
            payload["max_tokens"] = budget_v1
        # 思考强度：OpenAI 兼容的 `reasoning_effort`。
        # 「auto」和空值不传 —— 让端点用自己的默认，避免多塞参数。
        _EFFORTS = ("low", "medium", "high", "xhigh", "max")
        eff = str(effort or "").strip().lower()
        if eff in _EFFORTS:
            payload["reasoning_effort"] = eff

        try:
            with make_client(
                self.base_url, timeout=timeout or self.timeout
            ) as client:
                url = chat_completions_url(self.base_url)
                resp = client.post(url, json=payload, headers=headers)
                # 不少国内兼容端点不认 reasoning_effort，会直接 400。
                # 这种情况下**静默去掉该参数重试一次**：强度是个增强项，
                # 不能因为它让整次生成失败。
                if resp.status_code == 400 and "reasoning_effort" in payload:
                    low = (resp.text or "").lower()
                    if any(
                        k in low
                        for k in ("reasoning", "unknown", "unsupported", "invalid", "unrecognized")
                    ):
                        payload.pop("reasoning_effort", None)
                        resp = client.post(url, json=payload, headers=headers)
        except httpx.HTTPError as exc:
            raise ProviderError(f"网络错误：{exc}") from exc

        if resp.status_code == 429:
            raise ProviderError("HTTP 429 限流", rate_limited=True)
        if resp.status_code in (401, 403):
            # 认证类错误：**不触发降级**（备链多半也没配），直接提示去配密钥
            raise ProviderError(
                f"HTTP {resp.status_code}：API Key 无效或未配置"
                f"（base_url={self.base_url}）",
                auth_required=True,
            )
        if resp.status_code >= 400:
            body = resp.text[:300]
            quota = any(
                k in body.lower() for k in ("quota", "insufficient", "余额", "额度")
            )
            raise ProviderError(f"HTTP {resp.status_code}: {body}", quota=quota)

        try:
            reply: dict[str, Any] = resp.json()
        except json.JSONDecodeError as exc:
            raise ProviderError(f"响应不是合法 JSON：{exc}") from exc

        choices = reply.get("choices") or []
        if not choices:
            raise ProviderError("响应缺少 choices")
        message = choices[0].get("message") or {}
        content = str(message.get("content") or "").strip()
        if not content:
            raise ProviderError("响应内容为空")
        return content


# --------------------------------------------------------------------------
# Provider 路由（自动降级）
# --------------------------------------------------------------------------

@dataclass
class ProviderRouter:
    """Provider 选择与自动降级。"""

    cfg: AppConfig
    _failure_streak: int = 0
    _current: str = ""
    _fallback_active: bool = False
    _lock: threading.RLock = field(default_factory=threading.RLock)
    _last_error: str = ""
    _on_fallback: Any = None

    def __post_init__(self) -> None:
        self._current = self.cfg.ai.provider
        self._fallback_active = False

    # -- 构造具体 provider ------------------------------------------------
    def _sync_cfg(self) -> AppConfig:
        """始终使用当前配置。

        `store.reload()` 是**整体替换** AppConfig 对象，路由器如果一直握着
        启动时那份旧对象，设置页新填的 api_key / base_url 永远不生效
        （表现为 401：密钥没带上）。
        """
        current = get_config()
        if current is not self.cfg:
            self.cfg = current
        return self.cfg

    def build(self, name: str) -> Provider | None:
        cfg = self._sync_cfg()
        if name == "ollama":
            o = cfg.ai.ollama
            # v71k：**不要**在这里给 num_predict 填默认值。
            # 本地 ollama 同时承载两类任务：
            #   · 短输出（打标签/检索词/周报叙述）→ 需要压住上限，否则白烧几十秒；
            #   · 长输出（AI 摘要 analyze）→ 800 字摘要约 1200 token，
            #     压到 512 会被拦腰截断，摘要直接报废。
            # 所以预算由**调用方按任务给**（`max_tokens` 参数），
            # 而不是在 provider 上设一刀切的默认。
            return OpenAICompatProvider(
                base_url=o.base_url,
                model=o.model,
                timeout=o.timeout,
                name="ollama",
                kind="ollama",
                num_ctx=int(getattr(o, "num_ctx", 0) or 0),
            )
        if name == "openai_compat":
            # v57：端点/密钥/模型来自「接口档案」（用户在界面上自己添加的），
            # 老的单接口配置（ai.openai_compat + ark_api_key）仅在没有档案时兜底。
            from app.core.ai_profiles import provider_settings

            s = provider_settings()
            return OpenAICompatProvider(
                base_url=str(s["base_url"]),
                model=str(s["model"]),
                timeout=int(s["timeout"]),
                name="openai_compat",
                api_key=str(s["api_key"]),
            )
        return None

    @property
    def current_name(self) -> str:
        with self._lock:
            return self._current

    @property
    def fallback_active(self) -> bool:
        with self._lock:
            return self._fallback_active

    @property
    def last_error(self) -> str:
        with self._lock:
            return self._last_error

    def set_fallback_listener(self, callback: Any) -> None:
        """降级时回调（用于 toast 通知）。"""
        self._on_fallback = callback

    def switch(self, name: str, manual: bool = True) -> None:
        """手动切换 provider（手动切回以避免抖动）。"""
        with self._lock:
            self._current = name
            self._fallback_active = False
            self._failure_streak = 0
            self._last_error = ""
        if name == "ollama":
            # 切到本地模型时才拉起进程：主链是云端，拉起来纯属浪费内存
            self._ensure_local_model()

    def _ensure_local_model(self) -> None:
        """切到 ollama 时确保本机服务在跑（后台线程，不阻塞当前请求）。"""
        cfg = self._sync_cfg()
        if not cfg.ai.auto_start_ollama:
            return
        from app.services.ollama_service import ensure_running_async

        ensure_running_async(cfg.ai.ollama.base_url)

    def _trigger_fallback(self, reason: str) -> bool:
        """触发自动降级到 ollama；**只有真的切换了才返回 True**。

        v73：原来返回 None，调用方无条件执行备链重试 —— 于是用户在设置里
        关掉「自动降级」后，API 一失败仍然拿本地 9B 重跑，质量/耗时/思考
        开关全变且不知情。返回 bool 让调用方知道这次是否获准降级。
        """
        with self._lock:
            if not self._sync_cfg().ai.auto_fallback:
                return False
            if self._fallback_active or self._current == "ollama":
                return False
            self._fallback_active = True
            self._current = "ollama"
        if self._on_fallback:
            try:
                self._on_fallback(reason)
            except Exception:
                pass
        return True

    # -- 调用 -------------------------------------------------------------
    def complete(
        self,
        prompt: str,
        *,
        system: str = "",
        timeout: float | None = None,
        think: bool | None = None,
        model: str | None = None,
        provider: str | None = None,
        effort: str | None = None,
        fallback_to_ollama: bool = True,
        max_tokens: int | None = None,
    ) -> str:
        with self._lock:
            name = provider or self._current
        provider_obj = self.build(name)
        if provider_obj is None:
            raise ProviderError(f"未知的 provider：{name}")

        try:
            # v61：所有实际推理都经过闸门。本地 ollama 排队（等外接空闲 + 串行），
            # 外接 API 只登记进行中，供本地任务判断何时让路。
            from app.providers.local_gate import model_slot

            with model_slot(name, label=f"router:{model or name}"):
                try:
                    # 故意鸭子类型：新参数 think/model 只有部分 provider 接受，
                    # 不接受时走下方 except TypeError 的旧签名回退。
                    # 协议（Provider）保持最小契约，这里不能改协议签名去"骗" mypy。
                    result = provider_obj.complete(  # type: ignore[call-arg]
                        prompt,
                        system=system,
                        timeout=timeout,
                        think=think,
                        model=model,
                        effort=effort,
                        max_tokens=max_tokens,
                    )
                except TypeError:
                    # 老式 provider 实现不接受新参数 → 退回旧签名调用
                    result = provider_obj.complete(prompt, system=system)
        except LocalGateBusy as exc:
            # v73：本地模型排队超时 —— 转成友好错误，且绝不降级到 ollama
            # （备链同样抢不到锁，还会绕过 OOM 保护）
            raise ProviderError(
                f"本地模型忙，请稍后重试：{exc}", busy=True
            ) from exc
        except ProviderError as exc:
            # 认证类错误**不触发降级**：
            # 主链本身是好的，只是需要用户去登录一次。
            # 若把它当成"主链故障"降级到备链，备链多半也没起——反而更难排查。
            if exc.auth_required or exc.busy:
                with self._lock:
                    self._last_error = str(exc)
                    self._failure_streak = 0
                raise

            with self._lock:
                self._failure_streak += 1
                self._last_error = str(exc)
                streak = self._failure_streak
                threshold = self._sync_cfg().ai.fallback_threshold
                critical = exc.rate_limited or exc.quota

            if (critical or streak >= threshold) and fallback_to_ollama:
                did = self._trigger_fallback(
                    f"{name} 连续失败 {streak} 次（{exc}），自动降级到 ollama"
                )
                # v73：只有开关允许且真的切到 ollama 时才走备链。
                # 关掉 auto_fallback 后 did=False → 直接 raise 原异常，
                # 不再偷偷用本地模型重跑。
                if did and name != "ollama":
                    backup = self.build("ollama")
                    if backup is not None:
                        try:
                            # 备链是本地模型，同样排队（v61）
                            from app.providers.local_gate import model_slot

                            with model_slot("ollama", label="router:fallback"):
                                out = backup.complete(prompt, system=system)
                            with self._lock:
                                self._failure_streak = 0
                            return out
                        except LocalGateBusy as exc2:
                            # 备链抢本地锁也超时 —— 转成同类友好错误，
                            # 别让 RuntimeError 原样漏到 HTTP 层变 500。
                            with self._lock:
                                self._failure_streak += 1
                                self._last_error = str(exc2)
                            raise ProviderError(
                                f"本地模型忙，请稍后重试：{exc2}", busy=True
                            ) from exc2
                        except ProviderError as exc2:
                            with self._lock:
                                self._failure_streak += 1
                                self._last_error = str(exc2)
                            raise ProviderError(
                                f"主链与备链均失败。主链：{exc}；备链：{exc2}"
                            ) from exc2
            raise

        with self._lock:
            self._failure_streak = 0
        return result

    # 健康检查缓存：网络探测不该每次都真打（设置页会反复调）
    # 注意：dataclass 里带注解的类属性会被当成字段 → 必须用 ClassVar
    _health_cache: ClassVar[dict[str, Any]] = {}
    _health_cache_at: ClassVar[float] = 0.0
    HEALTH_TTL: ClassVar[float] = 60.0

    def _rescue_ollama(self, provider: Provider, health: ProviderHealth) -> ProviderHealth:
        """ollama 探测失败时尝试拉起，成功则重新探测一次。

        拉起动作本身有 60 秒冷却（在 ollama_service 里），
        所以设置页反复刷新不会反复 fork 进程。
        """
        cfg = self._sync_cfg()
        if not cfg.ai.auto_start_ollama:
            return health
        from app.services.ollama_service import ensure_running

        if ensure_running(cfg.ai.ollama.base_url, wait=6.0):
            return provider.health()
        return health

    def health(self, force: bool = False) -> dict[str, Any]:
        """所有 provider 的健康状态（设置页展示）。

        带 60 秒缓存——每次调用都打 /models 会把日志和网络刷爆，
        而健康状态本来就不需要秒级新鲜。设置页可传 force=True 强制刷新。
        """
        now = time.time()
        if (
            not force
            and self._health_cache
            and now - self._health_cache_at < self.HEALTH_TTL
        ):
            return dict(self._health_cache)

        out: list[dict[str, Any]] = []
        for name in ("ollama", "openai_compat"):
            provider = self.build(name)
            if provider is None:
                continue
            h = provider.health()
            if name == "ollama" and not h.ok:
                # 探测失败最常见的原因是没启动，而不是模型或地址不对
                h = self._rescue_ollama(provider, h)
            out.append(
                {
                    "name": name,
                    "ok": h.ok,
                    "detail": h.detail,
                    "latency_ms": h.latency_ms,
                    "model": h.model,
                    "active": name == self.current_name,
                }
            )
        payload = {
            "providers": out,
            "current": self.current_name,
            "fallback_active": self.fallback_active,
            "last_error": self.last_error,
            "cached": bool(self._health_cache) and not force,
        }
        # ClassVar 必须经类赋值：self.xxx = ... 会创建实例属性、遮蔽类变量，
        # 于是「60 秒健康缓存」对每个实例各存一份，缓存就失效了。
        ProviderRouter._health_cache = payload
        ProviderRouter._health_cache_at = now
        return dict(payload)


_router: ProviderRouter | None = None


def get_router() -> ProviderRouter:
    global _router
    if _router is None:
        _router = ProviderRouter(cfg=get_config())
    return _router
