"""v71al：分区树展示口径与样式的源码契约。"""
from __future__ import annotations

from pathlib import Path

FE = Path(__file__).resolve().parent.parent.parent / "frontend" / "src"


def test_manage_vocab_uses_root_count_and_disk_count() -> None:
    text = (FE / "views" / "manage" / "ManageVocab.vue").read_text(encoding="utf-8")
    assert "全部分区（含子级）" in text
    assert "partTree.length" in text
    assert "node.disk_count ?? node.count" in text
    assert "child.disk_count ?? child.count" in text
    assert ".tree-count" in text and ".tree-row.child" in text


def test_all_partition_counts_share_disk_field() -> None:
    for rel in (
        "components/home/SearchFilters.vue",
        "composables/review/usePartitionsTags.js",
    ):
        text = (FE / rel).read_text(encoding="utf-8")
        assert "node.disk_count ?? node.count" in text, f"{rel} 没有统一到磁盘口径"
