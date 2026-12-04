# 视频笔记能力重构方案（整合 SnapAny + VideoToNo · 2026-11-17）

## 0. 三份证据，一个结论

| 来源 | 它是什么 | 对本项目的价值 |
|---|---|---|
| **SecondBrain（现状）** | FastAPI + Vue3 + SQLite + Markdown vault；字幕只支持 B 站；无字幕走 CPU faster-whisper；摘要是一次性 AI 总结 | 底座可用，**采集与转写链路是瓶颈** |
| **SnapAny v1.1.6**（二进制静态分析） | Go + Wails 的下载器；扩展桥 + yt-dlp/ffmpeg + 结构化进度；云端四件套（OAuth/API/遥测/Sentry） | 借鉴**采集入口**与**进度模型**；云端部分明确排除 |
| **VideoToNo v1.4.8**（桌面源码 `D:/AllDocument666/_vtn_src/video-to-note-1.4.8`） | 同为"视频→Markdown"的**本地优先** FastAPI 服务；字幕优先→paraformer/whisper 转写→分段带时间轴笔记；MCP/Skill 接入；仅转录模式 | **产品方法论的教科书**——它趟过的坑正是我们要踩的；但工程质量一般（main.py 3315 行、script.js 3753 行），只借鉴设计不搬代码 |

**结论**：这不是"小修"，是**重写采集→转写→笔记这条主链**。目标是把你从"手动贴链接 + 一条视频卡 10–20 分钟"带到"一键汇聚 + 有字幕秒级出稿 + 无字幕也能稳出稿"。

**执行纪律（硬性）**：Phase A 只动前端 → 你确认 → Phase B 动后端。前端不改任何后端文件；需要后端配合处写"契约预留"，用兜底派生先上。

---

## 1. VideoToNo 提供的五个关键设计（这是"大改动"的内核）

### 1.1 「仅转录」是一等公民，不是降级产物

VideoToNo 的 `output: Literal["note", "transcript"]`——**转写结果（带时间轴）本身就是可交付物**，不依赖大模型、不需要 Key。这对你尤其重要：本机 CPU 跑大模型慢，但拿字幕/转文本身很快；用户先拿到转录稿，要不要再生成笔记由他决定。

**移植到我们**：
- 采集/加工流程拆成两级产物：`transcript.md`（字幕或转写，带时间轴）→ `note.md`（AI 总结，可选）
- 转化路径：转录稿可一键"送进原创区"或"生成笔记"，不再强制走 AI
- 复用：已转录的视频再次处理直接复用 transcript，不重复跑 ASR（VideoToNo 的 `load_transcript_result` 思路）

### 1.2 字幕优先 + 明确的失败原因

VideoToNo 抓字幕时区分：凭据缺失 / 视频没字幕 / 接口失败；yt-dlp 的 B 站 AI 字幕抓不到就直调 player API。我们现在的 `bilibili.py` 有字幕但失败原因不结构化。

**移植**：字幕来源四态 + 失败可解释（`平台字幕 / AI 字幕 / ASR 转写 / 无字幕`），前端显性化（A4）。

### 1.3 转写质量守卫

VideoToNo 有 `transcript_quality` 与重复/乱码检测——检测到 Whisper 循环退化和 Belle 长音频重复乱码，会拦下并自动换引擎。**这是 CPU 本地转写的必备护栏**，我们现在没有。

**移植**：Phase B 在 transcript 落盘前加质量检测；前端在徽标上显示"质量存疑"，给"换引擎重转"入口。

### 1.4 带时间轴的分段笔记

VideoToNo 的笔记按时间顺序逐段记录（"3 小时课不再丢 2 小时"），有"内容概览 + 带时间范围的目录"。我们现在是一次性摘要，长视频容易被截断/丢内容。

**移植**：Phase B 的笔记生成改为分段覆盖 + 概览；前端阅读页支持按时间轴跳转（视频链接 + `#t=秒`）。这是**输出侧最大的改动**。

### 1.5 Agent 可接入（MCP / Skill）

VideoToNo 提供 `transcribe_video` / `get_transcript` 等 MCP 工具 + Agent Skill。我们项目叫 SecondBrain，天然该被 Agent 调用——"一句话把链接变成笔记"。

**移植**：Phase C（新增阶段，B 之后）暴露本地 MCP 工具集；Skill 写入项目 `skills/secondbrain/`。

---

## 2. 明确不移植的东西

