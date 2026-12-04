"""读取 SecondBrain 主窗口的真实矩形（Win32，绕开 CDP 的假值）。"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt


def main() -> int:
    u = ctypes.windll.user32
    u.SetProcessDPIAware()
    sw, sh = u.GetSystemMetrics(0), u.GetSystemMetrics(1)
    print(f"屏幕(物理): {sw}x{sh}")

    hwnd = u.FindWindowW(None, "SecondBrain")
    if not hwnd:
        print("没找到 SecondBrain 窗口")
        return 1
    rect = wt.RECT()
    u.GetWindowRect(hwnd, ctypes.byref(rect))
    w = rect.right - rect.left
    h = rect.bottom - rect.top
    print(f"窗口(物理): {w}x{h}  位置 ({rect.left}, {rect.top})")
    ratio_w = w / sw
    ratio_h = h / sh
    print(f"宽占比 {ratio_w:.1%}  高占比 {ratio_h:.1%}")
    left = rect.left
    right = sw - rect.right
    print(f"左留白 {left}  右留白 {right}（差 {abs(left - right)}）")
    ok_w = 0.7 <= ratio_w <= 0.9
    ok_c = abs(left - right) < 80
    print()
    print("宽度≈80%:", "✓" if ok_w else "✗")
    print("水平居中:", "✓" if ok_c else "✗")
    return 0 if (ok_w and ok_c) else 1


if __name__ == "__main__":
    raise SystemExit(main())
