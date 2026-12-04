"""AI 接口档案（v57）：用户自己添加的「接口地址 + 密钥 + 模型」。

用户需求（2026-11-19）：
「把创作模型的内置模型 api 都去掉，让用户自己添加配置」——
所以这里不再有硬编码的模型预设表，候选模型**完全来自用户添加的档案**。

存储拆成两半，各有理由：
  · `config.toml` 的 `[ai] ai_profiles_json = base64(JSON)`：名称/地址/模型列表。
    档案属于「配置」，可以备份、可以贴给同事当模板；
  · `secrets.json` 的 `ai_profile_key_<id>`：密钥。密钥不能进 config.toml，
    否则一份配置备份就把 key 漏出去了（save_secret 在 Windows 上还会走 DPAPI）。

两条链的硬约束（同一条需求里明确）：
  · **AI 总结（create 链）只走外接 API** —— 用户原话「ai总结不用本地大模型，
    因为太笨了，影响输出质量」；
  · **采集区（extract 链）不碰外接 API** —— 批量提取用本机 ollama / 纯算法，
    不烧额度（用户原话「采集区不涉及外接的api大模型」）。

档案 id 一旦生成就不再变（密钥按 id 存），改名/改地址只更新字段。
"""

from __future__ import annotations

import base64
import json
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from app.core.config import (
    active_config_path,
    get_config,
    mask_secret,
    read_secret,
    save_secret,
    set_toml_value,
    store,
)

# 档案列表存 config.toml 的键名（base64(JSON) 绕开 TOML 字符串转义）
PROFILES_KEY = "ai_profiles_json"
# 当前「AI 总结」用哪条档案
ACTIVE_KEY = "ai_profile_active"
# 密钥在 secrets.json 里的键名前缀（后接档案 id）
KEY_PREFIX = "ai_profile_key_"

# 一个档案最多记多少个模型（防止把 /models 的几百条全塞进配置）
MAX_MODELS = 50


def key_name(profile_id: str) -> str:
    """档案密钥在 secrets.json 里的键名。"""
    return f"{KEY_PREFIX}{profile_id}"


def _host_of(url: str) -> str:
    """从 base_url 取一个像名字的东西（用户没填名称时当默认名）。"""
    try:
        host = urlparse(url).hostname or ""
    except ValueError:
        host = ""
    return host or "未命名接口"


def _clean_models(raw: Any) -> list[str]:
    """归一化模型列表：支持 list、逗号/换行分隔的字符串。"""
    out: list[str] = []
    if isinstance(raw, str):
        text = raw.replace("，", "\n").replace(",", "\n")
        items: list[Any] = text.split("\n")
    elif isinstance(raw, list):
        items = raw
    else:
        return out
    for item in items:
        name = str(item or "").strip()
        if name and name not in out:
            out.append(name)
    return out[:MAX_MODELS]


def normalize_profile(raw: dict[str, Any]) -> dict[str, Any] | None:
    """把一条档案归一化；没有 base_url 的直接丢弃（那样的档案不可用）。"""
    base_url = str(raw.get("base_url") or "").strip().rstrip("/")
    if not base_url:
        return None
    models = _clean_models(raw.get("models"))
    # 兼容旧字段 `model`（单个型号）：模型档案改版前这里存的是 model 字符串
    single = str(raw.get("model") or "").strip()
    if not models and single:
        models = [single]
    default = str(raw.get("default_model") or "").strip() or single
    if default and default not in models:
        models.insert(0, default)
    if not default and models:
        default = models[0]
    pid = str(raw.get("id") or "").strip() or uuid.uuid4().hex[:10]
    name = str(raw.get("name") or "").strip() or _host_of(base_url)
    return {
        "id": pid,
        "name": name,
        "base_url": base_url,
        "models": models,
        "default_model": default,
    }


def list_profiles() -> list[dict[str, Any]]:
    """当前配置里的档案（已归一化，坏数据丢弃）。"""
    out: list[dict[str, Any]] = []
    for raw in get_config().ai.model_profiles or []:
        if isinstance(raw, dict):
            prof = normalize_profile(raw)
            if prof is not None:
                out.append(prof)
    return out


def _config_path_for_write() -> Path:
    """取可写的 config.toml 路径，必要时先播种。

    坑：`set_toml_value()` 在文件不存在时 `read_text()` 抛 OSError 后**静默返回
    False** —— 全新安装（还没生成 config.toml）里第一次保存档案会「保存成功但
    读不到」。所以写之前先 `get_config()` 触发 `_seed_config()` 播种模板，
    极端情况下再兜底建一个空文件。
    """
    get_config()  # 首次调用会把模板播种到 active_config_path()
    path = active_config_path()
    if not path.exists():
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("", encoding="utf-8")
        except OSError:
            pass
    return path


