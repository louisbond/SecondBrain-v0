"""本机密钥的静态加密（移植自 VideoToNo 1.4.8 的 secret_box.py）。

Windows 下用 DPAPI（CryptProtectData/CryptUnprotectData）+ 本机随机盐值；
非 Windows 回退明文并如实上报存储方式。

威胁模型（诚实版）：DPAPI 绑定当前 Windows 用户，再叠一个只存在于本机
的随机盐值文件，把门槛从"以同一用户身份运行的任意进程"抬高到"能读取
workspace 目录的进程"。它**不**防御同用户下同时读到两个文件的进程，
也不防御你把整个 workspace 交给别人。需要真正隔离时请不要保存 Key。

为什么盐值损坏绝不静默重建：那会让已保存的 Key 全部作废，用户看到的
只是"Key 突然解不开"，无从排查。

与 VideoToNo 原版差异：
- 环境变量名改为 SECOND_BRAIN_DISABLE_DPAPI（本项目命名）；
- 增加 entropy_path() 供 config 层覆盖盐值位置（便于测试与多实例隔离）。
"""

from __future__ import annotations

import base64
import ctypes
import logging
import os
import secrets
import sys
from ctypes import wintypes
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

LOGGER = logging.getLogger(__name__)

ALG_DPAPI = "dpapi-cryptprotect-v1"
ALG_PLAIN = "plain-v1"
ENTROPY_FILE_NAME = ".profile_entropy.bin"
ENTROPY_MIN_BYTES = 16
ENTROPY_BYTES = 32
DISABLE_DPAPI_ENV = "SECOND_BRAIN_DISABLE_DPAPI"
IS_WINDOWS = sys.platform == "win32"
TRUTHY = {"1", "true", "yes", "on"}

# 信封标识：config.secrets.json 里带 alg + ciphertext 的 dict 视为加密信封
ENVELOPE_KEY = "alg"


class SecretBoxError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _windll_available() -> bool:
    """sys.platform=='win32' 不代表 ctypes.windll 真能用（如 MSYS/Git Bash 下的 Python）。

    必须实际探测：宁可回退明文并如实上报，也不能在保存 Key 时崩溃。
    """
    if not IS_WINDOWS:
        return False
    try:
        import ctypes.windll  # type: ignore[import-not-found]  # noqa: F401

        _ = ctypes.windll.crypt32  # type: ignore[attr-defined]
        return True
    except Exception:  # noqa: BLE001
        return False


def _detect_backend() -> str:
    if not _windll_available():
        return ALG_PLAIN
    if os.environ.get(DISABLE_DPAPI_ENV, "").strip().lower() in TRUTHY:
        return ALG_PLAIN
    return ALG_DPAPI


_STORAGE_BACKEND = _detect_backend()


def storage_backend() -> str:
    return _STORAGE_BACKEND


def is_secure_storage() -> bool:
    return _STORAGE_BACKEND == ALG_DPAPI


def mask_secret(value: str, keep_head: int = 4) -> str:
    """只保留前 N 位，避免 Key 明文出现在诊断输出。"""
    if not value:
        return ""
    return f"{value[:keep_head]}****"


def entropy_path() -> Path:
    """盐值文件默认位置：项目 config/ 下；可被 config 层 monkey-patch。"""
    from app.core.config import PROJECT_ROOT  # 延迟导入避免循环

    return PROJECT_ROOT / "config" / ENTROPY_FILE_NAME


def protect(plaintext: str, *, entropy_file: Path | None = None) -> dict[str, Any]:
    """加密字符串，返回可 JSON 序列化的信封。写后即读校验。"""
    if not plaintext.strip():
        raise SecretBoxError("empty_secret", "密钥为空，未写入本机")
    path = entropy_file or entropy_path()
    data = plaintext.encode("utf-8")
    if storage_backend() == ALG_DPAPI:
        envelope: dict[str, Any] = {
            "alg": ALG_DPAPI,
            "ciphertext": base64.b64encode(_dpapi_protect(data, _read_entropy(path))).decode("ascii"),
        }
    else:
        envelope = {
            "alg": ALG_PLAIN,
            "ciphertext": base64.b64encode(data).decode("ascii"),
        }
    envelope["saved_at"] = datetime.now(UTC).isoformat()
    try:
        verified = unprotect(envelope, entropy_file=path)
    except SecretBoxError as exc:
        raise SecretBoxError("verify_failed", f"本机加密结果无法回读（{exc}），已保留原有 Key") from exc
    if verified != plaintext:
        raise SecretBoxError("verify_failed", "本机加密结果校验不一致，已保留原有 Key")
    return envelope


