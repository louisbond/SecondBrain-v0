> **已被取代（2026-11-17）**：本方案已整合桌面 `video-to-note-1.4.8` 的方法论并重写为 `docs/VIDEO_NOTES_REBUILD_PLAN-2026-11-17.md`。本文件保留作为 SnapAny 静态分析证据存档，执行请以新方案为准。

# SnapAny 借鉴改造方案（前端先行 · 2026-11-17）

## 0. 目标与边界

**目标**：吸收 SnapAny 值得借鉴的工程做法，补 SecondBrain 的短板——采集入口太手动、字幕获取只支持 B 站、任务进度太粗糙、媒体组件获取太脆弱。**不碰**云 API、OAuth、Aptabase 遥测、Sentry 上报——这些与"纯本地、数据不出机"的定位冲突。

**用户补充（2026-11-17 官网截图）**：明确要参考官网列出的六项能力。逐项取舍如下——前四项与我们直接相关，后两项属于下载器特性、按"够用即可"处理：

| 官网功能 | 与本项目的关系 | 采纳决策 |
|---|---|---|
| 一键下载视频/音乐/图片（粘贴链接） | 采集入口正是手动粘贴 | 采纳（A1，做汇聚+批量） |
| 闪电下载速度（快至 10 倍） | 我们只取字幕/音频，不需要极速下载 | 部分采纳：多连接+国内镜像用于组件/音频，不追求 8K 视频 |
| 支持 8K 超清 | 我们只要文字，视频画质无用 | **不采纳**：反而浪费带宽与磁盘 |
| **智能字幕下载（多语言、独立字幕文件）** | **核心**：我们已有 B 站字幕，缺全平台字幕；有字幕就不必跑 CPU ASR（本机 16GB 无 GPU，转写最慢的一环） | **重点采纳**（A5 + B5，字幕优先管线） |
| 批量下载播放列表/频道 | 采集区一次贴多条已是批量，但无"播放列表展开" | 采纳为批量导入的增强（A1） |
| 下载特定音轨 | ASR 时可指定语言轨 | 低成本采纳：Phase B 作为 ASR 参数（B6） |

**执行顺序（硬性）**：
- **Phase A（本次）**：只改前端，改完由用户确认效果。
- **Phase B（确认后）**：再改后端，配套接口与数据契约。
- 前端期间**不得**改任何后端文件；需要后端配合的地方写在"契约预留"里，用前端兜底先行。

**SnapAny 静态证据**（只解包字符串，未运行程序、未抓包）：
| 结论 | 证据 |
|---|---|
| 本地处理 | `SnapAny.exe` 65MB，Go + Wails(`wails.io`)，内嵌 `frontend/dist`(React)、Gin 本地服务、WebView2 |
| 采集桥 | `native-messaging-manifest.json` → `hosts.exe`，两个 `chrome-extension://` ID |
| 媒体组件 | `files.feeprint.com` / `s3.smilelikeyou.com` 下载 ffmpeg/yt-dlp/deno/LUT |
| 进度事件 | `task:download:progress` / `task:converter:progress` 结构化进度 |
| 云端（不借鉴） | `snapany-api.smilelikeyou.com`、`snapany.com/auth/callback`(Google OAuth)、`aptabase`、`*.ingest.us.sentry.io` |

---

## 1. 三项借鉴的落地映射

| # | SnapAny 做法 | 我们的现状（痛点） | 前端改造（Phase A） | 后端改造（Phase B，本次不做） |
|---|---|---|---|---|
| **A** | 浏览器扩展 + 原生消息桥：网页一键把 URL/cookie 推给本地程序 | 采集区靠手动粘贴/选文件；抖音/快手匿名请求拿不到直链 → 抓取失败 | 采集区加"剪贴板智能监听 + 批量导入面板"，为扩展预留 `?url=&title=&source=ext` 深链入口；统一 URL 解析走现有 `collectApi.parse` | 新增本地回环 ingest 端点（仅 127.0.0.1 + token），接受扩展推来的 URL/cookie；复用 `collectApi.submit` 契约 |
| **B** | 组件版本固定 + 多源镜像下载 | `bin/yt-dlp.exe` 打包时内嵌，更新要重打包；ffmpeg 缺可得靠系统 PATH，大陆拉不到 GitHub release | 设置页加"组件状态"只读视图（yt-dlp/ffmpeg 是否就绪、版本、来源），数据先用前端探测 + `settingsApi.get` 现有字段兜底 | 组件管理器：固定版本号、多镜像（国内源优先）、校验 sha256、按需下载与自更新 |
| **C** | `task:*:progress` 结构化进度事件 | 顶栏只有 2s 轮询的百分比 + 一条 `message` 字符串；用户看不出"卡在哪一步" | 全局任务条升级为分阶段进度（抓取→字幕→转写→识别→AI→入库），阶段来自现有 `jobs.kind`，失败可就地重试；不引新接口，先从 `progress.active` + `collect.stats` 派生 | `progress` 返回 `tasks[]`（每条含 kind/state/progress/stage/detail/eta），前端切到新字段 |
| **D（新增·重点）** | 智能字幕下载：全平台抓现成字幕、多语言、存为独立 SRT/VTT | 只有 `bilibili.py` 会取字幕（含 AI 字幕）；其余平台一律走 CPU ASR——本机无 GPU，一条长视频转写要 10–20 分钟 | 采集区/加工区显示"字幕来源"徽标（平台字幕 / AI 字幕 / ASR 转写 / 无），让"这条为什么这么快/慢"可解释；纯前端从现有 `items` 字段派生，不调新接口 | 字幕优先管线：yt-dlp `--write-subs --write-auto-subs --sub-langs zh.*,en.*` 先拿字幕，成功即跳过 ASR；失败才降级转写；保留原始 SRT/VTT 与来源语言，支持手动导入字幕文件 |

