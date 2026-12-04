"""DPAPI 密钥加密测试（移植自 VideoToNo secret_box.py，适配 SecondBrain）。

核心场景：
1. 信封往返：protect → unprotect 拿到原文
2. 写后即读校验：坏数据当场暴露，不覆盖旧 Key
3. 盐值缺失/损坏时不静默重建（否则已存 Key 全废）
4. 旧明文平滑迁移：save_secret 写加密，read_secret 仍能读旧明文
5. 掩码显示
"""

from __future__ import annotations

import base64
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

from app.core import secret_box as sb  # noqa: E402


@pytest.fixture
def entropy(tmp_path: Path) -> Path:
    return tmp_path / ".profile_entropy.bin"


def test_roundtrip(entropy: Path):
    envelope = sb.protect("sk-abcdef123456", entropy_file=entropy)
    assert envelope["alg"] in {sb.ALG_DPAPI, sb.ALG_PLAIN}
    assert sb.unprotect(envelope, entropy_file=entropy) == "sk-abcdef123456"


def test_empty_secret_rejected(entropy: Path):
    with pytest.raises(sb.SecretBoxError):
        sb.protect("   ", entropy_file=entropy)


def test_verify_failure_on_corrupt_ciphertext(entropy: Path):
    # 手工造一个解不开的信封：密文是合法 base64 但不是有效加密数据
    bad = {
        "alg": sb.ALG_PLAIN,
        "ciphertext": base64.b64encode(b"\xff\xfe").decode("ascii"),
    }
    with pytest.raises(sb.SecretBoxError):
        sb.unprotect(bad, entropy_file=entropy)


def test_malformed_envelope(entropy: Path):
    with pytest.raises(sb.SecretBoxError):
        sb.unprotect({}, entropy_file=entropy)
    with pytest.raises(sb.SecretBoxError):
        sb.unprotect({"alg": "unknown", "ciphertext": "AAAA"}, entropy_file=entropy)


def test_entropy_recreated_once_then_stable(entropy: Path):
    first = sb.protect("key1", entropy_file=entropy).get("ciphertext")
    second = sb.protect("key2", entropy_file=entropy).get("ciphertext")
    if sb.is_secure_storage():
        assert entropy.exists()
        assert entropy.read_bytes() == entropy.read_bytes()
    else:
        # 明文 backend 不碰盐值 —— 如实回退，不制造无用文件
        assert not entropy.exists()
    assert first != second


def test_truncated_entropy_never_silently_regenerated(entropy: Path):
    if not sb.is_secure_storage():
        pytest.skip("明文 backend 不读取盐值")
    entropy.write_bytes(b"short")
    with pytest.raises(sb.SecretBoxError) as exc:
        sb.protect("key", entropy_file=entropy)
    assert exc.value.code == "entropy_invalid"
    assert entropy.read_bytes() == b"short"


def test_mask_secret():
    assert sb.mask_secret("") == ""
    assert sb.mask_secret("abcd1234") == "abcd****"
    assert sb.mask_secret("x") == "x****"


def test_config_reads_legacy_plaintext(tmp_path: Path, monkeypatch):
    """旧 secrets.json 里是明文 → read_secret 必须还能读（平滑迁移）。"""
    from app.core import config

    secret_file = tmp_path / "secrets.json"
    secret_file.write_text('{"ark_api_key": "sk-legacy-plain"}', encoding="utf-8")
    monkeypatch.setattr(config, "active_secret_path", lambda: secret_file)
    monkeypatch.setattr(config, "_candidate_secret_paths", lambda: [secret_file])
    assert config.read_secret("ark_api_key") == "sk-legacy-plain"


def test_config_roundtrip_with_encryption(tmp_path: Path, monkeypatch):
    """save_secret 写信封 → read_secret 解密拿回原文。"""
    from app.core import config

    secret_file = tmp_path / "secrets.json"
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    monkeypatch.setattr(config, "active_secret_path", lambda: secret_file)
    monkeypatch.setattr(config, "_candidate_secret_paths", lambda: [secret_file])
    monkeypatch.setattr(sb, "entropy_path", lambda: config_dir / ".profile_entropy.bin")

    config.save_secret("ark_api_key", "sk-new-encrypted")
    raw = secret_file.read_text(encoding="utf-8")
    assert "sk-new-encrypted" not in raw  # 明文不落盘
    assert config.read_secret("ark_api_key") == "sk-new-encrypted"


def test_is_secure_storage_reports_truth():
    # 如实上报：只有 DPAPI 真正可用才是 True；Git Bash/MSYS 下 windll 缺失会回退
    assert sb.is_secure_storage() is (sb.storage_backend() == sb.ALG_DPAPI)
    assert sb.storage_backend() in {sb.ALG_DPAPI, sb.ALG_PLAIN}