def save_profiles(profiles: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """整体保存档案列表（**不含密钥**，密钥走 set_profile_key）。"""
    cleaned: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in profiles:
        if not isinstance(raw, dict):
            continue
        prof = normalize_profile(raw)
        if prof is None or prof["id"] in seen:
            continue
        seen.add(prof["id"])
        cleaned.append(prof)
    payload = base64.b64encode(
        json.dumps(cleaned, ensure_ascii=False).encode("utf-8")
    ).decode("ascii")
    set_toml_value(_config_path_for_write(), "ai", PROFILES_KEY, payload)
    store.reload()
    return cleaned


def active_profile_id() -> str:
    """当前生效档案的 id（没设置过返回空串）。"""
    return str(getattr(get_config().ai, "profile_active", "") or "").strip()


def set_active_profile(profile_id: str) -> str:
    """指定 AI 总结用哪条档案；传空串 = 不用档案（回退老配置）。"""
    pid = (profile_id or "").strip()
    set_toml_value(_config_path_for_write(), "ai", ACTIVE_KEY, pid)
    store.reload()
    return pid


def active_profile() -> dict[str, Any] | None:
    """当前生效档案；配置里的 id 失效时退到第一条（避免设了个已删的 id）。"""
    profiles = list_profiles()
    pid = active_profile_id()
    for prof in profiles:
        if prof["id"] == pid:
            return prof
    return profiles[0] if profiles else None


def profile_key(profile_id: str) -> str:
    """读档案密钥（解密后的明文；没配返回空串）。"""
    if not profile_id:
        return ""
    return read_secret(key_name(profile_id)).strip()


def set_profile_key(profile_id: str, api_key: str) -> None:
    """写档案密钥（空串 = 删除）。"""
    if not profile_id:
        return
    save_secret(key_name(profile_id), (api_key or "").strip())


def delete_profile_key(profile_id: str) -> None:
    set_profile_key(profile_id, "")


def profile_public(prof: dict[str, Any]) -> dict[str, Any]:
    """给前端的档案视图：密钥只给脱敏值 + 是否已配置。"""
    key = profile_key(prof["id"])
    return {
        **prof,
        "has_key": bool(key),
        "masked_key": mask_secret(key),
        "active": prof["id"] == active_profile_id(),
    }


def _legacy_models(old: Any) -> list[str]:
    return _clean_models([old.model, old.model_extract, old.model_create])


def migrate_legacy() -> bool:
    """把老的单接口配置（ai.openai_compat + ark_api_key）迁成一条档案。

    只在「一条档案都没有、且旧段有 base_url」时执行。迁完**老字段保持不动**，
    这样用户回退旧版本仍然能用；新版本优先读档案。

    为什么需要：这次改版把「内置模型 + 单接口」换成了「多档案」，
    老用户升级后不能要求他手动重填一遍地址和密钥。
    """
    if list_profiles():
        return False
    old = get_config().ai.openai_compat
    base_url = (old.base_url or "").strip()
    if not base_url:
        return False
    prof = normalize_profile(
        {
            "id": "default",
            "name": _host_of(base_url),
            "base_url": base_url,
            "models": _legacy_models(old),
            "default_model": str(old.model_create or old.model or "").strip(),
        }
    )
    if prof is None:
        return False
    save_profiles([prof])
    if old.api_key:
        set_profile_key(prof["id"], old.api_key)
    set_active_profile(prof["id"])
    return True


def ensure_legacy_migrated() -> bool:
    """幂等地把老单接口配置迁成档案（v58 / AI 配置收敛）。

    `migrate_legacy()` 本身已经幂等（已有档案就返回 False），但调用方
    不该每次都去读一遍旧配置、也不该在配置目录不可写时抛异常打断启动。
    这里做一层薄包装：

      · 已有任何档案 → 一律不动，连 active 都不改；
      · 没有档案但老 base_url 也空 → 无事可做；
      · 其余情况调 `migrate_legacy()`（id 固定 default，密钥一起搬）。

    老字段 `ai.openai_compat.*` 与 `ark_api_key` 在迁移后**原样保留**，
    这样回退旧版本仍能正常工作。失败由调用方 warning，不阻止启动。
    """
    try:
        if list_profiles():
            return False
        old = get_config().ai.openai_compat
        if not (old.base_url or "").strip():
            return False
        return migrate_legacy()
    except Exception:  # noqa: BLE001 - 迁移失败不能阻止启动
        return False


def provider_settings() -> dict[str, Any]:
    """AI 总结（create 链）该用的端点参数：档案优先，老配置兜底。

    `models` 是**这条档案**的候选模型（前端下拉只列这些）；
    `model` 是当前选中的模型 —— 存在档案的 default_model 里（一个接口一个默认模型，
    换接口就跟着换模型，不会出现「地址换了模型还是上一个接口的」）。
    """
    old = get_config().ai.openai_compat
    prof = active_profile()
    if prof is not None:
        model = str(prof["default_model"] or "").strip()
        return {
            "profile_id": prof["id"],
            "profile_name": prof["name"],
            "base_url": prof["base_url"],
            "api_key": profile_key(prof["id"]),
            "model": model,
            "models": list(prof["models"]),
            "timeout": int(old.timeout or 180),
            # 「能调用」= 有地址且有选中模型；密钥不强制（有些内网端点不要 key）
            "configured": bool(prof["base_url"] and model),
        }
    # v58：老的单接口兜底已删除 —— 它导致「档案没配时填了老端点能跑、
    # 一旦加了档案老端点就静默失效」的双真相源。老配置由
    # ensure_legacy_migrated() 在启动时迁成档案；这里没有档案就是真没配。
    return {
        "profile_id": "",
        "profile_name": "",
        "base_url": "",
        "api_key": "",
        "model": "",
        "models": [],
        "timeout": int(old.timeout or 180),
        "configured": False,
    }


def set_default_model(profile_id: str, model: str) -> bool:
    """把某条档案的默认模型改掉（AI 总结下拉选模型时调）。"""
    model = (model or "").strip()
    if not profile_id or not model:
        return False
    profiles = list_profiles()
    changed = False
    for prof in profiles:
        if prof["id"] == profile_id:
            models = list(prof["models"])
            if model not in models:
                models.insert(0, model)
            prof["models"] = models
            prof["default_model"] = model
            changed = True
            break
    if not changed:
        return False
    save_profiles(profiles)
    return True
