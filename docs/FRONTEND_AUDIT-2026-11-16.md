# 前端业务逻辑验证报告（2026-11-16）

对象：`secondbrain/frontend`（Vue 3 + Vite）+ 与之耦合的后端接口契约  
范围：**只做前端**。后端待改项列在第 5 节，等前端效果确认后再动。

---

## 0. 结论

前端主链（采集 → 加工 → 入库 → 阅读/检索 → 原创）**此前有三条是不通的**，  
不是"体验不好"，是点了必然失败：

| 链路        | 修复前实际结果                                               |
| --------- | ----------------------------------------------------- |
| 原创区保存创作笔记 | 分区树解析错 → 只渲染出一个无名 chip → 提交 `[null]` → **422，永远存不进去** |
| 加工区处理一条素材 | 队列 chip 只能把条目在「未加工/待加工」间来回搬，**条目永远打不开**               |
| 加工区「重新分析」 | 对最常见的 `extracted` 状态必回 **400**                        |
| 采集区「素材入库」 | 对抓取失败的条目必回 **409**                                    |

现在：lint 0 问题、构建通过、结构/契约 8 例、渲染 24 项、两条真实浏览器 E2E 18 项全绿。

---

## 1. 怎么验的（可复现）

```bash
# 依赖（CI 最小集，不装语音/OCR 模型）
python -m venv .sbenv && .sbenv/Scripts/pip install -r backend/requirements-ci.txt

# 前端构建（后端从 frontend/dist 同源托管）
cd frontend && npx vite build

# 约束门禁 + 渲染
cd backend
python -m pytest tests/frontend_structure_test.py tests/frontend_contract_test.py -q   # 8 passed
python tests/frontend_render_test.py                                                  # 24/24
```

端到端脚本**各自起隔离实例**（temp vault + 随机端口，用完即毁），不需要手工起服务：

```bash
python verify_ui.py        # 原创区：套模板→未选分区被拦→选子分区→保存→查 md frontmatter
python verify_process.py   # 加工区：中文徽标 / 点 chip 打开条目 / 加入-退回待加工
python verify_ui2.py       # 本轮 7 项：Markdown 渲染 / 双链跳转 / 单一入库键 / 配图控件 / 标题 / 浅色主题
node mdcheck.mjs          # Markdown 渲染器 30 条纯函数断言（含 XSS 与协议白名单）
```

另有两条真实浏览器（Edge + CDP）端到端脚本，逐控件点击并断言后端落盘：

| 脚本                  | 覆盖                                               | 结果  |
| ------------------- | ------------------------------------------------ | --- |
| `verify_ui.py`      | 原创区：套模板 → 未选分区被拦 → 选子分区 → 保存 → 校验 md frontmatter | 9/9 |
| `verify_process.py` | 加工区：徽标中文、无「重新分析」、点 chip 打开条目、加入/退回待加工            | 9/9 |

> `verify_*.py` 放在工作区（审计用），不入库；断言都落在 API 与磁盘文件上，不看截图猜。

---

## 2. 已修复（P0：点了必失败）

**2.1 原创区无法保存（最严重）**

|                                                                           |   |              |   |      |
| ------------------------------------------------------------------------- | - | ------------ | - | ---- |
| `views/OriginalView.vue` 的 `loadPartitions` 写的是 \`r.items                 |   | r.partitions |   | r\`， |
| 而 `/api/partitions/tree` 返回 `{"tree":[...]}` —— 前两个字段都不存在，                |   |              |   |      |
| 整个对象被当成数组：`v-for` 遍历对象的值，只渲染出一个**没有名字的空 chip**；                           |   |              |   |      |
| 点它把 `undefined` 塞进 `draftPartitions`，`JSON.stringify` 后是 `[null]`，后端 422。 |   |              |   |      |

→ 显式取 `tree` 并兜底空数组；分区选择抽成 `components/original/ComposeTaxonomy.vue`，  
树摊平后**任意层级可选**（原来只渲染顶层，子分区选不到）。  
证据：`POST /api/notes {partitions:[null]}` → 422（修复前等价调用）；  
修复后 E2E 落盘 `partitions:\n  - 知识管理/方法论`。

**2.2 原创区标签删不掉**  
chip 上的 `✕` 只是文字，没有点击处理 → 加 `removeTag`。

**2.3 原创区点模板直接覆盖正文**  
`applyTemplate` 无确认 → 已有正文时先 `confirm`。

**2.4 加工区队列 chip 是死胡同**  
`useReview.pickQueue` 对 `raw_ready/ready_to_parse` 只做 `toggleQueue`，  
点一下把条目搬走、**永远打不开**，「待加工」组里的条目既不能看也不能跑 AI。  
→ 单击一律选中；队列归属改成核准卡头部的显式按钮「加入待加工 / 退回未加工」。

**2.5 加工区「重新分析」必 400**  
按钮不判状态，而 `POST /api/items/{id}/retry` 只接受  
`pending_review / ai_failed / extract_failed`（`app/api/routes/items.py:483-529`），  
`extracted` 落进 else 分支 → 400。→ 按状态显隐（`review/stageHints.js:REANALYZABLE`）。

**2.6 采集区「素材入库」必 409**  
`canCollect` 放了 `extract_failed`，而 `confirm-collect` 硬性要求  
`status == extracted`（`items.py:561-573`）。→ 主按钮收窄到 `extracted`；  
动作条拆出 `showActions`，失败条目仍保留「转写视频 / 重新采集 / 删除」。

---

## 3. 已修复（P1：给出错误结果或丢数据）

| #    | 现象                      | 根因                                           | 位置                                              |
| ---- | ----------------------- | -------------------------------------------- | ----------------------------------------------- |
| 3.1  | 加工区徽标显示裸状态码 `EXTRACTED` | 只映射 4 个状态，最常见的 `extracted` 落兜底               | `composables/review/stageHints.js`              |
| 3.2  | 「AI 摘要样式」永远是「要点式」       | 后端放在 `payload.item.ai_summary_type`，前端读顶层    | `useReview.js`                                  |
| 3.3  | **跨笔记写错手稿**             | 在 A 篇点「编辑手稿」后跳到 B 篇，编辑态不复位，保存把 A 的稿写进 B      | `NoteView.load(resetPanels)`                    |
| 3.4  | 展开原文后被合上                | 刷新信号也走 `load()`，无条件重置面板                      | 同上，拆分「换笔记」与「刷新」                                 |
| 3.5  | 加工区手稿切条目即丢              | `selectItem` 每次把 `personal_summary` 置空       | `manuscriptDrafts` 按 id 暂存                      |
| 3.6  | 标题编辑态跨条目泄漏              | 无 watch，输入框留着上一条的标题                          | `ReviewCard` / `workbench/ParseSection` 加 watch |
| 3.7  | 新建子分区落库挂错层级             | 把裸名塞进 `form.partitions`（存的是路径）               | `usePartitionsTags.createPartition` 用返回的 `path` |
| 3.8  | 后端一重启就弹幕式报错             | 3 秒轮询的 catch 每次都 toast                       | `useWorkbench.loadStatus` 只提示一次                 |
| 3.9  | 采集区自动选中已入库的素材           | 直接取 `states[0]`，不看阶段                         | `workbenchMeta.firstCollectable`                |
| 3.10 | 图谱失败时页面显示「暂无图谱数据」       | 裸 `fetch` 把 `{detail}` 当图谱数据                 | `HomeView` 走 api client                         |
| 3.11 | 删除笔记后图谱/文件树留着幽灵条目       | 只删了搜索结果                                      | `reloadAfterMove()`                             |
| 3.12 | 回查原文打开的是**另一条**素材       | `inbox_path.includes(stem)` 子串匹配             | 改按文件名精确匹配                                       |
| 3.13 | LAN 模式下分区/图谱/分段静默空掉     | 4 处裸 `fetch` 不带 `x-sb-token`                 | 统一走 client（新增 `api/taxonomy.js`）                |
| 3.14 | 侧边栏「失败任务」恒为 0           | 只统计 `ai_failed`，漏 `extract_failed`           | `App.vue` `failedCount`                         |
| 3.15 | 界面暴露内部 scheme           | 直接铺 `quicknote:2026-11-16T09:28:00:305461ee` | 采集区/状态页换中文来源                                    |

---

## 4. 其他修复（P2）

- **图谱读不出来**：默认视角下所有节点缩放比都在 1 附近，标签只在 `scale>1.15` 时画 →  
  一屏彩色圆点没有文字。改为 ≤60 节点全画标签。
- **拖拽误选**：旋转松手会补一个 `click` → 顺手选中节点。按位移 >4px 丢弃点击。
- **fps 恒为 0**：布局收敛后模拟冻结（刻意的省电设计），`0fps` 让人以为卡住 → 去掉该项。
- **超时文案「0 分钟」**：10s/30s 接口按分钟取整 → 不到 1 分钟按秒说。
- **状态条重复请求**：父级已有数据但没透传，`StatusStrip` 自己又拉一次 → 传 `:items`。
- **设置页「AI 链路」整块丢失**：v42 拆 SettingsView 时模板没搬过去，  
  只剩 `.provider-list` 孤儿样式，全站**再也没有切换主链/备链的入口** → 补回列表、  
  健康状态、切换、恢复主链、最近失败原因。
- **设置页提示词死代码**：`savePrompt/resetPrompt/promptText` 有定义无 UI  
  （提示词已在「提示词模板」页签）→ 删除，避免两处改同一份数据。
- **渲染测试对 `/manage` 的期望过期**：仍断言旧的六个页签 →  
  测试长期红 = 没有门禁。按当前三页签结构更新断言。

---

## 5. 待后端（确认前端效果后再动）

按影响排序，每条带位置：

1. **`ready_to_parse` 没有消费者**（`api/routes/workbench.py:60-82`）  
   队列切换只改状态，没有任何 worker 扫这个状态 → 「待加工」是纯标记，  
   加入后不会自动跑 AI。要么接一个 worker，要么把这个状态从产品里去掉。
2. **`retry` 的状态分支不完整**（`api/routes/items.py:483-529`）  
   `extracted` 无分支（落到 400）、`raw_ready` 直接 400「去加工区生成摘要」。  
   前端现在只能把按钮藏起来——用户仍缺一个"重跑 AI"的入口。
3. ~~**看板把 `raw_ready` 归到「其它」**~~ —— **已修（2026-11-16，见第 9 节）**。
   `STATUS_GROUPS` 补了 `raw_ready` / `ready_to_parse` 到 `waiting` 档，
   并加了回归用例 `test_group_status_covers_processing_queue_states`。
4. **`vocab.partitions` 只给名字不给路径**（`services/review_service.py:148-153`）  
   建议分区是 `知识管理`，树里勾选用的是 `知识管理/方法论` → 对齐不上。
5. **两个分区接口形状不一致**（`api/routes/partitions.py:28` vs `:33`）  
   一个 `{partitions, tree}`，一个只有 `{tree}`；前端已各自兜住，但应统一。
6. **`confirm` 的 `summary_type` 恒为 `bullets`**（`review_service.py:176`）  
   前端从不传，结构化摘要入库后被写成要点式。
7. **缺按 inbox 路径查条目**：阅读页回查原文只能拉 500 条在客户端匹配，  
   超过 500 条就查不到（`NoteView.openSource`）。
8. **`confirm-collect` 只接受 `extracted`**：若"抓取失败也可入库"是产品意图，  
   后端要放开；若不是，前端已按现状收窄（现在一致了）。

---

## 6. 第二轮（按反馈改掉的 7 项）

| # | 要求 | 改法 |
|---|---|---|
| 6.1 | 加工区只保留底部的「总结入库」 | 删掉 ① 解析下方那个，底部改成 `btn primary`（与原来那个同款），并在按钮左侧写明「手稿与分区可留空，入库后再补」 |
| 6.2 | 右栏「我的创作」标题别被截断 | 宽度不动；标题独占一行、允许折行，刷新收成 `⟳` 图标贴右上。实测 `scrollWidth == clientWidth`，计数也可见 |
| 6.3 | 阅读页正文渲染 Markdown、双链可点 | 新增 `utils/markdown.js`（纯函数，30 条断言）；正文走 `v-html`，`[[目标\|别名]]` 渲染成虚线链接，点击按「出链 → /api/notes/suggest」两级解析后跳转 |
| 6.4 | 去掉 AI 标签建议，改纯手工 | 删 `useTagSuggestions.js`、`reviewApi.suggestTags`、`pending_tags` 相关函数与 `form.new_tags`；标签只来自词表勾选与手输 |
| 6.5 | `sendToOriginal` 是死代码 | 接回按钮「✎ 送到原创区」（① 行尾），草稿走原来的 sessionStorage 通道；原创区载入前若已有内容会先确认 |
| 6.6 | 编辑器跟随浅色主题 | 抽 `components/editor/vditorSetup.js`：监听 `<html data-theme>` → `setTheme`；同步脚本改为整目录拷 `content-theme`（原先只拷了 dark.css） |
| 6.7 | 列表上限不该静默截断 | 首页 500 / 原创区 200 改为「多取一条判溢出」，超出时在列表底部显示「只显示前 N 篇 + 加载全部」 |
| 6.8 | 配图行别用原生文件控件 | 原生 `input` 隐藏只做触发，换成「📎 选择图片」按钮并把文件名回显在按钮上；顺手修掉「同一个文件选第二次没反应」 |

### 验证（隔离实例，不碰真实库）

| 层 | 命令 | 结果 |
|---|---|---|
| 纯函数 | `node mdcheck.mjs`（30 条：XSS 转义 / 链接协议白名单 / 各语法） | 30/30 |
| 样式与结构 | `eslint src` / `vite build` | 0 问题 / 通过 |
| 约束门禁 | `pytest frontend_structure_test frontend_contract_test` | 8 passed |
| 渲染 | `tests/frontend_render_test.py` | 24/24 |
| 端到端 | `verify_ui.py`（原创区保存）/ `verify_process.py`（加工区队列） | 9/9 · 9/9 |
| 端到端 | `verify_ui2.py`（本轮 7 项逐条断言） | 22/22 |

`verify_ui2.py` 覆盖：h2/li/pre/strong/blockquote 渲染、正文无裸 `##`、双链点击跳转成功、
入库按钮仅 1 个且带 primary、无可见原生 file 控件、标题不截断、浅色→`sb-editor--light`
且 Vditor 脱离 `vditor--dark`、深色可切回、无溢出时不显示截断提示。

