# 采集区 / 加工区 大改方案（2026-11-18）

> 需求来源：用户 2026-11-18 一次性提出的一批改动。
> 本文只写**涉及前后端业务逻辑**的部分；纯前端显示效果已直接改在代码里，
> 改动点在各节末尾标注了对应文件。
>
> **状态标记**：
> - ✅ 已实现（前端已改完并通过门禁）
> - 📋 待实现（需要后端改动，前端接口已占位）

---

## 0. 一句话总览

| # | 需求 | 性质 | 落地位置 | 状态 |
|---|------|------|---------|------|
| 1 | Whisper 模型 ≥7 档，排除 <200MB | 后端目录 | `app/core/asr_models.py` | ✅ 已实现 |
| 2 | 采集音频 → 保留音频（转写照旧 + 额外留音频） | 后端语义 | `app/workers/pipeline.py` | 📋 待实现（前端文案已改） |
| 3 | 任务状态栏 7 组 + hover 展开 + 终止/删除/重载 | 前后端 | 新组件 + 新端点 | 前端 ✅ / 端点 📋 |
| 4 | 各队列点进去 = 队列页，文件可展开详情 | 前后端 | 新路由 + 新端点 | ✅ 已实现（复用现有端点） |
| 5 | 采集区后加「审阅区」（两行文件名 + 详情） | 前后端 | 新组件 + 复用现有端点 | ✅ 已实现 |
| 6 | 加工区 AI 总结：多选文件（全选）+ 粘贴文字 | 前后端 | 新端点 + 新组件 | 前端 ✅ / 端点 📋 |
| 7 | 个人手稿后保留分区/标签（占两行） | 前端 | `views/process/` | ✅ 已实现 |
| 8 | 去掉采集队列 / 加工队列（有任务状态栏就够） | 前端 | `WorkbenchView` / `ProcessView` | ✅ 已实现 |
| 9 | 设置页去掉「提示词模板」，内容并入常规设置 | 前端 | `ManageView` / `ManageGeneral` | ✅ 已实现 |

---

## 1. Whisper 模型目录扩到 ≥7 档且排除 <200MB ✅ 已实现

### 现状
`app/core/asr_models.py` 有 8 档，但 `tiny`(75MB) / `base`(142MB) 低于用户要求的 200MB 下限，
实际可用只有 6 档。用户要「至少七个，且 200MB 以下不考虑」。

### 方案
目录扩到 **9 档**，全部 ≥200MB：

| id | 体积 | 说明 |
|----|------|------|
| `small` | ~466MB | 中文较准确（保留） |
| `medium` | ~1.5GB | 保留 |
| `large-v3` | ~3.1GB | 保留 |
| `large-v2` | ~3.1GB | **新增**，v3 的上一代 |
| `turbo` | ~1.6GB | 保留 |
| `distil-large-v3` | ~1.5GB | **新增**，蒸馏版，速度/体积折中 |
| `systran` | ~2.9GB | **新增**，多语言转写模型 |
| `belle-turbo-zh` | ~0.8GB | 中文精度最好（保留） |
| `paraformer-zh` | ~0.5GB | 中文最快（保留） |

删除：`tiny`(75MB)、`base`(142MB) —— 低于 200MB 下限。

### 兼容性风险与处置 ✅
- `AsrModelRequest.model_size` 的 `Literal` 白名单已同步加新 id（否则保存报 422）
- 老配置里若写了 `tiny`/`base`：**不回退到小档**，而是归一到 `small`。
  实现：`app/core/asr_models.py` 新增 `normalize_model_id()`，
  `app/core/config.py` 读取 `asr.model_size` 时调用它。
- `GET /api/settings/asr-models` 响应新增 `fallback_from` 字段：
  老配置写的档位已移出目录时，把「原来是什么」告诉前端，
  前端显示一行提示（「你原来选的 tiny 低于 200MB，已不在选型目录里 —— 已自动回退到 small」），
  **不静悄悄地换掉用户的选择**。

### 测试 ✅ 全绿（10 passed）
`backend/tests/test_asr_models.py`：
- `test_catalog_has_at_least_seven_models` —— 至少 7 档
- `test_catalog_excludes_models_under_200mb` —— 没有 <200MB 的档；tiny/base 已不在
- `test_catalog_contains_expected_models` —— 9 个 id 都在
- `test_new_model_ids_accepted_by_api` —— 新 id 都在 API 白名单里
- `test_legacy_model_size_falls_back_to_small` —— 老配置 `tiny` → 回退 `small`

