"""附件上传 API（截图 / 任意文件，插入编辑器用）。

v67（2026-11-21 用户要求「所有的编辑模式里都要有插入文件的功能」）：

原来只有 `screenshot`，且 `ALLOWED_EXT` 卡死 png/jpg/webp/gif —— 编辑时想插
一个 PDF、一份 docx、一个 zip 都做不到。现在分两条路：

| 类别 | 落点 | 插入的 Markdown |
|---|---|---|
| 图片 | `assets/` | `![[assets/x.png]]`（嵌入显示） |
| 其它任何文件 | `assets/files/` | `[[assets/files/x.pdf]]`（链接，不嵌入） |

为什么图片仍走 `assets/` 根：现有的截图/配图都在这，混到子目录会让
老笔记里的相对路径失效。

**安全**：其它文件只做"存起来 + 给个链接"，不执行、不解析。
文件名经 `_safe_name` 清掉路径分隔符与特殊字符，杜绝 `../` 穿越。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from fastapi import APIRouter, File, HTTPException, UploadFile

from app.core.config import get_config

router = APIRouter(prefix="/api/upload", tags=["upload"])

# 图片：嵌入显示
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".svg"}
# 其它允许作为附件插入的类型（故意不开可执行/脚本类）
FILE_EXT = {
    ".pdf", ".txt", ".md", ".csv", ".json", ".xml", ".yaml", ".yml",
    ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
    ".zip", ".7z", ".rar", ".tar", ".gz",
    ".mp3", ".wav", ".m4a", ".mp4", ".mov", ".webm",
}
# 视频/音频：单独一大类，因为体积上限与图片不同（见 MAX_BYTES）
MEDIA_EXT = {".mp4", ".mov", ".webm", ".m4v", ".avi", ".mkv", ".mp3", ".wav", ".m4a", ".ogg"}
# 明确拒绝：这些插进笔记库只会带来风险，没有任何正当用途
BLOCKED_EXT = {
    ".exe", ".dll", ".bat", ".cmd", ".ps1", ".sh", ".msi", ".scr",
    ".com", ".vbs", ".js", ".jar", ".py", ".reg", ".hta", ".cpl",
}

# v68：分开上限。用户要求「编辑页要能插入图片和视频」——
# 统一 20MB 会把绝大多数视频挡在门外（手机随手一段就上百 MB）。
MAX_IMAGE_BYTES = 20 * 1024 * 1024      # 图片 20MB
MAX_FILE_BYTES = 100 * 1024 * 1024      # 文档/压缩包 100MB
MAX_MEDIA_BYTES = 500 * 1024 * 1024     # 音视频 500MB（与 ASR 导入的上限一致）
MAX_SIZE = MAX_IMAGE_BYTES  # 向后兼容：老代码/老测试读这个名字


def _safe_name(name: str) -> str:
    stem = Path(name).stem
    suffix = Path(name).suffix.lower()
    cleaned = re.sub(r"[^\w\-一-鿿]+", "_", stem).strip("_")[:60] or "file"
    return f"{cleaned}{suffix}"


@router.post("")
async def upload_screenshot(file: UploadFile = File(...)) -> dict[str, Any]:
    """上传附件到库内，返回可直接插进 Markdown 的引用。

    图片返回 `![[...]]`（嵌入），其它文件返回 `[[...]]`（链接）。
    """
    cfg = get_config()
    original = file.filename or "file.bin"
    suffix = Path(original).suffix.lower()

    if suffix in BLOCKED_EXT:
        raise HTTPException(
            status_code=400,
            detail=f"出于安全考虑不接受 {suffix} 文件（可执行/脚本类不允许入库）",
        )
    is_image = suffix in IMAGE_EXT
    is_media = suffix in MEDIA_EXT
    if not is_image and not is_media and suffix not in FILE_EXT:
        raise HTTPException(
            status_code=400,
            detail=f"不支持的文件类型 {suffix or '（无扩展名）'}",
        )

    limit = MAX_IMAGE_BYTES if is_image else MAX_MEDIA_BYTES if is_media else MAX_FILE_BYTES
    data = await file.read()
    if len(data) > limit:
        raise HTTPException(
            status_code=413, detail=f"文件超过 {limit // (1024 * 1024)}MB"
        )
    if not data:
        raise HTTPException(status_code=400, detail="文件为空")

    cfg.vault.ensure()
    # 图片沿用 assets/ 根目录（老笔记的相对路径不能变）；其它文件放 assets/files/
    target_dir = cfg.vault.dir("assets") if is_image else cfg.vault.dir("assets") / "files"
    target_dir.mkdir(parents=True, exist_ok=True)

    path = target_dir / _safe_name(original)
    counter = 2
    while path.exists():
        path = target_dir / f"{path.stem}-{counter}{suffix}"
        counter += 1

    path.write_bytes(data)
    rel = path.relative_to(cfg.vault.path).as_posix()
    return {
        "ok": True,
        "path": path.as_posix(),
        "relative": rel,
        # 图片会真的显示出来；其它文件只能点开（Obsidian 支持 [[文件]] 点击打开）
        # 图片：Obsidian 嵌入语法；视频/音频：**HTML5 播放器**（Vditor 与浏览器
        # 都直接认 <video>，而 ![[x.mp4]] 在网页里不会变成播放器）。
        # 其它文件：[[链接]] 点击打开。
        "embed": (
            f"![[{rel}]]"
            if is_image
            else (
                f'<video src="/{rel}" controls preload="metadata" style="max-width:100%"></video>'
                if is_media and suffix not in (".mp3", ".wav", ".m4a", ".ogg")
                else (
                    f'<audio src="/{rel}" controls preload="metadata" style="width:100%"></audio>'
                    if is_media
                    else f"[[{rel}]]"
                )
            )
        ),
        "is_image": is_image,
        "is_media": is_media,
        "name": path.name,
        "size": len(data),
    }


# ---------------------------------------------------------------- 读取库内附件
@router.get("/file")
async def read_vault_file(path: str = "") -> Any:
    """读取 vault 内的附件（图片/音频/视频）—— v70z。

    ## 为什么必须加这个接口（用户 2026-11-24）

    用户：「阅读显示不出插入的图谱」+「是选择文件插入的」。

    查下来是一条**完整的断链**：
      ① 选择文件 → `POST /api/upload` → 文件**存对了**
         （`<vault>/assets/屏幕截图_xxx.png`，实测 173KB 在磁盘上）
      ② 正文写的是 `![[assets/屏幕截图_xxx.png]]`（Obsidian 嵌入语法）
      ③ 但浏览器里**没有任何 URL 能取到这个文件** ——
         `main.py` 挂的 `/assets` 指向的是**前端构建产物** `dist/assets`，
         和 vault 里的 `assets/` 是两个完全不同的目录。
      ④ Vditor 的 preview 只配了主题，没有 `![[...]]` → `<img>` 的转换。

    所以图片"插进去了但永远显示不出来"，而且不像报错 —— 静默失败。

    这个接口按相对路径从 vault 根读文件，配上前端的 `![[...]]` 转换，
    链路才通。

    ## 安全

    只允许读 **vault 目录内**的普通文件，且拒绝 `..` 越界 ——
    这是本地应用，但仍不能让一个畸形路径读到用户的其他文件。
    """
    from pathlib import Path as _P

    from fastapi.responses import FileResponse

    from app.core.config import get_config

    rel = str(path or "").strip().replace("\\", "/").lstrip("/")
    if not rel or ".." in rel.split("/"):
        raise HTTPException(status_code=400, detail="路径不合法")

    cfg = get_config()
    vault = _P(cfg.vault.path).resolve()
    target = (vault / rel).resolve()
    # 必须在 vault 之内（防目录穿越）
    try:
        target.relative_to(vault)
    except ValueError:
        raise HTTPException(status_code=400, detail="路径越界") from None
    if not target.is_file():
        raise HTTPException(status_code=404, detail="文件不存在")
    return FileResponse(target)