### 遗留（本轮未做）

- **列表截断的「超限」分支没有造 500 篇实测**：只验证了「不超限时提示不出现」。
  判定逻辑是「多取一条长度为 cap+1」，属确定性判断，但没跑真实大数据。
- 截断提示的「加载全部」按 5000 条请求，超大库仍会一次拉满（后续应改分页/懒加载）。
- ~~阅读页的「引用关系」恒空~~ → 已复核，是我测试环境的问题（临时目录 8.3 短名），
  产品本身正常，见第 9 节。

## 7. 门禁建议

现在这套约束全靠人手跑。最小闭环：

```yaml
# .github/workflows/frontend.yml
- npm ci && npx eslint src && npx vite build
- pytest tests/frontend_structure_test.py tests/frontend_contract_test.py
- python tests/frontend_render_test.py
```

`structure_test` 的 500 行棘轮两轮里被顶破四次（`client.js` 505 / `useWorkbench.js` 508 /
`MarkdownEditor.vue` 554 / `OriginalView.vue` 506），靠拆
`api/taxonomy.js`、`composables/workbenchMeta.js`、`composables/review/stageHints.js`、
`components/editor/vditorSetup.js`、`components/original/ComposeTaxonomy.vue`
和把通用正文排版移进 `assets/main.css` 压回限内。当前最紧的三个文件：`MarkdownEditor.vue`
与 `useWorkbench.js` 各 500 行（正好卡线），`OriginalView.vue` 499 —— 再动就得先拆。
不进门禁，下一次重构还会顶上去。

---

## 8. 改完怎么交付到 exe

打包版读的前端不是源码目录，而是包内的 `_internal/frontend/dist`
（`secondbrain.spec` 里 `datas.append((FRONTEND_DIST, "frontend/dist"))`）。
**源码改完不更新这一步，双击 exe 看到的还是旧界面。**

新增 `scripts/update_app.py` 把这件事变成一条命令：

```bash
python scripts/update_app.py           # 纯前端改动：构建 → 镜像进安装目录 → 校验（秒级）
python scripts/update_app.py --full    # 后端/依赖/spec 改动：PyInstaller 重打 + deploy.py 部署
python scripts/update_app.py --no-build --dry-run   # 只看差异，不动文件
```

它做的三件事：

1. `npm run build`（prebuild 会把 vditor 资源同步进 `public/`）；
2. 把 `frontend/dist` **镜像**到 `<安装目录>/_internal/frontend/dist`
   —— 旧目录整体挪到 `_dist-old-<时间戳>` 而不是删除，可整目录回滚；
3. **逐文件哈希比对**（文件数 + 总字节 + 每文件 sha256 + `index.html`），
   不一致直接非零退出。不靠「看起来没问题」。

安全约束：目标目录必须已有 `SecondBrain.exe`；检测到 exe 正在运行就中止
（Windows 文件锁会留下半新半旧的 dist → 白屏）。

首次执行实测（2026-11-16）：

```
当前安装目录：47 个文件 / 5.3MB / 入口 index-BNm-_U54.js
待装新版本：  51 个文件 / 5.4MB / 入口 index-DXDo2gU6.js
[3/3] 校验  ✓ 逐文件哈希一致（51 个文件）
```

再用打包版本身验证「它确实在提供新前端」：临时 `SECOND_BRAIN_CONFIG`
指向临时 vault 与端口 7811 启动 `SecondBrain.exe`，取首页与入口 chunk——

```
[首页] 入口 chunk = /assets/index-DXDo2gU6.js
[对比] 源 index.html sha256 = 6decfc8276235ad7…
[对比] 服 index.html sha256 = 6decfc8276235ad7…
[资源] /assets/index-DXDo2gU6.js → 200, 130KB, 与源一致=True
[后端] version=0.11.6 ok=True
```

不碰真实库（`D:/AllDocument666/Systems666/ChaoNaoKu`），跑完即关进程。
再跑一次脚本会输出「内容完全一致，无需更新」——幂等。

---

## 9. 第三轮：复核 + 后端修复（2026-11-16 下午）

### 9.1 撤销一条错误结论

前两轮我说「`links` 表没写进去，所以 `outlinks`/`backlinks` 恒空」——**这条是错的，撤销**。

根因在我自己的测试环境：`tempfile.mkdtemp()` 返回 `C://Users//LOUISB~1//AppData//Local//Temp//...`
（用户名带空格 → 8.3 短名），而 `Path.resolve()` / `_resolve_in_vault()` 会把短名展开成长名。
于是 links 表里存短名、查询用长名，`WHERE s.note_path = ?` 匹配不上。

换成 `E:/sbtest-longpath/vault`（长名）后，同一份代码：

```
links: [{'src_note_id': 1, 'dst_note_id': 2, 'kind': 'citation'}]
[1] 引用方  outlinks=[('目标', 'citation')]  backlinks=[]
[2] 目标    outlinks=[]                      backlinks=[('引用方', 'citation')]
```

修的是**测试夹具**：`tests/harness.py` 与 `tests/test_secondbrain.py` 的临时目录加 `.resolve()`，
并在两处写了注释说明"不 resolve 会让链接类断言假红"。
真实库路径（`D:/AllDocument666/...`）没有这个问题。

顺带说明：这个假红在修前会让整个后端套件出现 **1 failed**
（`test_citation_by_title_resolves_to_dated_filename`），修后 **239 passed / 1 skipped / 0 failed**。

### 9.2 新发现并修复：frontmatter 块标量（数据丢失级）

`dump_frontmatter()` 把含换行的字符串写成 `key: |`（块标量），
但 `parse_frontmatter()` 只把这种值置成空串就往下走，后面的缩进行继续按普通行解析：

- 行内有 ASCII 冒号 → 被当成新字段，frontmatter 被污染；
- 行首是 `- ` → 被当成数组项，多行文本变成**字符串列表**。

后果链条（首次入库就会触发）：

1. `review_service._write_processed()` 写入 `ai_summary: |` / `personal_summary: |`；
2. 阅读页 `note.summary` 读回来是 `[]` 或 `['第一行','第二行']` → 「AI 摘要」「个人手稿」两块空白/错乱；
3. `fill_manuscript()` 读出被污染的 frontmatter 再写回 → 磁盘上变成 `ai_summary: []`，**摘要被抹掉**。

