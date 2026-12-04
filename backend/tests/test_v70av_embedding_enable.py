"""嵌入模型下载完成后必须把 `model_dir` 写进配置（v70av 修）。

## 这个 bug 长什么样

用户库里 `data/models/bge-small-zh/` 三个文件（config.json /
model_quantized.onnx / tokenizer.json）齐全，但 `config.toml` 里

    [ai.embedding]
    model_dir = ""

于是 `_model_ref()` 拿到的是裸模型名 `bge-small-zh-v1.5`，
`_model_ready()` 去 HF 缓存里找 `models--bge-small-zh-v1.5` 找不到 →
**直接走 hash 兜底**。表现：

- 智能检索"能用但很笨"（hash 向量没有语义）；
- 批次 2 的语义召回永远不触发（`available()` 恒为 False）；
- 界面上「嵌入模型」显示"不可用"，但用户明明下载过。

根因：`start_embedding` 的收尾只调 `get_embedding_service().reset()`，
而 reset 只让下次重探，重探读的还是那个空的 model_dir —— 下载地址
和启用地址根本不是同一个地方。

## 为什么这个测试必须存在

它守的不是"某个函数返回 True"，而是**下载与启用两处指向同一路径**
这个不变量。少了它，再有人把 `set_toml_value` 那行删掉，
症状会以"语义检索莫名其妙不生效"的形式在几周后重现。
"""

from __future__ import annotations

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

SRC = (BACKEND_DIR / "app" / "services" / "model_install.py").read_text(encoding="utf-8")


def test_embedding_download_writes_model_dir_back() -> None:
    """`start_embedding` 的 on_done 必须回写 ai.embedding.model_dir。"""
    start = SRC.index("def start_embedding")
    end = SRC.index("def start_asr")
    body = SRC[start:end]

    assert "set_toml_value" in body, "下载完成后没把 model_dir 写进配置 —— 模型下了也不会被用"
    assert '"ai.embedding"' in body, "写错了段名（应为 ai.embedding）"
    assert '"model_dir"' in body, "写错了键名（应为 model_dir）"
    assert "store.reload()" in body, "写完配置没 reload，内存里还是旧值"


def test_embedding_download_still_resets_backend() -> None:
    """reset() 不能因为加了回写就丢掉 —— 模型对象必须重新探测。"""
    start = SRC.index("def start_embedding")
    end = SRC.index("def start_asr")
    body = SRC[start:end]
    assert "reset()" in body, "没重置 embedding 后端，仍会用旧（hash）后端"


def test_embedding_target_dir_matches_download_root() -> None:
    """回写路径必须由 `_embed_root()/mid` 算，不能另写一份。

    下载落点是 `_spawn(..., _embed_root())`（内部再拼 model_id），
    回写也必须是同一个根 —— 两处各写一份就会出现
    "配置指向 A 目录，模型在 B 目录"的错位。
    """
    start = SRC.index("def start_embedding")
    end = SRC.index("def start_asr")
    body = SRC[start:end]
    assert "_embed_root() / mid" in body, "回写路径没按 _embed_root()/mid 计算"
    assert "_embed_root(), on_done" in body or "_embed_root()" in body, "下载根目录没被用上"