**明确不做**：不接任何云端账号/统计/崩溃上报；不换技术栈（继续 Vue3 + FastAPI + PyInstaller）；不做扩展与云通信——扩展只与本机回环服务通信；不下载 8K 视频（只要文字）。

---

## 2. Phase A — 前端改造详细设计

### A1. 采集入口：从"粘贴"升级到"汇聚"

**目标**：让用户不用切换到本软件也能把链接送进来；先把浏览器侧能拿到的信息在前端做对，后端零改动。

**文件与改动**：
1. **新增 `frontend/src/composables/useClipboardCapture.js`**（≤120 行）
   - `watchClipboard()`：监听 `paste` 与"粘贴板轮询"（浏览器权限受限时降级为手动粘贴），抽 URL（复用/提取 `CollectSection` 里的 `URL_RE`，避免重复正则）
   - `parseIncoming(text, {origin})`：返回 `{entries, skipped, origin}`；`origin ∈ manual | paste | extension`
   - 深链解析：`?url=<encoded>&title=<encoded>&source=ext` → 直接生成一条 entry 并预填到采集框（路由 `onMounted` 读 `route.query`，处理完 `router.replace` 清 query，防刷新重复导入）
   - 边界：URL 解码失败/超长（>8KB）/无 URL → 落到 skipped 并显示中文原因，不抛异常
2. **改 `views/workbench/CollectSection.vue`**（当前 469 行）
   - 顶部加"来源"徽标：`手动 / 剪贴板 / 浏览器扩展`（数据来自 A1 的 origin，纯本地状态）
   - 批量导入面板：显示解析出的 N 条链接 + 去重预览，复用现有 `collectApi.parse` 的预览结果（不重复造接口）
   - **为不触发后端改动**：扩展深链只做"预填采集框"，不直接调 submit，用户仍点一次"加入采集"确认——这也符合"用户可控"
   - 拆出 `views/workbench/ImportPanel.vue`（~140 行）承载列表与预览，把 CollectSection 压回 ~400 行以内
3. **改 `frontend/src/router/index.js`**：`/workbench` 增加 query 声明注释与深链处理挂载点（不改路由结构）

**验收（前端可自证）**：
- 手工粘贴 3 条混合文本 → 正确拆出 N 条 URL，坏的进 skipped 且有中文原因
- 访问 `/workbench?url=https%3A%2F%2F…&title=xx&source=ext` → 采集框预填、来源徽标显示"浏览器扩展"，刷新后不重复导入
- 新增 `tests/frontend_*` 契约/渲染用例覆盖上述两条；`npm run build`、`eslint`、`frontend_structure_test` 全绿

### A2. 任务进度：从"一个百分比"升级到"分阶段"

**目标**：用户一眼看到"现在卡在哪一步、失败在哪一步"，并能就地重试。

**文件与改动**：
1. **改 `composables/useGlobalTasks.js`**（当前 ~160 行）
   - 新增 `derivedTasks` computed：从 `progress.active`（kind/message/progress）+ `collect.stats.by_status` 派生出阶段序列 `extract → asr → ocr → ai → embed → store`
   - 新增 `stageOf(job)` 纯函数（可单测）：`kind`/`message` → 阶段 key 与中文名；未知值落"其他"不报错
   - 新增 `failedTasks`：从 `stats.by_status` 的 `extract_failed/ai_failed` 派生，带"重试"跳转链接（跳 `/status?filter=fail`，复用现有筛选）
   - **契约预留**：`progress.value.tasks[]` 若存在（Phase B 后），优先用它；否则走派生兜底——这样前端先上、后端后补无需二次改 UI