修复：`app/core/vault.py` 的 `parse_frontmatter` 支持 `|` / `>` / `|-`，
按非空行最小缩进去 dedent（保留块内相对缩进），并新增 `_as_text()` 让
`Note.summary` / `Note.manuscript` 兼容历史上的列表脏数据。

证据（同一篇 md，修复前后）：

| | 修复前 | 修复后 |
|---|---|---|
| `summary` 类型 | `list` | `str` |
| 多行内容 | `['- 先写一句话…', '- 再列已知…']` | 原样多行文本 |
| 补写手稿后磁盘 `ai_summary` | `[]`（摘要丢失） | 仍是块标量，内容不变 |

回归用例：`tests/frontmatter_roundtrip_test.py`（20 条）——块标量三种写法、
块内 `- ` 行与冒号行不误判、块后字段仍能解析、dump→parse 逐字符往返、历史列表兼容。

### 9.3 前端：摘要/手稿也按 Markdown 渲染

正文渲染了、这两块还是 `pre-wrap`，同一页会出现两种排版：手稿里写的
`- 列表` / `**重点**` / `[[双链]]` 全是原样字符。现在共用 `utils/markdown.js`，
手稿里的双链与正文一样可点（CDP 实测：点「目标」跳到目标笔记）。

另加一层防御：`asText()` 在渲染前把数组拼回文本——**即使后端还是旧版本**（块标量缺陷未修），
阅读页也能把多行摘要正常显示成段落，而不是 `a,b,c`。

### 9.4 交付到 exe

| 改动 | 能否进现成 exe | 结果 |
|---|---|---|
| 阅读页摘要/手稿渲染 + 数组兼容 | 能（纯前端） | 已更新，入口 `index-CieARFlf.js`，运行中的实例刷新即生效 |
| frontmatter 块标量修复 | **不能**（需重打） | 源码 + 20 条测试已就绪 |
| 看板状态分档 | **不能**（需重打） | 源码 + 1 条测试已就绪 |

`update_app.py` 改成了「先暂存 → 校验 → 两次 rename 原子替换」，
所以**应用开着也能更新**（本次就是在 exe 运行中完成替换，端口 7688 立刻返回新入口）。

`--full` 这次跑不了：装 `backend/requirements.txt` 时 PyPI 返回 `502 Bad Gateway`
（Tunnel connection failed），打包依赖装不上（本机也没有 pyinstaller）。
网络恢复后执行 `python scripts/update_app.py --full` 即可把后端修复一起打进 exe。

⚠ 在重打之前，现成 exe 里的「补写手稿」仍会抹掉该笔记的 AI 摘要（9.2 的第 3 步）。
摘要原文还在数据库 `items.ai_summary` 里，可重新入库或用 SQL 取回，但 md 侧会空。


---

## 10. 第四轮：全局任务状态置顶 + 采集队列（v44）

### 10.1 采集区「任务状态」→「采集队列」；真正的状态置顶且全局

`WorkbenchView` 里那条带的标题改成**采集队列**（`StatusStrip` 默认标题也从
「任务状态」改成「队列」，采集区传「采集队列」、加工区本来就是「加工队列」）。

真正的全局状态新增 `components/GlobalTaskBar.vue`，挂在 App 壳层
`<header class="topbar">` 下面、`.content` 上面 —— 在滚动容器之外，所以任何页面
任何滚动位置都看得见：

```
任务 ●  2 采集中  1 AI 处理中  5 待入库  0 待加工  3 待核准  1 失败   语音转写 · 某标题 [====  ] 42%   全部任务
```

数据来自新 `composables/useGlobalTasks.js`（**模块级单例**）：进度接口 2s、
采集统计 5s，`start()/stop()` 引用计数，只在 App 挂载时起一次。

两个必须说清的点：

1. **六个阶段覆盖状态机里所有未完成状态**。第一版只写了五个，漏了 `extracted`
   （已抓到原文、等用户点「素材入库」）—— 实测 3 条这样的素材在任务条上显示 0，
   而采集队列里明明列着。现在补成「待入库」，顺序按生命周期排：
   采集中 → AI 处理中 → 待入库 → 待加工 → 待核准 → 失败。
2. **顺带消掉一处重复请求**。`AiProgressBar` 原本自带 2s 轮询，和新任务条各打一次
   `/api/workbench/progress`——打包版日志里同一秒两条 GET 长这样：
   ```
   11:30:54,932 GET /api/workbench/progress -> 200 (4.7ms)
   11:30:54,944 GET /api/workbench/progress -> 200 (6.8ms)
   ```
   现在浮窗只读同一份快照，自己只保留 1s 本地秒表。

### 10.2 采集链接段的「模型模块」——先说事实，再决定加什么

查了整条采集链路：`POST /api/collect/parse` 是**纯规则**（平台识别 + trafilatura
正文抽取），`ingest_service.preview()` 也只查已有 source_url 做精确去重。
**没有调用大模型**。`POST /api/collect/submit` 才用到本地 embedding 做相似度软提示
（`_similar_candidates`，不可用时静默跳过）。

所以「给采集链接加 AI 模块」没有真实对象可接。加一个空的「AI」进度只会是假控件。
改成**如实标注**：采集卡底部新增 `本段引擎` 一行 ——

```
本段引擎  规则解析  语音转写·画面 OCR·向量  大模型（摘要/标签）在加工区    ● 语音转写 · 42%
```

后三样是提交后**后台队列**里真会跑的东西（`jobs.kind` = asr / ocr / embed），
右侧那截实时读全局任务快照，显示当前跑到哪一步；没有任务时写「队列空闲」。

### 10.3 「采集模板」是个死配置（回答：它有何作用）

**没有任何作用。** 证据链：

| 位置 | 事实 |
|---|---|
| 界面 | 设置 → 提示词模板 → 采集（`ManagePrompts.vue` → `PromptEditor scope="collect"`） |
| 写入 | `POST /api/settings/prompts`，`scope=collect` → 写 `prompts/collect.txt` |
| 读取 | **无**。`grep -rn "collect.txt" backend/app` 只命中 settings 路由自身 |
| AI 真正读的 | `ai_service.load_prompt_template()`（`app/providers/ai_service.py:282`）只读 `prompts/extract.txt` |
| 采集链路 | 不调模型，没有 prompt 可注入（见 10.2） |

也就是说：在那里改内容 → 保存成功 → 刷新后显示你改过的样子 → **对任何流程都没影响**。
属于和「AI 标签建议」同一类假控件。

处理：删掉设置页的「采集」子页签（`subs` 从四项变三项，默认页签改为「解析」）。
后端 `/api/settings/prompts` 仍接受 `scope=collect`，将来采集真加了模型步骤可直接恢复，
不用改接口。渲染门禁里的 `/manage` 断言同步更新（否则它会因为少了两个字一直红）。

### 10.4 exe：后端修复终于打进去了（以及一个此前没人发现的缺口）

**前置发现：装好的 exe 里根本没有模型运行时。**
`SecondBrain/_internal` 下没有 `onnxruntime` / `cv2` / `rapidocr` / `faster_whisper` /
`ctranslate2`。也就是说打包版的**语音转写、画面 OCR、向量嵌入一直是不可用的**
（代码里是 try/except 惰性导入，所以只是静默降级，界面上看不出来）。

**本机打包的两个坑**

1. `requirements.txt` 缺 `pywebview` / `pythonnet`（`app/desktop.py:164` 是运行时可选导入）。
   不显式装，新 exe 会丢掉桌面窗口、退化成开系统浏览器 → 补装。
2. `onnxruntime` 在这台机器上**装得上但导不进**：
   - 1.32.0 → `0xC0000005` 访问冲突（PyInstaller 的隔离导入子进程直接段错误，构建中断）
   - 1.23 / 1.22 → `ImportError: DLL 初始化例程失败`
   - VC 运行库（`vcruntime140` / `msvcp140` / `vcruntime140_1`）都在 → 属 ort 与本机不兼容

修法：`secondbrain.spec` 里加构建期探测（子进程 `import onnxruntime`，返回码非 0 即排除），
把 `onnxruntime / rapidocr / faster_whisper / ctranslate2 / cv2` 从 `hiddenimports`、
`datas`、`excludes` 三处统一切掉，并**打印受影响的能力清单**：

```
[spec] 警告：onnxruntime 在本机无法导入，已排除模型栈 onnxruntime, rapidocr, faster_whisper, ctranslate2, cv2
[spec]       受影响的打包版能力：语音转写（ASR）、画面文字识别（OCR）、
[spec]       向量嵌入（相似提示）。三者会按代码里的降级路径静默跳过，
[spec]       其余功能（采集 / 加工 / AI 总结 / 搜索 / 双链）不受影响。
```

不这么做的话，换台能跑 ort 的机器打包时又会要重新踩一遍；也不至于产出一个
「OCR 静默全废」的包还以为是好的。

**部署与验证**

```
当前安装：110 个 .pyd → 新版 112 个
旧程序 → SecondBrain/_old-20261116-113454/（139MB，确认正常后可删）
用户数据：config / data 原地保留（vault 仍是 D:/AllDocument666/Systems666/ChaoNaoKu）
```

`verify_build.py`（12/12）不看我自己的构建日志，直接在**产物本身**上跑：

| 断言 | 结果 |
|---|---|
| 产物能启动（`--no-browser`，临时 config + 7811） | OK |
| `ai_summary: \|` 读回是字符串、多行完整（含 `- ` 列表行） | OK |
| 补写手稿后磁盘仍是块标量、不出现 `ai_summary: []` | OK |
| 回写后摘要内容不变 | OK |
| 看板 `status_groups` 里 `raw_ready` 不落进 other | OK |
| 新前端文案（采集队列 / 本段引擎）在产物 chunk 里 | OK（15 个 chunk） |

> 中间踩了一次自己的假红：断言只扫 `index-*.js`，而页面按路由拆 chunk（`WorkbenchView-*.js`），
> 于是「文案不在包里」——改扫全部 `*.js` 后通过。

部署后对**运行中的应用**（7688，用户真实库）跑渲染门禁：**24/24 通过**。

### 10.5 第四轮验证汇总

| 层 | 命令 | 结果 |
|---|---|---|
| 静态 | `eslint src` / `vite build` | 0 / 通过 |
| 约束 | `pytest frontend_structure_test frontend_contract_test` | 8 passed |
| 后端全量 | `pytest tests/ --ignore=tests/frontend_render_test.py` | 239 passed / 1 skipped |
| 渲染 | `tests/frontend_render_test.py`（对 7688 部署后的应用） | 24/24 |
| E2E | `verify_ui` / `verify_process` / `verify_ui2` / `verify_taskbar` | 9 / 9 / 22 / 9 |
| 产物 | `verify_build.py`（在 exe 上跑） | 12/12 |

