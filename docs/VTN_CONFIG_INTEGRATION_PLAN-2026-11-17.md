# VideoToNo 配置面板整合计划（2026-11-17）

> 用户给三张截图，指出 VideoToNo 的「总结模型 / 识别设置 / Whisper 模型选型」比 SecondBrain 做得好，要求整合覆盖。
> 本次是**配置治理层**改造，不动采集/加工/AI 核心链路。

---

## 0. 规格（先写清楚再动手）

### 0.1 目标（对照三张截图）

| 截图区块 | VideoToNo 有的 | SecondBrain 现状 | 本次要做 |
|---|---|---|---|
| **总结模型** | 多档案（各记模型+地址）、笔记风格、推理强度四档、API Key 绑定地址、测试连接/本机自检/保存到本机 | 单组 provider/model + 分链路，无档案/风格/强度 | 加档案、笔记风格、推理强度；保留分链路优势 |
| **识别设置** | ① 字幕优先 ② 转写兜底 的可视化优先级 | 后端 B 站有字幕能力，但无配置、无可视化 | 加识别策略配置 + UI 展示优先级 |
| **Whisper 模型** | 8 档模型（tiny→paraformer-zh）带体积/缓存状态，中文推荐标注 | 只有 `model_size: small` | 加模型目录（体积/推荐语/缓存状态）+ 选型 UI |

### 0.2 约束

- 不引入新依赖（离线约束）
- 兼容现有 `ai.provider_extract/create` 分链路配置
- ASR 引擎本机不可用（onnxruntime 排除）→ 模型列表**如实展示**、不假装能下载
- 前端文件 500 行棘轮、测试基线 279 passed 不降

### 0.3 明确不做

- 手动导入模型文件（依赖本机 ASR 可用，当前环境不具备）
- NVIDIA GPU 加速开关（无 GPU 机器无意义）
- 定时截图/截图间隔（属于视频处理，非配置面板）
- 照搬 VideoToNo 的 Vanilla JS（我们用 Vue3 组件）

---

## 1. 后端改造（TDD）

### B1 · ASR 模型目录（纯数据 + 缓存探测）
- 新建 `app/core/asr_models.py`：`ASRModelCatalog` 数据类，8 档模型 {id, label, size_mb, size_text, recommended, hint, chinese_only}
- `list_models()` 返回目录 + 每档缓存状态（查 `ASRConfig.cache_dir` / `model_dir` 下是否已有对应文件）
- 测试：目录完整性（8 档）、缓存探测（临时目录造文件）、paraformer-zh 标注为中文推荐

### B2 · 配置扩展（总结模型区）
- `AIConfig` 增加：`model_profiles: list[ModelProfile]`（档案：name/provider/base_url/model/api_key_hint）、`note_style: str`、`reasoning_effort: Literal["auto","off","high","max"]`
- `ASRConfig` 增加：`recognition_policy: Literal["subtitle_first","asr_only"]`（默认 subtitle_first）
- config.toml 读写兼容：缺省时给默认值，旧配置不破
- 测试：默认值、TOML 往返、旧配置无新字段时不报错

### B3 · API 端点
- `GET /api/settings/ai-profiles` — 列档案 + 当前选中
- `POST /api/settings/ai-profiles` — 保存档案（含推理强度/笔记风格/识别策略）
- `GET /api/settings/asr-models` — 模型目录 + 缓存状态
- 测试：默认读取、保存往返、鉴权（沿用现有 loopback）

---

## 2. 前端改造

### F1 · 后端 API 客户端
- `api/client.js` 的 `settingsApi` 加三个方法

### F2 · 模型档案卡（新组件 `settings/AiProfilesPanel.vue`）
- 档案下拉选择 + 新建/删除
- 每档显示：模型 + 地址 + 推理强度 + 笔记风格
- API Key 输入（复用现有 saveArkKey，但显示"仅在该地址复用"提示）

### F3 · 识别设置卡（新组件 `settings/RecognitionPanel.vue`）
- 两条优先级：① 优先读取字幕 ② 音频转写兜底（带说明，照截图语义）
- 识别策略切换（字幕优先 / 强制转写）