2. **改 `components/GlobalTaskBar.vue`**（当前 ~200 行）
   - 正在跑时把单条进度条换成"阶段步骤条"（5 个小节点，当前阶段高亮），复用现有 `.gtb-track` 样式语言
   - 失败标签点击直接到 `/status?filter=fail`（已有）
   - 空闲态不变（明确显示"空闲 · 库中 N 条"）
3. **改 `components/AiProgressBar.vue`**：若 `progress.tasks[]` 有 `eta_s`，显示"预计还有 X 秒"；无则维持现有秒表，不双重计时

**验收**：
- 模拟 `progress.active.kind='asr'` → 步骤条高亮"语音转写"；`kind='ai'` → 高亮"AI 总结"
- 后端未返回 `tasks[]` 时，界面与现在一致（回归保护）
- `node` 纯函数断言 `stageOf` 全部分支；结构测试 ≤500 行

### A3. 组件状态：设置页只读视图（前端先行）

**目标**：让用户能自查"为什么抓取失败是不是缺组件"，不用猜。

**文件与改动**：
1. **新增 `views/settings/SettingsComponents.vue`**（~120 行）
   - 三行状态卡：`yt-dlp / ffmpeg / deno`（deno 可选，SnapAny 有但我们未必需要，先显示"未使用"）
   - 每行显示：是否就绪 / 来源（内嵌 / 系统 PATH / 未找到）/ 版本（能读到就显示）
   - 一个"重新检测"按钮：前端重新读 `settingsApi.get()` 里的 bin 路径字段（Phase B 前只能读，不提供下载按钮）
2. **改 `views/SettingsView.vue` / `ManageView.vue` 的页签注册**：加入"组件"页签（若设置页已有类似结构，复用；保持主壳 ≤160 行）
3. **api/client.js**：若现有 `settingsApi.get` 已含 bin 字段则直接用；否则 Phase A 阶段组件状态统一显示"待后端支持（Phase B）"，不伪造数据

**验收**：
- 设置页能看到组件卡片，字段缺失时显示"待后端支持"而非空白或报错
- 页签切换正常、不破坏现有设置项

### A4. 字幕来源可视化（新增·对应官网"智能字幕下载"）

**目标**：把你已有的字幕能力"显性化"——用户能看出这条素材是秒级拿到字幕、还是要跑 10 分钟 ASR，并能手动补字幕；为 Phase B 的全平台字幕管线铺好 UI。

**现状核对**：`adapters/bilibili.py` 已支持 B 站字幕 + AI 字幕；`asr_service.py` 负责无字幕时转写；`items` 表已有 `asr`、`subtitle_type`、`has_subtitle` 等字段（见 adapter 返回）。

**文件与改动**：
1. **新增 `components/SourceBadge.vue`**（~80 行）
   - 输入 `item` 对象，输出徽标：`平台字幕` / `AI 字幕` / `ASR 转写` / `无字幕`
   - 依据：优先 `subtitle_type`，其次 `has_subtitle`，最后 `asr`；字段缺失显示"未知"而非报错
   - 鼠标悬停显示来源详情（字幕语言 / 转写模型 / 生成时间，有就显示）
2. **改 `views/workbench/ParseSection.vue`**（显示原文那一段）
   - 在"📄 原文 / 📄 语音转写"标题旁挂 `SourceBadge`，点击展开"字幕详情"小面板
   - 面板内提供"手动导入字幕"入口：文件选择（.srt/.vtt）→ 前端解析成纯文本 → **预填**到原文编辑框（不自动提交，用户确认）— Phase A 只做本地解析，不调后端
   - 拆出 `components/SrtImporter.vue`（~110 行）：SRT/VTT → 纯文本（去时间轴、序号、HTML 标签），带 3–5 条纯函数单测（含恶意标签转义）
3. **改 `composables/useGlobalTasks.js`**
   - `KIND_LABEL` 增 `subtitle: '获取字幕'`；阶段序列 A2 里在 `extract` 和 `asr` 之间插入 `subtitle` 步骤

**验收**：
- 造 4 种 item 数据 → 徽标分别显示四种来源，无字段时不报错
- SRT/VTT 样本导入 → 时间轴/序号被去掉、正文正确、`<script>` 被转义为文本
- 任务条步骤条出现"获取字幕"阶段；无该字段时不显示（回归保护）

### A5. 前端工程约束（必须同时满足）