`verify_taskbar.py` 覆盖：任务条常驻、六阶段齐全、counting 正确、有计数可点 /
0 计数不可点、点「待入库」跳到采集区、点 0 计数的「失败」不跳转、看板页也有任务条。

---

## 11. 第五轮：后端收尾（v44 后端）—— 从「半通」到「全通」

### 11.1 六项后端/前后端契约改动

本轮全部来自审计报告 §4–§5 已定位但**当时没做完**的项，逐条闭环：

| # | 问题（改前） | 改动 | 文件 |
|---|---|---|---|
| 1 | `ready_to_parse`（待加工）**没有任何消费者** —— 用户点进队列后什么都不发生，只是个状态标记 | 新增 `ingest_service.ready_to_parse_ids(limit)`（FIFO）+ `POST /api/workbench/queue/run`（手动触发，limit 1–20），把候选送进已注册的 `handle_ai`（AI 提取 → pending_review）。手动而非自动：本地模型单条 1–3 分钟、队列并发 2，批量导入后自动跑会瞬间打满 CPU | `ingest_service.py`、`workbench.py` |
| 2 | `/api/items/{id}/retry` 对 `extracted` / `raw_ready` / `ready_to_parse` 一律 400「去加工区」—— 但失败列表的重试按钮就是打这个接口，点了报错 | 三态统一入 `ai` 队列（与 `ai_failed` / `pending_review` 一致），不再 400 | `items.py` |
| 3 | 加工区词表 `vocab.partitions` 只有裸名 —— 层级分区无法正确引用，裸名会被挂到根分区 | 改为 `{name, path}` 数组，按 path 排序 | `review_service.py` |
| 4 | `GET /api/partitions` 返回 `{partitions, tree}`，`GET /api/partitions/tree` 只返回 `{tree}` —— 前端原创区曾因此把对象当数组，`[null]` 提交 → 422，整个区无法保存 | 两个接口统一返回 `{partitions, tree}`（前端保留显式取 `tree` 的兜底，可互换） | `partitions.py` |
| 5 | `review.confirm(summary_type=...)` 只写 B 层 md，不回写 `items.ai_summary_type` —— 核准后加工区徽标仍显示旧类型 | `ingest_service.update_item` 加 `ai_summary_type` 列；confirm 回写 | `review_service.py`、`ingest_service.py` |
| 6 | 阅读页「查看原文」拉 500 条列表在客户端按文件名过滤 —— 分页一深就找不到，还整列表传输；旧代码已修子串误命中但没修分页 | 新增 `GET /api/items/by-inbox?path=...`（完整路径精确 / 裸文件名收尾锚定），前端 `itemsApi.byInbox` + `NoteView.openSource` 改调它；404 视为「素材已删」而非报错 | `ingest_service.py`、`items.py`、`client.js`、`NoteView.vue` |

### 11.2 自检

- 新增 `TestBackendFinishV44`（9 个回归用例），直接打真实路由/服务方法，不靠源码字符串断言。
  - 一次**自我证伪**：`queue/run` 用例写死"送进本用例造的 id"，但测试库共享、前面用例留了更早的 `ready_to_parse` —— FIFO 正确地取了更早的。改断言为"路由送进队列的 = 服务层给出的候选"，而非改结论。
- 后端全量：`pytest tests/ --ignore=tests/frontend_render_test.py` → **248 passed / 1 skipped**（上轮 239，+9）。
- 结构/契约：8 passed；前端 `eslint src` 0 error、`vite build` 通过。

### 11.3 实例测试（真进程 + 真端口 + 真 SQLite）

`verify_backend_v44.py`（工作区）用 `IsolatedServer` 起真服务，走完整 HTTP 链路：**14/14 通过**。

一次**自我证伪**：首轮 7 红全是我脚本写错前置条件 —— submit 后还没抽原文（`inbox_path` 为空）、`toggle` 只接受 `raw_ready`、confirm 路径写反（应是 `/api/review/{id}/confirm`）、`/api/review/queue` 应为 `/pending`。查真实路由改正后全绿，产品代码未动。

### 11.4 重新打包部署 + 产物级验收

- `pyinstaller_v44.log`：`BUILD_EXIT=0`。模型栈排除告警是上轮既有的本机 onnxruntime 不兼容，本轮无新增问题。
- 部署：停 PID 61028 → `deploy.py` → 旧程序进 `_old-20261116-122444/`（259MB），`config`/`data` 原地保留，真实库 `D:/AllDocument666/Systems666/ChaoNaoKu` 未动。
- `verify_build_v44.py`（在**产物 exe 本身**上跑，临时 config + 7812）**11/11 通过**：by-inbox 命中/404、分区同形状、queue/run 真入队、三态 retry 不 400、confirm 落库、前端 byInbox 进包（15 chunks）。
- 上轮产物脚本 `verify_build.py` 复跑 **12/12**（块标量 / 回写不抹摘要 / 看板分档 / 新前端文案），无回归。

### 11.5 验收可用的验证矩阵

| 层 | 命令 | 结果 |
|---|---|---|
| 单元/路由 | `pytest tests/ --ignore=tests/frontend_render_test.py` | 248 passed / 1 skipped |
| 约束 | `pytest frontend_structure_test frontend_contract_test` | 8 passed |
| 前端静态 | `eslint src` / `vite build` | 0 / 通过 |
| 真实实例 | `verify_backend_v44.py` | 14/14 |
| 产物 | `verify_build_v44.py` / `verify_build.py` | 11/11 / 12/12 |
| 渲染门禁 | `render_gate_cdp.py`（CDP 版，6 页） | 6/6 |
| E2E | `verify_ui` / `verify_process` / `verify_ui2` / `verify_taskbar` | 9 / 9 / 22 / 9 |
| 前端改动专项 | `verify_open_source.py`（真实浏览器点「展开」→ 显示 A 层原文） | 4/4 |

> 渲染门禁原来用 `--dump-dom` 的那份在本会话失效（Edge 退出码 0 但输出 0 字节，独立 profile 也一样）——
> 是浏览器启动方式问题，CDP（`cdp_client.py`，E2E 一直在用）能把 Vue 正常挂载，故用 CDP 版做等价门禁。
> `verify_open_source.py` 亦两次自我证伪：按钮文案是「展开/收起」而非「查看原文」；首轮抓文本太早。
> 查 DOM 与 API 返回后改正脚本，产品代码未动。

### 11.6 遗留（不影响本轮验收，但需如实记录）

- **本机 onnxruntime 不兼容** → 打包版 ASR / OCR / 向量嵌入仍不可用（spec 构建期探测 + 静默降级，见 §10.4）。这是外部阻塞，本轮无法在本机消除。
- 安装目录下有两个旧程序备份：`_old-20261116-113454`（139MB）、`_old-20261116-122444`（259MB）。**未删除**（用户数据保护策略，需用户确认）。确认新版本稳定后可删。

---

## 12. 第六轮：替用户实际巡检（真实库只读 + 隔离实例写操作）

### 12.1 巡检方式与结果

用户要求「替我操作各方面实际跑一下，看看有啥问题」。做法：

1. **真实应用（跑用户真实库，只读）**：CDP 浏览器逐页打开 `/`、`/workbench`、
   `/process`、`/original`、`/status`、`/manage` 六页，页面内挂 fetch/XHR 探针统计
   每接口耗时与失败，抓 console 错误 / toast / 页面挂载情况 → `patrol_ui.py`。
2. **接口级**：把 20 个主要只读 GET 逐个打一遍记状态码/耗时 → `patrol_api.py`。
3. **写操作（隔离实例，不碰真实库）**：走完整「采集 → 待加工 → 核准入库 → 阅读页」
   流程，真实浏览器点按钮 → `patrol_flow.py`。

**页面层 0 问题**：六页全部 Vue 正常挂载、无 console 错误、无失败请求。

### 12.2 发现的两个真问题

**问题 1（已修）：加工队列不自动刷新。**

现象：隔离实例里页面停在 `/process`，采集提交后 worker 把条目推进到
`raw_ready` / `extract_failed`。6 秒后 API 已有 1 条、顶栏任务条也显示「失败 1」，
但加工队列仍「共 0 条 / 未加工 0 / 还没有任务」——用户开着页面永远看不到新素材，
必须手动刷新。

根因：`useReview.loadQueue()` 只在 `ProcessView` 的 `onMounted` 调一次；
全局任务条虽然 2s 轮询，但只更新 `/api/workbench/progress` 与
`/api/collect/stats` 的计数，不刷加工队列列表。

修法：`ProcessView.vue` 加 5 秒轮询 `loadQueue()`，页面不可见时跳过。
`loadQueue` 内部只在 `!current` 时自动选中，因此不会清掉用户正在写的手稿。
修复后实测 8 秒自动出现「共 1 条 / 未加工 1 / 刷新验证」并自动选中显示核准卡。

**问题 2（环境 + 配置，非代码缺陷）：设置接口慢 4 秒。**

`/api/settings/ai-model` 每次约 4090ms、`/api/settings/ollama` 约 2055ms。
根因：配置 `provider_extract = "ollama"`，但本机 11434 没有 ollama 监听
（`auto_start_ollama` 未能拉起），`_models_for` 对 ollama 每条链发 `/api/tags`
等 5 秒超时。加工区的 ModelPicker 挂载时就会卡这 4 秒。

这是本机未运行 ollama 与默认配置的组合结果，代码本身按设计降级（返回空列表 +
错误提示），不算 bug；但用户体验上每次进加工区都卡。要么启动 ollama，
要么把主链切到已配置的 API provider。本轮**未改默认配置**（属用户环境选择）。

### 12.3 三次自我证伪（探针/脚本误报，未改产品代码）

- `/api/config` 404 → 探针猜的路径，前端根本没用这个接口。
- 3 个接口报「error 字段」→ 响应里的正常字段 `error_reason: null`。
- 加工区「点待加工按钮没反应」→ 真正按钮在核准卡头部（`✎ 加入待加工`），
  工作区的「待加工」只是筛选标签；脚本点错位置。
- 「自动选中后可操作」断言失败 → worker 抢先跑 extract 失败，按钮是「重新分析」
  而非「加入待加工」；断言写窄，改判据为「核准卡出现」。

### 12.4 修复后的验证与部署

