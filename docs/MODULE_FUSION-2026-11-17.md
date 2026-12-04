# 两个项目的小模块融合记录（2026-11-17）

> 用户指示：「不如不改，把那两个项目中有用的小模块都融合我的项目」。
> 视觉改造四版全部作废，转向功能融合。

## 0. 两个项目的可融合资产盘点

| 项目 | 源码可得? | 结论 |
|---|---|---|
| **SnapAny 1.1.6** | ❌ 只有安装包 + Tauri 壳（`AppData/Roaming/SnapAny`，328MB，无 js/html/vue） | 只能借鉴**功能点**（批量链接解析、平台识别）——但 SecondBrain 的 `core/parser.py` 已有 `parse_links` / `detect_platform` / `pad_links`，**无重复可搬** |
| **VideoToNo 1.4.8** | ✅ 完整 Python 源码（11325 行） | 4 个硬模块值得搬，见下 |

**不搬的**：
- paraformer / Whisper ASR 引擎 — 要下 1.4GB 模型，用户 CPU-only + 16GB + 大陆网络，负担过重
- MCP server — Phase C 单独设计，且需要 API 暴露面规划
- 扫码登录 UI（bili_login / douyin_login） — 平台风控风险，且 SecondBrain 已有 cookie 注入路径

## 1. 已移植模块

### M1 · 转写质量守卫 + 字幕解析
**来源**：VideoToNo `backend/transcript.py` → `app/core/transcript.py`

- `transcript_quality()` — 检测 Whisper 系 CPU 解码退化的「X, C, A, X, X. X.X」循环乱码；检测语音覆盖率不足
- `parse_subtitle_payload()` — 统一 SRT / VTT / B站 JSON / Whisper JSON 为 `TranscriptSegment`
- `segments_to_srt()` / `format_srt_timestamp()` — SRT 导出（毫秒用逗号）
- `merge_segment_lines()` / `chunk_segments()` — 分段合并与按字符预算切块

**移植时的改进**：原版对"整体无中文"的英文视频一律豁免，导致纯拉丁乱码也漏检；本次抽出 `_segment_is_strong_noise()`，强噪声（单字母/X 堆砌）即使整体无中文也判可疑，避免误伤正常英文口播。

**测试**：`tests/test_transcript.py` 16 条全绿。

### M2 · DPAPI 密钥加密
**来源**：VideoToNo `backend/secret_box.py` → `app/core/secret_box.py`，接入 `app/core/config.py`

- Windows：`CryptProtectData` + 本机随机盐值（`.profile_entropy.bin`），写后即读校验
- 非 Windows / `windll` 不可用（如 Git Bash 的 Python）：回退明文并如实上报
- 盐值损坏绝不静默重建（否则已存 Key 全部作废）
- `save_secret` / `read_secret` 签名不变，向下兼容旧明文：旧项原位保留直到被覆写

**移植时发现的真实缺陷**：
1. `_detect_backend` 原来只看 `sys.platform == "win32"`，但 MSYS/Git Bash 下 `ctypes.windll` 不存在 → 改为实际探测 `_windll_available()`
2. `is_envelope` 的判断 key 写成了不存在的 `_alg` → 修正为 `alg`

**测试**：`tests/test_secret_box.py` 9 passed / 1 skipped（明文环境跳过 DPAPI 专属）。

### M3 · 断点续传下载
**来源**：VideoToNo `backend/download.py` → `app/core/download.py`

- Range 断点续传：`.part` 文件保留，中断后从已下载字节继续
- 服务端忽略 Range（返回 200）时丢弃 `.part` 从头下
- Content-Length 完整性校验：截断文件保留在 `.part`，**绝不改名成正式文件**
- 取消事件响应 + 4 次重试 + 进度回调节流

**用途**：为未来 ASR 模型下载准备，补 SecondBrain 原先只有 yt-dlp 子进程下载（视频）而没有 HTTP 单文件下载（模型）的空白。

**测试**：`tests/test_download.py` 6 条全绿（标准库 `http.server`，不新增依赖）。

## 2. 验证

| 项 | 结果 |
|---|---|
| 全量 pytest | **279 passed, 2 skipped**（基线 248 → +31） |
| mypy | 79 个源文件无问题 |
| ruff | 全项目 All checks passed |
| 打包 spec | 三个模块加入 hiddenimports（防止函数内延迟导入被静态分析漏掉） |

### 过程中修的一个存量测试

`tests/test_secondbrain.py::test_seeded_config_has_no_machine_paths_or_secrets` 断言 `secrets.json` 里是明文 `"abc"` —— 加密后该断言过期。改为验证"明文不落盘 + `read_secret` 往返读回"，保持测试意图（密钥不落明文）不变。

## 3. 状态

## 4. 部署（已完成）

- PyInstaller 重打包成功：新 exe `13.8MB`（旧 19MB，差异来自本机 onnxruntime 不可用 → spec 排除模型栈，属历史已知降级，不影响本次三模块）
- 部署前实测新产物：`--help` 正常、API health 通过、POST `/api/settings/ai-key` 后 `secrets.json` 为信封格式（明文不落盘）→ 三模块确实进包生效
- 用户确认后关闭正在运行的 exe，`deploy.py` 全量部署到 `D:/AllDocument666/Systems666/SecondBrain/`
- 旧程序备份：`_old-20261117-174718/`；用户数据 `config/`、`data/`（含 secondbrain.db）原地保留
- 部署后复核：新 exe v0.11.6、三个模块名在 exe 二进制中可搜到、数据库文件完好

### 顺手修的 deploy.py 缺陷

`KEEP_DIRS` 原来不含 `.workbuddy`、`KEEP_PREFIXES` 不含 `.` —— 部署会把 WorkBuddy 项目数据（会话/记忆）当程序文件挪走。已加入保留清单。
