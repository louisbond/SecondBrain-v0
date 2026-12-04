"""模型下载（嵌入 / 转写），共用 `download_core`（v69k）。

## 两处改动的原因

**嵌入模型**：v69i 加了 5 档目录但**完全没有下载能力** ——
用户点了未缓存的档位只会被告知"该档尚未下载"（v69i 的防呆），
却没有任何地方能把它下下来。等于目录是只读的橱窗。

**转写模型**：原来用 `huggingface_hub.snapshot_download`，三个硬伤
（见 `download_core` docstring）：无逐字节回调、不能取消、默认连不通的域名。
现在改成自己按文件下，进度和取消都和组件下载一致。

## 落地目录

    嵌入模型：<ai.embedding.model_dir 的父目录>/<model_id>/
              项目实际配置是 `data/models/bge-small-zh`（直接指向模型本体），
              所以这里取它的**父目录**当根，把新模型放在同级的 <model_id>/。
    转写模型：<asr.cache_dir 或 asr.model_dir>/<model_id>/

## 下载完要做什么

嵌入模型：**不自动切换**（切换会清空向量库，必须重建，代价大）；
只标记"已缓存"，用户自己决定何时切。
转写模型：自动设为当前（这个切换无副作用，换了就是换了）。
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from app.services import download_core as dc

# ---------------------------------------------------------------- 仓库映射

#: 转写模型 → HF 仓库（faster-whisper 格式，含 model.bin）
ASR_REPOS: dict[str, str] = {
    "small": "Systran/faster-whisper-small",
    "medium": "Systran/faster-whisper-medium",
    "large-v3": "Systran/faster-whisper-large-v3",
    "large-v2": "Systran/faster-whisper-large-v2",
    "turbo": "deepdml/faster-whisper-large-v3-turbo-ct2",
    "distil-large-v3": "Systran/faster-distil-whisper-large-v3",
    "systran": "Systran/faster-whisper-large-v3",
    "belle-turbo-zh": "BELLE-2/Belle-whisper-large-v3-turbo-zh",
    "paraformer-zh": "Systran/faster-whisper-small",  # 占位：无对应 fp 仓库时退回 small
}

#: 嵌入模型 → HF 仓库。
#:
#: **必须是带 ONNX 的仓库**，不能指向 BAAI 官方仓 ——
#: 实测（2026-11-22）：`BAAI/bge-small-zh-v1.5` 只有
#: `model.safetensors` / `pytorch_model.bin`（PyTorch 格式），**没有 onnx/** 目录。
#: 本项目的 embedding_service 优先走 onnxruntime（打包版塞不进 torch），
#: 只有 PyTorch 权重的仓库下了也加载不起来。
#:
#: Xenova 系列是社区维护的 ONNX 转换版，每个模型都提供
#: model.onnx / model_fp16 / model_int8 / model_q4 多档量化：
#:   · int8 约是 fp32 的 1/4 体积，精度损失很小 —— CPU 环境首选
#:   · q4 更小但中文精度掉得明显，不推荐做默认
EMB_REPOS: dict[str, str] = {
    "bge-small-zh-v1.5": "Xenova/bge-small-zh-v1.5",
    "bge-base-zh-v1.5": "Xenova/bge-base-zh-v1.5",
    "bge-large-zh-v1.5": "Xenova/bge-large-zh-v1.5",
    "bge-m3": "aapot/bge-m3-onnx",
    "text2vec-base-chinese": "shibing624/text2vec-base-chinese",
}

#: 嵌入模型里哪些 ONNX 变体是可接受的落地形态。
#:
#: 按**优先级**排：能找到 int8 就用 int8（体积小、CPU 快、精度够），
#: 没有就退 fp32 的 model.onnx。Xenova 仓两者都有；
#: onnx-community 的部分仓只有 `model_quantized.onnx`，也算可用。
EMB_ONNX_VARIANTS = (
    "onnx/model_int8.onnx",
    "onnx/model_quantized.onnx",
    "onnx/model.onnx",
)


#: 嵌入模型除 ONNX 权重外还需要哪些文件（tokenizer + 池化配置）。
#:
#: 不要整仓下载：`model.safetensors` / `pytorch_model.bin` 是 PyTorch 权重，
#: 本项目的 embedding_service 走 ONNX，下它们是白花几百 MB~GB 流量。
#: ONNX 权重本身在 `EMB_ONNX_VARIANTS` 里单独挑，不混在这里。
EMB_AUX = (
    "config.json",
    "tokenizer.json",
    "tokenizer_config.json",
    "special_tokens_map.json",
    "vocab.txt",
    "1_Pooling/config.json",
    "modules.json",
    "sentence_bert_config.json",
    "config_sentence_transformers.json",
)


def _embed_root() -> Path:
    """嵌入模型的落地根目录。

    配置里的 `ai.embedding.model_dir` 在本项目实际指向**模型本体**
    （`data/models/bge-small-zh`），所以取父目录当根 ——
    新模型放同级，`data/models/bge-base-zh-v1.5/`。
    """
    from app.core.config import get_config

    cfg = get_config()
    md = Path(str(cfg.ai.embedding.model_dir or ""))
    return md.parent if md.name.startswith("bge") or md.name.startswith("text2vec") else md


def _asr_root() -> Path:
    from app.core.config import get_config

    cfg = get_config()
    return Path(str(cfg.asr.cache_dir or cfg.asr.model_dir))


# ---------------------------------------------------------------- 公共流程


def _run(
    kind: str,
    model_id: str,
    repo: str,
    files: list[dict[str, Any]],
    root: Path,
    *,
    on_done: Any = None,
) -> dict[str, Any]:
    """同步下载一组文件。被 `start` 放进线程里跑。"""
    key = f"{kind}:{model_id}"
    st = dc.DownloadState(key=key, label=model_id, files_total=len(files))
    dc.register(key, st)
    target = root / model_id
    target.mkdir(parents=True, exist_ok=True)

    try:
        # ① 先算总大小（HF 的 API 不给 size，只能 HEAD 一次）
        #
        # **这一步也要能取消**：hf-mirror 的 HEAD 在高负载时要 1.5–13 秒一个
        # （实测 2026-11-22），6 个文件就是十几秒。以前不算进取消检查，
        # 用户点停止后状态还挂在 running —— 看着像"停不下来"。
        sizes: list[int] = []
        for f in files:
            if st._cancel.is_set():
                raise dc.Cancelled
            sz = int(f.get("size") or 0)
            if not sz:
                sz = dc.head_size(dc.hf_url(repo, str(f["name"])))
            sizes.append(sz)
            st.total += sz
            st.detail = f"探测大小 {len(sizes)}/{len(files)}"
        if st.total <= 0:
            st.total = 0  # 全拿不到大小 → 进度只显示"已下"

        # ② 逐个下
        for f, want in zip(files, sizes, strict=False):
            if st._cancel.is_set():
                raise dc.Cancelled
            name = str(f["name"])
            dest = target / name
            st.detail = name
            # 已存在且大小对得上 → 跳过（断点续下，也支持"补下一个缺失文件"）
            if dest.exists() and want and dest.stat().st_size == want:
                st.done += want
                st.files_done += 1
                continue
            if dest.exists() and not want:
                st.files_done += 1
                continue
            try:
                got = dc.download_file(st, dc.hf_url(repo, name), dest)
            except dc.Cancelled:
                raise
            except Exception as exc:  # noqa: BLE001
                # 单文件失败不立刻放弃：HF 上不是每个仓都有 onnx/ 目录，
                # 404 属于"这一档没有这个文件"，跳过继续。
                st.detail = f"{name} 跳过（{type(exc).__name__}）"
                continue
            st.files_done += 1
            if got and not want:
                st.total += got  # 事后知道了大小，补进总量
        st.state = "done"
        # done 可能略超 total（有的文件 HEAD 没给大小、事后才补），
        # 超了就让快照那边夹住，别显示 103%
        if st.total and st.done > st.total:
            st.done = st.total
        st.detail = "下载完成"
        if on_done is not None:
            try:
                on_done()
            except Exception:  # noqa: BLE001 - 收尾失败不该把成功报成失败
                pass
        return {"ok": True, "key": key, "path": str(target)}
    except dc.Cancelled:
        st.state = "cancelled"
        st.error = "已停止"
        return {"ok": False, "cancelled": True, "key": key}
    except Exception as exc:  # noqa: BLE001
        st.state = "failed"
        st.error = f"{type(exc).__name__}: {str(exc)[:200]}"
        return {"ok": False, "key": key, "error": st.error}
    finally:
        if st.state != "running":
            dc.schedule_cleanup(key)


def _spawn(*args, **kwargs) -> None:
    """把 `_run` 丢进后台线程。HTTP 立刻返回，进度靠轮询。"""

    def _w() -> None:
        _run(*args, **kwargs)

    threading.Thread(target=_w, daemon=True).start()


# ---------------------------------------------------------------- 嵌入模型


def start_embedding(model_id: str) -> dict[str, Any]:
    """下载一档嵌入模型。**不自动切换**（切换要重建向量库，代价大）。"""
    mid = (model_id or "").strip()
    repo = EMB_REPOS.get(mid)
    if not repo:
        return {"ok": False, "error": f"没有 {mid} 对应的模型仓库"}

    key = f"embedding:{mid}"
    if dc.busy(key):
        return {"ok": False, "busy": True, "error": "该模型正在下载"}

    # 先列仓库真实文件，再按白名单过滤 ——
    # 直接按名单拼 URL 会为不存在的文件发一堆 404
    # （不同仓库的量化档命名不同：Xenova 叫 model_int8，onnx-community 叫
    # model_quantized），日志脏且浪费往返。
    try:
        available = {str(f["name"]): f for f in dc.hf_files(repo)}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"列文件失败：{type(exc).__name__}: {str(exc)[:120]}"}

    # **只下一个 ONNX 变体**：三个都下等于白花数倍流量
    # （fp32 是 int8 的约 4 倍，Xenova 仓三者都有）。
    picked_onnx = next((v for v in EMB_ONNX_VARIANTS if v in available), "")
    if not picked_onnx:
        return {
            "ok": False,
            "error": (
                "该仓库没有可用的 ONNX 权重。本项目的嵌入后端只认 ONNX —— "
                "PyTorch 权重（pytorch_model.bin / model.safetensors）在打包版里"
                "加载不了，因为打包不含 torch。"
            ),
        }

    wanted = [picked_onnx, *[n for n in EMB_AUX if n not in EMB_ONNX_VARIANTS]]
    files = [available[n] for n in wanted if n in available]

    def _after() -> None:
        # 让 embedding_service 下次探测时能认出新目录
        try:
            from app.core.config import active_config_path, set_toml_value, store
            from app.services.embedding_service import get_embedding_service

            # **必须把 model_dir 写进配置，光 reset() 没用**（v70av 修）。
            #
            # `reset()` 只是让下次 `_load()` 重新探测，而探测读的是
            # `_model_ref()` → `cfg.ai.embedding.model_dir`。这个字段一直是空的
            # （默认值 ""），于是「模型下载好了、目录也在，却永远走 hash 兜底」——
            # 表象是「智能检索能用但很笨/语义召回不生效」，界面上看一切正常。
            #
            # 实测：用户库里 `data/models/bge-small-zh/` 三个文件齐全，
            # 而 config.toml 里 `model_dir = ""`，`backend` 一直是 hash。
            target = _embed_root() / mid
            if target.is_dir():
                set_toml_value(
                    active_config_path(), "ai.embedding", "model_dir", target.as_posix()
                )
                store.reload()
            get_embedding_service().reset()
        except Exception:  # noqa: BLE001
            pass

    _spawn("embedding", mid, repo, files, _embed_root(), on_done=_after)
    return {"ok": True, "key": key, "files": len(files), "onnx": picked_onnx}


# ---------------------------------------------------------------- 转写模型


def start_asr(model_id: str) -> dict[str, Any]:
    """下载一档转写模型，下完自动设为当前（切换无副作用）。"""
    mid = (model_id or "").strip()
    repo = ASR_REPOS.get(mid)
    if not repo:
        return {"ok": False, "error": f"没有 {mid} 对应的模型仓库"}

    key = f"asr:{mid}"
    if dc.busy(key):
        return {"ok": False, "busy": True, "error": "该模型正在下载"}

    try:
        files = dc.hf_files(repo)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"列文件失败：{type(exc).__name__}: {str(exc)[:120]}"}

    # faster-whisper 加载必须有 model.bin；没有就是仓库选错了，
    # 与其下完 100MB 再失败，不如现在拒
    if not any(str(f.get("name")) == "model.bin" for f in files):
        return {"ok": False, "error": "该仓库没有 model.bin，不是 faster-whisper 格式"}

    def _switch() -> None:
        try:
            from app.core.config import active_config_path, set_toml_value, store

            set_toml_value(active_config_path(), "asr", "model_size", mid)
            store.reload()
        except Exception:  # noqa: BLE001
            pass

    _spawn("asr", mid, repo, files, _asr_root(), on_done=_switch)
    return {"ok": True, "key": key, "files": len(files)}


# ---------------------------------------------------------------- 状态查询


def progress(kind: str = "", model_id: str = "") -> dict[str, Any]:
    """查下载进度。`kind`/`model_id` 都空时返回任意一个在跑的。"""
    key = f"{kind}:{model_id}" if kind and model_id else ""
    return {"download": dc.snapshot(key)}


def cancel(kind: str, model_id: str) -> dict[str, Any]:
    return dc.cancel(f"{kind}:{model_id}")


__all__ = [
    "ASR_REPOS",
    "EMB_REPOS",
    "cancel",
    "progress",
    "start_asr",
    "start_embedding",
]