VideoToNo 有但我们**不要**的：
- **它的前端架构**：Vanilla JS 3315 行/3753 行单体——我们是 Vue3 + 组件化，更先进，保持
- **它的多模型下载 UI**：我们已有 ModelPicker + Ollama，够用
- **Word/HTML/PNG 导出**：我们产出 Markdown 进 vault，是刻意设计，不追格式数量
- **B 站扫码登录 UI**：借用"凭据加密存储"思想（Phase B），不搬它的登录交互

SnapAny 有但**不要**的（沿用上版结论）：云 API、OAuth、Aptabase、Sentry、8K 视频下载、10 倍速追求、Go/Wails 换栈。

---

## 3. Phase A — 前端大改（本次，前端确认前不动后端）

> 目标：把"转录优先、来源可见、批量汇聚、进度可懂"的用户界面先做出来，用兜底数据跑通，**不依赖任何新后端接口**。

### A1. 采集汇聚（SnapAny 一键粘贴 + 批量）
- 新增 `composables/useClipboardCapture.js`：URL 抽取、深链（`?url=&title=&source=ext`）、剪贴板监听（默认关）
- 新增 `views/workbench/ImportPanel.vue`：批量链接预览/去重/来源徽标，复用现有 `collectApi.parse`
- 改 `views/workbench/CollectSection.vue`（469 行）：挂 ImportPanel，拆出后压回 ~380 行
- **验收**：3 条混合文本正确拆分；深链预填且不自动提交；刷新不重复；`structure_test` 全绿

### A2. 转录优先的任务模型（VideoToNo 1.1 的 UI 表达）
- 新增 `components/TranscriptCard.vue`：一张卡展示"转录稿"产物——来源徽标、时间轴段落数、质量提示、两个出口（送原创区 / 生成笔记）
- 改 `views/workbench/ParseSection.vue`：原文区顶部挂 TranscriptCard，按钮走**现有** `notesApi.create`/`workbenchApi.parse`，不新加接口
- 新增 `composables/useTranscript.js`：从 `item` 现有字段派生 transcript 状态；`segments` 缺失时用纯文本按行切段兜底
- **验收**：造有/无 segments 的 item → 卡片正常；两个出口按钮调用现有 API 成功；不出现"未定义接口"错误

### A3. 分阶段进度（SnapAny 事件模型）
- 改 `composables/useGlobalTasks.js`：阶段序列 `采集→字幕→转写→识别→AI→入库`，从 `progress.active.kind` 派生；`KIND_LABEL` 增 subtitle；`tasks[]` 字段预留
- 改 `components/GlobalTaskBar.vue`：步骤条显示当前阶段；失败标签直达 `/status?filter=fail`
- **验收**：模拟各 kind 高亮正确；无新字段时与现状一致（回归）

### A4. 字幕来源可视化 + 手动导入（VideoToNo 1.2 + SnapAny 字幕）
- 新增 `components/SourceBadge.vue`：四态徽标（平台/AI/ASR/无），从 `item.subtitle_type/has_subtitle/asr` 派生
- 新增 `components/SrtImporter.vue`：SRT/VTT → 带时间轴段落，预填到原文框，用户确认后使用；XSS 转义
- 改 `components/AudioTranscript.vue` 或原文区：挂徽标与导入入口
- **验收**：四种来源正确显示；SRT 导入后时间轴/序号去除、正文正确；`<script>` 被转义

### A5. 阅读页时间轴导航（VideoToNo 1.4 的前端部分）
- 新增 `components/TimelineNav.vue`：从 transcript 的 segments 生成目录（时间点 + 摘要短语），点击跳到笔记中对应段落或打开源视频 `#t=`
- 改 `views/NoteView.vue`（424 行）：笔记正文中挂 TimelineNav；注意与 Markdown 渲染的锚点配合
- **验收**：有 segments 时目录正确；无 segments 时隐藏；点击跳转定位正确

### A6. 设置页组件状态只读视图
- 新增 `views/settings/SettingsComponents.vue`：yt-dlp/ffmpeg/paraformer 状态卡，读现有 settings 字段，缺失显示"待后端支持"
- 改设置页页签注册（主壳 ≤160 行）
- **验收**：卡片不空白、不报错；页签切换正常

### A7. 前端工程约束（每项必过）
- 所有文件 ≤500 行，四主壳 ≤160 行（`frontend_structure_test.py` 硬门禁）
- 禁裸 fetch；文案全中文；不暴露内部 scheme
- 每完成一项跑：`npm run build` + `eslint src` + `pytest tests/frontend_structure_test.py tests/frontend_contract_test.py -q`
- 全部完成后真实浏览器截图确认，交你验收

