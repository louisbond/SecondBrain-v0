"""采集解析层：粘贴文本 → 结构化链接 + 去重判断（批次 6 第 1 步）。

## 为什么单独一层

`ingest_service.py` 原来 1532 行、同时干 7 件事（解析 / 去重 / md 写入 /
队列投递 / 审阅查询 / 统计 / 补正文）。改任何一处都要通读 1532 行，
是「改了一边漏另一边」的主要原因。

这一步先把**纯判断**的部分搬出来 —— 它只读数据库、只回答案，
不写任何东西。所以它是最安全的一块：出问题最坏情况是"判断错了"，
不会毁数据。

## 和 `app/core/parser.py` 的分工（别搞混）

| 模块 | 管什么 | 有没有 DB |
|---|---|---|
| `core/parser.py` | **纯文本 → 链接**：正则抽取、平台识别、规范化、BV 号 | 无 |
| 本模块 | **链接 + 库 → 该不该收**：已存在？死记录？短链要展开吗？ | 只读 |

`core/parser.py` 早就是独立纯函数模块了（479 行，有单独测试）。
这一层补的是"拿到链接之后、真正写入之前"的判断。

## 为什么把 `record_alive` 放这里

它决定「source_url 命中的那条记录还算不算数」。这是**去重语义**的一部分：
一条 md 已被删掉的死记录如果判成"活着"，用户重新采同一个链接就会被
静默跳过、永远进不来（2026-11-23 用户的真实反馈）。
它不是写操作，属于本层。
"""

from __future__ import annotations

from typing import Any

from app.core.parser import (
    ParsedLink,
    canonical_source_url,
    is_short_link,
    parse_links,
)


def parse(text: str) -> list[ParsedLink]:
    """粘贴文本 → 链接列表（含平台、标题、原始位置）。

    只是 `core.parser.parse_links` 的转发 —— 保留这层是为了调用方
    （`IngestService`）不必知道底层实现，将来要换解析器只改这里。
    """
    return parse_links(text)


def existing_map(db: Any) -> dict[str, dict[str, Any]]:
    """库里**还活着**的 `source_url`（小写）→ 条目摘要。

    为什么键要小写：`canonical_source_url` 产出的 URL 大小写不敏感
    （B 站的 BV 号、YouTube 的 v= 参数都可能被用户手改成大写），
    不统一小写会让"同一条链接"判成两条。

    为什么全量取：采集页预览一次最多几十个链接，涉及的表也只有 items；
    为了几十条去写一条 `WHERE source_url IN (...)` 反而要处理 SQL 长度
    与参数拼接。条目量大到几万条时再改成按需查询。

    ## v71aa（用户 2026-12-01）：「删除了的文件再导入还是显示已存在」

    这里以前**不过 `record_alive`**，把所有记录都当成"已存在"。
    而 `dedupe.exact_hit` 是过 `record_alive` 的 —— 于是同一份数据
    在两条路径上得出相反结论：

      · 预览列表说「已存在」（`existing_map` 的锅）
      · 真提交时又放行了（`exact_hit` 判死记录为不存在）

    用户看到的就是"明明删干净了，导入还说过存在"。
    现在两边统一走 `record_alive`。

    注意 `SELECT *` 是必须的：`record_alive` 要读 raw_text / inbox_path，
    只选 id/title/status 会让它永远判"没路径、没正文"→ 全部判死，
    反过来把真记录也放行成新采集，制造重复。
    """
    rows = db.query("SELECT * FROM items")
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        url = r["source_url"]
        if not url:
            continue
        entry = dict(r)
        if not record_alive(entry):
            continue
        out[str(url).lower()] = {
            "id": entry["id"],
            "title": entry["title"],
            "status": entry["status"],
            "platform": entry["platform"],
        }
    return out


def preview(text: str, db: Any, batch_limit: int) -> dict[str, Any]:
    """采集页预览：解析 + 标记「已存在」。

    返回的每条带 `canonical_url` / `existing` / `existing_id`，
    前端据此把重复项标灰并显示"已存在（当前状态）"。
    """
    links = parse(text)
    existing = existing_map(db)
    items: list[dict[str, Any]] = []
    for link in links:
        canonical = canonical_source_url(link.url, link.platform)
        info = link.to_dict()
        info["canonical_url"] = canonical
        info["existing"] = existing.get(canonical.lower())
        info["existing_id"] = existing.get(canonical.lower(), {}).get("id")
        items.append(info)
    return {
        "items": items,
        "count": len(items),
        "batch_limit": batch_limit,
        "over_limit": len(items) > batch_limit,
    }


def expand_if_needed(url: str, platform: str, timeout: int) -> str:
    """短链展开（b23.tv / v.douyin.com 等）。

    短链不展开就得不到规范化 source_url，精确去重会直接失效
    （同一个视频的短链和长链会被当成两条）。所以在提交前展开。

    展开失败时**保留原链接**并继续 —— 抓取阶段还会再试一次，
    在这里抛异常会让整批提交失败，代价远大于"少展开一条"。
    """
    if not is_short_link(url):
        return url
    try:
        from app.adapters import get_adapter

        adapter = get_adapter(platform, timeout=timeout)
        if adapter is not None:
            # v58 / T2.7：批量 100 条短链 = 100 个 httpx.Client 泄漏 ——
            # adapter 用完必须 close（连接池 + TLS 上下文）。
            try:
                return adapter.expand(url) or url
            finally:
                try:
                    adapter.close()
                except Exception:  # noqa: BLE001 - 关闭失败不影响展开结果
                    pass
    except Exception:  # noqa: BLE001 - 展开失败不该阻断提交
        pass
    return url


def record_alive(row: Any) -> bool:
    """这条 items 记录还"算存在"吗（v70k，用户 2026-11-23）。

    ## 为什么必须校验文件

    用户报：「源文件已被删除的任务，这里显示已存在，逻辑有问题」。
    实测他的库：id=3（reviewed）和 id=5（pending_review）的 A 层 md
    **已经不存在了**，但 items 记录还在，于是：

      · 去重按 `source_url` 命中这条死记录 → 判定「已存在，跳过」
      · 而它的内容早就没了，重新采集也进不来
      · 用户看到 5 个文件全是「已存在，跳过」，审阅区却空着

    判据（v70m 收紧，上一版不够彻底）：

      · `queued` / `extracting` —— 还没落盘，不能用文件判定，算活着
      · **`inbox_path` 有值但文件不存在 → 死记录**（无论 raw_text 在不在）
      · `inbox_path` 为空 → 退化成看 raw_text 是否有内容
      · 其他情况 → 看 md 是否真的存在

    上一版写的是「有正文 **或** md 在就算活着」，等于只要 DB 里还有
    raw_text 就永远判活 —— 而用户删掉的正是 md 文件，DB 正文还在，
    于是 5 个文件继续被判「已存在跳过」。用户 2026-11-24 直接指出
    「所有文件我都删了，解析时还是跳过了三个文件」。

    :param row: 至少含 status / raw_text / inbox_path 的映射
    """
    entry_status = str(row.get("status") or "")
    # 还没落盘的状态不能用文件判定
    if entry_status in ("queued", "extracting"):
        return True
    path = str(row.get("inbox_path") or "").strip()
    if path:
        # 有路径就必须真在 —— 文件被删就是死记录。
        # 用共享判定：相对 vault 的路径不能按 cwd 解析（见 md_check 说明）
        from app.core.md_check import md_exists

        return md_exists(path)
    # 没路径（比如只有 DB 正文的手工条目）：退化成看正文
    return len(str(row.get("raw_text") or "").strip()) > 0