纯前端改动（只加轮询），走 `scripts/update_app.py` 秒级更新安装目录：
入口 `index-DbpMjjxy.js` → `index-06oaaErK.js`，51 文件哈希一致，
旧 dist 备份 `_dist-old-20261116-124722`。

| 层 | 命令 | 结果 |
|---|---|---|
| 前端静态 | `eslint src` / `vite build` | 0 / 通过 |
| 约束 | `pytest frontend_structure_test frontend_contract_test` | 8 passed |
| 后端全量 | `pytest tests/ --ignore=tests/frontend_render_test.py` | 248 passed / 1 skipped |
| 全流程 | `patrol_flow.py`（隔离实例写操作） | 8/8 |
| 队列刷新回归 | `verify_queue_refresh.py` | 3/3 |
| 渲染 | `render_gate_cdp.py`（对部署后应用） | 6/6 |
| E2E | `verify_ui` / `verify_process` / `verify_ui2` / `verify_taskbar` | 9 / 9 / 22 / 9 |

---

## 13. 第七轮（v45）：七大类 17 项改造

用户给了一份跨七个模块的需求清单。**复查找出的关键事实**：11-18 13:50–14:23
已有一轮改动（53 文件 / 2580 插入），17 项里 1 项已完成、4 项部分完成，
其余未做 —— 所以这轮是在既有基础上补齐，不是从零重写。

### 13.1 逐项落地

| # | 需求 | 改法 | 状态 |
|---|---|---|---|
| 1 | 未归类放在待入库与失败之间，统一样式 | 「未归类」从任务条右侧独立位置移入分组序列；胶囊与浮层样式逐项照抄 `TaskGroupPop`（尺寸/行高/列表上限/悬停 180ms 延迟关闭） | ✅ |
| 2 | 升级知识图谱引擎与视觉 | 邻接表高亮一跳邻居；边按两端节点色做渐变；焦点双层光晕；背景细网格；`hexAlpha` 显式算 rgba（不再拼 `#RRGGBBAA`，旧 WebView 会画成黑色）；调色板拆到 `graph/palette.js` 控制主文件行数 | ✅ |
| 3 | 移除识别与转写下方的解析部分及跳转链接 | 删掉「▤ 解析」标题块、空态文案与 `RouterLink to="/status"`；重试按钮下移到条目信息行；条目详情/原文/入库/重采/删除全部保留 | ✅ |
| 4 | 审阅内容改弹窗，取消展开收起 | 审阅区不再内联渲染正文；点文件名/「详情」开 `FullTextModal`（带行号） | ✅ |
| 5 | 审阅素材可删，原文旁加删除按钮 | 弹窗头部「🗑 删除」（先变「确认删除」再点执行）；`DELETE /api/items/{id}` 会删 A 层 md + items 行 + jobs，条目自动从待加工队列消失 | ✅ |
| 6 | 移除重复「生成结果」，保留「AI 总结详情」 | 删掉 `ParseSection` 里那块只读预览（它上面只加了注释说"统一"，实际还在渲染 —— 复查时发现的） | ✅ |
| 7 | 加工区逻辑参照采集区 | 新增 `process/SummaryReview.vue`，结构与样式对齐采集区 `ReviewSection` | ✅ |
| 8 | AI 总结默认多文件分开 + 创作模型右侧「合并总结」 | 勾选从文件选择区移到 `ModelPicker kind="create"` 右侧，选 <2 篇置灰；**后端补 `POST /parse/batch`**（原来前端在调但端点不存在，一次选 3 篇直接 404） | ✅ |
| 9 | 已总结文件名两行 + 下方正文 + 点击切换 | `SummaryReview` 两行胶囊 + `RawTextBlock` 阅读态；`useParsePanel` 新增 `summaryFiles/activeSummary/selectSummaryFile` | ✅ |
| 10 | 样式统一 + 默认阅读含行号 + 可切编辑 | `RawTextBlock` 重做：默认阅读态（行号/不可编辑）+「✎ 编辑」切 textarea；新增 `ContentEditor` 组合 `RawTextBlock` + `MarkdownEditor`，用于个人手稿与原创区 | ✅ |
| 11 | 看板四模块 + A/B/C/D 四层 | 后端 `GET /api/stats/layers`（A/B/C 扫目录、D 读 jobs）；`POST /api/stats/layers/d/export` 按需导出 MD 到 `_reports/`；前端 `LayerPanel` | ✅ |
| 12 | 平台适配迁入看板 + 已测时间 | `AdapterPanel` 迁入；新增 `app/core/adapter_state.py` 记录实测时间，显示「未测试 / X 小时前已测」 | ✅ |
| 13 | AI 链路迁入看板 + API 密钥整合 | `AiChainPanel`：链路切换 + 两条链 ModelPicker + base_url/模型/密钥同一块；设置区独立「API 密钥」卡已删 | ✅ |
| 14 | 五项配置合并到采集区 | 新增 `workbench/CollectSettings.vue`（默认收起、五个子页签）承载识别设置/转写模型/总结模型档案/个人创作/面向接口模板；`ManageGeneral` 只剩索引维护/Vault/系统 | ✅ |
| 15 | 牛皮纸护眼主题 + 更多个性化 | `html[data-theme='kraft']` 变量组；新增字号/边角/动效三个开关（localStorage + `data-*`，`main.js` 启动即应用）；Vditor 把 kraft 当浅色处理 | ✅ |
| 16 | 组件可点击选择 + 自动获取配置 | `GET /api/settings/components` 真实探测 yt-dlp/ffmpeg（PATH + bin_dir + `--version`，走 `proc.run` 防黑窗）与转写模型目录；前端行可展开，转写模型可直接点选档位 | ✅ |
| 17 | 手机端同步 | `main.css` 追加 720px/380px 块：任务条横向滚动不换行、四层/适配/链路单列、弹窗全屏、生成控制行竖排、组件行换行；实测四页 375px 无横向溢出 | ✅ |

### 13.2 复查发现的既有缺陷（不在用户清单里，但也修了）

1. **`/parse/batch` 与 `/parse/text` 后端从未实现** —— 前端 11-18 就写好了调用，选了多篇直接 404。这是本轮最大的硬缺口。
2. **`SettingsComponents` 读的字段后端不存在**（`ytdlp_ready` / `ffmpeg_ready` / `asr_ready`），三行永远「待后端支持」，是假控件。
3. **`ParseSection` 的「生成结果」只是加了注释说统一，实际仍在渲染** —— 需求 6 看起来已完成，实则没有。
4. **`ManageStorage` / `ManageMaintenance` / `ManageAi` 三个组件无任何引用**（死文件），未删（不在需求范围）。

### 13.3 两个数据安全修正（差点写出串篇 bug）

批量分开总结时，第 N 个结果对应第 N 条素材，而表单只绑定 `current` 一条。
如果切换总结文件时把内容回填表单、或批量结果无条件回填第一篇，
就会把 B 篇摘要写进 A 条素材的 `ai_summary`，入库时内容串篇。

处理：
- `selectSummaryFile` **只切下标、不回填**；
- 批量回填加了 `first.item_id === current.item.id` 条件；
- 合并总结只在「当前条目 = 落库那条」时回填，否则 toast 提示合并稿落在哪条。

### 13.4 验证矩阵

| 层 | 命令 | 结果 |
|---|---|---|
| 前端静态 | `eslint src` / `vite build` | 0 / 通过 |
| 结构约束 | `frontend_structure_test` + `frontend_contract_test` | 8 passed |
| 后端全量 | `pytest tests/ --ignore=tests/frontend_render_test.py` | **313 passed** / 2 skipped（新增 5 条批处理用例） |
| 需求验收 | `verify_v45.py`（26 项，覆盖七大类 + 手机端 375px） | **26/26** |
| 渲染门禁 | `render_gate_cdp.py`（对部署后应用） | 6/6 |
| E2E | `verify_ui` 9 / `verify_process` 9 / `verify_ui2` 22 / `verify_taskbar` 10 / `verify_queue_refresh` 3 / `verify_open_source` 4 | 全通过 |

### 13.5 部署

改了后端 + 前端 → 全量重打（`BUILD_EXIT=0`）+ `deploy.py`，
再用 `update_app.py` 把最新前端（55 文件）覆盖进包（打包启动早于最后一轮前端改动）。
旧程序 → `_old-20261118-170828/`；`config`/`data` 原地保留，真实库未动。

### 13.6 验证脚本的自我证伪（都改脚本，未改产品）

- `verify_ui`「模板写入正文 0 字」：断言读 `.vditor-ir`，而原创区已改默认阅读态 →
  改读 `.ce .rtb-lt`（实测套模板后正文 22 行正常写入）。
- `verify_process` 两项：`.strip-item` 队列条 11-18 就删了；且页面自动选中哪条
  与脚本取的第一条不一致 → 改为「两条都推进到 raw_ready + 只断言显示了某条」。
- `verify_ui2` 四项：编辑器主题断言改到「先点编辑再验」。
- `verify_taskbar` 两项：阶段数从 6 变 8（多了未归类）；0 计数不可点是 JS 早退
  不是 DOM disabled → 改判 `zero` class。
- 渲染门禁三条：采集队列/本段引擎/提示词模板等文案本轮按要求删除 → 同步更新断言。

---

## 14. 第八轮（v46）：细化修正 12 项

用户对上一轮结果逐条纠偏，其中两处明确点出「你没改」（核准的文件名区、审阅的内容格子）。

### 14.1 逐项落地