> **踩坑记录**：这个回退测试最初用裸 `os.environ` + `try/finally` 写，
> 退出时虽然 pop 了，但 `ConfigStore` 是**全局单例且带缓存**，
> 后续用例会读到临时目录 —— 一次改动打挂 55 个测试。
> 改用 `monkeypatch`（pytest 自动还原）后解决。**教训：改全局环境变量一律用 monkeypatch。**

---

## 2. 「采集音频」→ 「保留音频」

### 用户确认的语义
**转写照旧 + 额外保留音频文件**。

### 现状
`items.collect_audio`（INTEGER）目前只控制一件事：采集时是否**强制跑 ASR**
（`pipeline.py:232` `need_transcript = collect_audio or ...`）。
音频文件本身在 ASR 成功后就落在 `data/media/audio/<hash>.mp3` 归档，是转写的副产品。

### 问题
用户勾「保留音频」期望「音频文件一定留下来」，但当前逻辑下：
- 勾选 → 强制转写 → 音频归档（碰巧成立）
- 不勾选但平台自带字幕 → **不跑 ASR → 没有音频文件**
所以「保留音频」在「有字幕」的场景下名不副实。

### 方案
拆成**两个独立语义**，共用一个勾选框：

1. `collect_audio` 字段语义扩展为「保留音频」：
   - 仍然强制转写（保持现状，避免行为回退）
   - **额外**：即使不需要转写（平台已有字幕），若拿到视频直链也把音频抽出来归档
2. 新增字段 `keep_audio`（INTEGER，migration 加列）：
   - 独立表达「只要音频文件，不一定要正文转写」
   - 勾选且**不需要转写**时：排一个 `audio` job，只抽音频归档，不做 ASR

### 迁移
`app/core/migrations.py` 追加 `_items_keep_audio(conn)`：
`ALTER TABLE items ADD COLUMN keep_audio INTEGER NOT NULL DEFAULT 0`。

老数据 `collect_audio=1` 的条目：`keep_audio` 初始为 0，但采集时按 `collect_audio or keep_audio` 判断，
行为不变。

### 抽音频不转写
`pipeline.py` 里需要一个新分支：`need_audio_only = keep_audio and not need_transcript`
→ 排 `asr` job 但传 `transcribe=False`。
实现上更干净的做法：`asr_service` 加 `extract_only()` 方法（只下载 + 抽 MP3，不加载模型）。

### 测试
- `test_keep_audio_keeps_file_without_transcribing` —— keep_audio=1 且有字幕时，
  音频文件存在但 `items.asr == 0`
- `test_collect_audio_still_forces_transcript` —— 回归：老行为不变

---

## 3. 任务状态栏：7 组 + hover 展开 + 终止/删除/重载

### 目标分组（用户指定）✅ 前端已实现
`空闲 / 采集中 / 待加工 / 加工中 / 待手核 / 待入库 / 失败`

### 与现状的映射 ✅
现状 `useGlobalTasks.js` 的 `STAGES` 是 6 组：

```js
collecting: ['queued', 'extracting', 'asr']
ai:         ['ai_processing']
tocollect:  ['extracted']
todo:       ['raw_ready', 'ready_to_parse']
review:     ['pending_review']
failed:     ['extract_failed', 'ai_failed']
```

新 7 组的对应：

| 新组 | 含义 | 状态集合 |
|------|------|---------|
| **空闲** | 排队准备采集的文件（用户确认） | `['queued']` |
| 采集中 | 正在抓取/转写 | `['extracting', 'asr']` |
| 待加工 | 原文就绪，等进加工队列 | `['raw_ready', 'ready_to_parse']` |
| 加工中 | AI 处理中 | `['ai_processing']` |
| 待手核 | AI 出稿，等用户确认 | `['pending_review']` |
| 待入库 | 原文已抓取，等点「素材入库」 | `['extracted']` |
| 失败 | 出错了 | `['extract_failed', 'ai_failed']` |

注意「空闲」不再是「没有任务」，而是「**排队等待采集**」这一组 —— 与「采集中」区分开。
`busy` 判定相应改为：`running > 0 || ai.active`，不受空闲组影响。

### hover 展开 ✅ 前端已实现
每个分组 hover → 向下展开一个浮层（`components/TaskGroupPop.vue`），**最多显示 3 个文件**：
- 文件名 + 右侧「✕」
- 浮层内容可**滚轮上下滚动**（`.pop-list` 的 `max-height: 74px` = 3 条，超出滚动）
- 浮层底部「查看全部 N 条 →」跳到该组的队列页

数据来源：`useGlobalTasks` 新增 `stageItems` / `itemsOf(stageKey)`，
一次拉取 `GET /api/workbench/status?limit=200`，5 秒轮询一次，hover 时不再打接口。

