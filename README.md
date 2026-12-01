# SecondBrain

<p align="center">
  <img src="secondbrain/docs/assets/release/v0.11.6/04-graph.png" width="100%">
</p>

<p align="center">
  <b>一个跑在你自己电脑上的个人知识库，只做一件事：把视频和文章，变成你自己的经验。</b>
</p>

---

粘贴一个分享链接（或把音视频文件拖进来），它自动抓正文、转写口播、生成 AI 摘要。你在原文旁边核对、写下自己的想法，一键编入经验树。三个月后回看，先看到的是当时的判断，而不是一段别人视频的复述。

**本地优先**：Markdown 文件是唯一真相源，SQLite 只是可随时重建的索引。默认只监听 `127.0.0.1:7688`，数据留在本机；用 API 模型时只把正文发给模型服务商。就算不用这个软件，你的笔记用 Obsidian 照样能打开。

技术栈：FastAPI 后端 + Vue 前端，PyInstaller 打包，Windows 单机运行。

---

## 界面一览

### ① 采集：粘贴链接，剩下的交给它

<p align="center">
  <img src="secondbrain/docs/assets/release/v0.11.6/01-paste-link.png" width="100%">
</p>

链接、标题、简介整段粘进去就行，自动识别平台，取出**原文**而不是「标题＋摘要」。视频没有字幕就走本地语音转写；抖音、小红书这类抓不到直链的，直接把音视频文件拖进来。

采集完成的素材停在**审阅区**，原文暂存在缓存区——**在这里就能直接看到正文**，不必等写入 A 层。核对无误点「审阅通过（A 层）」才正式入库。支持多选批量操作；删除一条素材会自动算好级联清单，连带清掉它的派生文件和记录。

### ② 加工：原文与 AI 摘要并排核对

<p align="center">
  <img src="secondbrain/docs/assets/release/v0.11.6/02-review.png" width="100%">
</p>

AI 先给一版结构化摘要，你对着原文核对。哪句不准就改，或者补一段自己的手稿让它按你的语气重写——**摘要只是初稿，不是结论**。标签、分区在这里定，核准后写入 B 层。

可选本地 ollama 或 API 模型（如 Doubao）。本地模型处理久一点，但每一步都有进度条可见。

### ③ 原创：从模板开始写

<p align="center">
  <img src="secondbrain/docs/assets/release/v0.11.6/07-original.png" width="100%">
</p>

内置日记、周回顾、知识提炼等模板，从空白直接写，写完即入 C 层。你自己的想法不需要经过任何 AI 加工。

### ④ 整合：三棵知识树 + 智能检索

<p align="center">
  <img src="secondbrain/docs/assets/release/v0.11.6/04-graph.png" width="100%">
</p>

知识图谱按 **A / B / C 三层**各成一棵树：A 层原素材、B 层提炼成品、C 层原创笔记，互不串层。节点可单击展开操作面板（改名、移动、连关系），双击直接打开笔记。分区、标签、附件各有独立的图例与开关。

上方搜索框支持智能检索，标签建议按需触发。

### ⑤ 文件管理：四层目录一目了然

<p align="center">
  <img src="secondbrain/docs/assets/release/v0.11.6/06-files.png" width="100%">
</p>

按 A / B / C / D 四层浏览知识库，支持多选批量删除、改名、移动。删除 A 层素材会自动级联清理它的 B 层成品与 C 层引用，不留孤儿文件。

### ⑥ 数据看板：看见自己的积累

<p align="center">
  <img src="secondbrain/docs/assets/release/v0.11.6/05-stats.png" width="100%">
</p>

四层卡片 + 采集趋势 + 占比环形图，7 / 30 / 90 天切换。D 层系统日志可导出。

---

## 下载与运行

去 [Releases](../../releases) 下载 `SecondBrain-v0.11.6-win64-app.zip`（约 240 MB）：

1. 解压到任意目录（不要在压缩包里直接双击）
2. 双击 `SecondBrain.exe`
3. 首次打开进「设置 → 常规设置」选模型：本地 ollama 或 API（如 Doubao）任选一个
4. 回到「采集区」，粘贴一个链接试试

首次运行会在本机创建数据库和配置文件。局域网访问默认关闭，需要在设置里显式开启（开启时会自动生成访问令牌）。

> 发布包不含任何密钥、账号配置、笔记内容、日志或音频缓存。

## 数据在哪

默认在你的 Obsidian 库目录（`config.toml` 里的 `vault.path`）：

```
01_Inbox/      A 层：采集到的原文
02_Processed/  B 层：AI 摘要 + 你的手稿
03_Notes/      C 层：原创笔记
_reports/      D 层：系统日志与报表（非 MD，可导出）
```

四个目录都在你指定的库里，随时可以用 Obsidian 打开、用 Git 备份、用任何编辑器改。数据库删了能重建。

## 常见问题

**杀毒软件报毒？** PyInstaller 打包的程序常被启发式误报，可以加白名单后正常运行。

**一定要装本地模型吗？** 不装也能用——在设置里配 API 模型（如 Doubao）即可。本地模型的好处是离线可用、数据不出本机，但要接受更长的处理时间（界面会显示进度）。

**采集完为什么在审阅区而不是直接入库？** 这是设计：采集只写缓存区，你核对过原文后才点「审阅通过」写入 A 层。避免机器抓错的内容直接污染你的知识库。

**能手机访问吗？** 能。设置里显式打开局域网监听（`allow_lan`），首次开启会自动生成访问令牌，同网段用手机浏览器打开即可。

---

MIT License，第三方组件见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