| # | 用户要求 | 改法 |
|---|---|---|
| 1 | 去掉采集区的「采集与加工配置」 | 删 `CollectSettings.vue` 及挂载（五项配置改由各自场景承接） |
| 2 | 识别与转写 / 转写模型移到「保留音频」右边 | `CollectAsrBar` 去掉 margin/padding/上边框，移入 `.mb-actions` 同一行，省掉一整行高度 |
| 3 | 审阅要保留内容格子，只显示部分，点详情看全部 | `RawTextBlock` 新增 `previewLines`（默认 8 行）+ 截断提示「还有 N 行」+ 头部「详情」按钮 → 全屏弹窗 |
| 3b | AI 总结详情、个人手稿、原创稿同样要格子 | `ContentEditor` 统一：阅读态（RawTextBlock 截断）+「详情」+「编辑」；`ReviewCard` 的 AI 总结详情从 RawTextBlock 换成 ContentEditor |
| 4 | 本地导入的删除键移到审阅右侧 | 从 `ParseSection` 移除，加到审阅区 meta 行（与核准同一语义：删当前选中文件） |
| 5 | 核准去掉「加入待加工」「跳过本条」 | 两个按钮删除；队列归属由「待加工」分组决定 |
| 5b | 核准下要两行文件名空间（同审阅） | `ReviewCard` 顶部加 `.rv-names` 两行胶囊，`manualQueue + queue` 并集，点击 `selectItem` 切换 |
| 6 | 创作模型只允许 API Key 接入 | `providerOptions` 对 `kind=create` 只返回 API；提取链仍可本地 |
| 6b | 能设置 API Key、添加模型、检验通过才进列表 | 新增 `POST /api/settings/ai-key/test`（发一次 1-token 请求）；ModelPicker 加「＋」浮层：base_url/key/模型 → 检验 → 通过才 `saveAiKey(activate=true)` |
| 7 | 「思考」改「思考强度」，低/中/高/超高/极致多档 | 后端 `chains[kind].effort` + `efforts`（API 五档、ollama 关/低）；`save_ai_model` 接受 `effort`，ollama 映射成 `think` 布尔 |
| 8 | 合并总结 + 模板 + 字数合成「创作要求」，在创作模型右侧 | `ParseSection` 新增 `.create-req` 虚线块，三者收进去 |
| 8b | 模板列表要有「添加模板」行 + 每项叉号删除 | `PopSelect` 新增 `deletable` / `addLabel`（通用能力，转写模型也复用）；`ParseSection` 接 `createTemplate` / `deleteTemplate` |
| 9 | 原创区空模板右边加号、各模板名右边叉号 | 抽出 `views/original/DraftTemplates.vue`（原文件已 626 行超限），内置增删 |
| 10 | 看板 AI 链路改「本地模型设置」，只管本地模型 | 新组件 `LocalModelPanel`：服务状态/版本/地址、已装模型（参数量/量化/体积/更新时间）、设为默认、拉取带进度、自动拉起开关；`AiChainPanel` 退场 |
| 10b | 去掉该页冗余模块、合理布局 | 删掉与四层重复的 4 张 StatCard 与 StockPanel；保留趋势图与状态分档，「待补手稿」压成侧栏小卡 |
| 11 | 个性化很多功能用不了 | 根因：字号只改 `html` font-size 而组件全是 px，压根没生效 → 改用 `body { zoom }`；圆角扩大选择器覆盖面；新增「强调色」4 预设 |
| 12 | 组件区要可选 + 自定义添加 | 后端 `components/path`（自定义可执行路径）+ `components/custom`（新增/移除自定义组件）；前端每行可填路径、底部可添加组件 |
| 13 | 转写模型列表加「添加下载/本地路径」，下载显示进度，完成自动对接 | 新组件 `AsrModelAdd`（两种方式）；后端 `asr-model/download`（后台任务 + 目录体积算百分比）+ `asr-model/local`（校验 model.bin 后写配置并热生效） |
| 14 | 每周回顾与看板在登入时自动更新 | `main.py` 启动 3 秒后跑一次增量 `scan_vault()` |

### 14.2 这轮被测试救下的启动崩溃

`_boot_scan` 最初写在 `lifespan()` 内部，里面 `from app.services.index_service import get_index_service`。
Python 规则：函数内任何位置的 import 都会让该名字变成**整个函数**的局部变量 ——
于是上面那段「空索引自动扫描」会 `UnboundLocalError`，exe 直接起不来
（windowed 模式没控制台，只看到进程在、端口不通）。
`TestLifespanScope::test_no_shadowing_import_in_lifespan` 精确抓到，
把 `_boot_scan` 移到模块级后 313 passed。

### 14.3 验证

| 层 | 结果 |
|---|---|
| eslint / vite build | 0 error / 通过 |
| 结构约束 + 契约 | 8 passed（`OriginalView` 曾 626 行，抽出模板组件后 498） |
| 后端全量 | **313 passed** / 2 skipped |
| v46 验收 `verify_v46.py` | **23/23** |
| v45 回归 `verify_v45.py` | 27/27（断言更新到 v46 设计） |
| 其余 E2E | ui 9 / process 6 / ui2 22 / taskbar 10 / queue_refresh 3 |

### 14.4 断言过期（改脚本，未改产品）

- `verify_process`「加入待加工按钮」→ 本轮按要求删除，改判「总结入库主按钮」
- `verify_v45` 五项：AI 链路改本地模型设置、API 密钥迁走、点文件名改为点「详情」、删除键位置变、采集配置块删除
- 两套脚本造数据从 `raw_ready` 改 `pending_review`：前者会被 worker 立刻拉去提取，
  审阅区看不到素材，**假红**（这个坑在 v46 又踩了一次，已在脚本里注明）

### 14.5 部署后发现的真实事故：用户配置被写坏

部署完成、启动部署版后，日志第一行就是：

```
[config] 解析 E:/AllDocument666/Systems666/SecondBrain/config/config.toml 失败
（Cannot overwrite a value (at line 58, column 37)）→ 回退内置默认值，文件里的设置全部不生效
```

**现象**：`[ai.openai_compat]` 段里有两个 `model = ...` → 整份 TOML 非法 →
程序回退内置默认值，用户配置的所有模型、端点、开关全部静默失效。

**根因**（`app/core/config.py:583` 原实现）：

```python
if stripped.startswith(f"{key}") and "=" in stripped:
```

写 `key="model"` 时，`model_create = ...` 与 `model_extract = ...` 也以 `model`
开头，被当作同一个键替换掉；真正的 `model` 行没动。于是一行变两行，
而且**用户的 `model_create` 值被覆盖**。

**修复**：按键名精确匹配 —— `stripped.split("=", 1)[0].strip() == key`。
补 3 条回归测试（`TestSetTomlValuePrefix`）：`model` 不碰 `model_create` /
写后无重复键 / `think_extract` 不碰 `think_create`。

**用户数据处置**：
- 备份：`config/config.toml.bak-v46-190102`
- 去掉重复的 `model` 行，`model_create` / `model_extract` 原值保留（未被覆盖）
- 修复后 `tomllib` 解析通过，`provider=openai_compat`、`provider_extract=ollama` 均正常

这是一次**产品缺陷导致用户配置损坏**的事故，不是测试环境问题 ——
`set_toml_value` 被 `/ai-model`、`/ai-key`、`/asr-model`、`/ollama` 等多处调用，
任何一次保存都可能触发。

---

## 15. 第九轮：全量自检（未起效 / 矛盾 / 冗余）

用户要求「自检有哪些未起效、矛盾和冗余」。逐项核对后共发现 11 处，其中 3 处是会让功能直接失效的硬缺陷。

### 15.1 未起效（控件在、但不起作用）

| # | 现象 | 根因 | 修法 |
|---|---|---|---|
| 1 | **点「AI 总结」必然失败** | 模板写 `@click="runParse"`，Vue 把 MouseEvent 当 `mode` 传进 payload；后端 `pattern="^(ai\|local)$"` 直接 422 | 改成 `@click="runParse('ai')"`；实测请求体已是 `"mode":"ai"` |
| 2 | **思考强度选了不保存** | 保存写进 `config.toml` 的 `effort_create`，但 `OllamaProviderConfig` 里没有这个字段，解析时被丢掉，读回永远是 `auto` | dataclass 补 `effort_extract/effort_create` + 两段解析补读取；补 3 条持久化测试 |
| 3 | **思考强度不影响请求** | `reasoning_effort` 全项目只在设置路由里读写，AI 请求侧从不使用 | `ai_service` 加 `_effort(kind)` 并在三处调用点传参；`ai_providers` 的 API 通道带上 `reasoning_effort`，**对不认该字段的端点 400 时静默去掉重试一次** |
| 4 | **识别设置 / 提示词 / 模型档案 / 模板正文编辑全部不可达** | `views/SettingsView.vue` 从来没有注册路由（`/manage` 指向 ManageView），而 `SettingsAi`/`SettingsCollect` 只被它引用 —— 整链是死页面 | 新建 `SettingsDrawer` 抽屉，在使用它们的地方留入口：采集区「识别设置」、加工区「提示词」「模型档案」、原创区「管理」。实测四个抽屉都能打开出内容 |
| 5 | **本地模型面板的「模型目录」显示错的东西** | 接的是 `cfg.ai.embedding.model_dir`（bge 嵌入模型），让人以为 ollama 大模型存在那儿 | 改为 `OLLAMA_MODELS` 环境变量或 `~/.ollama/models` |

### 15.2 矛盾（两处行为不一致）

| # | 矛盾 | 处理 |
|---|---|---|
| 6 | 审阅区删除**点了就删**（不可恢复），而核准卡删除有 `confirm` —— 用户明确要求「作用和核准的删除键一样」 | 审阅也加同一个 `confirm` |
| 7 | 审阅区有**两个删除键**（meta 行 + 弹窗内），做同一件事 | 去掉弹窗里那个，只留 meta 行（用户要求「移到审阅的右边」） |
| 8 | 粘文字模式仍显示「合并总结」，恒置灰、永远无意义 | `v-if="sourceMode === 'file'"` 隐藏 |
| 9 | 选中篇数降到 1 时「合并总结」勾选仍为 true，行为却走单篇分支 | `watch(selectedIds)` 自动清掉勾选 |
| 10 | 看板四层（磁盘 MD 数）与四模块（数据库条目数）口径不同，界面没说明，用户会以为数字矛盾 | 标题旁写明「前三层数磁盘 MD，下面四个模块数数据库条目」 |

### 15.3 冗余

| # | 冗余 | 处理 |
|---|---|---|
| 11 | 8 个死文件：`SettingsView`（无路由）、`SettingsAi`、`SettingsCollect`、`ManageAi`/`ManageMaintenance`/`ManageStorage`（都是指向 SettingsView 的薄壳）、`ManageAdapters`（已迁看板）、`StatCard`（本轮删卡片后） | 全部删除；`SrtImporter`（180 行字幕导入器）**保留** —— 它是未接线功能而非废弃，删掉会丢失潜在能力 |
| 12 | 3 个重复 API 方法：`getComponents` / `setAutoStartOllama` / `getOllamaSettings`（前端已改用 `componentsApi` / `ollamaApi`） | 删除 |
| 13 | `StatsView` 228 行超过页面主壳上限 | 抽出 `ManuscriptCard`，回到 214 行 |

### 15.4 验证

