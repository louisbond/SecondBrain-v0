# ruff: noqa: E501, E402
"""v69k 模型下载实测：嵌入模型 + 转写模型，真下载真停止。

验的是"用户能不能把模型装下来"这件事本身：
  ① 嵌入模型下载（v69i 完全没有这能力）
  ② 字节级进度（不是按目录体积猜）
  ③ 可停止，且半成品删干净
  ④ 下完能真正加载（embedding_service.reset 后 backend=onnx）
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, r"D:\AllDocument666\Systems666\_new_repo\secondbrain\backend")
home = Path(tempfile.mkdtemp(prefix="sb_ml_"))
(home / "data" / "models").mkdir(parents=True)
(home / "vault").mkdir(parents=True)
os.environ["SECOND_BRAIN_HOME"] = str(home)
os.environ["SECOND_BRAIN_CONFIG"] = str(home / "config.toml")

# 造配置：让嵌入模型目录指向 data/models/bge-small-zh（与真实部署一致）
real = Path(r"D:\AllDocument666\Systems666\SecondBrain\config\config.toml")
cfg = real.read_text(encoding="utf-8") if real.exists() else ""
import re

cfg = re.sub(r'(?m)^path\s*=\s*".*"', f'path = "{(home / "vault").as_posix()}"', cfg, count=1)
cfg = re.sub(r'(?m)^data_dir\s*=\s*".*"', f'data_dir = "{(home / "data").as_posix()}"', cfg, count=1)
cfg = re.sub(r'(?m)^db_path\s*=\s*".*"', f'db_path = "{(home / "data").as_posix()}/secondbrain.db"', cfg, count=1)
cfg = re.sub(
    r'(?m)^model_dir\s*=\s*".*"',
    # as_posix() 必须：Windows 的 str(path) 带反斜杠，写进 TOML 后
    # `\U` 会被当成 Unicode 转义 → 整份配置解析失败（v69k 实测踩到）
    f'model_dir = "{(home / "data" / "models" / "bge-small-zh").as_posix()}"',
    cfg,
    count=1,
)
(home / "config.toml").write_text(cfg, encoding="utf-8")

from app.services import download_core as dc, model_install as mi

P: list[str] = []
F: list[tuple[str, str]] = []


def ok(label: str, cond: bool, detail: str = "") -> None:
    print(f"{'PASS' if cond else 'FAIL'}  {label}" + (f"  [{detail}]" if detail else ""))
    if cond:
        P.append(label)
    else:
        F.append((label, detail))


print("【1】仓库文件清单（走 hf-mirror）")
files = dc.hf_files("BAAI/bge-base-zh-v1.5")
ok("能列文件", len(files) > 3, f"{len(files)} 个")

print("\n【2】起下载（bge-base-zh-v1.5，110MB 级 → 只跑几秒就停，验停止）")
r = mi.start_embedding("bge-base-zh-v1.5")
ok("下载能启动", r.get("ok") is True, str(r)[:100])

seen: list[float] = []
for _ in range(30):
    time.sleep(0.5)
    p = mi.progress("embedding", "bge-base-zh-v1.5").get("download")
    if p:
        seen.append(float(p.get("percent") or 0))
        if p.get("state") != "running":
            break
ok("拿到进度上报", len(seen) >= 2, f"{len(seen)} 次")
ok("进度递增", seen == sorted(seen), str(seen[:4]) + ".." + str(seen[-2:]))

print("\n【3】停止下载")
c = mi.cancel("embedding", "bge-base-zh-v1.5")
ok("停止接口可用", c.get("ok") is True, str(c))
time.sleep(2.0)
p2 = mi.progress("embedding", "bge-base-zh-v1.5").get("download")
ok("状态变 cancelled", (p2 or {}).get("state") == "cancelled", str((p2 or {}).get("state")))

target = Path(mi._embed_root()) / "bge-base-zh-v1.5"
parts = list(target.rglob("*.part")) if target.exists() else []
ok("没有 .part 残留", len(parts) == 0, str([f.name for f in parts]))

print("\n【4】真下一个小的（bge-small-zh-v1.5 的 onnx 约 24MB 级，下完验能加载）")
# 清掉上一步可能的部分文件，从头下
shutil.rmtree(target, ignore_errors=True)
r2 = mi.start_embedding("bge-small-zh-v1.5")
ok("启动小模型下载", r2.get("ok") is True, str(r2)[:100])

final = None
for _ in range(240):
    time.sleep(0.5)
    p = mi.progress("embedding", "bge-small-zh-v1.5").get("download")
    if p:
        final = p
        if p.get("state") != "running":
            break
ok("下载完成", (final or {}).get("state") == "done", str((final or {}).get("state")))
if final:
    print(f"    最终 {final.get('percent')}% · {final.get('size_text')} · "
          f"{final.get('files_done')}/{final.get('files_total')} 文件")

landed = Path(mi._embed_root()) / "bge-small-zh-v1.5"
onnx = list(landed.rglob("*.onnx")) if landed.exists() else []
ok("ONNX 权重落地", len(onnx) > 0, str([f.name for f in onnx]))
ok("config.json 落地", (landed / "config.json").exists() if landed.exists() else False)

print("\n【5】下完能被 embedding_service 认出来（reset 生效）")
# 把配置指到刚下好的目录，模拟用户切过去
from app.core.config import active_config_path, set_toml_value, store
from app.services.embedding_service import get_embedding_service

set_toml_value(active_config_path(), "ai.embedding", "model_dir", landed.as_posix())
set_toml_value(active_config_path(), "ai.embedding", "model", "bge-small-zh-v1.5")
# 维度也要一起改：新下载的 bge-small 是 512 维，配置里若还是别的值，
# 算余弦会不报错地给出垃圾结果
set_toml_value(active_config_path(), "ai.embedding", "dim", "512", raw=True)
store.reload()
# 确认配置真读进来了（不是回退默认值）
from app.core.config import get_config as _gc

_md = str(_gc().ai.embedding.model_dir or "")
ok("配置未回退（model_dir 生效）", "bge-small-zh-v1.5" in _md, _md[-50:])
svc = get_embedding_service()
svc.reset()
backend = svc.backend
vec = svc.encode("知识管理")
ok("后端不是 hash 兜底", backend != "hash", backend)
ok("能编码出向量", bool(vec), f"dim={len(vec) if vec else 0}")

print("\n【6】转写模型入口可用（不真下 483MB，只验能启动 + 校验）")
bad = mi.start_asr("不存在的档位")
ok("未知档位被拒", bad.get("ok") is False, str(bad.get("error"))[:60])

print(f"\n=== {len(P)} 通过，{len(F)} 失败 ===")
for n, d in F:
    print(f"  ✗ {n}: {d}")
sys.exit(1 if F else 0)