### F4 · ASR 模型选型卡（新组件 `settings/AsrModelPicker.vue`）
- 8 档模型下拉，每项显示 `label · 缓存状态 · 体积`
- 中文推荐档（paraformer-zh / belle-turbo-zh）加标记
- 保存即写 `ai.asr.model_size`

### F5 · 设置页集成
- `SettingsAi.vue` 引入三卡（注意 500 行棘轮，超了就拆）
- 或放进 `ManageAi.vue`（当前只有 18 行，是空壳）

---

## 3. 执行顺序与门禁

1. B1 → 测试绿 → B2 → 测试绿 → B3 → 测试绿
2. F1 → F2/F3/F4 → F5 → build/eslint
3. 全量 pytest 279 基线不降 + 结构门禁 + 浏览器截图验证
4. PyInstaller 重打 + 部署到 exe

---

## 4. 风险与对策

| 风险 | 对策 |
|---|---|
| 配置字段多了导致旧 config.toml 解析失败 | 全部给默认值，测试覆盖"缺字段"场景 |
| 模型缓存探测扫错目录 | 只读探测，找不到就标未缓存，不报错 |
| 前端文件超 500 行 | 新功能拆独立组件，SettingsAi 只做组装 |
| exe 体积/模型栈 | 本次纯配置，不碰模型栈 |


---

## 5. 执行结果（2026-11-17 完成）

### 后端
- `app/core/asr_models.py` — 8 档模型目录（体积/中文推荐/仅中文标注）+ 只读缓存探测，6 测试
- `app/core/config.py` — `AIConfig` 加 `note_style`/`reasoning_effort`/`model_profiles`（base64 JSON 绕开 TOML 转义），`ASRConfig` 加 `recognition_policy`；旧配置无新字段时给默认值，4 测试
- `app/api/routes/settings.py` — 新增 `GET/POST /api/settings/ai-profiles`、`GET /api/settings/asr-models`、`POST /api/settings/asr-model`，6 测试

### 前端
- `api/client.js` — settingsApi 加 4 个方法
- 新组件：`views/settings/AiProfilesPanel.vue`（147 行）、`RecognitionPanel.vue`（134 行）、`AsrModelPicker.vue`（99 行）
- `views/settings/SettingsAi.vue`（195 行）挂三卡；实测挂在管理区「常规设置」页签（`ManageAi.vue` 是未被引用的孤儿壳）

### 验证
- 全量 pytest **295 passed, 2 skipped**（基线 248 → 本日累计 +47）
- mypy 80 文件 clean、ruff clean、结构契约 8 passed、eslint 0、vite build 通过
- 真实浏览器截图确认三卡渲染：模型档案（笔记风格/推理强度）、识别设置（两条编号选项+当前策略高亮）、转写模型（体积/未缓存/推荐标注），无错位

### 过程中的真问题
1. **TOML 转义**：直接把 JSON 写进 TOML 字符串，内层双引号破坏语法 → 改 base64 编码
2. **两个面板互相覆盖**：识别面板保存时用 Pydantic 默认值覆盖档案数据 → 两个面板保存前都先 GET 全量再合并
3. **引用不存在的 API**：`saveAsrModel` 组件里调了但后端没有 → 补 `POST /api/settings/asr-model` + 测试
4. **页签定位**：`ManageAi.vue` 是孤儿，AI 设置实际在 `ManageGeneral.vue` 里嵌的 `SettingsAi`

### 来源核实
用户询问是否用了桌面源码。核实：桌面 `video-to-note-1.4.8/video-to-note-1.4.8/` 与 D 盘解包版 `diff -rq` 零差异，本轮所有引用文件逐字节一致。

### 部署（已完成）
- PyInstaller 重打包 `BUILD_EXIT=0`；新 exe 实测三端点全通（档案保存往返、8 档模型目录、推理强度 high 写入读回）
- 用户确认后关闭运行中的 exe，`deploy.py` 全量部署到 `D:/AllDocument666/Systems666/SecondBrain/`
- 旧版备份 `_old-20261117-183946/`；本次 `.pyd` 数量 110→110 无残留风险
- 部署后复核：v0.11.6、三模块名在 exe 内可搜到、用户数据库（16:15）原地完好