| 层 | 结果 |
|---|---|
| eslint / vite build | 0 error / 通过 |
| 结构约束 + 契约 | 8 passed（页面主壳清单里 `SettingsView` 换成 `StatsView`，并注明删除原因） |
| 后端全量 | **319 passed** / 2 skipped（新增 3 条强度持久化用例） |
| E2E | v46 23/23、v45 27/27、ui 9/9、process 6/6、ui2 22/22、taskbar 10/10 |
| 交互实测 | 四个抽屉全部可打开且有内容；AI 总结请求体为 `"mode":"ai"`；组件自定义路径真实改变探测结果；审阅删除真实删除条目 |

### 15.5 未处理项（已确认，不影响使用）

- `components/SrtImporter.vue`（180 行）：字幕导入器，无任何入口。属未接线功能。
- 后端仍有若干端点前端不调用（`/api/notes/{id}/similar`、`/backlinks`、`/daily` 等）：它们服务于其它页面或 CLI，不是死代码。
- `ManageView` 的「组件」页里 `asr` 行与采集区的转写模型下拉功能重叠：前者看状态、后者选型号，属职责不同，保留。

---

## 16. 第十轮（v47）：交互细化 20 项

用户对上一轮的结果逐条纠偏，涵盖采集区、审阅区、加工区、看板、设置五处，
以及一次**流程级改造**（采集→待审阅→入库→待加工）。

### 16.1 逐项落地

| # | 用户要求 | 改法 |
|---|---|---|
| 1 | 采集区「保留音频」那行去掉识别设置 | 删 `CollectAsrBar` 里的「识别设置 ⋯」按钮与 `SettingsDrawer`（`RecognitionPanel` 仍由采集区其它入口承载） |
| 2 | 各控件距离有点近，调整位置 | `.mb-actions` gap 8→14px、`.audio-toggle` 内边距、`.asr-bar` gap 8→12px |
| 3 | 审阅去掉下面那个详情（重复） | `RawTextBlock` 加 `detailable` 开关，审阅的格子关掉内建「详情」 |
| 4 | 详情右边加编辑按钮 | 审阅 meta 行改为「详情 · ✎ 编辑」；编辑态是可编辑 textarea，保存走 `PATCH /api/items/{id}` 的 `raw_text` |
| 5 | 删除键位置与样式同核准 | 审阅的删除从 meta 行移到 **card-title 行最右**，`btn ghost sm` + danger 色，与核准逐项一致 |
| 6 | 文件选择区右边加「审阅通过」「重命名」，左边有多选和全选 | 审阅区新增 `.rv-bar`：左文件名区、右操作组（多选/全选/重命名/审阅通过） |
| 7 | 核准的文件选择区除审阅通过外同样改 | 核准区同样加 `.rv-bar` + 多选/全选/重命名（**不加「审阅通过」** —— 它的入库是下方「总结入库」） |
| 8 | 状态栏加「待审阅」列表 | `useGlobalTasks.js` 的 STAGES：`extracted` 从「待入库」改名为「待审阅」，位置在「采集中」之后 |
| 9 | 采集完进待审阅，审阅通过后入库并进待加工 | 「审阅通过」= `confirm-collect`：`extracted → raw_ready`（入库落 A 层 md），而 raw_ready 属于「待加工」组 |
| 10 | 「解析并入库」改「解析」 | 采集区按钮改名；同时**删掉解析区重复的「素材入库」** —— 入库动作统一收到审阅区 |
| 11 | 创作模型的 API 列表去掉，加号移到该位置改名「添加模型」 | `ModelPicker` 的 provider 下拉在创作链隐藏，原位置换成「＋ 添加模型」按钮 |
| 12 | API 模型名右边有删除符号，点击提示确认后删除 | `PopSelect` 的 `deletable` 复用；后端新增 `POST /api/settings/ai-model/forget` |
| 13 | 创作模型内与创作要求内模块间距相等 | `ModelPicker` gap 8→10px、`.create-req` gap 8→10px、padding 对齐 |
| 14 | 添加模板除取名外还要能粘贴内容 | 新建模板表单加 `textarea`（支持 Markdown 与 `{{date}}/{{title}}` 占位符），随 body 一起提交 |
| 15 | 核准区域两个文件名去掉下面那个 | 删 `ReviewCard` 的 `.title-row`（标题改由上方文件名胶囊显示） |
| 16 | AI 总结详情标号，和下面一样 | 标签改「① AI 总结详情」「② 个人手稿」，并删掉个人手稿上方重复的 `<label>` |
| 17 | 看板去掉没用的图，换有用的，形式多样，起码五个 | 新增 `GET /api/stats/charts`；前端 8 个图（漏斗/趋势/来源/分区/四层占比/AI 率/状态分档/图谱规模），形式含横向条形、趋势线、环形 |
| 18 | 设置去掉警告 | `SettingsSystem.vue` 三处黄框提示改成普通灰字（它们是使用提示不是错误） |
| 19 | 软件启动闪白 | ① `index.html` head 里加**同步内联脚本**：首帧前把主题/字号/圆角/动效/强调色写到 `<html>` 并设底色；② `desktop.py` 的 `create_window` 加 `background_color="#0d1117"`（WebView2 容器在首帧前是系统白底） |

### 16.2 顺带修掉的两个真问题

1. **「未归类」位置错了**：v45 把它挂在「待审阅」chip 之后，实际落在序列中段，
   与「放在待入库与失败之间」的要求不符。v47 改为挂在**「失败」chip 之前**。
2. **模型删除是假删除**：早期 `forget` 对内置预设直接 400（内置在代码里是常量），
   但 UI 上叉号对所有模型都显示 —— 用户点了撞墙。改成**隐藏语义**：
   记进 `ai.hidden_models`，生成列表时过滤，任何型号都能删且不会复活。

### 16.3 验证

| 层 | 结果 |
|---|---|
| eslint / vite build | 0 error / 通过 |
| 结构约束 + 契约 | 8 passed |
| 后端全量 | **322 passed** / 2 skipped（新增 3 条模型删除用例） |
| v47 验收 `verify_v47.py` | **42/42**（逐条对应本轮 20 项） |
| 其余 E2E | v46 23 / v45 27 / ui 9 / process 6 / ui2 22 / taskbar 10 / queue_refresh 3 / open_source 4 |

### 16.4 断言过期（改脚本，未改产品）

- `verify_v46/v45`「审阅有内容格子」：审阅区 v47 起只列 `extracted`，
  测试数据仍造 `pending_review` → 审阅区为空。改造 `extracted` + `quick_note` 平台。
- `verify_taskbar` / `verify_v45`「待入库」：分组已改名「待审阅」。
- `verify_process`「加工区自动选中」：`.title-text` 随重复标题行删除而消失，
  改读 `.rv-name.on`。
- `verify_v46/v45`「删除键在审阅右侧」：删除键已移到 card-title 行，改按新位置找。
- `verify_v47` 三处：`meta_btns` 里「✎ 编辑」不是等于「编辑」；
  删除键颜色取 computed rgb 而非变量名；模型列表刷新比删除动作慢，改轮询等待。

---

## 17. 第十一轮（v48）：编辑体验 + 排版提示词 + 个性化

用户本轮 8 项要求；其中「组件下载对接」用户中途明确指示**先不做**，
改为实现「可靠候选路径 + 一键选用」（下载代码已撤销）。

### 17.1 逐项落地

| # | 用户要求 | 改法 |
|---|---|---|
| 1 | 采集区要一块类似「AI 总结详情」的区域 | 审阅区原文格子换成 `ContentEditor` —— 与加工区「① AI 总结详情」「② 个人手稿」同一个组件：带行号阅读态 + 详情弹窗 + 一键编辑 |
| 2 | 加工区去掉模型档案 | 删入口与抽屉；`AiProfilesPanel` 的四个字段里 `profiles`/`note_style` 是只存不用的死设置、`reasoning_effort` 与 ModelPicker 的思考强度重复、`recognition_policy` 已在采集区有入口 → 整面板删除。同时删掉无引用的 `CollectSettings.vue`/`RecognitionPanel.vue`/`AsrModelPicker.vue`（后两者无独有能力） |
| 3 | 提示词移到采集区保留音频一行，改名「排版提示词」，只做基础排版 | 新建 `layout_prompts` 表 + 迁移 + `text_layout.py` 纯规则排版器 + `LayoutPromptService` + 5 个 API；前端 `LayoutPromptPicker` 接进 `CollectAsrBar`（即「保留音频」那一行）。内置「基础排版」走规则（快、免费、确定），自定义提示词走模型 |
| 3b | 排版提示词样式与创作要求模板列表完全一致 | 抽 `TemplateListSelect.vue` 共享组件（下拉 + 叉号 + 添加 + 正文粘贴表单），两处都用同一个组件 → 一致性由结构保证 |
| 4 | 创作要求三模块间距基本一致 | 用户说上次没改：实测确认上次只有 `gap=10px`，但三个子元素类型不同（label/PopSelect/PopSelect），视觉间距不齐。给每个子项套等宽 margin 容器，实测间距 **22 / 22 / 22** |
| 5 | 编辑器实时/源码/阅读模式不起作用 | **根因**：Vditor 3.11 实例没有 `setMode` 方法，原代码 `ed.setMode(next)` 抛 TypeError 被空 catch 吞掉 → 只有按钮 active 变了，编辑器没动。修法见 17.2 |
| 6 | 看板中间不要空位，模块按重要性分配面积 | `chart-grid` 从 auto-fit 平铺改为 12 列显式网格 + dense 填充；趋势图 span 8，其余 7 个各 span 4，窄屏降级 |
| 7 | 个性化只有主题切换起作用 | 实测六项 CSS **全都生效**，但差异小到察觉不到（字号仅 ±6%、密度只改卡片内边距、圆角只覆盖 14 个选择器但全站有 129 处硬编码、动效只关 0.12s 过渡）。逐项放大：字号 ±16%/32% 并加「特大」档；密度扩到行高/控件高度；圆角全局覆盖 + 圆形元素豁免；动效加「减弱」中间档；强调色加「AI 紫」档 |
| 8 | 组件都要手填路径是最坏情况 | 用户中途说「下载的先不做」→ 撤销下载安装代码，改为扫出**当前真实存在的**常见安装位置（winget/choco/scoop/官方安装器默认位置 + 程序 bin 目录），前端一键选用；保留自定义路径输入作兜底 |

### 17.2 编辑器三模式的三个坑（都是实测踩出来的）