def unprotect(envelope: dict[str, Any], *, entropy_file: Path | None = None) -> str:
    """解密信封。旧明文（非信封 dict）原样返回，供平滑迁移。"""
    if not isinstance(envelope, dict):
        raise SecretBoxError("malformed", "密钥记录格式无法解析")
    algorithm = str(envelope.get("alg") or "")
    raw = str(envelope.get("ciphertext") or "")
    if not raw:
        raise SecretBoxError("malformed", "密钥记录缺少密文")
    try:
        data = base64.b64decode(raw, validate=True)
    except Exception as exc:  # noqa: BLE001
        raise SecretBoxError("malformed", "密钥记录格式无法解析") from exc
    if algorithm == ALG_PLAIN:
        return _decode(data)
    if algorithm == ALG_DPAPI:
        if storage_backend() != ALG_DPAPI:
            raise SecretBoxError(
                "undecryptable",
                "该密钥由 Windows 机器加密，当前系统无法解密，请重新填写",
            )
        path = entropy_file or entropy_path()
        return _decode(_dpapi_unprotect(data, _read_entropy(path)))
    raise SecretBoxError("unsupported_alg", f"未知的密钥加密方式：{algorithm}")


def is_envelope(value: Any) -> bool:
    """判断一个 secrets.json 里的值是否是加密信封。"""
    return isinstance(value, dict) and ENVELOPE_KEY in value and "alg" in value


def _decode(data: bytes) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SecretBoxError("undecryptable", "密钥无法解密（可能来自其他机器或 Windows 账户）") from exc


def _read_entropy(path: Path) -> bytes:
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        data = b""
    except OSError as exc:
        raise SecretBoxError("entropy_unavailable", f"无法读取本机加密盐值：{exc}") from exc
    if data:
        if len(data) < ENTROPY_MIN_BYTES:
            raise SecretBoxError("entropy_invalid", "本机加密盐值文件已损坏，请删除后重新保存密钥")
        return data
    data = secrets.token_bytes(ENTROPY_BYTES)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_bytes(data)
        try:
            temporary.chmod(0o600)
        except OSError:
            pass
        temporary.replace(path)
    except OSError as exc:
        raise SecretBoxError("entropy_unavailable", f"无法创建本机加密盐值：{exc}") from exc
    return data


class _DataBlob(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


_CRYPTPROTECT_UI_FORBIDDEN = 0x01
_CRYPTPROTECT_FLAGS = wintypes.DWORD(_CRYPTPROTECT_UI_FORBIDDEN)


def _make_blob(data: bytes) -> tuple[_DataBlob, Any]:
    buffer = ctypes.create_string_buffer(data, len(data))
    blob = _DataBlob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))
    return blob, buffer


def _dpapi() -> Any:
    if not IS_WINDOWS:
        raise SecretBoxError("unsupported_platform", "DPAPI 仅在 Windows 可用")
    import ctypes.windll  # type: ignore[import-not-found]  # noqa: F401

    return ctypes.windll.crypt32  # type: ignore[attr-defined]


def _dpapi_call(function: Any, data: bytes, entropy: bytes) -> bytes:
    blob, blob_buffer = _make_blob(data)
    entropy_blob, entropy_buffer = _make_blob(entropy)
    out_blob = _DataBlob()
    ok = function(
        ctypes.byref(blob),
        ctypes.byref(entropy_blob),
        None,
        None,
        _CRYPTPROTECT_FLAGS,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise SecretBoxError("dpapi_failed", f"DPAPI 调用失败，错误码 {ctypes.get_last_error()}")
    if not out_blob.pbData or out_blob.cbData == 0:
        raise SecretBoxError("dpapi_failed", "DPAPI 返回空数据")
    result = ctypes.string_at(out_blob.pbData, out_blob.cbData)
    _local_free(out_blob.pbData)
    del blob_buffer, entropy_buffer
    return result


def _local_free(pointer: Any) -> None:
    try:
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        kernel32.LocalFree(pointer)
    except Exception:  # noqa: BLE001
        pass


def _dpapi_protect(data: bytes, entropy: bytes) -> bytes:
    return _dpapi_call(_dpapi().CryptProtectData, data, entropy)


def _dpapi_unprotect(data: bytes, entropy: bytes) -> bytes:
    return _dpapi_call(_dpapi().CryptUnprotectData, data, entropy)
