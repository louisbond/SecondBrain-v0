"""附件上传的分流与安全边界（v67）。

**背景（用户原话）**：「所有的编辑模式里都要有插入文件的功能」。

原来 `/api/upload` 只收 png/jpg/webp/gif，且一律返回 `![[...]]`（嵌入）。
想插一个 PDF 做不到 —— 会被 400 顶回来。

现在按扩展名分两条路：
  图片（png/jpg/…）→ `![[assets/x.png]]`  嵌入显示
  其它允许类型     → `[[assets/files/x.pdf]]` 链接
  可执行/脚本类     → 400 直接拒

这组测试直接打 `_safe_name` 与扩展名白/黑名单这三条纯逻辑，
不起服务、不落盘 —— 它们才是"会不会被绕过"的地方。
"""

from __future__ import annotations

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

from app.api.routes.upload import (  # noqa: E402
    BLOCKED_EXT,
    FILE_EXT,
    IMAGE_EXT,
    MAX_SIZE,
    _safe_name,
)


def test_image_and_file_sets_do_not_overlap() -> None:
    """图片与附件集合不能有交集 —— 有交集说明某类文件会被两边同时认领。"""
    assert not (IMAGE_EXT & FILE_EXT), f"重叠：{IMAGE_EXT & FILE_EXT}"


def test_executables_are_always_blocked() -> None:
    """可执行/脚本类必须在黑名单里，且不能被白名单顺带放进来。"""
    must_block = {".exe", ".dll", ".bat", ".cmd", ".ps1", ".sh", ".vbs", ".js", ".jar"}
    missing = must_block - BLOCKED_EXT
    assert not missing, f"这些危险扩展名没被拦：{missing}"

    # 黑名单优先级最高：即使将来有人往白名单里加了同一个扩展名，
    # 路由里的判断顺序是 BLOCKED 在前，所以仍然会被拒。
    leaked = BLOCKED_EXT & (IMAGE_EXT | FILE_EXT)
    assert not leaked, f"黑名单与白名单冲突：{leaked}（路由会先命中黑名单，但语义已经混乱）"


def test_common_attachments_allowed() -> None:
    """日常要插的附件类型必须放行，别动不动就 400。"""
    for ext in (".pdf", ".docx", ".xlsx", ".pptx", ".zip", ".txt", ".md", ".mp4", ".mp3"):
        assert ext in FILE_EXT, f"{ext} 不在允许列表里"


def test_safe_name_strips_path_traversal() -> None:
    """文件名里的路径成分必须被清掉，否则能写到库外面去。"""
    # 典型穿越写法：Windows 与 POSIX 两种分隔符都要处理
    for evil in ("../../etc/passwd", "..\\..\\windows\\system32\\x.txt", "/abs/path/a.pdf"):
        name = _safe_name(evil)
        assert "/" not in name and "\\" not in name, f"没清掉分隔符：{name}"
        assert ".." not in name, f"还留着上跳：{name}"


def test_safe_name_keeps_extension_and_chinese() -> None:
    """中文文件名要保留（库里全是中文标题），扩展名不能丢。"""
    name = _safe_name("注意力经济-读书笔记.pdf")
    assert name.endswith(".pdf"), name
    assert "注意力经济" in name, name


def test_safe_name_falls_back_when_stem_empty() -> None:
    """全是非法字符的 stem 要兜底，不能生成 `.pdf` 这种隐藏文件。"""
    name = _safe_name("///.pdf")
    assert name.startswith("file"), f"兜底名不对：{name}"


def test_size_limit_is_sane() -> None:
    """20MB 上限：既够放 PDF/短视频，又不会把库塞爆。"""
    assert MAX_SIZE == 20 * 1024 * 1024