- 所有源文件 ≤500 行，四个页面主壳 ≤160 行（`frontend_structure_test.py` 是硬门禁）
- 新组件走现有 `api/client.js` 的 `api.get/post`，**禁止裸 `fetch`**（LAN token 与错误处理统一；审计报告 3.13 已因此踩坑）
- 文案全中文，不暴露内部 scheme（同上 3.15）
- 每完成一项立即跑：`npm run build` + `eslint src` + `pytest tests/frontend_structure_test.py tests/frontend_contract_test.py -q`

---

## 3. Phase B — 后端改造预览（Phase A 确认后才动）

| 项 | 接口/模块 | 要点 |
|---|---|---|
| B1 扩展 ingest | `POST /api/collect/extension` | 仅 `127.0.0.1` + `x-sb-token`；body `{url,title,cookie?,referer?}`；复用 `canonical_source_url` 去重与 `submit` 入队；cookie 只用于当次抓取、不落库 |
| B2 组件管理 | `GET /api/settings/components`、`POST /api/settings/components/install` | 固定版本 + 多镜像（`https://mirrors.aliyun.com` / ModelScope / 自建），sha256 校验，失败可换源；`bin_dir` 由配置决定 |
| B3 任务进度 | `GET /api/workbench/progress` 增 `tasks[]` | 每条 `{item_id,kind,stage,state,progress,detail,eta_s,error}`；前端 A2 已预留消费 |
| B4 失败重试 | `POST /api/jobs/{id}/retry`（已存在 `retryFailed`） | 统一 `extracted`/`raw_ready` 的重试分支（审计报告待办第 2 条） |
| **B5 字幕优先管线** | `app/services/subtitle_service.py`（新）+ 改 `asr_service.py`/`pipeline.py` | yt-dlp 先取现成字幕（`--write-subs --write-auto-subs --sub-langs "zh.*,en.*"`），命中则直接写 A 层 md 并跳过 ASR；未命中才走 faster-whisper；原始 SRT/VTT 存入 `cache/subtitles/<item_id>/`；新增 `POST /api/items/{id}/subtitle/import` 接收前端手动导入；**全程本地，不上传任何内容** |
| **B6 指定音轨** | ASR 参数扩展 | 用户可选语言轨（zh/en/ja…）传给 yt-dlp `--extract-audio --audio-language`；与 B5 共用语言选择 UI |

**B 的前置条件**：A 全部验收通过 + 用户明确确认"前端 OK，开始后端"。

---

## 4. 风险与对策

| 风险 | 等级 | 对策 |
|---|---|---|
| 500 行棘轮被顶破 | 高 | 每个新功能先拆组件再写；`ImportPanel`/`SettingsComponents` 独立成文件；每次提交跑结构测试 |
| 前端改了但后端没跟上导致报错 | 高 | A 阶段所有新数据用"兜底派生 + 待后端支持"文案，不调用不存在的接口 |
| 深链 URL 注入/XSS | 中 | URL 参数只进 `input.value`，不进 `v-html`；超长/非法直接拒绝；渲染走现有转义 |
| 剪贴板轮询隐私观感 | 中 | 默认关闭；只在用户点"监听剪贴板"后开启，提供明显关闭入口；只读 URL，不存历史 |
| 浏览器扩展本身工作量 | 中 | Phase A 只做"接收侧"（深链预填）；扩展本体放 Phase B 之后单独立项，避免范围失控 |
| 组件下载触及境外源 | 中 | 镜像源全部国内可达；下载前显示来源与目标路径，用户可取消；sha256 校验防篡改 |

---

## 5. 执行清单（照此推进）

**Phase A（前端，本次）**
1. `useClipboardCapture.js` + 深链预填 + 来源徽标 → 验
2. `ImportPanel.vue` 拆分 + 批量预览 → 验
3. `useGlobalTasks` 派生阶段（含字幕阶段） + `GlobalTaskBar` 步骤条 → 验
4. `SourceBadge.vue` + `SrtImporter.vue` + 原文区挂接 → 验
5. `SettingsComponents.vue` + 页签 → 验
6. 全量门禁 + 浏览器截图确认 → 交付给用户确认

**Phase B（用户确认后）**
1. `/api/collect/extension` → 2. 组件管理器 → 3. `progress.tasks[]` → 4. 失败重试分支 → 5. **字幕优先管线（重点）** → 6. 指定音轨 → 全量回归

---

## 6. 明确排除

不做：云 API 调用、OAuth 登录、Aptabase 统计、Sentry 上报、Go/Wails 换栈、扩展云同步、8K/高清视频下载（只要文字，下载画质是纯浪费）、追求"10 倍下载速度"（我们只取字幕/音频，速度瓶颈在 ASR，已被字幕优先管线绕开）、任何把用户数据送出本机的功能。