### ✕ 按钮的两种语义（用户指定）✅ 前端已实现 / 📋 端点待实现
| 所在分组 | 按钮 | 行为 |
|---------|------|------|
| 非失败组 | ✕ | **终止**该任务 → 任务进入**失败队列** |
| 失败组 | ✕ | **删除**该条目（含 A 层 md、媒体文件） |
| 失败组 | ↻（重载符号） | **重试**该条目 |

前端已实现的细节：
- 失败组的 ✕ 是**不可恢复操作** → 二次确认（第一次点变「?」，3 秒内再点才真删）
- 删除走已有的 `itemsApi.del`；重试走已有的 `itemsApi.retry` —— **这两个端点已存在，不用新写**
- 终止走新端点 `jobsApi.terminate(itemId)`（前端已占位）

### 需要的新端点 📋 待实现

```
POST /api/jobs/terminate/{item_id}
  → 终止正在跑的任务：标记 job 为 cancelled + item 转入失败态
  → 幂等；已完成的返回 ok=false, message='这条已经结束了，终止不了'
```

**终止的实现难点**：`queue.cancel(job_id)` 只对 `state='pending'` 生效，
已经在跑的 job（`state='running'`）取消不掉 —— 需要：

1. `jobs` 表加 `cancel_requested` 标记（或复用 `state='cancelled'` + 单独判断）
2. `pipeline.py` 的各阶段处理函数在关键节点检查该标记，命中就**提前退出**并把 item 置为失败
   - 检查点位置：`handle_extract` / `handle_asr` / `handle_ai` 的阶段循环里
   - 转写是长耗时操作（faster-whisper），只能在**段落之间**检查，不能瞬时打断 —— 这是物理限制，
     UI 上要如实提示「将在当前段落结束后停止」
3. item 状态转 `extract_failed`（或按 kind 转对应失败态），`error_reason='terminated'`

### 失败队列的「重载」📋 待验证
`POST /api/items/{id}/retry` 已有，但它只处理 `extract_failed` / `ai_failed` 等状态。
被「终止」产生的条目要走同一条路径 → 需确认 `error_reason='terminated'` 时
`retry_item` 的分支能正确入队（当前 `status == 'extract_failed'` 分支已覆盖，需补测）。

### 扩展 status 端点 📋 待实现
`GET /api/workbench/status` 增加每条 item 的 `job_id` 与 `job_state`，
让前端能判断「这条是不是真的在跑」（决定 ✕ 显示为「终止」还是不可用）。

### 测试 📋 待补
- `test_terminate_moves_item_to_failed`
- `test_terminate_is_idempotent`
- `test_terminate_retry_works`（终止后重试能重新入队）
- `test_status_returns_job_id`

---

## 4. 队列页（点分组或文件进入）✅ 已实现

### 路由
新增 `/queue?stage=<分组 key>&item=<条目 id>`（`views/QueueView.vue`）。
不是一级导航，从任务状态栏浮层或状态页跳入（与现在的 `/status` 同级）。

### 页面结构
- 顶部：七组切换 chips（一眼看完所有队列）+ 「全部任务 →」出口
- 中间：排队文件的列表，每行可**点击展开详情**
  - 展开内容：来源、字数、错误详情、来源链接、正文（可滚动）
- 支持 URL query `?stage=failed&item=12` 直接定位到某个文件并展开

### 端点
复用 `GET /api/workbench/status?limit=200`（列表）
+ `GET /api/items/{id}/content`（正文，**已存在**）—— **不需要新后端端点**。

### 队列页与状态页的关系
`/status`（任务状态页）保留 —— 它是「全流水线」视角。
`/queue` 是「单组视角」，更聚焦。两者可互相跳转（队列页右上角有「全部任务 →」）。

---

## 5. 采集区后的「审阅区域」✅ 已实现

### 用户描述
> 采集区域后加一个审阅区域，留两行区域显示文件名，下面紧跟详细内容
> （默认选择第一篇，可点击文件名改选查看）

### 位置
**采集区页面内**，采集卡（采集段 + 解析段）之后 —— `views/workbench/ReviewSection.vue`。

### 结构
```
审阅区
┌──────────────────────────────────────────┐
│ ① 文件名 A      ② 文件名 B      ③ 文件名 C │  ← 固定两行高度（52px）
├──────────────────────────────────────────┤
│ 详细内容（选中项的正文，可滚动）              │
└──────────────────────────────────────────┘
```
- 文件名区**固定两行**高度（`.rv-names { height: 52px }` = 2×22px + 间距），
  超出部分横向滚动，不把整块撑高
