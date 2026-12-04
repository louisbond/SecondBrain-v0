"""Embedding 服务：bge-m3 CPU 编码、余弦召回。

对齐 v0.5.0 §6.4 / §9 / P9：
- B 层笔记入库时用（title + ai_summary + 手稿前 500 字）编码，存 `embeddings`；
- 召回：全库余弦 Top-5（排除自身与 A 层）→ `embedding_related`；
- LLM keywords 作为第二查询信号补充召回；
- 核准页用户勾选 → `confirmed_related`；
- embedding 不可用 → 相关召回降级为关键词匹配，不阻塞主流程。

实现：优先用 sentence-transformers / onnxruntime 的 bge-m3；
都不可用时退化为**确定性哈希向量**（可跑通流程但召回质量下降，明确降级告警）。
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import sqlite3
import struct
import threading
from pathlib import Path
from typing import Any

from app.core.config import get_config
from app.core.db import get_db
from app.core.transcript import strip_timestamps

logger = logging.getLogger(__name__)

_TOKEN_RE = re.compile(r"[\u4e00-\u9fff]|[A-Za-z0-9]+")


class EmbeddingService:
    """语义向量服务。"""

    def __init__(self) -> None:
        self.cfg = get_config()
        self.db = get_db()
        self._model: Any = None
        # ONNX 后端状态（不依赖 torch）
        self._onnx_session: Any = None
        self._onnx_tok: Any = None
        self._onnx_inputs: set[str] = set()
        self._onnx_dim = 0
        self._backend = "none"
        self._lock = threading.Lock()
        self._loaded = False
        # 向量快照缓存（批次 2）：键是 (max(rowid), count)，值是按路径排好序的向量。
        # 见 `load_all_vectors()` 里的说明。
        self._vec_cache: tuple[
            tuple[int, int, str], list[tuple[str, list[float]]]
        ] | None = None

    # -- 后端加载 ---------------------------------------------------------
    def _load(self) -> str:
        """加载 embedding 后端，返回后端名。

        顺序：本地模型目录（离线）→ sentence-transformers → transformers → 哈希降级。

        **离线纪律**：这里是纯本地应用，绝不能因为"想加载模型"而联网。
        transformers 的 `from_pretrained("bge-m3")` 会去 huggingface.co
        查 revision，网络不通时**不是失败而是挂住**（实测 socket 建连无限等），
        整个采集流程与单测都卡死在这里。所以先用 `_model_ready()` 判断
        本地到底有没有模型，没有就直接走哈希降级。
        """
        with self._lock:
            if self._loaded:
                return self._backend
            self._loaded = True
            model_ref = self._model_ref()

            if not self._model_ready(model_ref):
                self._backend = "hash"
                return self._backend

            # ONNX 优先：bge-m3 需要 torch + 2GB 权重，打包版塞不进去；
            # bge-small-zh 的 int8 ONNX 只有 24MB，CPU 单条 10ms 级，够用。
            if self._try_load_onnx(model_ref):
                self._backend = "onnx"
                return self._backend

            # 有本地模型：强制离线，避免任何一次 hub 往返
            os.environ.setdefault("HF_HUB_OFFLINE", "1")
            os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")

            try:
                from sentence_transformers import SentenceTransformer  # type: ignore

                self._model = SentenceTransformer(model_ref, device="cpu")
                self._backend = "sentence-transformers"
                return self._backend
            except Exception:
                self._model = None
            try:
                from transformers import AutoModel, AutoTokenizer  # type: ignore

                self._tokenizer = AutoTokenizer.from_pretrained(
                    model_ref, local_files_only=True
                )
                self._torch_model = AutoModel.from_pretrained(
                    model_ref, local_files_only=True
                )
                self._torch_model.eval()
                self._backend = "transformers"
                return self._backend
            except Exception as exc:  # noqa: BLE001
                # v58 / T1.11：原来静默降级 hash，语义召回质量塌陷
                # 但界面上完全看不出来。至少留一条 warning。
                logger.warning(
                    "transformers 模型加载失败，降级为 hash 向量（语义召回不可用）：%s", exc
                )
                self._backend = "hash"
                return self._backend

    def _try_load_onnx(self, ref: str) -> bool:
        """加载本地 ONNX 编码器（torch-free 路径）。

        目录里需要：`tokenizer.json` + 任一 ONNX 权重。

        **ONNX 权重可能在根目录，也可能在 `onnx/` 子目录**（v69k 修）：
          · 本项目部署的 `data/models/bge-small-zh/` 是平铺的（根目录）；
          · 从 HF 的 Xenova / onnx-community 仓下载的模型是
            `onnx/model_int8.onnx`（子目录）。
        原来只找根目录，于是**刚下载完的模型加载不了** ——
        表现是 `backend` 一直是 `hash`（静默降级成哈希兜底），
        界面还显示"已缓存"，用户完全看不出问题在哪。

        维度优先读同目录 `config.json` 的 hidden_size，读不到再看输出张量。
        """
        base = Path(ref)
        if not base.is_dir():
            return False
        model_file = None
        for name in (
            "model_quantized.onnx",
            "model_int8.onnx",
            "model.onnx",
            "onnx/model_quantized.onnx",
            "onnx/model_int8.onnx",
            "onnx/model.onnx",
        ):
            cand = base / name
            if cand.exists():
                model_file = cand
                break
        # tokenizer 也可能在子目录（少数仓放在 onnx/ 同级）
        tok_file = base / "tokenizer.json"
        if not tok_file.exists():
            tok_file = base / "onnx" / "tokenizer.json"
        if model_file is None or not tok_file.exists():
            return False
        try:
            import onnxruntime as ort  # type: ignore
            from tokenizers import Tokenizer  # type: ignore

            tok = Tokenizer.from_file(str(tok_file))
            tok.enable_truncation(max_length=512)
            sess = ort.InferenceSession(
                str(model_file), providers=["CPUExecutionProvider"]
            )
            dim = 0
            # config.json 一般在根目录；Xenova 仓的 onnx/ 子目录里也可能有
            cfg_file = base / "config.json"
            if not cfg_file.exists():
                cfg_file = base / "onnx" / "config.json"
            if cfg_file.exists():
                try:
                    dim = int(
                        json.loads(cfg_file.read_text(encoding="utf-8")).get(
                            "hidden_size"
                        )
                        or 0
                    )
                except Exception:  # noqa: BLE001
                    dim = 0
            if dim <= 0:
                shape = sess.get_outputs()[0].shape
                if isinstance(shape[-1], int):
                    dim = shape[-1]
            self._onnx_tok = tok
            self._onnx_session = sess
            self._onnx_inputs = {i.name for i in sess.get_inputs()}
            self._onnx_dim = dim or 512
            return True
        except Exception:  # noqa: BLE001  加载失败就退回原路径
            self._onnx_session = None
            self._onnx_tok = None
            return False

    def _onnx_encode(self, text: str) -> list[float] | None:
        """BGE 系列用 CLS pooling + L2 归一化（与 sentence-transformers 一致）。"""
        try:
            import numpy as np  # type: ignore

            enc = self._onnx_tok.encode(text)
            ids = np.array([enc.ids], dtype=np.int64)
            feeds: dict[str, Any] = {}
            if "input_ids" in self._onnx_inputs or not self._onnx_inputs:
                feeds["input_ids"] = ids
            else:
                feeds[next(iter(self._onnx_inputs))] = ids
            if "attention_mask" in self._onnx_inputs:
                feeds["attention_mask"] = np.ones_like(ids)
            if "token_type_ids" in self._onnx_inputs:
                feeds["token_type_ids"] = np.zeros_like(ids)
            out = self._onnx_session.run(None, feeds)[0]
            vec = np.asarray(out)[0, 0, :]  # [batch, seq, hidden] → CLS
            norm = float(np.linalg.norm(vec))
            if norm <= 0.0:
                return None
            return [float(x) for x in (vec / norm).tolist()]
        except Exception:  # noqa: BLE001
            return None

    @staticmethod
    def _model_ready(ref: str) -> bool:
        """本地到底有没有这个模型（有才允许尝试加载）。

        - `ref` 是目录 → 直接看目录在不在（用户自己放的模型）；
        - `ref` 是裸模型名 → 看 HF 缓存里有没有，没有就别去联网。
        """
        if not ref:
            return False
        if Path(ref).exists():
            return True
        try:
            from huggingface_hub import constants  # type: ignore

            cache = Path(constants.HF_HUB_CACHE)
        except Exception:
            cache = Path.home() / ".cache" / "huggingface" / "hub"
        return (cache / f"models--{ref.replace('/', '--')}").exists()

    def _model_ref(self) -> str:
        """模型引用：优先本地目录（离线可用），否则用模型名。"""
        local_dir = self.cfg.ai.embedding.model_dir
        if local_dir and Path(local_dir).exists():
            return str(local_dir)
        return self.cfg.ai.embedding.model

    def available(self) -> bool:
        """是否可用真实模型（hash 后端仍可用于流程测试）。"""
        backend = self._load()
        return backend in ("sentence-transformers", "transformers", "onnx")

    def reset(self) -> None:
        """丢掉已加载的模型与**已缓存的配置**，下次 `_load()` 重新探测。

        **什么时候必须调**（v69k）：刚下载完一档嵌入模型 / 刚切换模型档位之后。

        两样东西都要清，少一样就出问题：
          · 模型对象（onnx session / SentenceTransformer）：不清会继续用旧权重；
          · **`self.cfg` 快照**：它在 `__init__` 时 `get_config()` 拿的是**对象引用**，
            但 `store.reload()` 会**新建**一个 AppConfig 替换旧的 —— 本实例手里的
            `self.cfg` 还指着旧对象。于是 `_model_ref()` 读到旧的 model_dir，
            刚下好的模型永远加载不到（实测现象：`backend` 一直是 `hash`）。
        """
        from app.core.config import get_config as _get_cfg

        with self._lock:
            self.cfg = _get_cfg()  # ← 关键：重新绑定，别用旧快照
            self._loaded = False
            self._backend = "none"
            self._model = None
            self._onnx_session = None
            self._onnx_tok = None
            self._onnx_inputs = set()
            self._onnx_dim = 0

    @property
    def backend(self) -> str:
        return self._load()

    # -- 编码 -------------------------------------------------------------
    def encode(self, text: str) -> list[float] | None:
        """编码为向量。返回 None 表示不可用。"""
        text = (text or "").strip()
        if not text:
            return None
        backend = self._load()
        if backend == "onnx":
            return self._onnx_encode(text)
        if backend == "sentence-transformers":
            try:
                vec = self._model.encode(text, normalize_embeddings=True)
                return [float(x) for x in vec]
            except Exception as exc:  # noqa: BLE001
                logger.warning("sentence-transformers 编码失败：%s", exc)
                return None
        if backend == "transformers":
            try:
                import torch  # type: ignore

                with torch.no_grad():
                    inputs = self._tokenizer(
                        text, return_tensors="pt", truncation=True, max_length=512
                    )
                    output = self._torch_model(**inputs)
                    cls = output.last_hidden_state[:, 0]
                    vec = torch.nn.functional.normalize(cls, dim=-1)[0]
                return [float(x) for x in vec.tolist()]
            except Exception as exc:  # noqa: BLE001
                logger.warning("transformers 编码失败：%s", exc)
                return None
        return self._hash_encode(text)

    def _hash_encode(self, text: str) -> list[float]:
        """确定性哈希向量（降级后端）。

        用字符二元组哈希投影到固定维度，语义相关性弱，但流程可跑通。
        """
        dim = self.cfg.ai.embedding.dim
        tokens = _TOKEN_RE.findall(text.lower())
        if not tokens:
            tokens = list(text[:200])
        vec = [0.0] * dim
        grams: list[str] = []
        for tok in tokens:
            grams.append(tok)
        joined = "".join(tokens)
        grams.extend(joined[i : i + 2] for i in range(len(joined) - 1))
        for gram in grams:
            digest = hashlib.blake2b(gram.encode("utf-8"), digest_size=8).digest()
            idx = int.from_bytes(digest[:4], "big") % dim
            sign = 1.0 if digest[4] % 2 == 0 else -1.0
            vec[idx] += sign
        norm = math.sqrt(sum(v * v for v in vec))
        if norm > 0:
            vec = [v / norm for v in vec]
        return vec

    # -- 存取 -------------------------------------------------------------
    @staticmethod
    def pack(vector: list[float]) -> bytes:
        return struct.pack(f"<{len(vector)}f", *vector)

    @staticmethod
    def unpack(blob: bytes) -> list[float]:
        count = len(blob) // 4
        return list(struct.unpack(f"<{count}f", blob[: count * 4]))

    def save_vector(self, note_path: str, vector: list[float]) -> None:
        from app.core.vault import now_iso

        def _run(conn: sqlite3.Connection) -> None:
            conn.execute(
                "INSERT INTO embeddings(note_path, vector, model, updated_at) "
                "VALUES(?,?,?,?) ON CONFLICT(note_path) DO UPDATE SET "
                "vector=excluded.vector, model=excluded.model, updated_at=excluded.updated_at",
                (
                    note_path,
                    self.pack(vector),
                    f"{self.cfg.ai.embedding.model}@{self.backend}",
                    now_iso(),
                ),
            )

        self.db.write(_run)
        # 显式失效：`updated_at` 只到秒，同一秒内连改两篇时版本号不变，
        # 光靠 `_vectors_version()` 会命中旧快照。
        self.invalidate_vector_cache()

    def load_all_vectors(self) -> list[tuple[str, list[float]]]:
        """整表读向量（带进程内快照缓存）。

        **为什么必须缓存**（批次 2）：普通搜索原来只走 BM25，不碰这张表；
        接入向量召回后**每次搜索**都会走这里，而它原来是"全表读 + 全量
        `struct.unpack`"。1000 篇 × 512 维还好，5000 篇就是每次搜索白读
        10MB 二进制并反序列化 —— 笔记越多搜索越慢，与"搜索应该瞬时"矛盾。

        **失效判据见 `_vectors_version()`**：`max(rowid)` + `COUNT(*)` +
        `MAX(updated_at)` 三个一起看，覆盖增/删/改三种情况。代价是每次搜索
        多一条聚合 `SELECT`（微秒级），换来不读整表。
        """
        version = self._vectors_version()
        cached = self._vec_cache
        if cached is not None and cached[0] == version:
            return cached[1]

        rows = self.db.query(
            "SELECT note_path, vector FROM embeddings ORDER BY note_path"
        )
        out: list[tuple[str, list[float]]] = []
        for row in rows:
            blob = row["vector"]
            if not blob:
                continue
            out.append((str(row["note_path"]), self.unpack(blob)))
        self._vec_cache = (version, out)
        return out

    def _vectors_version(self) -> tuple[int, int, str]:
        """向量表版本号 `(max rowid, 行数, 最新 updated_at)`。

        **为什么三个都要**（失效判据漏一个就会有"重新生成向量后搜索还用旧语义"）：
          · `max(rowid)` + `COUNT(*)` 抓增/删；
          · `MAX(updated_at)` 抓 **UPSERT 改向量** —— `save_vector` 用的是
            `ON CONFLICT(note_path) DO UPDATE`，rowid 和行数**都不变**。
        `updated_at` 只到秒，同一秒内连续改两次会漏，所以 `save_vector`
        里另外显式调一次 `invalidate_vector_cache()` 兜底。
        """
        row = self.db.query_one(
            "SELECT COALESCE(MAX(rowid), 0) AS mx, COUNT(*) AS c, "
            "       COALESCE(MAX(updated_at), '') AS ts FROM embeddings"
        )
        if row is None:
            return (0, 0, "")
        return (int(row["mx"] or 0), int(row["c"] or 0), str(row["ts"] or ""))

    def invalidate_vector_cache(self) -> None:
        """丢掉向量快照（写路径改完全表后调；版本号通常也能自愈，这是保险）。"""
        self._vec_cache = None

    def search_vector_batch(
        self,
        vector: list[float],
        *,
        paths: set[str] | None = None,
        top_k: int = 200,
        min_score: float = 0.0,
    ) -> dict[str, float]:
        """只算余弦、不查 notes 表，返回 {note_path: 相似度}。

        **与 `search_vector()` 的分工**：那个是给「找相似」用的完整封装
        （自己查标题/层级、自己拼 wikilink、每次都对每个候选查一次
        `SELECT ... FROM notes WHERE note_path = ?`）。普通搜索**已经有**
        BM25 那一路把标题/层级带出来了，再查一遍是 N+1。

        这里只做纯计算：快照 → 过滤 → 余弦 → 阈值 → Top-K。
        """
        candidates = self.load_all_vectors()
        if not candidates:
            return {}

        scored: list[tuple[float, str]] = []
        for path, vec in candidates:
            if paths is not None and path not in paths:
                continue
            score = self._cosine(vector, vec)
            if score > min_score:
                scored.append((score, path))
        if not scored:
            return {}
        scored.sort(key=lambda x: (-x[0], x[1]))
        return {path: round(s, 4) for s, path in scored[:top_k]}

    # -- 召回 -------------------------------------------------------------
    def _cosine(self, a: list[float], b: list[float]) -> float:
        if not a or not b or len(a) != len(b):
            return 0.0
        dot = sum(x * y for x, y in zip(a, b, strict=True))
        na = math.sqrt(sum(x * x for x in a))
        nb = math.sqrt(sum(y * y for y in b))
        if na == 0 or nb == 0:
            return 0.0
        return dot / (na * nb)

    def search_vector(
        self, vector: list[float], top_k: int = 5, exclude: set[str] | None = None
    ) -> list[dict[str, Any]]:
        """余弦 Top-K 召回。"""
        exclude = exclude or set()
        candidates = self.load_all_vectors()
        if not candidates:
            return []

        # 排除 A 层（只有 B/C 层参与召回）
        valid_paths = {
            str(r["note_path"])
            for r in self.db.query("SELECT note_path FROM notes")
        }

        scored: list[tuple[float, str]] = []
        for path, vec in candidates:
            if path in exclude:
                continue
            if valid_paths and path not in valid_paths:
                continue
            score = self._cosine(vector, vec)
            if score > 0:
                scored.append((score, path))

        scored.sort(key=lambda x: x[0], reverse=True)
        results: list[dict[str, Any]] = []
        for score, path in scored[:top_k]:
            row = self.db.query_one(
                "SELECT note_path, title, level FROM notes WHERE note_path = ?", (path,)
            )
            results.append(
                {
                    "note_path": path,
                    "title": str(row["title"]) if row else path,
                    "level": str(row["level"]) if row else "",
                    "score": round(score, 4),
                    "wikilink": f"[[{Path(path).stem}]]",
                    "reason": "embedding 相似度",
                }
            )
        return results

    # -- 业务封装 ---------------------------------------------------------
    def related_for_item(self, item_id: int, top_k: int = 5) -> list[dict[str, Any]]:
        """B 层入库时召回相关笔记（§6.4）。"""
        row = self.db.query_one(
            "SELECT title, ai_summary, raw_text, inbox_path FROM items WHERE id = ?",
            (item_id,),
        )
        if row is None:
            return []
        text = " ".join(
            [
                str(row["title"] or ""),
                str(row["ai_summary"] or ""),
                str(row["raw_text"] or "")[:500],
            ]
        ).strip()
        if not text:
            return []
        vector = self.encode(text)
        if vector is None:
            return []
        return self.search_vector(vector, top_k=top_k)

    def similar_notes(self, note_path: str, top_k: int = 10) -> list[dict[str, Any]]:
        """找相似笔记。"""
        row = self.db.query_one(
            "SELECT vector FROM embeddings WHERE note_path = ?", (note_path,)
        )
        if row is None or not row["vector"]:
            return []
        vector = self.unpack(row["vector"])
        return self.search_vector(vector, top_k=top_k, exclude={note_path})

    def similar_to_text(self, text: str, top_k: int = 5) -> list[dict[str, Any]]:
        """文本 → 相似笔记（C 层灵感推荐）。"""
        vector = self.encode(text)
        if vector is None:
            return []
        return self.search_vector(vector, top_k=top_k)

    def similar_to_incoming(
        self, url: str, title: str, top_k: int = 3
    ) -> list[dict[str, Any]]:
        """入库前的向量软提示（相似度 > 0.85）。"""
        if not title:
            return []
        vector = self.encode(title)
        if vector is None:
            return []
        return self.search_vector(vector, top_k=top_k)

    def embed_note_by_item(self, item_id: int) -> None:
        """为某条目生成 embedding。

        v69h 修了两个让它**永远不产生向量**的问题（实测 `embeddings` 表 0 行）：

        ① **不含正文**。以前只拼 `title + ai_summary + manuscript`，
           而采集阶段这两个字段都是空的（还没加工），于是 text 基本只有标题。
           现在把 `raw_text` 也算进去 —— 采集阶段真正有信息量的就是它。

        ② **采集阶段直接 return**。以前 `if not processed_path: return`，
           而 processed_path 要等 B 层核准才有 —— 也就是说采集完成后
           这条素材**根本不会拥有向量**，智能检索永远搜不到采集内容。
           现在：有 B 层就存到 B 层路径（原有行为），
           没 B 层就存到 **A 层 md 路径**（inbox_path），这样"刚采完就能语义搜到"。

        A 层和 B 层各有一份向量是刻意的：B 层是提炼稿（有摘要和手稿），
        A 层是原文（有完整转写）。两篇在不同层级，各自参与检索互不干扰。
        """
        # **items 表没有 personal_summary 列**（手稿存在 notes 表和 B 层 md 里），
        # 原来查这一列必然抛 OperationalError → 每次入库的 embed 任务都失败，
        # 「相关笔记推荐」永远是空的。
        row = self.db.query_one(
            "SELECT title, ai_summary, processed_path, inbox_path, raw_text FROM items "
            "WHERE id = ?",
            (item_id,),
        )
        if row is None:
            return

        # 手稿从本条目对应的 B 层 md 里读
        manuscript = ""
        processed_path = str(row["processed_path"] or "").strip()
        if processed_path:
            try:
                from app.core import vault as vault_mod

                note = vault_mod.read_note(Path(processed_path))
                if note is not None:
                    manuscript = str(note.frontmatter.get("personal_summary") or "")[:500]
            except Exception:  # noqa: BLE001 - 读不到手稿不该让整个 embed 失败
                manuscript = ""

        text = " ".join(
            [
                str(row["title"] or ""),
                str(row["ai_summary"] or ""),
                manuscript,
                # 采集阶段的关键内容（转写/抓取的正文），截断防超长
                str(row["raw_text"] or "")[:2000],
            ]
        ).strip()
        if not text:
            return
        vector = self.encode(text)
        if vector is None:
            return

        # **必须写回本条目自己的笔记**，不能写"最近入库的任意一篇"
        # （原来取 `ORDER BY reviewed_at DESC LIMIT 1`，连续入库会互相覆盖）。
        #
        # 优先 B 层（加工后的提炼稿）；没有 B 层就写 A 层原文 ——
        # 采集刚完成时就是这种情况，不写的话语义检索搜不到。
        target = processed_path or str(row["inbox_path"] or "").strip()
        if not target:
            return
        self.save_vector(target, vector)

    def rebuild_all(self, progress: Any = None) -> dict[str, Any]:
        """全库向量重建。"""
        rows = self.db.query(
            "SELECT n.note_path, n.title FROM notes n WHERE n.level IN ('processed','note')"
        )
        count = 0
        for index, row in enumerate(rows):
            path = str(row["note_path"])
            note = None
            try:
                from app.core import vault as vault_mod

                note = vault_mod.read_note(Path(path))
            except Exception:
                note = None
            if note is None:
                continue
            text = " ".join(
                [
                    note.title,
                    note.summary,
                    note.manuscript[:500],
                    # v70ai（批次 3）：先剥时间码再截断。`- [mm:ss] ` 每行
                    # 11 个字符，1500 字预算里会白占约 44%，向量实际看到的
                    # 正文量腰斩 —— 剥掉后同样的预算能覆盖两倍内容。
                    strip_timestamps(note.body)[:1500],
                ]
            ).strip()
            if not text:
                continue
            vector = self.encode(text)
            if vector is None:
                break
            self.save_vector(path, vector)
            count += 1
            if progress:
                progress(index + 1, len(rows))
        return {"ok": True, "count": count, "backend": self.backend}

    def embed_note(self, note_path: str) -> bool:
        """为单个笔记生成向量。

        v69f：**给标题和标签加权**（用户要求「给笔记正文也做 embedding 时
        加入标题/标签权重」）。

        为什么需要加权：bi-encoder 把整段文本压成一个向量，
        若正文很长（1500 字），标题的 10 个字只占 0.7% 的 token，
        语义会被正文稀释 —— 一篇标题是「卡片盒笔记法的核心」、
        正文大量举例的文章，向量会偏向"举例的内容"而不是"卡片盒"。
        用户搜「卡片盒」时排不上来。

        做法是不引入新模型的最朴素方案：**按权重重复拼接**。
        bge 这类模型的向量是 token 的池化结果，同一段文字出现 3 次
        对向量的影响远大于出现 1 次，等价于提高了它在池化中的权重。
        这比"手工加权求和多个向量"更稳（不用猜归一化方式），
        也比微调一个带权模型便宜得多（CPU 机器上不现实）。

        | 字段 | 权重 | 理由 |
        |---|---|---|
        | 标题 | ×3 | 标题是作者对全文的最高度概括 |
        | 标签 | ×2 | 用户手工打的标签是**显式**主题标记 |
        | 分区 | ×2 | 同上，分区也是用户显式归类 |
        | 摘要 | ×1 | 已是压缩过的正文 |
        | 手稿 | ×1 | 用户自己的判断，价值高但不必压过标题 |
        | 正文 | ×1（截 1500 字） | 只是补充细节 |
        """
        from app.core import vault as vault_mod

        note = vault_mod.read_note(Path(note_path))
        if note is None:
            return False

        title = str(note.title or "").strip()
        tags = " ".join(str(t) for t in (note.tags or []) if str(t).strip())
        parts = " ".join(str(p) for p in (note.partitions or []) if str(p).strip())
        body = strip_timestamps(str(note.body or ""))[:1500]

        # 按权重重复拼接（见上面 docstring 的取舍说明）
        segments: list[str] = []
        if title:
            segments.extend([title, title, title])  # ×3
        if tags:
            segments.extend([tags, tags])  # ×2
        if parts:
            segments.extend([parts, parts])  # ×2
        if note.summary:
            segments.append(str(note.summary))
        if note.manuscript:
            segments.append(str(note.manuscript)[:500])
        if body:
            segments.append(body)

        text = " ".join(segments).strip()
        if not text:
            return False
        vector = self.encode(text)
        if vector is None:
            return False
        self.save_vector(note_path, vector)
        return True


_embedding: EmbeddingService | None = None


def get_embedding_service() -> EmbeddingService:
    global _embedding
    if _embedding is None:
        _embedding = EmbeddingService()
    return _embedding