---

## 4. Phase B — 后端大改（你确认前端后才动）

| 序 | 模块 | 要点（移植自 VideoToNo 的设计，非代码） |
|---|---|---|
| B1 | `POST /api/collect/extension` | 仅 127.0.0.1 + token；接浏览器扩展推来的 URL/cookie；复用现有 submit 去重 |
| B2 | `services/subtitle_service.py` | yt-dlp 先抓字幕（`--write-subs --write-auto-subs --sub-langs`），B 站 AI 字幕走 player API 兜底；原始 SRT/VTT 留档 |
| B3 | `services/transcript_service.py` | 一级产物 `transcript.json`（segments + language + source + quality），落 `cache/transcripts/<item_id>/`；可复用、可手动导入、可导出 SRT |
| B4 | 质量守卫 | 移植 `transcript_quality` 思路：重复/乱码检测，失败自动换引擎或提示，不静默出烂稿 |
| B5 | 转写引擎升级 | 在 faster-whisper 之外引入 paraformer-zh（CPU 更快，VideoToNo 实测中文首选）；失败降级 whisper；长视频建议换模型 |
| B6 | 分段笔记生成 | 长视频按时间块逐段覆盖 + 概览 + 带时间范围目录，防截断；与现有 `analyze_with_template` 融合 |
| B7 | `progress.tasks[]` | 结构化任务列表（kind/stage/state/progress/detail/eta/error），前端 A3 已预留 |
| B8 | 组件管理器 | 固定版本 + 国内镜像 + sha256 + 按需下载；B2/B5 依赖它 |
| B9 | 密钥安全 | 参照 DPAPI 思路加密存储 API Key/B 站凭据（Windows 用 DPAPI，其他平台 fallback） |

**验收**：新增每个模块配独立白盒测试；全量回归（当前 248 passed 基线不降）；真实隔离实例跑 1 条有字幕 + 1 条无字幕视频，测端到端时间与产物质量。

## 5. Phase C — Agent 接入（新增，B 之后）

- 暴露本地 MCP 工具：`transcribe_video`、`get_transcript`、`create_note_from_transcript`、`list_llm_keys`（只读）
- 项目内 `skills/secondbrain/SKILL.md`：一句话把链接变笔记
- **验收**：从 Agent 侧调用工具跑通全链；不依赖任何云端服务

---

## 6. 风险与对策

| 风险 | 等级 | 对策 |
|---|---|---|
| 500 行棘轮被顶破 | 高 | 新功能先拆组件（ImportPanel/TranscriptCard/TimelineNav/SettingsComponents）；每次提交跑结构测试 |
| 前端兜底与后端真实字段不一致 | 高 | A 阶段所有新数据派生+兜底，字段缺失显示"待后端支持"，绝不调不存在接口 |
| 转写质量差/乱码 | 高 | B4 质量守卫 + 多引擎降级；前端显性提示，不静默 |
| 长视频笔记被截断 | 高 | B6 分段覆盖策略（VideoToNo 已趟通），配长文本回归用例 |
| 凭据/密钥泄露 | 中 | B9 加密存储；日志不打印 Key；前端不回显完整值 |
| 组件下载失败（大陆网络） | 中 | B8 国内镜像优先 + sha256 校验 + 用户可取消 |
| 剪贴板监听隐私观感 | 中 | 默认关闭、只读 URL、不存历史、明显关闭入口 |
| 范围失控 | 中 | 严格按 A→（确认）→B→C 推进；B 阶段逐模块验收，不批量合入 |

---

## 7. 执行清单

**Phase A（本次）**：A1 采集汇聚 → A2 转录卡 → A3 进度 → A4 字幕徽标/导入 → A5 时间轴 → A6 组件状态 → A7 全量门禁 + 浏览器确认 → **交你确认**

**Phase B（确认后）**：B1 扩展 ingest → B2 字幕 → B3 转录产物 → B4 质量 → B5 引擎 → B6 分段笔记 → B7 进度契约 → B8 组件 → B9 密钥 → 全量回归 + E2E

**Phase C（B 后）**：MCP 工具 + Skill + Agent 侧验收

---

## 8. 明确排除

云 API/OAuth/Aptabase/Sentry、Go/Wails 换栈、8K 视频下载、10 倍速追求、VideoToNo 的单体前端架构与多格式导出、任何把用户数据送出本机的行为。