1. **实例没有 `setMode`** —— Vditor 3.11 只有 `getCurrentMode()` / `setPreviewMode('both'|'editor')`，后者只控制预览区显不显示，改不了编辑器内核（ir 富文本 vs sv CodeMirror 源码是两套 DOM）。旧代码调 `ed.setMode()` 是 TypeError，被空 catch 吞掉，表现就是「按了没反应」。
2. **`currentMode='preview'` 会让 Undo 模块崩** —— Undo 里访问 `this[vditor.currentMode].undoStack`，而 preview 分支根本不存在 → `undefined.undoStack`。所以纯阅读一律「初始化成 sv + 手动隐藏编辑区」，绝不传 `mode:'preview'`。
3. **destroy 是异步的** —— 直接重建让新旧两套 DOM 混在一起，控制台报 `undoStack`/`lastText` 未定义。修法：清空挂载点 + 等 600ms 再重建。

最后实测：源码档 `.vditor-sv=block/324`、阅读档 `ir=none, sv=none, preview=block`、实时档 `.vditor-ir=block`，控制台 0 错误。

### 17.3 顺带修的工程问题

- **测试污染**：新增的 `test_layout.py` 直接 `os.environ[...] = ...` 并单例化 `ConfigStore`/`Database`，导致后面 5 个不相干的用例跟着红。改为 `monkeypatch` + teardown 里 `reset_db()` 和 `store._config = None`。
- **文件超 500 行**：`MarkdownEditor.vue` 573 行、`SettingsComponents.vue` 508 行。按测试意图抽组件/逻辑，不是放宽上限：
  - `composables/useEditorMode.js`（模式逻辑）
  - `composables/useImageDrop.js`（图片粘贴/拖拽）
  - `components/settings/AddCustomComponent.vue`（自定义组件表单）
  - 结果：MarkdownEditor 483 行、SettingsComponents 降到上限内。
- **`extract.txt` 的编辑入口不能丢**：加工区「提示词」按钮删掉后，把死文件 `ManagePrompts.vue` 挂回设置 → 常规设置（解析模板 / 个人创作模板 / 面向接口提示词）。

### 17.4 验证

| 层 | 结果 |
|---|---|
| eslint / vite build | 0 error / 通过 |
| 结构约束 + 契约 | 8 passed（两个超限文件已拆） |
| 后端全量 | **345 passed** / 2 skipped（新增 23 条排版测试） |
| v48 验收 `verify_v48.py` | **29/29** |
| E2E 回归 | v47 42/42、v46 23/23、v45 27/27、ui 9/9、process 6/6、ui2 22/22、taskbar 10/10 |

### 17.5 未做（按用户明确指示）

- **组件下载安装**：后端目录、下载线程、进度表、解压落位都已写好并实测下载能跑，但用户说「下载的先不做」→ 已撤销相关代码（`component_install.py`、install 路由、前端下载 UI），只保留候选路径一键选用。
- `components/SrtImporter.vue` 仍是未接线功能（非废弃），保留。

---

## 18. 第十二轮（v49）：三处纠偏

用户指出上一轮三处不对；全部已修。

### 18.1 常规设置的三个页签又加回来了

- **现象**：v48 把死文件 `ManagePrompts.vue` 挂回常规设置，用户明确指出不需要。
- **修法**：撤销挂载。三项在各自使用页面已有入口：
  - 解析模板 → 加工区「创作要求」的模板列表（增删 + 粘贴正文）
  - 个人创作模板 → 原创区空模板行（增删）
  - 面向接口提示词 → 采集区「排版提示词」（自定义提示词走模型，位置更贴近使用场景）
- `extract.txt` 的独立编辑入口随之移除 —— 用户明确表示这些应在各自页面改。

### 18.2 yt-dlp / ffmpeg 要改成和转写模型一样

- **上一轮做法不对**：给的是「常见位置胶囊 + 手填路径框」，用户要的是转写模型那种**可选档位网格**。
- **修法**：
  - 后端 `component_catalog.py` 重写：`candidate_paths()` 返回结构与 `/api/settings/asr-models` 对齐
    `{id, label, detail, valid, error}`；每条候选**实际执行**版本命令（`yt-dlp --version` / `ffmpeg -version`，
    走 `app.core.proc.run` 避免 Windows 黑窗），能吐版本号才算 valid。
  - 无效候选不隐藏 —— 标红显示 `✗` 与原因，让用户知道「这里有文件但跑不起来」。
  - 前端展开区换成与转写模型**同一个 CSS 类**（`.model-grid` / `.model-chip`），
    点一下即 `setPath` 写入配置并重新探测；选中项高亮；点无效项先 confirm 提示。
  - 手填路径保留作兜底（宽泛场景：便携版、自定义安装位置）。
- **路径有效性实测**：隔离实例里扫到 `bin/yt-dlp.exe`，实际版本命令返回 `rc=1` 且无输出 →
  正确标为 `valid=false, error="能执行但没输出版本号"`，并在界面红字显示。

### 18.3 个性化点按钮报 `Cannot create property 'value' on string`

- **现象**：截图显示点字号、边角等时右下角连弹「界面出错了」。
- **根因**：`<script setup>` 模板里 ref **自动解包** ——
  `@click="setOpt('font', f.key, font, FONTS, '字号')"` 传进函数的是**字符串** `'normal'`，
  不是 ref 对象；`refObj.value = value` 于是给字符串加属性 → TypeError。
- **修法**：`setOpt` 不再接收 ref 参数，改为内部 `OPTION_REFS = { density, font, radius, accent, motion }` 按 key 查找，模板调用去掉第三个参数。
- 顺带按截图收紧布局：间距 14→10px、卡片内边距 12/14→9/11px、
  网格从强行 4 列均分改为 `auto-fill minmax(150px, 1fr)`（两项不再各占半行宽）。
- **验证**：用索引精确点击 5 个选项，dataset 全部切到目标值，console 报错 0 条。

### 18.4 验证

| 层 | 结果 |
|---|---|
| eslint / vite build | 0 error / 通过 |
| 后端全量 | **345 passed** / 2 skipped |
| v49 验收 `verify_v49.py` | **15/15** |
| E2E 回归 | v48 29/29、v47 42/42、v46 23/23、v45 27/27、ui 9/9、process 6/6、ui2 22/22、taskbar 10/10 |

### 18.5 踩坑

- 测试脚本用 `innerText.includes('大')` 点卡片，先命中了「适合大屏」的描述 →
  误判 density/font 没生效。改用**索引**精确点击后 5 项全对。
- `/manage` 默认页签是「常规设置」，个性化卡片不渲染 ——
  测个性化必须先点「个性化」页签，否则「0 报错」是假象。

---

## 19. 第十三轮（v50）：设计 token 统一 + 动效编排

用户要求：「对前端页面的布局和样式等做出微调，使之具有前沿的范式和较为统一的显示效果，并做好相关的交互和动态效果。」

### 19.1 方向锁定

产品是 Industrial / utilitarian（B 端知识工具），深色底 + 紫 accent + 等宽数字。
本轮方向定为**「安静的精密感」**：不动大结构，做三件事——

1. **设计 token 统一**：动效时长/缓动、圆角、阴影全部进 `:root` 变量；
2. **动效编排**：页面切换过渡 + 首屏卡片 stagger + 微交互；
3. **排版微调**：focus 描边、按压反馈等键盘/触觉细节。

### 19.2 设计 token（新增）

| 组 | 值 |
|---|---|
| 缓动 | `--ease-out: cubic-bezier(0.22,1,0.36,1)`、`--ease-spring`（按压回弹） |
| 时长 | `--dur-fast: 0.15s`（微交互）/ `--dur-normal: 0.3s`（常规）/ `--dur-slow: 0.55s` |
| 圆角 | `--radius-xs:4 / --radius-sm:6 / --radius-md:8 / --radius:10 / --radius-lg:14` 五档 |
| 阴影 | `--shadow-1/2/3`（Y 偏移 2/8/24px 三级） |

圆角**全站收敛**：main.css 与 47 个 .vue 组件里的 8/5/7/11/12/14px 等散值全部映射到 token；
999px 胶囊与 50% 圆点（语义圆形）保留。收敛后组件层只剩 999px / 2px（直角覆盖）/ 12px（已收编）。

### 19.3 动效编排（三件套）

1. **页面切换**：`RouterView` 包 `<Transition name="view" mode="out-in">`——
   新页淡入 + 4px 上移（0.3s out-cubic），旧页快速淡出（0.12s，不拖尾）。
2. **首屏卡片 stagger**：`.content .card` 用 `card-rise`（8px 上浮 + 淡入），
   `nth-child` 错开 40ms、最多 8 档，`backwards` 保证 delay 期间不闪现。
3. **微交互**：卡片 hover 抬升 1px + 一档阴影（`@media (hover:hover)` 限定，触屏不误触）；
   按钮 `:active` 按压缩放 + `:focus-visible` 描边；输入框 focus 的 accent 柔光圈。

### 19.4 降级与兼容（三层保险）

- `html[data-motion='off']`：全局 `animation:none !important` —— 实测 stagger 动画名变 `none`；
- `html[data-motion='reduced']`：时长压到 0.001s，保留状态切换但无位移感；
- `prefers-reduced-motion: reduce`：系统级兜底，时长全压。

三主题（dark/light/kraft）全部走既有变量，无写死颜色。

### 19.5 验证

| 项 | 结果 |
|---|---|
| eslint / vite build | 0 error / 通过 |
| 结构约束 + 契约 | 8 passed（App.vue 317 行，未超限） |
| 后端全量 | 345 passed（本轮未改后端） |
| E2E 全量 | v49 15/15、v48 29/29、v47 42/42、v46 23、v45 27、ui 9、process 6、ui2 22、taskbar 10 |
| 动效实测 | 入场中间态 `card-rise / op≈0.83 / delay 0.06s`；hover 过渡属性含 transform/box-shadow；`motion=off` 时动画名 `none` |
| 部署 | 秒级更新 55 文件哈希一致；渲染门禁 6/6；部署版 token 与动画抽查全过 |

### 19.6 范围与克制

- **字体不动**：打包 exe 必须离线运行，不引入网络字体；展示质感靠字距、等宽数字与布局层次。
- **颜色不动**：既有紫 accent + 三主题体系是产品识别，本轮只统一 token 不换方向。
- **只做 CSS + App.vue 一处结构改动**（RouterView 包 Transition），47 个组件只做圆角字面替换，逻辑零改动——回归全绿验证了这一点。
