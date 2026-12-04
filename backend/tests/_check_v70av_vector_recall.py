"""批次 2 实测：普通搜索接向量召回前后的对比（v70av）。

不启服务、不碰真实库写入 —— 只读运行目录的库，逐条打印
「纯 BM25」与「BM25 + 向量 + rerank」的首条与耗时，验证三件事：

1. 语义查询（字面无重叠）能不能找对；
2. 精确词查询会不会被语义带偏；
3. 单次搜索耗时是不是仍在毫秒级（§9.3 预估 10ms 以内）。

用法：

    ../.venv/Scripts/python.exe tests/_check_v70av_vector_recall.py
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

# 指向**运行目录**的真实库（只读）。不设这两个环境变量会回退到源码树的空 vault。
REAL_HOME = Path("D:/AllDocument666/Systems666/SecondBrain")
os.environ.setdefault("SECOND_BRAIN_HOME", str(REAL_HOME))
os.environ.setdefault("SECOND_BRAIN_CONFIG", str(REAL_HOME / "config.toml"))

QUERIES = [
    # 语义型：字面与目标笔记无重叠（§9.1 实测关键词找错的那些）
    "餐厅生意不好怎么办",
    "年轻人创业融资",
    "效率太低怎么改进",
    # 精确词：必须不被语义带偏
    "翻台",
    "赵长鹏",
    "这是我",
    # 完全不存在的词：两条通道都应该 0 条
    "zzz不存在的词qqq",
]


def main() -> int:
    from app.core.config import get_config
    from app.services.embedding_service import get_embedding_service
    from app.services.search_service import get_search_service

    cfg = get_config()

    # 运行目录的 config.toml 里 `model_dir` 是空的 → 会退化成 hash 向量
    # （"语义召回不可用"，测出来的全是假绿）。这里只在**内存里**指向
    # 已下载的模型，不写回配置文件。
    if not cfg.ai.embedding.model_dir:
        local = Path(cfg.vault.path).parent / "data" / "models" / "bge-small-zh"
        if local.exists():
            cfg.ai.embedding.model_dir = local
            print(f"[!] config 里 model_dir 为空，本次仅在内存指向 {local}")
            print("    （界面上「嵌入模型」没启用时，语义召回会静默降级）")
    else:
        print(f"model_dir: {cfg.ai.embedding.model_dir}")

    print(f"vault   : {cfg.vault.path}")
    print(f"embedding: backend={get_embedding_service().backend} "
          f"available={get_embedding_service().available()}")
    print(f"[search] vector_recall={cfg.search.vector_recall} "
          f"min_score={cfg.search.vector_min_score} top_k={cfg.search.vector_top_k}")
    print()

    svc = get_search_service()
    # 冷启动一次（ONNX 模型加载 640ms 只发生一次），不计入下面的耗时
    svc.search("预热")

    for q in QUERIES:
        print(f"── {q} " + "─" * max(0, 40 - len(q)))

        cfg.search.vector_recall = False
        t0 = time.time()
        base = svc.search(q, limit=10)
        base_ms = (time.time() - t0) * 1000

        cfg.search.vector_recall = True
        t0 = time.time()
        fused = svc.search(q, limit=10)
        fuse_ms = (time.time() - t0) * 1000

        def head(r: dict) -> str:
            rs = r.get("results") or []
            if not rs:
                return "（0 条）"
            top = rs[0]
            return f"{str(top.get('title'))[:34]}  score={top.get('score')}"

        print(f"  纯 BM25   {base_ms:6.1f}ms  total={base['total']:<3}  {head(base)}")
        print(f"  含向量    {fuse_ms:6.1f}ms  total={fused['total']:<3}  {head(fused)}")
        d = fused.get("diag") or {}
        print(f"             diag: 关键词独有={d.get('lexical_only')} "
              f"向量独有={d.get('vector_only')} 两路都中={d.get('both')} "
              f"fuse={fused.get('fuse_ms')}ms")
        if fused.get("degraded"):
            print("             （本次 strict 未命中，结果来自 OR 降级）")
        print()

    print("=== 逐条明细（含向量那一路，看排序理由）")
    for q in QUERIES[:3]:
        cfg.search.vector_recall = True
        r = svc.search(q, limit=5)
        print(f"── {q}")
        for i, item in enumerate(r.get("results") or [], 1):
            print(f"  {i}. {str(item.get('title'))[:40]:42} "
                  f"score={item.get('score')} engine={item.get('engine')} "
                  f"why={item.get('rank_reason')}")
        print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
