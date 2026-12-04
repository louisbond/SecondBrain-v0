"""把 frontend/tests/*.test.mjs 纳入后端门禁（v70c）。

**为什么需要这个文件**

前端那批测试（`frontend/tests/*.test.mjs`）是纯 Node 脚本，只能手动
`node tests/xxx.test.mjs` 跑。结果就是**没人跑** —— 这次加
`review-visibility.test.mjs` 时才发现，之前的五个 mjs 全靠自觉。

「靠自觉的测试等于没有测试」：那条 `cleanBody` 的缺陷（把含有
"等待本地视频转写"的正常正文整行删掉）如果没人跑，会一直躺在那儿。

所以这里在 pytest 里逐个执行它们，失败就红。环境里没有 node 时
**跳过而不是失败**（CI 容器可能确实没装 node），但要给出明确 skip 原因。
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent
FRONTEND_TESTS = BACKEND_DIR.parent / "frontend" / "tests"

NODE = shutil.which("node")


def _cases() -> list[Path]:
    """glob 收集，不写死文件名。

    教训：门禁里曾硬编码 4 个测试文件名，其中 3 个后来被删掉，
    这项检查就**静默失效**了很久（见 MEMORY.md「门禁里别写死测试文件路径」）。
    """
    if not FRONTEND_TESTS.is_dir():
        return []
    return sorted(FRONTEND_TESTS.glob("*.test.mjs"))


@pytest.mark.parametrize("script", _cases(), ids=lambda p: p.name)
def test_frontend_node_script(script: Path) -> None:
    """逐个跑 node 测试脚本，非 0 退出即失败。"""
    if NODE is None:
        pytest.skip("环境里没有 node，跳过前端脚本测试")
    proc = subprocess.run(
        [NODE, str(script)],
        cwd=str(script.parent.parent),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    if proc.returncode != 0:
        raise AssertionError(
            f"{script.name} 失败（exit {proc.returncode}）\n"
            f"--- stdout ---\n{proc.stdout}\n"
            f"--- stderr ---\n{proc.stderr}"
        )


def test_has_frontend_tests() -> None:
    """mjs 测试不能凭空消失（否则上面的 parametrize 会变成空集合而静默通过）。"""
    assert _cases(), f"没找到任何前端测试脚本：{FRONTEND_TESTS}"