- 默认选中第一篇
- 点文件名切换详情

### 与「解析段」的关系
现在采集卡下半部分是「解析段」（选一条任务看正文，带「素材入库」等写操作）。
审阅区是**纯浏览**——批量看刚采集的素材，逐篇翻阅，不改任何东西。

### 数据 ✅ 复用现有端点
列表：`GET /api/workbench/status?limit=100`
正文：`GET /api/items/{id}/content`（**已存在**）
筛选状态：`extracted` / `raw_ready` / `ready_to_parse` / `pending_review`

---

## 6. 加工区 AI 总结：多选文件 + 粘贴文字

### 用户确认的语义
> 默认每篇文件各一篇，可选择合并成一篇笔记

### 现状
`POST /api/workbench/parse` 只接受单个 `item_id`（`ParseIn`），
处理完把结果落到该 item 的 `ai_summary`。

### 方案

#### 6.1 多选文件（各自一篇）✅ 前端已实现 / 📋 后端待实现
新端点：
```
POST /api/workbench/parse/batch
  body: { item_ids: [1,2,3], template_id, min_chars, mode: 'separate' }
  → mode='separate'：逐条跑 analyze_with_template，各自落 ai_summary，返回逐条结果
```
前端已实现的部分（`views/process/ParseSection.vue` + `composables/review/useParsePanel.js`）：
- 「选文件 / 粘文字」两个来源切换
- 文件清单带复选框 + 「全选」「清空」+ 「已选 N / M 篇」计数
- 多选且**未勾**「合并成一篇」→ 调 `parseBatch`（每篇各一篇）
- 多选且**勾了**「合并成一篇」→ 调 `parse`，payload 带 `item_ids` + `merge: true`
- 结果区显示逐篇一览（✓/✕ + 标题 + 字数/错误）

**为什么推荐队列化**：N 篇 × 1–3 分钟，同步调用会 HTTP 超时。
建议后端为每条 item 排一个 `ai` job（复用现有 `handle_ai` worker），
前端用现有的 `useGlobalTasks` 进度条看进度 —— 几乎不用新写 worker。

#### 6.2 粘贴文字 ✅ 前端已实现 / 📋 后端待实现
新端点：
```
POST /api/workbench/parse/text
  body: { text, template_id, min_chars }
  → 建一个 source_kind='paste' 的临时 item（platform='quick_note' 已有先例）
  → 跑 analyze_with_template
  → 结果进「待手核」队列
```
前端已实现：加工区「粘文字」模式下的 textarea + 「AI 总结」按钮，
调 `workbenchApi.parseText({ text, template_id, min_chars, mode })`。

---

## 7. 个人手稿后的分区 / 标签（占两行）✅ 已实现

### 现状
`views/process/ReviewCard.vue` 顺序：
`SourceText` → `ai-summary-line` → `ParseSection(①AI总结)` → `②个人手稿` → `TaxonomySection(③标签④分区)` → 入库按钮

用户要求：「个人手稿后面还是要有分区和标签模块，**占两行即可**」。

### 方案 ✅
`TaxonomySection.vue` 重写为**两行**：
- 第 1 行：③ 标签 —— chips 横向排 + 「＋ 标签（回车）」输入框
- 第 2 行：④ 分区 —— 已选分区 chips + 待定分区 chips + 「▤ 分区树（N）」按钮

分区树收进**行内浮层**（`.tree-pop`，320px 宽），
不再像以前那样纵向展开吃掉半屏。浮层里有分区树 + 新建分区输入框。

---

## 8. 去掉采集队列 / 加工队列条 ✅ 已实现

### 现状
- `WorkbenchView.vue` 顶部有 `<StatusStrip title="采集队列">`
- `ProcessView.vue` 顶部有 `<StatusStrip title="加工队列" :groups="queueGroups">`

用户要求：「软件中，去掉采集/加工队列，有任务状态栏就够了」。

### 方案 ✅
- 两个页面都移除 `StatusStrip`（组件本身保留，`/status` 页仍在用同类视觉）
- 加工区的**队列加载逻辑保留**（`loadQueue` 5 秒轮询）：
  采集提交后 worker 会把条目推进到 `raw_ready` / `extract_failed`，
  不刷新就一直显示旧数据
- 采集区失去的「点条目选中」入口，由**审阅区**承担（文件列表可点选）

---

## 9. 任务状态栏的位置调整（"夹进采集区顶部格子"）✅ 已实现

### 用户描述
> 顶部的采集区格子的中间空很多，把置顶的任务状态栏给夹进去（还是全局位置）

