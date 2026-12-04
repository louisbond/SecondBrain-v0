"""zhconv vs zhconv-rs 逐字对比（v67 换库前的准入测试）。

**为什么要这么测**：换繁简库最大的风险是"看起来都对，但某类字改坏了"。
例如 zhconv 把「乾」在「乾淨」里转成「干净」，但单独的「乾」（乾坤/乾隆）
不该转。这类差异只在特定词境出现，抽样看几句是发现不了的。

所以这里准备一批**带坑的样本**（一简对多繁、异体字、专有名词、地区词），
两边都转一遍，逐条比对，把差异全部打印出来。

判定口径：**只要 zhconv-rs 没有变差就通过**。个别地方 rs 更准是可接受，
但任何"rs 转错而 zhconv 转对"都必须单独列出，由人拍板。

跑法：
    cd backend && ../.venv/Scripts/python.exe ../scripts/compare_t2s.py
"""

from __future__ import annotations

import time
from typing import Any

# 带坑的样本：每条都注明"坑在哪"
SAMPLES: list[tuple[str, str]] = [
    # --- 一简对多繁：最容易转错的一类 ---
    ("頭髮很長，他發現了這個問題", "髮/發 同简化为「发」，不能互串"),
    ("乾乾淨淨的乾隆皇帝在乾坤之間", "乾=干/乾(gan)/乾(qian) 三种读法"),
    ("後來我們討論關於電腦網路的設計", "基本形近"),
    ("這個軟體的界面設計很漂亮", "台湾用词：軟體/介面"),
    ("他隻身一人隻身前往", "隻 vs 只"),
    ("鬆了一口氣，變得輕鬆", "鬆/松"),
    ("鐘錶店的鐘聲響起", "鐘/鍾 都简化为「钟」"),
    ("藝術家的藝业", "藝/艺"),
    ("複雜的問題需要複雜的解法", "複/复"),
    ("臺灣的高雄市", "台湾地名"),
    # --- 异体/生僻 ---
    ("憂鬱的臺灣烏龜", "经典测试句"),
    ("麵條與麵包", "麵/面"),
    ("鬥爭與戰鬥", "鬥/斗"),
    ("萬里長城萬里路", "萬/万"),
    # --- 专有名词（不该被乱转）---
    ("賈伯斯在矽谷吃漢堡", "人名+地名，台湾译名"),
    ("比爾蓋茲創辦微軟", "人名+公司"),
    # --- 中英混排 / 数字 / 标点 ---
    ("Python 3.13 的 asyncio.to_thread 很好用", "纯英文不该动"),
    ("他說：「這是個問題！」", "全角标点"),
    # --- 长句（真实转写风格）---
    (
        (
            "我們剛才討論的這個問題呢，其實核心在於怎麼樣把一個複雜的系統"
            "拆解成可以驗證的小塊，然後逐個擊破，這樣才能保證整體的穩定性。"
        ),
        "口语化长句，接近 ASR 输出",
    ),
]


def zhconv_convert(text: str) -> str:
    from zhconv import convert

    return convert(text, "zh-cn")


def rs_convert(text: str) -> str:
    """zhconv_rs_opencc 的调用方式。

    实测确认的 API（0.4.2）：
      · 模块名 `zhconv_rs_opencc`（pip 包名是 zhconv-rs-opencc）
      · 函数 `zhconv(text, target)` —— 不是 convert
      · target 用 BCP-47 标签：zh-Hans（只转字形）/ zh-CN（含大陆用词）

    这里用 zh-CN，与 zhconv 的 'zh-cn' 语义对齐（都含地区词替换）。
    """
    import zhconv_rs_opencc

    # 模块名是 zhconv_rs_opencc（不是 zhconv_rs）；函数名 zhconv，不是 convert
    return zhconv_rs_opencc.zhconv(text, "zh-CN")


def bench(fn: Any, text: str, rounds: int = 20) -> float:
    """返回平均耗时（毫秒）。先跑一次预热，排除首次加载字典的开销。"""
    fn(text)
    t0 = time.perf_counter()
    for _ in range(rounds):
        fn(text)
    return (time.perf_counter() - t0) / rounds * 1000


def main() -> int:
    print("=" * 78)
    print("1) 逐条对比")
    print("=" * 78)

    diffs: list[tuple[str, str, str, str]] = []
    for text, note in SAMPLES:
        a = zhconv_convert(text)
        b = rs_convert(text)
        flag = "同" if a == b else "异"
        if a != b:
            diffs.append((text, a, b, note))
        print(f"[{flag}] {note}")
        if a != b:
            print(f"      原文: {text}")
            print(f"  zhconv: {a}")
            print(f"     rs : {b}")

    print()
    print("=" * 78)
    print("2) 速度对比（同样的长文本）")
    print("=" * 78)
    long_text = SAMPLES[-1][0] * 60
    print(f"样本长度: {len(long_text)} 字")
    t_a = bench(zhconv_convert, long_text)
    t_b = bench(rs_convert, long_text)
    print(f"  zhconv : {t_a:8.3f} ms  ({len(long_text) / t_a / 1000:.2f} MB/s)")
    print(f"     rs  : {t_b:8.3f} ms  ({len(long_text) / t_b / 1000:.2f} MB/s)")
    if t_b > 0:
        print(f"  加速比 : {t_a / t_b:.1f}x")

    print()
    print("=" * 78)
    print("3) 结论")
    print("=" * 78)
    if not diffs:
        print("✅ 全部样本输出一致 —— 可以直接换，零风险")
    else:
        print(f"⚠️  有 {len(diffs)} 条差异，需要人工判断是否可接受：")
        for text, a, b, note in diffs:
            print(f"  · {note}\n    zhconv: {a}\n       rs: {b}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())