### 解读
任务状态栏目前是 **App 壳层全局**（`App.vue` 里 `<GlobalTaskBar />`，
在 topbar 之下、所有页面共享）。用户看到采集区顶部空出一大块，
希望状态栏**视觉上嵌进那个位置**，但**位置仍是全局的**。

### 方案 ✅
`GlobalTaskBar.vue` 的样式从「贴边细条」改成「**内容区顶部的第一张卡片**」：
```css
.gtb {
  margin: 12px 20px 0;      /* 左右与 .content 的 padding 对齐 */
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--bg-panel);
}
```
同时 `.content` 的 `padding-top` 从 20px 收到 14px，避免顶部出现双层留白。

效果：任务状态栏与下面的卡片左右对齐、圆角一致 —— 视觉上就是内容区的第一张卡片，
正好填上原来空掉的位置。**位置仍是全局的**：所有页面共享这一条。

---

## 10. 设置页：去掉「提示词模板」，内容并入常规设置 ✅ 已实现

### 现状
`ManageView.vue` 四个页签：`提示词模板 / 个性化 / 组件 / 常规设置`

`ManagePrompts.vue` 内含三个子页签：`解析 / 个人创作 / 面向接口（AI提示词）`
- 解析 → `ManageParseTemplates.vue`（解析模板 CRUD）
- 个人创作 → `ManageNoteTemplates.vue`（创作模板 CRUD）
- 面向接口 → `PromptEditor.vue`（prompts/extract.txt 编辑）

### 剩余待办（需后端改动）

| 项 | 端点 | 状态 |
|----|------|------|
| 终止正在跑的任务 | `POST /api/jobs/terminate/{item_id}` | 📋 待实现 |
| status 端点带 job_id | `GET /api/workbench/status` 扩展 | 📋 待实现 |
| 多选批量总结 | `POST /api/workbench/parse/batch` | 📋 待实现 |
| 粘贴文字总结 | `POST /api/workbench/parse/text` | 📋 待实现 |
| 保留音频语义 | `app/workers/pipeline.py` + migration | 📋 待实现 |

---

## 11. 实施顺序（每步都是「红→绿」）

| 步骤 | 内容 | 门禁 | 状态 |
|------|------|------|------|
| 1 | ASR 模型目录扩到 9 档（§1） | `pytest tests/test_asr_models.py` | ✅ |
| 2 | 保留音频语义（§2） | 新增 2 个 pytest | 📋 |
| 3 | status 端点带 job_id（§3） | 契约测试 | 📋 |
| 4 | terminate 端点（§3） | 3 个 pytest | 📋 |
| 5 | 任务状态栏 7 组 + hover 浮层（§3） | eslint + 渲染验证 | ✅ |
| 6 | 队列页 `/queue`（§4） | 渲染验证 | ✅ |
| 7 | 审阅区（§5） | 渲染验证 | ✅ |
| 8 | AI 总结多选 + 粘贴（§6） | 前端 ✅ / 后端 📋 | 前端 ✅ |
| 9 | 分区标签压两行（§7） | 结构测试 | ✅ |
| 10 | 移除采集/加工队列条（§8） | 渲染验证 | ✅ |
| 11 | 状态栏位置调整（§9） | 截图比对 | ✅ |
| 12 | 设置页合并（§10） | 结构测试（行数棘轮） | ✅ |

**本轮门禁结果**：pytest 299 passed / 2 skipped · mypy 80 files clean ·
ruff clean · structure+contract 8 passed · eslint 0 · vite build OK

---

## 12. 风险清单

| 风险 | 等级 | 处置 |
|------|------|------|
| 终止正在跑的 ASR 任务不能瞬时生效 | 中 | 只能在段落边界检查；UI 如实说明 |
| `collect_audio` 语义扩展可能影响老用户预期 | 中 | 保留强制转写行为，只**新增**能力，不改老路径 |
| 多选 AI 总结 N 篇 × 3 分钟 = 长时间等待 | 中 | 队列化 + 复用现有进度条 |
| 采集区失去「点条目选中」入口 | 低 | 由审阅区承担 |
| `ManageGeneral` 拆分会动到设置页结构 | 低 | 有渲染测试兜底 |
| 500 行棘轮 | 低 | 每步都跑 `frontend_structure_test.py` |
| 测试改全局环境变量污染其他用例 | **已发生** | 用 `monkeypatch`，不要裸 `os.environ` |

---

## 13. 明确不做

- 不改后端 ASR 引擎本身（仍是 faster-whisper CPU）
- 不引入新的前端框架/状态库
- 不动 `/status` 页（任务状态完整页保留）
- 不做队列页的批量操作（批量删除/重试）—— 先做单条

