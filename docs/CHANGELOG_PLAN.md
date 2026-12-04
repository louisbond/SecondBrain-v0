# SecondBrain 变更说明（Change Log）

> 对应计划：`docs/REFACTOR_PLAN.md`
> 编写时间：2026-11-25 23:36
> 状态：**批次 1 已实施（v70ai）**，其余未实施。
> 每批实施后在此追加实际结果。

---

## 一、变更总览

| 批次 | 变更标题 | 类型 | 影响面 | 破坏性 |
|---|---|---|---|---|
| **1** | 搜索查询构造修正 | Bug 修复 + 行为优化 | 所有搜索 | **无**（有降级兜底） |
| **2** | 普通搜索接入向量召回 | 功能增强 | `/api/search` | 无（响应只增字段） |
| **3** | 转写时间轴写入正文 | 功能增强 | 新采集的 md | 无（仅新数据） |
| **4** | 队列配额与排队可见 | 功能增强 + 新限制 | 提交任务 | **有**（新增队列上限） |
| **5** | OCR 触发条件放宽 | 行为变更 | 采集流水线 | 无（可配置关闭） |
| **6** | 拆分 `ingest_service.py` | 纯重构 | 无对外变化 | 无（facade 保持） |
| **7** | 前端审阅组件抽公共 | 纯重构 | 两个页面 | 无（视觉不变） |
| **8** | 能力探测 + 失败原因绑定 | 新功能 | 新增接口 + UI | 无（新增） |
| **9** | 软删除宽限期 | 行为变更 | 删除操作 | **有**（删除语义改变） |

**破坏性变更只有两个：批次 4 和批次 9。** 其余全部向后兼容。

---

## 二、逐批次变更单

---

### 批次 1：搜索查询构造修正

#### 变更 1.1　单字数字/字母不再参与 OR 匹配

| 项 | 内容 |
|---|---|
| **类型** | Bug 修复 |
| **文件** | `backend/app/core/tokenizer.py` |
| **函数** | `_is_single_cjk()` → 改名 `_is_noise_token()` |
| **破坏性** | 无 |

**现状**

```python
def _is_single_cjk(tok: str) -> bool:
    return len(tok) == 1 and bool(_CJK_RE.match(tok))
```

只过滤单字中文。实测「我的3位」生成的表达式：

```
MATCH : "3"* OR "我的"*
```

`"3"*` 前缀匹配会命中所有含 `3` 的文档 —— 与 v70ad 修掉的「的」污染是同一个 bug，只是字符类别不同。

**变更后**

```python
_NOISE_SINGLE = re.compile(r"^[\u4e00-\u9fff\u3400-\u4dbf0-9a-zA-Z]$")

def _is_noise_token(tok: str) -> bool:
    return bool(_NOISE_SINGLE.match(tok))
```

**边界保护**（必须保留）：用户只输入单个字时仍要能搜。

```python
effective = [t for t in tokens if not _is_noise_token(t)]
if effective:
    tokens = effective      # 全被过滤掉时退回原始 tokens
```

**不受影响**：长度 ≥2 的 token（`zzz`、`qqq`、`Orange`、`翻台`）全部保留。

**验收**
| 查询 | 变更前 | 变更后 |
|---|---|---|
| `我的3位` | `"3"* OR "我的"*` | `"我的3位"*` 或 `"我的3位"` 分词 |
| `鹏`（单字） | `"鹏"*` | `"鹏"*`（不变）|
| `zzz` | `"zzz"*` | `"zzz"*`（不变）|

---

#### 变更 1.2　AND 优先，结果不足才降级 OR

| 项 | 内容 |
|---|---|
| **类型** | 行为优化 |
| **文件** | `backend/app/core/tokenizer.py`（新增）、`backend/app/services/search_service.py`（调用） |
| **破坏性** | 无（最坏退化为当前行为） |

**现状**

`build_match_query()` 把所有 token 用 `OR` 连接。实测副作用：

| 查询 | 现状结果 | 问题 |
|---|---|---|
| `老板翻台` | 3 条，含无关的「这是我的3位」 | 噪声 |
| `zzz不存在的词qqq` | 1 条（含「存在」的文档） | 边界可接受 |

**变更后**

新增 `MatchPlan` 结构，**不改 `build_match_query` 签名**（现有调用点：`ftp.py:103`、`notes_service.py:44`、`search_service.py:73`，共 3 处，均无需改动）。

```python
@dataclass(frozen=True)
class MatchPlan:
    strict: str   # AND 连接
    loose: str    # OR 连接
```

调用侧（`search_service.search`）：

```python
plan = build_match_plan(q)
rows = _run(plan.strict)
degraded = False
if len(rows) < DEGRADE_THRESHOLD and plan.loose != plan.strict:
    rows = _run(plan.loose)
    degraded = True
```

配置项 `[search] degrade_threshold`，**默认 1**。

> ⚠️ 实施时用真实库纠正过：原计划写 3，实测反了。
>
> | 查询 | AND 命中 | OR 命中 |
> |---|---|---|
> | 这是我 | **1（精准）** | 3（含无关）|
> | 老板翻台 | **1** | 2 |
> | 一句话结论 | **1** | 2 |
>
> 阈值 3 的语义是「AND 少于 3 条就换成 OR」，等于把精准结果扔掉换噪声。
> 取 **1** = 只在 AND 完全没命中时才降级。

**响应新增字段**（仅 `search_mode` 同级追加，不删不改变量）：

```json
{ "degraded": true }
```

前端 `HomeView.vue` 可选消费，不消费也不报错。

**验收**
| 查询 | 变更前 | 变更后 |
|---|---|---|
| `老板翻台` | 3 条（含噪声） | **1 条精准**（strict 命中） |
| `我的3位` | 2 条 | 有结果（strict 0 条 → 降级 OR）|
| `zzz不存在的词qqq` | 1 条 | **0 条** |

**回滚**：`[search] and_first = false` 一键退回 OR 行为，无需改代码。

---

### 批次 2：普通搜索接入向量召回

#### 变更 2.1　`/api/search` 增加向量召回 + `rerank.py` 融合

| 项 | 内容 |
|---|---|
| **类型** | 功能增强 |
| **文件** | `backend/app/services/search_service.py` |
| **破坏性** | 无（响应只增字段） |

**现状**

```python
# search_service.py:110
"bm25(notes_fts, ?, ?, ?, ?, ?, ?, ?, ?) AS score"
```

只有 BM25。而 `smart_search_service` 已有「多词改写 → 向量 → `rerank.py`」的完整链路。**两条路各自独立，普通搜索拿不到语义召回。**

**变更后**

```
search()
  ├─ BM25（现有，含批次 1 的 AND 优先）
  └─ embedding.search_vector(q, top_k=200)     ← 新增
       ↓
  按 note_path 合并候选
       ↓
  rerank()（复用现有 app/services/rerank.py，不新写）
       ↓
  排序返回
```

**关键决策：不引入 RRF。** `rerank.py` 已经是加权融合（向量 0.45 / 标题 0.25 / 标签 0.12 / 分区 0.10 / 正文 0.08），信息量比 RRF（只看排名）更丰富。换掉是倒退。

**响应新增 `diag` 字段**

```json
{
  "results": [...],
  "diag": {
    "lexical_only": 2,
    "vector_only": 3,
    "both": 1,
    "degraded": false,
    "elapsed_ms": 42
  }
}
```

**性能要求**：单次搜索 ≤ 变更前 3 倍。超出则必须把向量召回改成异步或加缓存。

---

#### 变更 2.2　向量快照加缓存（前置依赖）

| 项 | 内容 |
|---|---|
| **类型** | 性能优化（变更 2.1 的前置条件） |
| **文件** | `backend/app/services/embedding_service.py:348` |
| **破坏性** | 无 |

**现状**

```python
def load_all_vectors(self) -> list[tuple[str, list[float]]]:
    rows = self.db.query("SELECT note_path, vector FROM embeddings")   # 全表
```

**每次搜索都全表读 + 全量反序列化**。几百篇时无感，上千篇会明显变慢。

**变更后**

进程内按版本缓存：

```python
def _snapshot(self):
    ver = self.db.query("SELECT COALESCE(MAX(rowid),0) AS v FROM embeddings")[0]["v"]
    if self._cache_ver != ver:
        self._cache = self.load_all_vectors()
        self._cache_ver = ver
    return self._cache
```

**不引入 `sqlite-vec`** —— 你的量级（几百篇 × 512 维 ≈ 2MB）用不上扩展，加缓存即可。

**风险提示**：向量模型首次加载会卡 2~5 秒。必须做**懒加载 + 启动后后台预热**，否则用户第一次搜索会以为卡死。

---

### 批次 3：转写时间轴写入正文

#### 变更 3.1　md 正文从纯文本改为带时间戳

| 项 | 内容 |
|---|---|
| **类型** | 功能增强 |
| **文件** | `workers/pipeline.py:786`（segments 落盘处）、`services/ingest_service.py:832`（正文组装处）、`core/config.py` |
| **破坏性** | 无（**仅新采集**，老数据不回填） |

**现状**

```
✅ media_service.py:502  save_segments() 已把带时间戳分段存成 JSON
❌ md 正文只有纯文本
```

真实 md：

```markdown
## 字幕/正文全文
22岁中国小伙大三措学,平常拿到赵长鹏的8000万天使投资...
他叫赵凯,一个安徽富阳小城走出来的00后...
```

**丢失时间维度的后果**：AI 总结无法引用「第 12:35 处」，无法点回视频位置，长视频无法按段落定位。

**变更后**

```markdown
## 字幕/正文全文

[00:00] 22岁中国小伙大三措学,平常拿到赵长鹏的8000万天使投资
[00:08] 他叫赵凯,一个安徽富阳小城走出来的00后

<details>
<summary>纯文本（供检索复制）</summary>

22岁中国小伙大三措学...

</details>
```

**三条硬约束**

1. **FTS 必须继续索引纯文本**。`fts_payload()` 必须过滤掉 `[mm:ss]` 前缀，否则时间戳会变成索引噪声 token，污染 BM25。
2. **老数据不回填**。只对新采集生效 —— 批量重写上千个 md 会引发 IO 灾难。
3. **配置开关**：`[asr] timestamp_body = true`，默认开，出问题能关。

**影响到的下游**
| 下游 | 是否受影响 | 处理 |
|---|---|---|
| `raw_length` | **会变**（含时间戳后变长） | 统计口径需同步，或单独存纯文本长度 |
| FTS 索引 | 不受影响 | `fts_payload` 过滤前缀 |
| AI 总结输入 | **会变**（多出时间戳字符）| 建议喂纯文本版本，避免浪费 token |
| SRT 导出 | 不受影响 | 走 `segments` JSON，不走正文 |

**验收**：新采集一条视频 → md 有 `[00:00]` → 搜正文词仍命中（证明 FTS 用纯文本）→ `raw_length ≠ 带时间戳长度`（证明两者分离）。

---

### 批次 4：队列配额与排队可见　⚠️ 破坏性

#### 变更 4.1　新增入队上限

| 项 | 内容 |
|---|---|
| **类型** | 新限制（**破坏性**） |
| **文件** | `backend/app/workers/queue.py:53` |
| **破坏性** | **有** —— 超过上限的提交会失败 |

**现状**：无任何上限。导入 100 个素材全部无条件入队。

**变更后**

```python
MAX_PENDING = 50      # 配置项 [queue] max_pending

def submit(self, ...):
    depth = self.pending_count()
    if depth >= MAX_PENDING:
        raise QueueFull(f"队列已满（{depth} 个待处理），请稍后再试")
```

**兼容性处理**：`QueueFull` 必须被 API 层捕获并转成 **HTTP 429**（不是 500），带 `Retry-After` 头。前端要能识别并提示「队列已满，请稍后」。

**回退**：`max_pending = 0` 表示不限制，退回当前行为。

---

#### 变更 4.2　`/api/workbench/status` 增加排队信息

| 项 | 内容 |
|---|---|
| **类型** | 功能增强 |
| **文件** | `services/workbench_service.py`、`components/TaskGroupPop.vue` |
| **破坏性** | 无（新增字段） |

```json
"queue": {
  "position": 1,
  "ahead": 1,
  "est_wait_s": 240,
  "asr_workers": 1,
  "hint": "语音转写串行执行（CPU 限制），当前排队 3 个"
}
```

前端「排队中」文案从状态标签改为「排队 3/10 · 预计 4 分钟」。

**估算依据**：用历史同类型任务的平均耗时 × 前方任务数。首次无历史时给 `null`，前端显示「预计时间未知」。

---

### 批次 5：OCR 触发条件放宽

#### 变更 5.1　新增 `sparse` 触发档

| 项 | 内容 |
|---|---|
| **类型** | 行为变更 |
| **文件** | `backend/app/core/config.py:396`、`services/ocr_service.py` |
| **破坏性** | 无（默认值可保持 `asr_empty`） |

**现状**

```python
auto_trigger: str = "asr_empty"    # asr_empty | always | off
```

只有 ASR **完全没转出东西**时才跑 OCR。

**问题**：PPT 讲解、代码演示、软件操作类视频是「口播少、屏幕字多」。ASR 能转出几十字（「大家好」「我们来看一下」），OCR **永不触发**，真正的信息全在屏幕上丢失。

**变更后**

> ⚠️ **判据已更正（实测后）。原「ASR 密度 < 80」不可用。**
> 完整数据见 `docs/OCR_THRESHOLD_STUDY.md`

```python
auto_trigger: str = "sparse"    # asr_empty | sparse | always | off
```

```python
def should_ocr(asr_chars: int, edge_lines: float, mid_chars: float) -> tuple[bool, str]:
    if asr_chars == 0:
        return True, "asr_empty"
    if edge_lines >= 8:        # 边缘有标签栏/任务栏 → 桌面录屏
        return True, "desktop_recording"
    if mid_chars >= 60:        # 屏幕中部有正文
        return True, "screen_text"
    return False, ""
```

**为什么换判据**（实测数据）

| 原判据 | 实测结果 |
|---|---|
| ASR 密度 < 80 字/分 | 22 条口播样本密度**最低 189**，阈值 80 永不触发 |
| ASR 密度 < 150 | PS 教学类老师全程讲解，密度不低，仍不触发 |

**新判据在 5 个真实视频上 5/5 全对**

| 视频 | 边缘行数 | 中部字符 | 判定 | 实际 |
|---|---|---|---|---|
| PS教学-女性素体 | 13.9 | 42.6 | 跑 | ✅ |
| PS教学-骨骼比例 | 20.8 | 77.5 | 跑 | ✅ |
| 口播 ×3 | 2.0 | 22~43.8 | 不跑 | ✅ |

**代价**：每帧 OCR 3~11 秒，8 帧 = 20~90 秒预处理。建议采样降到 4 帧。

**默认值**：建议**先保持 `asr_empty`**，让你自己试一次新档再切默认。因为 OCR 是 CPU 密集型，触发变多会显著拖慢队列。

**必须与批次 4 一起上线**：没有配额保护的 OCR 放宽会让队列彻底失控。

---

### 批次 6：拆分 `ingest_service.py`　纯重构

#### 变更 6.1　1522 行拆成 5 个模块 + 1 个 facade

| 项 | 内容 |
|---|---|
| **类型** | 纯重构（**对外无变化**） |
| **文件** | `backend/app/services/ingest_service.py`（1522 行）→ `services/ingest/` 包 |
| **破坏性** | 无（facade 保持所有导出） |

**现状**：同时承担 7 件事

```
URL 解析 / 平台适配调度 / 去重判定 / md 写入 / 队列投递 / 审阅队列查询 / 统计
```

是第二大文件（`recap_service.py` 865 行）的 1.76 倍。

**目标结构**

```
services/ingest/
├── __init__.py         只 re-export（保证 20 处调用方零改动）
├── url_parser.py       "链接 → (platform, id)"，纯函数
├── dedupe.py           "是否已存在/相似"
├── dispatcher.py       "派给哪个 adapter"
├── writer.py           "写 A 层 md"（write_inbox / promote_inbox）
└── queue.py            "投递任务"
```

**`ingest_service.py` 保留为 facade**：

```python
# backend/app/services/ingest_service.py（重构后，只做 re-export）
from app.services.ingest import *          # noqa
from app.services.ingest import IngestService, get_ingest_service
```

**必须分 4 步做**（每步独立验证，不做完不算）

| 步骤 | 抽什么 | 风险 | 必跑验证 |
|---|---|---|---|
| 1 | `url_parser.py` | 极低（纯函数） | pytest |
| 2 | `dedupe.py` | 低 | pytest |
| 3 | `writer.py` | **高**（涉 A 层写入） | pytest + `_verify_approve_chain.py` |
| 4 | `dispatcher.py` / `queue.py` | 中 | pytest + 真机采集 |

**禁止**：一次拆完。这是纯重构，功能不变但极易引入回归，**必须单独分支**。

---

### 批次 7：前端审阅组件抽公共　纯重构

#### 变更 7.1　抽出 3 个共享单元

| 项 | 内容 |
|---|---|
| **类型** | 纯重构（**视觉零变化**） |
| **文件** | `views/workbench/ReviewSection.vue`(619)、`views/process/ReviewCard.vue`(534) 等 |
| **破坏性** | 无 |

**现状**：两组「逐项相同」的孪生组件，代码里到处是「与采集区审阅同款」的注释 —— **同一处 UI 改动要在两处各做一遍**。

已发生的事故：只改了 `ReviewSection` 的 `.rv-bar--stack`，漏了 `ReviewCard`，导致核准区布局没变。

**变更后**

```
components/review/
├── ReviewToolbar.vue     操作行（多选/全选/排版模板/应用排版/重命名/通过）
├── FileNameList.vue      文件名胶囊列表（可折行 2 行）
└── useReviewBar.js       两处共用逻辑（布局/多选/批量）
```

**关键约束（今日踩过的 CSS 顺序坑）**

```css
/* 错：--stack 在前，被后面的 flex:1 覆盖 → 文件名被压成一行（实测 30px） */
.rv-bar--stack .rv-names { flex: none; }
.rv-bar .rv-names { flex: 1; }

/* 对：通用规则在前，覆盖在后 */
.rv-bar .rv-names { flex: 1; }
.rv-bar--stack .rv-names { flex: none; }
```

抽组件时**两处的 `<style scoped>` 必须合并成一份**，禁止再各写一遍。

**验收**：`_real_ui_test.py` 量几何坐标，两处按钮位置与文件名折行行为**完全一致**。

---

### 批次 8：能力探测 + 失败原因绑定

#### 变更 8.1　新增 `GET /api/capabilities`

| 项 | 内容 |
|---|---|
| **类型** | 新接口 |
| **文件** | `backend/app/api/routes/capabilities.py`（新建） |
| **破坏性** | 无（纯新增） |

**现状**：前端不知道 OCR / 向量 / ASR 是否可用，只能试了才知道。

已发生的困惑：隔离实例跑源码时页面只显示 `{"message":"SecondBrain 后端已启动，前端尚未构建"}` —— 用户看到这个只会一脸懵。

**变更后**

```json
{
  "frontend_built": true,
  "asr":       { "available": true,  "model": "faster-whisper-small", "workers": 1 },
  "ocr":       { "available": false, "reason": "未安装 paddleocr" },
  "embedding": { "available": true,  "backend": "onnx", "dim": 512 },
  "llm":       { "provider": "openai_compat", "configured": true },
  "vault":     { "writable": true,    "path": "..." }
}
```

前端用法：不可用的能力 → 按钮置灰 + 悬浮提示「需要安装 X」。

---

#### 变更 8.2　失败原因绑定到素材卡

| 项 | 内容 |
|---|---|
| **类型** | UI 改进 |
| **文件** | `components/StatusStrip.vue`（已展示 `error_reason`）+ 素材卡片 |
| **破坏性** | 无 |

**现状**：`extract_failed` 有 `error_reason` 字段，`StatusStrip.vue:180-190` **已在状态条里展示**，但只显示笼统文案，没和具体素材卡片绑定，也没给出处置建议。

真实案例（今日测试）：

```
PermissionError: [WinError 5] 拒绝访问。
'D:\...\cache\incoming\new_34882308.mp4'
```

用户看到只会一头雾水。

**变更后**

> ❌ 上传失败：文件写入被拒绝
> 路径：`data/cache/incoming/new_34882308.mp4`
> 建议：检查磁盘空间，或该目录是否被其他程序占用
> `[重试]` `[查看详情]`

---

### 批次 9：软删除宽限期　⚠️ 破坏性

#### 变更 9.1　删除改为标记 + 30 天清理

| 项 | 内容 |
|---|---|
| **类型** | 行为变更（**破坏性**） |
| **文件** | `core/db.py`、`core/migrations.py`、`workers/scheduler.py` |
| **破坏性** | **有** —— 删除语义改变 |

**现状**：`db.py:74` 有 `archived` 字段，但删除是硬删，不可恢复。

今日已发生：测试脚本误把用户的 `id=1` 状态改了（`pending_review` → `raw_ready`）。状态能改回，**如果是删除就回不来了**。

**变更后**

```sql
-- 走 migrations.py 的 register 机制（幂等，schema_migrations 留痕）
ALTER TABLE items ADD COLUMN deleted_at TIMESTAMP NULL;
ALTER TABLE notes ADD COLUMN deleted_at TIMESTAMP NULL;
```

- 删除 = 写 `deleted_at`
- 所有查询加 `WHERE deleted_at IS NULL`
- 30 天后由 `scheduler` 真删
- 前端「回收站」可恢复

**最大风险**：**所有查询都要加条件，漏一处就出现「已删除的还能搜到」**。

**强制做法**：在 `Database.query()` 层做统一注入，**不允许逐条 SQL 手写**。

**迁移注册方式**（沿用现有机制）：

```python
# core/migrations.py
@register("2026-11-26-soft-delete")
def _soft_delete(conn):
    for tbl in ("items", "notes"):
        cols = [r[1] for r in conn.execute(f"PRAGMA table_info({tbl})")]
        if "deleted_at" not in cols:
            conn.execute(f"ALTER TABLE {tbl} ADD COLUMN deleted_at TIMESTAMP NULL")
```

---

## 三、影响面汇总

### 按文件看

| 文件 | 涉及批次 | 改动性质 |
|---|---|---|
| `app/core/tokenizer.py` | 1 | 修改 + 新增 |
| `app/services/search_service.py` | 1, 2 | 修改 |
| `app/services/embedding_service.py` | 2 | 新增缓存 |
| `app/workers/pipeline.py` | 3 | 修改（传递 segments） |
| `app/services/ingest_service.py` | 3, 6 | 修改 → 拆分 |
| `app/core/config.py` | 3, 4, 5 | 新增配置项 |
| `app/workers/queue.py` | 4 | 新增准入 |
| `app/services/workbench_service.py` | 4 | 新增字段 |
| `app/services/ocr_service.py` | 5 | 修改判定 |
| `app/core/db.py` | 9 | 新增列 |
| `app/core/migrations.py` | 9 | 新增迁移 |
| `app/api/routes/capabilities.py` | 8 | **新建** |
| `views/workbench/ReviewSection.vue` | 7 | 重构 |
| `views/process/ReviewCard.vue` | 7 | 重构 |
| `components/TaskGroupPop.vue` | 4 | 修改 |
| `components/StatusStrip.vue` | 8 | 扩展 |

### 按数据库看

| 变更 | 批次 | 需要迁移 |
|---|---|---|
| `items.deleted_at` | 9 | ✅ |
| `notes.deleted_at` | 9 | ✅ |
| FTS 表结构 | — | **不变**（`unicode61` 保持） |

**只有批次 9 需要数据库迁移。**

### 按 API 契约看

| 接口 | 批次 | 变化 | 兼容性 |
|---|---|---|---|
| `POST /api/search` | 1, 2 | 响应增 `degraded` / `diag` | ✅ 向后兼容 |
| `POST /api/items/upload` | 4 | 队列满时返回 **429** | ⚠️ 新增错误码 |
| `GET /api/workbench/status` | 4 | 响应增 `queue` | ✅ 向后兼容 |
| `GET /api/capabilities` | 8 | **新增** | ✅ 纯新增 |
| `DELETE` 系列 | 9 | 变为软删除 | ⚠️ 行为变化 |

---

## 四、上线顺序与依赖

```
批次 1  ──→ 批次 2          （1 的 AND 优先是 2 的查询基础）
   │
批次 5  ──→ 必须等批次 4     （无配额时放宽 OCR 会拖垮队列）

批次 3  ── 独立，可任意时候做

批次 9  ── 建议最后做       （影响所有查询，风险最高）
```

**推荐实施顺序**：

| 阶段 | 批次 | 说明 |
|---|---|---|
| 第一轮 | **1** | 单文件、可秒回滚、效果立现 |
| 第二轮 | **3** | 体验差异最大（能定位到秒） |
| 第三轮 | **5 + 4** | 必须成对上线 |
| 第四轮 | **2** | 需先做 2.2 缓存，否则性能不达标 |
| 第五轮 | **8** | 纯新增，低风险 |
| 第六轮 | **7** | 纯重构，视觉验证 |
| 第七轮 | **6** | 大重构，单独分支 |
| 最后 | **9** | 影响面最广 |

---

## 五、回滚方案

| 批次 | 回滚方式 | 需要重部署 |
|---|---|---|
| 1 | 配置 `[search] and_first = false` | ❌ 不用 |
| 2 | 配置 `[search] vector_recall = false` | ❌ 不用 |
| 3 | 配置 `[asr] timestamp_body = false`（新采集停止加时间戳） | ❌ 不用 |
| 4 | 配置 `[queue] max_pending = 0` | ❌ 不用 |
| 5 | 配置 `[ocr] auto_trigger = "asr_empty"` | ❌ 不用 |
| 6 | `git revert`（facade 保证无外部影响） | ✅ 需重打包 |
| 7 | `git revert` | ✅ 需重构建前端 |
| 8 | 前端忽略新接口即可 | ❌ 不用 |
| 9 | ⚠️ **需要迁移脚本还原**（把 `deleted_at IS NOT NULL` 的行真删） | ✅ 需重打包 |

**结论**：批次 1~5、8 全部可通过配置秒级回滚，不用重新部署。批次 6/7 走 git revert。**批次 9 回滚最麻烦，这是建议最后做的原因。**

---

## 六、每批验收标准（通用）

```bash
# 1. 静态检查
cd backend
../.venv/Scripts/python.exe -m ruff check .
../.venv/Scripts/python.exe -m mypy app

# 2. 单元测试（基线：551 passed 1 skipped，不许减少）
../.venv/Scripts/python.exe -m pytest tests -q

# 3. 涉及前端时
cd ../frontend
npx eslint src
npx tsc -p jsconfig.json --noEmit
npx vite build --outDir "$TEMP/sb-fe" --emptyOutDir    # 必须输出到 TEMP

# 4. 涉及真实链路时
../.venv/Scripts/python.exe tests/_verify_v70ae.py         # 搜索
../.venv/Scripts/python.exe tests/_verify_approve_chain.py # 审阅
../.venv/Scripts/python.exe tests/_real_ui_test.py         # UI 几何
```

**硬性门槛**：
- pytest 数量 **不得少于 551**
- 新增功能 **必须补至少 1 条防回归测试**
- 涉及 UI 的批次，**必须跑真机验证**，不能只跑单元测试

---

## 七、本文与计划文档的关系

| 文档 | 用途 |
|---|---|
| `docs/REFACTOR_PLAN.md` | **怎么做** —— 具体代码、实现步骤、踩坑记录 |
| 本文 `docs/CHANGELOG_PLAN.md` | **改什么、影响谁、怎么退** —— 用于评审和排期 |

两份配合看：计划文档给开发看，本文给决策看。

---

## 八、待确认事项

实施前需要你拍板的三件事：

1. ~~**批次 1 的降级阈值**（`degrade_threshold = 3`）~~ **已定：1（实测校正）**
   阈值越小越容易放宽，越大越严格。3 是我按「至少 3 条算有结果」估的，需要你实际用一周再调。

2. **批次 5 的 OCR 判据阈值**（`edge_lines >= 8` / `mid_chars >= 60`）
   统计已跑完（`docs/OCR_THRESHOLD_STUDY.md`），但**样本只有 5 个**。
   建议先扩大样本（我可以写脚本批量跑你所有视频），确认判据准确率后再上线。

3. **批次 9 的软删除天数**（`30 天`）
   30 天占多少空间取决于你的删除频率。如果确认你的库不大，也可以设 90 天。

**这三个数字都是可配置的，先给个初值跑起来，不合适随时改。**
---

## 九、批次 2 可行性实测（2026-11-26，未实施）

> 用户要求「先跑一下 1 和 2 的完整测试再决定」。这是批次 2 的验证结果。

### 9.1 价值验证：向量召回确实能补关键词的短板

构造「语义相关但字面无重叠」的查询，对比两条通道的首条结果：

| 查询 | 关键词首条 | 向量首条 | 谁对 |
|---|---|---|---|
| 餐厅生意不好怎么办 | 这是我的3位 ✗ | **ff82fa（翻台检查）0.62** | 向量 |
| 年轻人创业融资 | 这是我的3位 ✗ | **43c0017（赵长鹏）0.57** | 向量 |
| 怎么带团队 | 这是我的3位 ✓ | 这是我的3位 0.54 | 都对 |
| 恋爱关系怎么维持 | e3341a ✓ | e3341a 0.55 | 都对 |
| 效率太低怎么改进 | 这是我的3位 | ff82fa 0.50 | 向量更对 |

**2 个用例关键词找错、向量找对。** 价值成立。

### 9.2 阻塞项：现成的「智能检索」不能复用

`smart_search_service` 已经是「多路召回 + rerank」，
但实测每次 **20~25 秒**：

```
餐厅生意不好怎么办   20037ms
怎么带团队          22225ms
年轻人创业融资       25663ms
```

原因：它调**本地大模型**做「提炼检索词 + 3 条改写变体」(`_extract_terms`)。
这个设计适合「点智能检索按钮后等结果」，**不能用在搜索框里**。

### 9.3 性能实测（去掉 LLM 改写的部分）

| 环节 | 耗时 |
|---|---|
| 冷启动首次 encode（含 ONNX 模型加载） | **640 ms**（仅一次） |
| 后续 encode | 1 ms |
| `search_vector`（5 条候选） | 2~3 ms |
| 关键词搜索（AND 优先） | 1~2 ms |

**只用「向量 + rerank」预计 10ms 以内**，可接受。

### 9.4 前置问题（已修）

`notes` 5 条但 `embeddings` 17 行 —— 12 行孤儿。
`reindex_all()` 只重建 notes/links/FTS，不碰 embeddings。
已在 `ebec742` 修：重建时清孤儿（实测清掉 12 行，恢复 5=5）。

批次 2 依赖 `load_all_vectors()`，不修的话每次搜索都白读 12 行废数据。

### 9.5 实施建议（待决策）

**必须遵守的三条约束**

1. **不要复用 `smart_search_service`**（20s），只复用它的
   `embedding.search_vector` + `rerank.py`。
2. **必须有分数下限**（建议 0.50）。库只有 5 条时向量分数集中在
   0.42~0.62，不设下限等于「任何查询都返回 3 条」，会把精准结果冲淡。
3. **关键词优先**：向量只做补足（关键词命中 < N 时才加），
   或融合后用 rerank 保证标题命中权重（0.25）压住。

**预计改动**

| 文件 | 改什么 |
|---|---|
| `services/search_service.py` | 加向量召回 + 调 `rerank()` |
| `services/embedding_service.py` | `load_all_vectors` 加进程内缓存（按 max(rowid) 失效） |
| `core/config.py` | `[search] vector_recall` / `vector_min_score` / `vector_top_k` |

**风险**

- 小库上语义区分度低（0.42~0.62），下限设高了召回不到、设低了加噪声，
  需要按真实库调。
- `rerank()` 需要 tags/partitions，每个候选多一次查询；候选多时会变慢。
- 冷启动 640ms：必须「懒加载 + 后台预热」，否则第一次搜索像卡住。

---

## 十、批次 3 实施记录：转写时间轴进 md 正文（2026-11-26，已实施）

### 10.1 结果长什么样

A 层 md 的 `## 字幕/正文全文` 从"一串没有时间的纯文本"变成一句一行：

```markdown
## 字幕/正文全文

- [00:00] 啥是伟大的爱情?
- [00:01] 你看人质相树里写的那个爱情说
- [00:03] 我觉得这个写的特别好
```

实测一条 60 秒视频：**28 行时间轴**，md 1157 字，对应 `raw_text` 305 字。

### 10.2 正文和检索必须是两份内容

| 用途 | 内容 | 存在哪 |
|---|---|---|
| 给人看（Obsidian / 原文框 / 复制） | 带 `- [mm:ss]` | A 层 md 正文 |
| FTS 索引 / 向量 / AI 分析 | 纯文本 | `items.raw_text` |

**为什么不能共用一份**：实测 `[00:00]` 经 jieba + bigram 会产出
`00`、`08`、`12`、`35` 这类纯数字 token —— 索引里留着它们，
「搜 00」会命中所有视频笔记。同理 `- [mm:ss] ` 每行 11 个字符，
在 embedding 的 1500 字预算里白占 44%，向量实际看到的正文量腰斩。

剥离放在 `fts_payload()` 一处（索引、重建、增量更新都经过它），
以及 embedding 取 body 的两处（先剥再截断）。

### 10.3 三处写路径改成"各写各的段"

改之前，ASR / OCR / 手工补齐各自用 `partition("## 来源")` **整体重建**
`## 字幕/正文全文`，于是：

| 场景 | 旧行为 |
|---|---|
| OCR 补画面文字 | 用 `raw_text` 重建正文 → **时间轴被换成纯文本** |
| 重试 ASR | 整段重建 → **OCR 段被删掉** |
| 手工补齐正文 | 同上，OCR 段被删掉 |
| 重试 OCR | `raw_text + 新段` → 叠两份画面文字 |

现在统一走 `splice_section(body, heading, content)`：只替换自己那个
`## 段`，不存在就插到 `## 来源` 之前，幂等。四个场景全部互不覆盖。

### 10.4 改动清单

| 文件 | 改什么 |
|---|---|
| `core/transcript.py` | **新增** `render_timeline` / `strip_timestamps` / `has_timeline` / `splice_section` / `drop_section` |
| `core/tokenizer.py` | `fts_payload` 先剥行首时间码（所有索引路径的唯一入口） |
| `core/config.py` | `ASRConfig.timestamp_body = True`，加载 `asr.timestamp_body` |
| `workers/pipeline.py` | ASR 收尾用 `render_timeline` + `splice_section`；OCR 只替换自己那段；重试 OCR 先剪旧段 |
| `services/ingest_service.py` | 手工补齐保留 OCR 段；`rebuild_items_from_inbox` 把 md 正文写进 `raw_text` 前剥时间码 |
| `services/embedding_service.py` | 取 body 时先剥时间码再截 1500 字（两处） |

**没有** `pipeline_service.py` —— 转写落盘在 `workers/pipeline.py`。

### 10.5 验证

**单元测试** `tests/test_transcript_timeline.py`（18 项）：渲染格式、
段内换行压平、1 小时以上格式、dict/对象两种入参、空分段兜底、
剥离不误伤正文中引用与普通列表、FTS 无数字 token、四次写路径叠加后
时间轴与 OCR 段都在、幂等、默认配置为开。

**全量回归**：`583 passed, 1 skipped`（基线 566 + 新增 17，无回归）。

**真机链路** `tests/_check_v70ai_timeline.py`（19/19）：

```
✓ md 里有时间轴行           [28 行]
✓ md 首行时间码是 00:00
✓ 文件已搬进 01_Inbox
✓ 晋升后时间轴仍在
✓ raw_text 不含时间码
✓ md 与 raw_text 是两份内容  [md=1157 raw=305]
✓ 正文关键词能搜到           [爱情]
✓ FTS 载荷无时间数字 token   [干净]
✓ 开关能关掉时间轴
```

**踩到的坑**：隔离 home 的 `model_dir` 被重定向到空目录 → faster-whisper
回退 HuggingFace Hub → 大陆网络 **502**，整条链路在第一步就断（跟改动无关）。
脚本现在把两个 `model_dir` 指回真实模型目录（只读）。

### 10.6 明确没做的（取舍，不是遗漏）

1. **审阅区仍显示纯文本**。审阅区编辑的是 `items.raw_text`，md 是产物层。
   如果审阅区也显示时间轴，用户在框里删掉 `- [00:00]` 就会和 md 不一致。
2. **AI 摘要仍读 `raw_text`**，所以暂时不会说「第 12:35 处提到…」。
   要做的话得把带时间码的文本喂给模型并改提示语，属于另一批改动。
3. **md 里的时间码不可点击**。做成 `[00:00](...#t=0)` 需要视频路径与
   播放器协议，等有播放器组件时一起做。
4. **老数据不回填**。只对新采集生效 —— 大批量重写 md 会把 IO 打满，
   而收益只是历史笔记多了时间轴。

### 10.7 顺手修的既有问题：音频死链

真机验证时发现：没勾「保留音频」时，`_drop_audio_if_not_requested` 会删掉
MP3、清空 `audio_path/audio_hash`，**但 md 里的 `![[xxx.mp3]]` 和
frontmatter 的 `audio_file` 还留着** —— 打开 A 层原文就是一个点不动的坏块。

修法：删音频时同步调 `_detach_audio_embed()` 摘掉内嵌行与两个 frontmatter
字段。用户之后勾「保留音频」重试时，ASR 收尾会把内嵌行加回去（双向自愈）。

### 10.8 部署脚本加了前置校验（一次真实事故）

部署时 `deploy_dist.py` 把运行目录的 `assets/` 清空后才发现**产物里的
`frontend/dist` 缺 index.html**（源码树的 dist 是残破状态，打包照样收了），
于是目标 index.html 引用的 `index-yEMrPTRx.js` 被删 —— 线上白屏，
而且脚本直到最后才报 FAIL。

现在 `check_src_complete()` 在**清空目标之前**校验：

- `_internal/frontend/dist/index.html` 存在；
- 它引用的 `assets/*`、`vditor/*` 在产物里都存在；
- `assets/` 非空。

不满足就退出，**目标目录一个字节都不动**。

### 10.9 开关

```toml
[asr]
# A 层 md 正文是否写 [mm:ss] 时间轴（默认 true）
timestamp_body = true
```

关掉只影响**新采集**的正文渲染；`raw_text`、FTS、向量都是纯文本，
不受影响，所以随时能关，不需要回滚数据。


---

## 十一、批次 4 实施记录：队列配额 + 排队位置（2026-11-26，已实施）

### 11.1 结果长什么样

任务栏浮层（悬停「等待」那一组）每行现在带位置：

```
等待 3 条
  #1 · 进行中          9f662a26…（转写中）
  #2 · 约 3 分钟       43c00170…
  #3 · 约 5 分钟       ff82faf3…
```

队列页（/queue）的行首同样带 `#2 · 约 3 分钟` 徽标。

导入第 51 个素材时接口返回 **429**：

```json
{"detail": "队列已满：还有 50 个素材在排队（上限 50 个），等前面的处理完再导入",
 "queue_full": true, "depth": 50, "limit": 50}
```

前端把它归到「未导入（队列已满）」，与真正的失败分开显示 ——
文件没坏，只是暂时排不上，等前面的处理完直接再点一次。

### 11.2 配额：三个细节都是为了不误伤

| 细节 | 不这么做会怎样 |
|---|---|
| `COUNT(DISTINCT item_id)` | 一个素材产生 extract/asr/embed 多个 job，按 job 算等于把配额缩小到 1/3 |
| 计数**排除自身**（`item_id != ?`） | 同一条素材的 extract→asr 会被自己挤掉：导入 50 条时第 50 条的 asr 就被拒 |
| 只查 `extract` / `asr` | pipeline 自动补排的 embed/ocr/layout 一旦被拒，已经采完的素材会卡在半路（且异常被 worker 吞掉，静默） |

**默认 50 个素材**（`[queue] max_pending_items`，0 = 不限制）。
按 2 分钟素材 ≈ 42 秒转写估，50 个约 35 分钟 —— 再多用户等不下去。

### 11.3 排队位置：口径必须只有一处

`JobQueue.pending_items()` 按 `MIN(job.id)` 升序返回素材，正在跑的那条
一定排最前（它的 MIN(id) 最小）—— 这就是 `_claim_next` 的排序。
`workbench_service._queue_context()` 直接复用它，不另写一套。

另写一套的后果：界面说「你排第 2」，实际先跑第 3 个。

### 11.4 ETA：按音频时长算，不用历史均值

```
前 N 个素材的 Σ(音频秒数) × 0.35
```

0.35 = 实测 60 秒音频转 21 秒（7840HS / CPU / small int8）。
还没抽音频的素材按 `default_media_seconds`（120 秒）估。

不用历史平均的原因：等待时间几乎完全由**前面素材的总时长**决定，
与历史均值无关。正在跑的那条按整段计时（不是剩余）—— 高估比低估好：
说「约 2 分钟」结果等 10 分钟，比反过来更伤人。

### 11.5 踩到的真 bug：429 留下僵尸条目

真机验证时发现：先落盘建条目、最后才 `enqueue`，队列满时接口返回 429，
**但条目已经建好了** —— 库里多一条永远不动的「排队中」，
用户看到"导入失败"却在任务栏看到它。

修法两层：
1. **预检**：`JobQueue.ensure_capacity()` 在落盘/建条目**之前**问一句，
   `items.py` 的 upload / upload-media / retry 三个入口都加了；
2. **竞态兜底**：批量上传几路并发时可能都通过预检，`enqueue` 仍会抛。
   捕获后 `_rollback_new_upload()` 删掉本次新建的条目行 + 缓存 md +
   incoming 文件（不碰内容寻址的音频）。

### 11.6 改动清单

| 文件 | 改什么 |
|---|---|
| `core/config.py` | 新增 `QueueConfig`（max_pending_items / asr_realtime_factor / default_media_seconds）+ `[queue]` 加载 |
| `workers/queue.py` | `QueueFull`、`QUOTA_KINDS`、`_pending_depth()`、`ensure_capacity()`、`pending_items()` |
| `services/workbench_service.py` | `_queue_context()` + 每条 item 的 `queue_position` / `queue_eta_s` + 顶层 `queue` 概览 |
| `main.py` | `QueueFull` → 429（带 depth/limit） |
| `api/routes/items.py` | 上传/补传/重试三处预检；`_rollback_new_upload()` |
| `frontend/utils/queueText.js` | **新增**：`etaText` / `queueText` / `queueTitle`（两处共用一套文案） |
| `TaskGroupPop.vue` / `QueueView.vue` | 显示 `#3 · 约 2 分钟` |
| `useMediaUpload.js` / `CollectSection.vue` | 队列满单独统计与配色（黄点，不是红点） |

### 11.7 验证

- 单测 `tests/test_v70aj_queue_quota.py`（10 项）：默认值、第 N+1 个被拒、
  同素材不重复计数、后处理不受限、dedupe 复用、跑完释放名额、
  limit=0 不限制、`pending_items` 顺序、`_queue_context` 位置与 ETA。
- 全量：`594 passed, 1 skipped`。
- 真机 `tests/_check_v70aj_queue.py`（15/15，上限临时改 3）：

```
✓ 第 4 个被拒（429）
✓ 拒绝原因说人话        [队列已满：还有 3 个素材在排队（上限 3 个）…]
✓ 被拒不留下条目        [库里 3 条]
✓ 位置是 1/2/3
✓ 位置顺序 = 提交顺序
✓ ETA 单调递增          [[0, 206, 307]]
✓ 删一条 → 第 4 个现在能进
```

### 11.8 明确没做的

1. **不按素材类型分别限流**（现在长短视频一个价）。真要用起来发现长视频
   占满队列是问题，再加「按时长加权」的配额。
2. **ETA 不含下载耗时**（链接类素材要先抓视频）。抓取时间不可预测，
   宁可只承诺"转写部分"。
3. **配额不持久化到界面可改**（只能改 config.toml）。这是运维参数，
   不是日常开关。

---

## 十二、批次 8 实施记录：能力探测（2026-11-26，已实施）

### 12.1 `/api/capabilities` 长什么样

```json
{
  "version": "0.11.6",
  "frontend_built": true,
  "asr": {"available": true, "engine": "faster-whisper", "model": "small",
          "model_local": true, "workers": 1, "reason": "", "hint": ""},
  "ocr": {"available": true, "engine": "rapidocr", "auto_trigger": "sparse", "reason": ""},
  "embedding": {"available": true, "backend": "onnx", "model": "bge-small-zh-v1.5",
                "dim": 512, "reason": ""},
  "llm": {"configured": true, "provider": "openai_compat", "profiles": 2, "reason": ""},
  "vault": {"writable": true, "path": "...", "reason": ""},
  "queue": {"limit": 50, "asr_workers": 1, "pending_items": 0}
}
```

### 12.2 为什么和 health / settings / diagnostics 分开

四个接口回答的是不同问题，混在一起就会出现「改一处漏一处」：

| 接口 | 回答 | 刷新节奏 |
|---|---|---|
| `/api/health` | 现在是否正常（磁盘在、DB 能读） | 20 秒轮询 |
| `/api/settings` | 配置项是什么（大对象，设置页专用） | 手动 |
| `/api/diagnostics` | 现在有没有出问题（含 DNS/代理探测） | 手动，几十秒 |
| `/api/capabilities` | **能做什么、不能做的话为什么** | 启动一次 + 手动，毫秒级 |

### 12.3 判定口径（哪些算"不可用"）

- **ASR**：包能 import 即算可用。模型不在本地**不算不可用**（首次会自动下载），
  但 `model_local: false` + `hint` 会提示"第一次要下 460MB"。
- **OCR**：包能 import **且**引擎没报过错。这里不主动初始化引擎（要 1~2 秒），
  但打包漏 config.yaml 那种"初始化失败"会通过 `_engine_error` 带出来 ——
  只看"包在不在"会漏掉这类静默失效。
- **embedding**：`backend != "hash"`。hash 是没模型时的兜底，
  流程能跑但语义检索不可用，必须如实说。
- **LLM**：有档案（含 base_url）或 provider=ollama。**不做连通性测试** ——
  那要 3~10 秒，还会唤醒本地模型。
- **vault**：目录可写。不可写时采集会全失败，属于"必须提前知道"。

### 12.4 缓存：一次探测实测 730ms

`collect()` 首次要 import rapidocr、加载 ONNX，实测 **730ms**；
第二次 16ms。所以进程内缓存 30 秒，`?refresh=1` 绕过
（设置页「重新探测」用，装完组件不用重启程序）。

### 12.5 前端接在哪

1. **设置 → 存储 → 能力卡**（新组件 `CapabilityCard.vue`）：
   6 行状态 + 不可用时的原因原文，只读。
2. **搜索空态**：语义检索降级时多一行
   「语义检索当前不可用（原因），这次只按关键词匹配」——
   否则用户会以为"我明明有这条内容，怎么搜不到"。

没有把按钮置灰：OCR/向量都是后台自动的，没有"用户点的按钮"可置灰；
AI 按钮的失败提示本来就有。capabilities 先解决"能不能一眼看到现状"。

### 12.6 改动清单

| 文件 | 改什么 |
|---|---|
| `core/frontend_path.py` | **新增**：从 main.py 抽出 `find_frontend_dist()`，capabilities 与静态挂载共用一份判断 |
| `services/capabilities.py` | **新增**：六段探测 + 30 秒缓存 |
| `api/routes/system.py` | **新增**：`GET /api/capabilities?refresh=1` |
| `main.py` | 改用 `find_frontend_dist()`（删掉本地副本） |
| `frontend/composables/useCapabilities.js` | **新增**：单例，一次拉取 + 手动刷新 |
| `frontend/components/settings/CapabilityCard.vue` | **新增**：设置页能力卡 |
| `frontend/components/home/SearchResults.vue` | 空态加"语义检索降级"说明 |

### 12.7 验证

- 单测 `tests/test_v70ak_capabilities.py`（11 项）：结构完整、可用时 reason 为空、
  前端未构建、OCR 缺包、OCR 引擎初始化失败、embedding hash/onnx、
  LLM 未配置/已配置、单段崩溃不影响其它段、队列字段。
- 全量：`605 passed, 1 skipped`。
- 真机 `tests/_check_v70ak_capabilities.py`（19/19）：
  接口 200、八个 key 齐全、asr/ocr/embedding/llm/vault 与真实一致、
  缓存 730ms → 16ms、`refresh=1` 可绕过。

### 12.8 明确没做的

1. **失败原因绑定到素材卡**（批次 8.2 那一半）——`error_reason` 翻成人话 +
   处置建议 + 展开详情，是独立的一块 UI 工作，先不做。
2. **按钮置灰**：当前没有合适的按钮可挂（见 12.5）。
3. **不探测网络连通性**：capabilities 只反映"本机装了什么"，
   网络问题仍然看自检卡（`/api/diagnostics`）。

---

## 十三、批次 8.2 实施记录：失败原因绑定到素材卡（2026-11-26，已实施）

### 13.1 用户看到的变化

改之前（素材卡上）：
```
采集失败 · extract_failed
PermissionError: [WinError 5] 拒绝访问。'D:/.../incoming/new_34882308.mp4'
```

改之后：
```
✕ 文件写入被拒绝
  路径：…\cache\incoming\new_34882308.mp4
  检查磁盘空间是否够用，以及该目录是否被其他程序占用
  （杀毒软件的实时扫描偶尔会短暂锁住新文件）
  [重试]  [看日志]
```

三种典型失败的实际渲染（`docs/shots-v70al/`）：

| 场景 | 标题 | 动作 |
|---|---|---|
| WinError 5 | 文件写入被拒绝 | 重试 / 看日志 |
| 没读到人声 | 没读到人声 | 转写本地视频 / 手动补正文 / 重试 |
| 未登记的码 | 处理失败 | 重试 / 看日志（detail 带原码） |

### 13.2 判断顺序：先异常类型，再 error_reason

同一个 `extract_failed` 可能是两件完全不同的事：

| error_detail 里有什么 | 真实原因 | 该给的建议 |
|---|---|---|
| `PermissionError` / `WinError 5` | 文件写不进去 | 查磁盘空间/目录占用 |
| `Errno 28 No space left` | 磁盘满 | 清理磁盘 |
| `WinError 32` | 文件被别的程序占着 | 关掉播放器 |
| `502 / 503 / 504` | 上游接口挂了 | 等几分钟或换接口 |
| 都没有 | 链接失效/要登录 | 手补正文或用本地视频 |

只按 `error_reason` 查表会说"链接失效、需要登录"——而真实原因是磁盘权限，
用户按错误建议折腾一圈还是失败。

### 13.3 三条硬约束

1. **未知码必须兜底**。`title="处理失败"`，detail 里带原码
   （`原因码 brand_new_code：RuntimeError: …`）——新加的 error_reason
   忘了登记时界面不能空白。
2. **不猜**。看不出具体原因就说"具体原因见下方详情"，
   不要编一个"网络问题"糊弄。
3. **detail 要压缩**。路径只留末三级（完整路径在界面上必被省略号吃掉，
   用户真正要认的是 `incoming/new_xxx.mp4`）；traceback 只取末行
   `异常类型: 消息`，不显示调用栈。

### 13.4 顺手修掉的两处不一致

**① 诊断页自己写了一套 hint。** `diagnostics._failed_items` 里有三条
if-else 硬编码"点重新采集会重跑抓取/转写"这类文案，和素材卡上的说法
不一样——隔着两个页面看同一个失败，用户会以为情况变了。现在两处
都走 `core/failure_reason.explain()`。

**② 状态条只认两个码。** `StatusStrip` 判断"这条是不是坏的"用的是
`error_reason === 'parse_failed' || status === 'ai_failed'`，
于是 `extract_failed` 全都没有 ✕ 标记。现在统一用 `item.failure`。

### 13.5 按钮：从三个变成一个

原来素材卡底部固定摆「转写视频 / 重新采集 / 重试转写」。
问题：
- 用户分不清"重新采集"和"重试转写"的区别；
- **选错了没有提示**：转写失败的点"重新采集"会把已经转好的正文再覆盖一次；
- 有些按钮在这个场景下没意义（没读到人声时，"重试转写"重跑还是空）。

现在按钮跟着原因走（后端给 `actions`），且 `retry` 按阶段分派：
- 抓取类原因 → `/retry` 重新抓
- `asr_failed` / `asr_empty` → 只重跑转写，不动已落盘的正文

### 13.6 顺带修的视觉问题

截图时发现：素材失败时「审阅通过（A 层）」按钮**其实已经 disabled**
（`isApproveReady` 不含 `extract_failed`，后端也 400），但 `.btn.primary:disabled`
只是 `opacity: .45`，蓝底仍然很明显——看着像能点，点下去没反应，
用户会以为软件坏了。改成禁用时**去掉底色、改描边灰**。

### 13.7 改动清单

| 文件 | 改什么 |
|---|---|
| `core/failure_reason.py` | **新增**：14 个码 + 8 类异常特征 → title/detail/advice/actions |
| `services/workbench_service.py` | 每条 item 带 `failure`（非失败态 None） |
| `api/routes/diagnostics.py` | 改用同一份翻译（删掉自己的三条 if-else） |
| `frontend/components/FailureNote.vue` | **新增**：失败说明块 |
| `frontend/views/workbench/MaterialShell.vue` | 换掉直接贴异常的 alert；按钮跟着原因走 |
| `frontend/views/workbench/ReviewSection.vue` | 徽标改人话；空态不重复贴异常原文 |
| `frontend/components/StatusStrip.vue` | 判断依据改成 `item.failure` |
| `frontend/assets/main.css` | 禁用的主按钮改描边灰 |

### 13.8 验证

- 单测 `tests/test_v70al_failure_reason.py`（11 项）：正常条目返回 None、
  14 个真实码都有人话、PermissionError 压过通用原因、磁盘满/被占用区分、
  5xx 不甩锅给用户、未知码带原码、动作 key 全部登记、
  有音频时不建议重传、traceback 压一行、空 detail 有兜底、
  `ocr_skipped` 不给重试按钮。
- 全量：`616 passed, 1 skipped`。
- 真机 `tests/_check_v70al_failure_ui.py`（12/12）：造真实 PermissionError
  条目 → 接口带 `failure` → 标题是「文件写入被拒绝」且不含机器码 →
  正常条目 `failure` 为 None。
- 界面 `tests/_check_v70al_ui.py`：用**打包产物**渲染三种失败并截图。

### 13.9 明确没做的

1. **不自动修**（比如自动清理磁盘/自动换接口）——只告诉用户该做什么。
2. **失败原因不进 AI 摘要**（那是加工层的输入，混进去会让摘要跑偏）。
3. **不做「同类失败聚合」**（"5 个素材都是网络问题"）。
   当前逐条显示；真出现批量失败时再看要不要合并。

---

## 十四、批次 9 实施记录：软删除宽限期（2026-11-26，已实施）

### 14.1 为什么**没有**用原计划的 `deleted_at` 字段

原计划是「给 items / notes 加 `deleted_at`，所有查询加
`WHERE deleted_at IS NULL`」。动手前清点了一遍：

```
117 处 FROM items / FROM notes，散在 23 个文件里
（ingest 24 / notes 14 / metrics 11 / review 9 / stats 9 …）
```

这里面有 JOIN、子查询、聚合、动态拼 SQL。逐条加条件**必然漏**，
而漏一处的症状是「删掉的素材还能被搜到 / 还出现在看板统计里」——
这是上线几周后才会被发现、且发现时数据已经脏了的错。

「在 `Database.query` 层自动注入」也做不到：SQL 是字符串，
加条件要解析 JOIN 与别名，用正则去改只会制造更难查的问题。

### 14.2 实际做法：硬删仍然硬删，删之前留一份可复原的东西

```
data/trash/<trash_id>/
    meta.json            快照：被删的行（含关联表）+ 原始文件清单
    files/<原相对路径>     被移走的文件（保留目录结构，便于原样放回）
```

数据库行照旧 `DELETE` —— **117 处查询一行都不用改**，
不存在"漏一处"的可能。

代价（如实说明）：回收站里的条目**不参与搜索/看板/图谱**，
因为它真的不在库里了。这符合"删了就该消失"的直觉，
也正是 `deleted_at` 方案想达到的效果，只是路径更简单。

### 14.3 顺序不能反

`trash.create()` **必须在真删数据库行之前**调。先删后快照等于没有回收站。
同理恢复时是**先搬文件、再插行**：反过来会出现"条目回来了但文件还没到"，
用户点开就是「读取失败」。

### 14.4 三个必须处理的边界

**① id 复用。** SQLite 的 `INTEGER PRIMARY KEY` 不带 `AUTOINCREMENT` 时会
复用已删的最大 id。恢复时若把快照里的旧 id 塞回去，**会把一条全新的素材
覆盖掉**。做法：`INSERT` 时去掉 id 让它重新分配，再把 `ai_suggestions`
里 `item:<旧id>` 改成新 id；notes 的 links / note_tags / note_partitions
外键全部重写。

**② source_url 撞 UNIQUE。** 同一条链接重新采过，恢复会撞约束。
不覆盖（那是用户新采的内容），改成 `原url#restored-<旧id>` 放回，
并在 `warnings` 里明确说「原链接已有新素材占用」。静默失败比这个糟得多。

**③ 恢复失败必须保留回收站记录。** 这是最阴的一处：`restore()` 第一步
已经把文件搬回原位了，如果后面写数据库失败而代码返回 `ok: True` 并把
meta 删掉 —— 用户看到"恢复成功"，实际什么都没回来，**数据永久丢失**。
测试逮到了这个（`test_restore_failure_keeps_trash_entry` 一开始是红的）。
现在的处理：失败时把已搬出的文件送回回收站，`ok=False`，记录保留。

### 14.5 保留期与清理

`[maintain] trash_keep_days = 30`（0 = 永久保留）。
`workers/scheduler.py` 每小时检查一次（过期按天算，不必每分钟扫目录）。

`days_left` 用**向上取整**：直接 `(end - now).days` 是向下取整，
刚创建（29 天 23 小时 59 分）会显示「还剩 29 天」——
用户刚删完就看到少了一天，会以为算错了。

### 14.6 改动清单

| 文件 | 改什么 |
|---|---|
| `core/trash.py` | **新增**：目录布局、行快照、文件搬运、恢复、过期清理 |
| `core/config.py` | `MaintainConfig.trash_keep_days = 30` + `[maintain]` 加载 |
| `services/trash_service.py` | **新增**：恢复的一致性（id 重映射、路径对齐、重建索引） |
| `api/routes/trash.py` | **新增**：`GET /api/trash`、`GET /{id}`、`POST /{id}/restore`、`DELETE /{id}` |
| `api/routes/items.py` | 删除前建回收站记录；返回体加 `trash_id` / `recoverable` |
| `services/notes_service.py` | `delete_note` 同样先进回收站 |
| `workers/scheduler.py` | 每小时清一次过期记录 |
| `frontend/components/settings/TrashCard.vue` | **新增**：设置页回收站卡 |
| `frontend/components/TaskGroupPop.vue` | 删除提示补「已放入回收站，30 天内可恢复」 |

### 14.7 验证

- 单测 `tests/test_v70am_trash.py`（11 项）：删除→文件搬走→记录在；
  恢复→文件回原位、行回来、正文一致；**id 复用不覆盖新素材**；
  source_url 冲突给警告；恢复失败保留记录；彻底删除清干净；
  过期清理只清旧的；`keep_days=0` 永久保留；笔记恢复连双链一起回来。
- 全量：`627 passed, 1 skipped`。
- 真机 `tests/_check_v70am_trash.py`（28/28，真实 60 秒视频）：
  上传→转写→入 A 层→删除（md 不在原位、条目 404）→回收站可见
  （30 天 / 5245 B / 文件在位）→恢复（正文 305 字一字不差、
  状态 raw_ready 原样回到 raw_ready、搜索命中）→再删→彻底删
  （记录清空、md 真没了）。
- 界面：`docs/shots-v70am/`（用打包产物渲染两条已删记录）。

### 14.8 明确没做的

1. **不做批量恢复**。批量删 50 条还想全恢复，说明用户其实想撤销一次
   批量操作 —— 那该在删除那一刻给「撤销」，而不是事后到回收站里挑。
2. **回收站不进搜索**（见 14.2 的取舍）。
3. **不记录"谁删的"**（单用户桌面应用，没有多用户审计需求）。

---

## 十五、批次 7 实施记录：审阅/核准工具栏抽公共（2026-11-26，已实施）

### 15.1 动因

采集区审阅（`ReviewSection.vue`）和加工区核准（`ReviewCard.vue`）是
**「逐项相同的孪生」**：模板、CSS 各写一份，注释里到处是「与采集区审阅同款」。

后果是同一个 UI 改动要在两处各做一遍。批次 7 的起因正是我改了
`.rv-bar--stack` 忘了另一处，核准区布局没变。

### 15.2 抽了什么

```
components/review/
├── FileNameList.vue     文件名胶囊列表（固定 76px、长标题折两行、多选态、
│                        md_missing 标记、空态与错误提示）
└── ReviewToolbar.vue    上下两行结构（操作行 order:1 / 文件名行 order:2）
                         多选·全选内置，左右两段用 #left / #right 插槽
```

**CSS 只在共享组件里写一份**，两个父组件不许再定义 `.rv-bar` /
`.rv-names` / `.rv-name` / `.rv-ops` / `.rv-chk`（`test_v70m_fixes.py` 里
有一条断言专门守这个）。

行数变化：

| 文件 | 前 | 后 |
|---|---|---|
| `ReviewSection.vue` | 628 | 385 |
| `ReviewCard.vue` | 534 | 394 |
| `components/review/`（新） | — | 391 |

净减约 390 行重复代码。

### 15.3 CSS 顺序是硬约束

```css
.rv-bar .rv-names { flex: 1; }              /* 通用规则，必须在前 */
.rv-bar--stack .rv-names { flex: none; }    /* 覆盖，必须在后 */
```

两者优先级相同（一个类 + 一个类），后写的赢。反过来时 `flex: 1` 生效，
column 方向等价于 `flex-basis: 0`，把 76px 固定高度压成一行 30px。

这条以前在两个文件里各断言一次；现在只在共享组件里断言一次，
并额外断言"父组件不许重复定义"。

### 15.4 验收：几何一致性（这批次的核心）

`tests/_check_v70an_toolbar_parity.py`（20/20，源码实例 + CDP 量计算样式）：

```
两页 11 项 CSS 计算值完全一致：
  76px / hidden / 520px / 12px / 12px / 4px 11px / clamp 2
  column / order 1 / order 2
操作行都在文件名上方（ops.y < names.y，两页各验一次）
右段在左段右侧（left.x + left.w <= right.x）
胶囊数量一致（3 vs 3）
```

**折行验证踩了一次假绿**：第一版用 42 字标题，在 484px 宽、12px 字号下
正好一行放得下，量出来 27px（单行），"折行"这项其实是假的。
换成 110 字标题后：胶囊 45px（单行约 27px），两处都是 45px —— 真折了。

### 15.5 旧测试的断言位置要跟着搬（三条）

`test_v70m_fixes.py` 里有三条断言直接搜父组件源码里的类名与文案，
抽取后必然失败。**改的是断言位置，不是放松要求**：

| 测试 | 原来 | 现在 |
|---|---|---|
| `test_frontend_renders_md_missing` | 两个父组件各自包含 `md_missing` | 共享组件包含，且两个父组件**不许再重复渲染** |
| `test_review_filename_row_below_ops_row` | 两个父组件各自检查 CSS 顺序 | 只在共享组件检查顺序 + 父组件不许重新定义这些类 |
| `test_layout_template_aligned_left` | 父组件里有 `rv-ops-left` | 共享组件有左右两段 + 采集区把排版模板放进 `#left` 插槽 |

顺带记一个坑：定位「排版模板」时不能直接 `src.index("排版模板")` ——
这个词在上方注释里也出现过，`index()` 命中注释导致断言永远为假。
改用 `class="dim rv-layout-lbl"` 定位。

### 15.6 验证

- 全量：`627 passed, 1 skipped`（与批次 9 后一致，无回归）。
- 几何：`_check_v70an_toolbar_parity.py` 20/20。
- 界面截图：`docs/shots-v70an/`（采集区审阅 / 加工区核准各一张，
  用 110 字标题渲染，能看到胶囊折成两行并被截断）。

### 15.7 明确没做的

1. **`useWorkbenchReview.js`（578 行）没动**。它和核准区的 `useReview`
   逻辑确实有重叠，但两者数据形状不同（一个读 items 列表，一个读
   approved 队列），强行合并会把两套状态揉在一起 —— 风险远大于收益。
2. **不改行为**。这是纯重构批次，所有交互、文案、禁用条件都保持不变。

---

## 十六、批次 6 第 1 步：抽 `services/ingest/url_parser.py`（2026-11-26，已实施）

### 16.1 先纠正一个前提

计划书写的是「先抽 `url_parser.py`（纯函数，零风险）」。动手前核实：

**纯函数层早就存在** —— `app/core/parser.py`（479 行）里有
`parse_links` / `detect_platform` / `canonical_source_url` / `extract_bvid` /
`is_short_link`，全部无 DB 依赖，也有单独测试。`IngestService.parse()`
此前只是一行转发。

所以这一步实际做的是：**把 `IngestService` 里剩下的"解析+去重判断"
编排抽出去** —— 它混着 DB 只读查询，不是纯函数，但同样不改数据。

### 16.2 搬了什么

`services/ingest/url_parser.py`：

| 函数 | 原位置 | 干什么 |
|---|---|---|
| `parse(text)` | `IngestService.parse` | 转发 `core.parser.parse_links` |
| `preview(...)` | `IngestService.preview` | 解析 + 标记「已存在」 |
| `existing_map(db)` | `IngestService._existing_map` | `source_url`（小写）→ 条目摘要 |
| `expand_if_needed(...)` | `IngestService._expand_if_needed` | 短链展开（b23.tv 等） |
| `record_alive(row)` | `IngestService._record_alive` | 死记录判定（去重语义） |

**调用方零改动**：`IngestService` 保留同名方法做薄转发，
`collect.py` 等 3 处调用 `svc.preview()` / `svc.parse()` 的代码一行没动。

### 16.3 为什么 `record_alive` 算"解析层"

它决定「source_url 命中的那条记录还算不算数」—— 这是**去重语义**的一部分，
不是写操作。一条 md 已被删掉的死记录如果判成"活着"，用户重新采同一个
链接就会被静默跳过、永远进不来（2026-11-23 的真实故障）。

### 16.4 发现一处**原有**不一致（没在本批次修）

真机验证时撞到的：

| 环节 | 死记录（md 已删）怎么处理 |
|---|---|
| `POST /api/collect/parse`（预览） | **不过滤** —— `existing_map` 是全量的，仍显示「已存在」 |
| `POST /api/collect/submit`（提交） | 用 `record_alive` 判活 —— **不判重，能重新采** |

也就是说：预览告诉你「已存在，跳过」，你照样提交却能进。

**这是抽取前就有的行为**（原 `_existing_map` 同样是全量查询），
本批次是纯重构，**不顺手改行为**。真机脚本里把它断言成"当前事实"并
标注了原因，避免以后被误认为"已修好"。

要修的话是另一处改动：`preview` 也按 `record_alive` 过滤
（预览列表里死记录标成"可重新采集"而不是"已存在"）。
已记在 `REFACTOR_PLAN.md` 的待办里。

### 16.5 验证

- 单测 `tests/test_v70ao_url_parser.py`（14 项）：
  - 死记录：`queued/extracting` 判活（不能用文件判定）、
    `inbox_path` 有值但文件不在 → 死（**哪怕 raw_text 还在**）、
    无路径才退化成看正文；
  - 短链：非短链不碰网络、展开失败返回原链接（不能抛）、
    adapter 可用时用 adapter、没有 adapter 时保留原链接；
  - `existing_map` 键全小写、空 url 丢掉；
  - `preview` 的 `existing`/`existing_id`、`over_limit`、空文本。
- 全量：`641 passed, 1 skipped`（627 + 14）。
- 真机 `tests/_check_v70ao_parse_chain.py`（16/16，真实 HTTP）：
  预览（去重/大小写归一/canonical）→ 提交（accepted 2 条、重复提交判
  `exact_duplicate`）→ 死记录（等条目离开 extracting 后删 md，
  提交不判重能重新采）。

### 16.6 旧断言又搬了一次

`test_v70m_fixes.py` 有两条断言搜 `ingest_service.py` 源码里的
`md_check import md_exists` / `return md_exists(path)` —— 实现搬走后
必然失败。同样**改位置不放松**：

- `test_md_check_shared_by_all_services`：检查三个真实实现方
  （workbench / review / **url_parser**），并额外断言
  `ingest_service` 不许自己再判一遍；
- `test_record_alive_strict_on_missing_md`：断言改到 `url_parser.py`，
  并指向行为测试（那个用真实临时文件，比读源码硬）。

### 16.7 下一步（批次 6 剩余）

按计划顺序：`dedupe`（相似度软提示 + 冲突决策）→ `writer`（A 层写入，
**最危险**）→ `dispatcher` / `queue`。

`writer` 那一步必须跑真机入库验证，不能只看单测。

---

## 十七、批次 6 第 2 步：抽 `services/ingest/dedupe.py`（2026-11-26，已实施）

### 17.1 调用点清单（动手前先查的）

`_similar_candidates` **全项目只有一个调用方**，这是本次抽取能安全落地的原因：

| 位置 | 作用 |
|---|---|
| `app/services/ingest_service.py:271` `submit()` 内 | **唯一调用方** |
| `app/services/ingest_service.py:321` 定义处 | 本次改为薄转发 |

冲突决策的五个分支出现在同一个 100 行循环里：

| 触发条件 | 落点 | 结果 |
|---|---|---|
| 无 url | `submit()` 循环开头 | `rejected · empty_url` |
| `source_url` 命中**且活着** | `_record_alive` + 查询 | `duplicates · exact_duplicate` |
| 向量相似 > 阈值且未 force | `_similar_candidates` | `similar`（不阻断） |
| `INSERT` 撞 UNIQUE（并发） | `_insert_item` | `rejected · duplicate_conflict` |
| 超出 `batch_limit` | 循环结束后 | `rejected · batch_limit` |

外部调用面（都只碰 `submit()`，不碰内部方法）：

- `POST /api/collect/submit` → `svc.submit(entries, force_similar=)`（`routes/collect.py:83`）
- 前端 `useWorkbench.doSubmit` → `collectApi.submit({entries})`（**从不传 `force_similar`**）

### 17.2 抽成什么样

```
services/ingest/dedupe.py
├── exact_hit(db, canonical)            source_url 命中**且活着**
├── similar_candidates(url, title, …)   向量软提示（阈值过滤、异常吞掉）
├── evaluate(…) -> Verdict              一次判定：accept / duplicate / similar
└── Verdict(kind, item_id, title, status, candidates)   frozen dataclass
```

`submit()` 里那五个分支收敛成：

```python
verdict = dedupe.evaluate(db=…, canonical=…, title=…, force=…, threshold=…)
if verdict.kind == dedupe.KIND_DUPLICATE: …continue
if verdict.kind == dedupe.KIND_SIMILAR:   …continue
# 剩下就是写
```

`duplicate_conflict` **故意留在 `submit()`**：它是写的时候才发现的并发竞态，
放进判断层会让人误以为"判断过就一定不会冲突"。

### 17.3 三条判定语义（都用例锁住了）

**① `force` 绕不过精确重复。** 只绕过相似提示。放任它绕过会让
`_insert_item` 走"复活"分支 → `raw_text = NULL`，用户已转写好的正文直接没了。

**② 精确重复优先于相似提示。** 一条链接真在库里，说"已有一条很像的"是误导——
它就是同一条。

**③ 阈值是严格大于。** 改 `>=` 会让"刚好 0.85"在两台机器上行为不一致
（浮点末位差异），这种 bug 极难复现。

**④ force 时不查向量。** 查了也是白查，还要白等模型加载（实测首次 700ms）。

### 17.4 真机验证踩到的三个假绿/假红

这一段是本次最有价值的部分——三次都**不是代码问题**，是验证脚本自己错了。

**① 写坏 TOML → 整份配置静默回退默认值。**
我的 `set_limits()` 用"追加到文件末尾"的方式写 `model_dir`，结果同一个 section
里出现两遍 `model_dir`，TOML 解析失败：

```
[config] 解析 ... 失败（Cannot overwrite a value (at line 145, column 88)）
       → 回退内置默认值，文件里的设置全部不生效
```

于是 `batch_limit` 一直是最初的 100，三条"批量上限"断言全红。
**教训**：改配置必须原地 upsert；而且 `[config] 解析失败` 这行日志必须当错误看，
它意味着**文件里所有设置都没生效**，不只是出问题的那一行。

**② 向量维度不一致 → 余弦 0.96 却召回为空。**
脚本在本进程里 `encode()` 拿到 **1024 维**，服务用 **512 维**，
`_cosine` 对维度不等直接 `return 0.0` → `search_vector` 永远返回空。
根因是本进程的 `get_config()` 是单例、早就按默认路径加载过了，
改 `SECOND_BRAIN_HOME` 不会重读。改成起子进程、用与服务相同的环境编码。
**教训**：跨进程比较向量前先断言维度一致（已加 `注入的向量维度自洽`）。

**③ 「相似提示」压根不搜 items。**
`similar_to_incoming` → `search_vector` 用 `notes` 表当白名单，
采集阶段的素材（还没进 notes）会被过滤掉。所以"采一条再采一条很像的"
永远触发不了软提示——必须直接注入 notes + embeddings。

### 17.5 发现一处**原有**不一致（没修，已记录）

| 环节 | 大小写 |
|---|---|
| `preview` 的 `existing_map` | 键 `.lower()`，查也 `.lower()` → **不敏感** |
| `submit` 的 `WHERE source_url = ?` | **敏感** |

而 BV 号是 base58 变体、**大小写敏感**（`BV1GJ411x7h7` ≠ `bv1gj411x7h7`）。
所以严格说 preview 那边是错的：它会把 A 视频说成"和 B 视频重复"，
而前端 `validItems` 会把 `existing` 的条目从提交列表里剔掉 ——
用户看到"已存在"就没法提交了。

本批次是纯重构，不改行为。真机脚本把这个断言成**当前事实**并注明原因，
避免以后被误认为"已修好"。

### 17.6 改动清单

| 文件 | 改什么 |
|---|---|
| `services/ingest/dedupe.py` | **新增**：`exact_hit` / `similar_candidates` / `evaluate` / `Verdict` |
| `services/ingest_service.py` | `submit()` 改调 `dedupe.evaluate`；`_similar_candidates` 改薄转发 |
| `tests/test_v70k_fixes.py` | 旧断言搬进 `dedupe.py`，并**加严**：额外要求 `submit()` 真的调判定层 |

`ingest_service.py` 1470 → 1455 行；`dedupe.py` 190 行。

### 17.7 验证

- 单测 `tests/test_v70ap_dedupe.py`（17 项）：正常/重复/相似/force 四种组合、
  阈值严格大于、无标题不查向量、embedding 不可用不抛、异常不抛、
  `Verdict` 不可变、**真库跑两遍确认接线没接错**。
- 全量：`658 passed, 1 skipped`。
- 真机 `tests/_check_v70ap_dedupe_chain.py`（**27/27**，真实 HTTP）：
  精确重复 → force 绕不过 → 追踪参数归一 → 批量上限 → 相似提示（真实模型
  512 维、分数 0.9649）→ force 绕过相似 → 预览口径。

### 17.8 下一步

`writer`（A 层写入，**最危险的一步**）。它要动 `_write_inbox` /
`promote_inbox` / `update_item` / `insert_screenshot` / `remove_screenshot`
五处写路径，每一步都必须跑真机入库验证——批次 3 就是在这一带动过
`splice_section`，改坏了会让正文静默变空。

---

## 十八、配置容错修复（v70aq，2026-11-26，已实施）

### 18.1 用户报的现象

「batch_limit 改成 100 这个 bug 也修掉」。

排查后发现问题比"某个值没生效"严重得多：**整份配置文件被丢掉**。

### 18.2 三个连环缺陷

**① 解析失败 → `return {}`，整份配置失效。**

`_read_toml` 里 TOML 解析一失败就 `return {}`，效果是用户所有设置一起
回退默认值：模型路径、采集上限、相似阈值、OCR 开关、队列配额 —— 全部。
而在这行 `return` **之后**还写着一整段逐行降级解析：

```python
except Exception:
    print("[config] 解析失败 → 回退内置默认值")
    return {}              # ← 从这里就返回了
# 极简回退解析：仅支持 key = value / [section] 结构
data = {}                  # ← 这段永远执行不到（死代码）
```

**② 报错只打到 stderr，打包后没人看得见。**

`print(..., file=sys.stderr)` 对双击启动的 exe 来说是黑洞。
用户只知道"我改的设置没生效"，不知道原因，更不知道改哪里。

**③ 写配置时不校验，写坏了也不知道。**

`set_toml_value` 直接 `path.write_text(...)`。历史上两次写坏配置
（v46 的 `startswith` 误匹配、本次的追加写重复键）都是**写的时候
不知道写坏了**，等下次启动才炸。

### 18.3 顺带发现的类型污染

`set_toml_value(path, section, key, value)` 在 `raw=False`（默认）时
**一律加双引号**，于是：

| 调用方 | 写出 | 实际类型 |
|---|---|---|
| `set_toml_value(p, "collect", "batch_limit", 4)` | `batch_limit = "4"` | str |
| `set_asr_gpu` → `"true" if enabled else "false"` | `gpu = "true"` | str |
| `set_embedding` → `str(dim)` | `dim = "512"` | str |
| `parser.timeout` → `str(...)` | `timeout = "30"` | str |

下游 `_as_int` / `_as_bool` 都能容错，所以**功能一直是正常的** ——
这才是它藏了这么久的原因。但配置文件本身是错的：
任何 `if cfg.x:` 的裸判断都会把 `"false"` 当真值。

### 18.4 修法

**① 解析失败改成「逐行抢救」**（`_salvage_toml`）：

```
[section] → 按 `.` 展开成嵌套 dict（`[ai.embedding]` → data["ai"]["embedding"]）
key = val → 解析成合适的类型（bool / int / float / 字符串 / 数组）
坏行      → 跳过，不带走同段其它键
```

嵌套展开这一条特别重要：第一版把 `[ai.embedding]` 存成平铺键
`"ai.embedding"`，而 `_get()` 是**逐层往下找**的 → `ai` 整段读不到
→ 模型路径全部回退默认值。**比原来的 bug 更隐蔽**（配置看起来读到了，
只是值是默认的）。

**② 问题记进 `_CONFIG_PROBLEMS`，由 `/api/capabilities` 带出去。**

新增 `config` 段：

```json
"config": {
  "ok": false,
  "path": "...config.toml",
  "problems": [{"error": "Cannot overwrite a value (at line 19, column 73)", ...}],
  "reason": "配置文件有语法错误：...。已尽量抢救出 8 项设置，但部分设置可能没生效 —— 请检查 ..."
}
```

前端「🧩 能力」卡**第一行**显示它。放第一位是因为它回答的是
「你改的设置到底生效了没有」，比任何单项能力都更根本。

**③ 写入前用真解析器校验，不合法一个字节都不动**（`_commit_toml`）。

注意不能用 `_salvage_toml` 校验 —— 它天生容错（故意跳过坏行），
用它校验等于永远通过。

**④ `set_toml_value` 按值的实际类型写。**

```python
raw=True          → 原样（老逃生舱，向后兼容）
bool / int / float → 裸字面量（`gpu = true` / `batch_limit = 4`）
其它              → 加双引号 + TOML 转义（Windows 路径安全）
```

签名从 `value: str` 放宽到 `value: Any`，并把 4 个调用点的
`str(...)` / `"true" if ... else "false"` 改掉。

### 18.5 改动清单

| 文件 | 改什么 |
|---|---|
| `core/config.py` | `_read_toml` 抢救 + `_salvage_toml` / `_coerce_toml_scalar` / `_ensure_nested` / `_flat_sections`；`config_problems()` / `clear_config_problems()`；`_commit_toml` 写入校验；`_is_toml_scalar` / `_toml_literal`；`reload()` 前清空问题 |
| `services/capabilities.py` | 新增 `_config_block()`，`collect()` 返回里加 `config` 段 |
| `api/routes/settings.py` | `gpu` / `dim` / `parser.timeout` / `parser.enabled` 改传真类型 |
| `frontend/components/settings/CapabilityCard.vue` | 第一行显示配置状态 |

### 18.6 验证

- 单测 `tests/test_v70aq_config_salvage.py`（18 项）：
  先断言样例**真的**会被严格解析器拒绝（否则后面全是假绿）、
  抢救保住好设置、嵌套段正确展开、坏行不污染同段、类型保真、
  问题被登记、正常文件不留记录、写入拒绝非法内容、写入保留类型、
  `raw=True` 仍生效、capabilities 能带出问题。
- 全量：`676 passed, 1 skipped`。
- 真机 `tests/_check_v70aq_config_salvage.py`（**15/15**）：
  构造真的坏配置（`batch_limit = 4` + 两遍 `model_dir`）→ 服务照样起来
  → `capabilities.config.ok == false` 且理由是人话 → 子进程读出
  **`batch_limit = 4`（不是默认 100）**、`min_chars`、阈值、模型路径全部保住
  → **端到端提交 7 条只收 4 条**（证明用户的上限真的生效了）。

### 18.7 明确没做的

1. **不自动修复坏文件**（比如自动删掉重复键）。用户的注释、排版、
   顺序都是他自己排的，程序不该猜。只告诉他在哪一行、什么问题。
2. **不做配置文件的「编辑前后 diff」**。范围超出这次修复。
3. 降级解析器**不是完整 TOML 实现**（不认多行字符串、内联表、日期）。
   它只在"文件已经坏了"这条路上跑，用途是抢救而不是替代。

---

## 十九、完整 TOML 解析器（v70ar，2026-11-26，已实施）

### 19.1 上一版的问题：一个"睡在 except 里"的应急补丁

v70aq 写的 `_salvage_toml` 只有一百行，逐行扫字符串：

```python
if line.startswith("[") and line.endswith("]"):   # 多行字符串？直接当表头
if "=" in line:                                    # 跨行数组？只读第一行
```

它不认多行字符串、内联表、日期、跨行数组、点号键边界。
更要命的是它**平时完全不跑** —— 只在 `except` 分支里被调用，
所以写错了永远没人发现，直到用户真的把配置写坏。

### 19.2 三种运行模式

| 模式 | 行为 |
|---|---|
| `auto`（默认） | 自带解析器出结果；`tomllib` 同时跑一遍当裁判；两边都一致才算干净 |
| `builtin` | 只用自带解析器（差分测试 / 排查用） |
| `tomllib` | 只用标准库；它拒绝时**退回自带解析器抢救** |

环境变量 `SECOND_BRAIN_TOML_PARSER` 选择。

`auto` 让新解析器**每次加载都真的在跑**，不再是"等人踩雷"；
同时用 `tomllib` 当裁判 —— 任何解析差异都变成一条可见记录，
而不是静默的错误结果。

### 19.3 裁判必须双向判

第一版实现是"自带解析器成功就直接返回"，两个方向都漏了：

| 情况 | 第一版 | 现在 |
|---|---|---|
| 自带报错、标准库接受（我们**太严格**） | 直接返回报错 | 采用标准库结果 + 报警（bug） |
| 自带成功、标准库拒绝（我们**太宽松**） | 直接返回我们的 | 两边都判，采用标准库 + 报警 |
| 两边都成功但结果不同 | 不比对 → 静默错值 | 采用标准库 + 报警 |

**"我们太严格"这个方向最隐蔽**：一个合法的配置被我们判成语法错误，
用户看到的现象就是"我写的配置没生效"，和原来的 bug 一模一样。

### 19.4 支持范围（TOML 1.0 全集）

- **键**：bare / 基本字符串 / 字面量字符串 / 点号分隔
- **表**：`[table]`、`[[array of tables]]`、隐式与显式定义、
  重复定义检测、点号键与表头的冲突检测、内联表封闭检测
- **字符串**：四种（基本、多行基本、字面量、多行字面量），
  含 `\u` / `\U` / 全部简单转义、多行行尾续行、内容里的连续引号
- **数字**：十进制 / `0x` / `0o` / `0b`（含下划线）、浮点（小数、指数）、
  `inf` / `-inf` / `nan`、前导零拒绝
- **日期时间**：offset date-time、local date-time、local date、local time、
  空格分隔、小写 `t` / `z`
- **数组**：多行、尾逗号、嵌套、元素间注释
- **内联表**：含点号键、不能跨行、闭合后不可扩展

### 19.5 验证：三层差分

| 层 | 内容 |
|---|---|
| 固定用例 | 47 个合法 + 21 个非法（TOML 1.0 各类构造） |
| 错误检测 | 非法输入**两边都必须拒绝**（只测"我们拒绝"不够，可能是错杀） |
| 随机差分 | 200 份随机文档 + 120 份随机破坏文档 |

自写解析器的正确性只能靠**和参照实现逐条比对**，不能靠"我觉得对"。
随机差分那一层最有价值：固定用例只覆盖"我想到的"，随机组合能撞出
表 + 点号键 + 数组表的交互 bug。

实测：真实 `config.toml`（3952 字节）两套解析器结果**完全一致**；
自带 0.66ms / `tomllib` 0.38ms，加比对总共不到 1ms，可忽略。

### 19.6 踩到的三个坑

**① 测试用例自己写错了。** `r'a = "hello"\nb = ...'` 里 `\n` 在 `r`
前缀下是**两个字面字符**而不是换行，`tomllib` 报 `Expected newline`。
必须用 `"""..."""` 保留真实换行。

**② `nan != nan`。** 含 `nan` 的用例用 `==` 比较永远失败 —— 这是浮点
语义不是解析差异。diff 测试必须用递归比较函数，特殊处理 `nan`。

**③ 别凭空加规范里没有的限制。** 我以为 TOML 整数是 64 位、超范围该拒绝，
实测 `tomllib` 接受 `9223372036854775808`（Python int 任意精度）。
**多限制一条就多一种"用户写的合法配置读不出来"。**

另外把"数组元素类型必须一致"也删了 —— 那也是 1.0 的早期草案，
正式规范允许混合（`[1, "two", true]` 合法）。

### 19.7 改动清单

| 文件 | 改什么 |
|---|---|
| `core/toml_parser.py` | **新增**：完整解析器（`parse` / `parse_with_recovery` / `TomlError`） |
| `core/config.py` | `_read_toml` 重写为三模式；`_parse_toml_text` 双向裁判；`_toml_equal`；删掉 `_salvage_toml` / `_coerce_toml_scalar` / `_ensure_nested` |
| `services/capabilities.py` | 提示里带行列号 |
| `tests/test_v70ar_toml_parser.py` | **新增** 78 项（含随机差分） |
| `tests/test_v70ar_parser_wiring.py` | **新增** 13 项（接线 / 三种模式 / BOM / 编码） |

### 19.8 行为变化（需要知道）

**重复键从"后者覆盖"变成"报错并跳过那一行"。**

v70aq 的应急版本会静默取后者，看起来"宽容"，但真 TOML 里重复键就是
非法输入。静默接受等于掩盖用户的笔误 —— 用户写了 `batch_limit = 4`
和 `batch_limit = 40`，程序选了一个，他永远不知道另一个没生效。

现在：报错（带行号）+ 保留第一个值。`test_duplicate_key_is_reported`
锁住这个行为。

### 19.9 验证

- 单测：`78 + 13 = 91` 项新增
- 全量：`767 passed, 2 skipped`
- 真机 `_check_v70aq_config_salvage.py` 仍是 15/15，提示里已带"第 20 行"
- 真实配置：两套解析器结果完全一致，无问题记录

### 19.10 明确没做的

1. **不实现 TOML 1.1 的新特性**（`\e` 转义、秒可选的时间、多行内联表）。
   配置文件用不到，且 `tomllib` 也只支持 1.0。
2. **不做"写回时保留原始格式"**。`set_toml_value` 仍是行级替换，
   会丢掉被替换行的行内注释（已知，与本次改动无关）。

---

## 二十、批次 6 第 3 步：A 层写入结构层（v70as，2026-11-26，已实施）

### 20.1 动手前先数了一遍

A 层 md 的结构只有四个段落（标题 / 正文 / OCR / 来源），但在改造前：

```
9 处 `## 字幕/正文全文`
8 处 `## 来源`
3 处 `## 画面文字（OCR）`
```

**散落在 4 个文件里，每处都自己 `partition()` 切一遍再拼回去。**
每一处都独立决定"哪里是正文、要不要保留 OCR 段"。批次 3 踩过的三次
事故（OCR 补字把时间轴换纯文本、重试 ASR 删掉 OCR 段、重试 OCR 叠两份）
全都是这个结构的必然结果 —— 拼错了还是一份"看起来正常"的 markdown，
所以全部静默。

### 20.2 做法：读成结构、改字段、整体渲染

`services/ingest/inbox_doc.py`：

```python
@dataclass
class AInboxDoc:
    title: str            # # 原始内容：{title}
    audio_embed: str      # ![[xxx.mp3]]
    transcript: str       # ## 字幕/正文全文
    ocr: str              # ## 画面文字（OCR）
    source: str           # ## 来源
    extra: list[tuple]    # 用户自己加的段，原样保留
```

调用方只需要说"换正文"（`doc.with_transcript(x)`）或"换 OCR"
（`doc.with_ocr(x)`），**互不干扰由类型保证**，不靠每处自己记得保留。

段落标记现在只在 `inbox_doc.py` 里出现一次。

### 20.3 底线：渲染必须逐字节一致

格式变一个空行都会让用户已有的 A 层 md 整体改写一遍（diff 噪音、
可能打断 Obsidian 的块引用）。所以第一条测试拿**真实产物**
（`docs/shots-v70ai/sample-inbox-timeline.md`，批次 3 真机跑出来的）
当基准，断言 `parse → render` 逐字节相同。

`render()` 里两个容易做错的细节：

| 情况 | 错误做法 | 正确做法 |
|---|---|---|
| 文档有 `## 来源` 但内容为空 | 省略整段 → 用户 diff 看到"少了一段" | 保留空段 |
| 文档根本没有 `## 来源` | 硬加一个空标题 | 不加（记 `has_source`） |

### 20.4 真机验证抓到的两个真 bug

**① 截图插进了 OCR 段（`insert_screenshot` / `remove_screenshot`）。**

旧实现：

```python
head, _, tail = body.partition("## 字幕/正文全文")
content, _, source_part = tail.partition("## 来源")
```

`content` 里**带着整个 `## 画面文字（OCR）` 段**（它在正文与来源之间）。
于是 `position=-1`（追加到末尾，最常见的用法）时配图落进 OCR 段里面。

我把旧实现拿出来复现：**5 个落点里有 2 个（-1 和越界）会插错位置**。
单测和真机都只测了"没 OCR 段的文档"，所以一直没发现。

**② `PATCH /api/items/{id}` 改正文会清掉一切（`_sync_inbox_meta`）。**

```python
head = f"# 原始内容：{head_title}\n\n"
body = head + raw_text.strip() + "\n"
```

整个文件只剩「标题行 + 这段正文」—— OCR 段、`## 来源`、用户手写的
`## 我的笔记` 全部消失。这是**第 10 处**手工拼接，我一开始数漏了；
真机脚本里"先 PATCH 再 manual-fill"的顺序把它暴露出来。

### 20.5 顺带加的：原子写入

`core/vault.write_note_atomic`：先写同目录临时文件，再 `os.replace`。

`path.write_text()` 是**先截断再写**，中间任何失败（断电、磁盘满、
杀毒软件锁文件、Obsidian 正在同步）都会留下空文件或半截文件。
而 A 层 md 是"唯一真相源"（`rebuild_items_from_inbox` 靠它重建条目），
空文件的症状极难定位：条目还在、DB 的 `raw_text` 还有内容、
但打开原文是空的，**没有任何报错**。

临时文件必须放**同目录**（不是系统 temp）：跨盘 rename 不是原子操作，
会退化成复制+删除，就失去了意义。

### 20.6 改动清单

| 文件 | 改什么 |
|---|---|
| `services/ingest/inbox_doc.py` | **新增**：`AInboxDoc` / `parse_body` / `audio_embed_for` / `default_frontmatter` |
| `core/vault.py` | **新增** `write_note_atomic` |
| `services/ingest_service.py` | `_write_inbox` / `_update_inbox_body` / `insert_screenshot` / `remove_screenshot` 改走结构层 |
| `api/routes/items.py` | `_sync_inbox_meta` 改走结构层（**修的第二个真 bug**） |
| `workers/pipeline.py` | ASR 收尾 / OCR 补字改走结构层；`_replace_transcript` 薄封装 |

### 20.7 验证

- 单测：`test_v70as_inbox_doc.py`（26 项）+ `test_v70as_screenshot_ocr.py`（13 项）
- **验证了测试不是假绿**：把旧实现拿出来套同样的断言，
  截图的 5 个落点里有 2 个失败 → 测试确实能抓到那个 bug
- 全量：`806 passed, 2 skipped`
- 真机 `tests/_check_v70as_inbox_write.py`（**33/33**，真实 60 秒视频）：
  上传 → 缓存区 md（staged 标记 + 28 行时间轴）→ 晋升 A 层 →
  插配图（断言 `img < ocr` 相对位置）→ PATCH 改正文（OCR/来源保住）→
  manual-fill（同上）→ 重复晋升幂等 → 无 `.tmp` 残留

### 20.8 明确没做的

1. **`promote_inbox` / `rename_inbox` 没改**。它们做的是"搬文件 + 改
   frontmatter + 改文件名"，对正文只做字符串替换（换音频内嵌名），
   不涉及段落结构。硬套结构层反而增加"搬文件失败"的风险面。
2. **`rebuild_items_from_inbox` 没改**。它是只读扫描（从 md 反推条目），
   不改文件。
3. **不做"写前备份"**。原子写已经保证不会出现半截文件；
   再加一层备份会让每次编辑都写两遍（D 盘小文件慢，用户体验差）。

---

## 二十一、批次 6 第 4 步：投递与调度（v70at，2026-11-26，已实施）

### 21.1 开工前的两条账

**13 个 `enqueue` 调用点、30 个 `transition` 调用点**，每个都自己排列
「先改状态还是先入队」。三个真实故障都出在这里：

| 现象 | 根因 |
|---|---|
| 队列满时条目卡在 `queued` 永远不动 | 先 `transition("queued")` 再 `enqueue`，后者抛 `QueueFull` |
| 采集完了任务栏还显示「进行中」 | 先 `enqueue` 再改状态，中间失败 |
| 重试点了没反应，状态却变了 | `transition` 静默返回 False，调用方全忽略返回值 |

### 21.2 真机验证抓到的**最大漏洞**：配额在采集主路径上从未生效

批次 4 给队列加了 `max_pending_items`，并在上传接口做了预检。
但真机验证这次发现：**`/api/collect/submit` 这条主路径完全没查配额**。

原因是 `ingest_service._enqueue` 自己写 SQL：

```python
cur = conn.execute("INSERT INTO jobs(...) VALUES(?,?,'pending',?,?,?)", ...)
```

**完全绕过 `JobQueue.enqueue`**，所以批次 4 的检查在这条路上是死代码。

证据：上限设 2，连提交 3 条 → `accepted=3`。

修法：`_enqueue` 改走 `dispatch()`，于是同时获得「容量 → 状态 → 入队，
失败回滚」这套保证。修完后同一条验证变成 `accepted=2, rejected_full=1`。

另外补了 `_discard_unenqueued_item`：`submit` 的顺序是「先 insert 条目
→ 再 enqueue」，入队失败必须把刚建的条目删掉，否则又留一条没有 job
的僵尸（正是批次 4 在上传接口修过的同一个问题）。

### 21.3 顺序规则收进一处

`services/ingest/dispatch.py`：

```
① 先问容量（ensure_capacity）—— 满了就在**什么都没改**的状态下抛 QueueFull
② 再改状态（transition）
③ 最后入队（enqueue）；失败则把状态兜回调用方给的原值
```

第 ②③ 步之间仍可能失败（数据库锁、外键竞态），所以失败要回滚。
不回滚就是开头那条"卡在排队中"。

`DispatchResult` 带 `depth` / `limit`，让接口能回一个带真实数字的 429
—— 原来是 `QueueFull(0, 0)`，用户看到"还有 0 个素材在上限 0 个"。

### 21.4 `JOB_KINDS` 是个"只定义、不使用、内容是错的"常量

```python
JOB_KINDS = ("extract", "asr", "ai", "embed", "reindex")   # 只有 5 个
```

但 `register_jobs()` 实际注册并投递的有 **8 种** —— `ocr` / `layout` /
`suggest` 全不在里面。而且这个常量**从来没被任何代码读过**，
所以错了几个月也没人发现。

一个"只定义、不使用、内容还是错的"常量比没有更糟：它会让人以为
"不在列表里的类型不存在"。现在内容补全、搬到语义层，并在
`test_v70at_dispatch.py` 里**从源码正则读出 `register(...)` 调用做交叉校验**
—— 以后加类型忘了改常量会直接红。

### 21.5 补上"僵尸任务"这个缺口

`_claim_next` 有一道素材闸门：只要有 job 是 `running`，就**只给同一条
素材派活**。这个设计是对的（避免几条素材的 CPU 推理互相拖慢），
但它有个致命前提：**running 的 job 最终会结束**。

前提不成立时（模型下载卡在网络上、引擎初始化死锁、ffmpeg 被外部锁住），
那条 job 永远 running → **其它所有素材都排不上**。用户看到「第一条
转写中」卡几小时，后面全不动，**零报错**。

新增 `reclaim_stale_running()`：`updated_at` 超过 30 分钟没动的 running
放回 pending，并写一条可读的 `last_error`。调度器空闲时每 ~60 秒查一次。

**这里踩了一个假绿**：第一版 cutoff 写成 `isoformat(sep=" ")`（空格分隔），
而 `now_iso()` 用 `isoformat()`（T 分隔）：

```
"2026-11-26T10:00:00" < "2026-11-26 10:00:00"   →  False
```

于是 `WHERE updated_at < cutoff` **永远一条都不命中**，回收函数
"跑了、返回 0"，看起来完全正常。现在有一条专门断言两种时间戳
**格式一致**（都含 T、长度相同）的用例锁住它。

### 21.6 改动清单

| 文件 | 改什么 |
|---|---|
| `services/ingest/dispatch.py` | **新增**：`dispatch` / `DispatchResult` / `JOB_KINDS` / `QUOTA_KINDS` / `kinds_by_item` |
| `workers/queue.py` | `JOB_KINDS` 改为从语义层导入（不再重复定义）；新增 `STALE_RUNNING_SECONDS` + `reclaim_stale_running()`；调度循环周期调用 |
| `services/ingest_service.py` | `_enqueue` 改走 `dispatch`（**修的配额漏洞**）；`submit` 接住 `QueueFull` 并清理未入队条目 |
| `api/routes/items.py` | 上传 / 补传 / retry 三处改走 `dispatch` |

### 21.7 验证

- 单测 `tests/test_v70at_dispatch.py`（21 项）：
  - **容量满时状态一个字节都不变**（"卡在排队中"那 bug 的直接断言）
  - 入队失败回滚状态；`rollback_to` 优先
  - 状态机拒绝时仍入队（否则任务该跑却没跑）
  - 配额类型 vs 非配额类型（`ocr/layout/suggest/embed` 必须跳过检查）
  - `JOB_KINDS` 与 `register(...)` 交叉校验
  - 僵尸回收：只回收超时的、不误杀干活的、时间戳格式一致
- 全量：`827 passed, 2 skipped`
- 真机 `tests/_check_v70at_dispatch.py`（**11/11**，上限设 2）：
  `accepted=2 / rejected_full=1`、无僵尸条目、队列满时 embed 仍能入队、
  回收方法在真实库上不误杀

### 21.8 测试自身的两处修正

**① `test_secondbrain.py` 的 session 配置要关掉配额。**
那批集成测试里 `test_batch_limit_enforced` 一次提交 120 条，之后队列
一直积压。`submit` 开始受配额约束后，**后面的用例全部拿到空 accepted**
—— 不是功能坏了，是前面那个用例把队列塞满了。显式写
`max_pending_items = 0`，配额行为由专用测试覆盖。

**② `test_retry_ai_failed_still_enqueues_ai` 的断言露出了改动生效的证据。**
它原来断言 `seen == ["ai", "ai"]` 且能过 —— 因为
`ingest_service._enqueue` 直写 SQL，**假 queue 根本拦不到**。
改走 `dispatch` 后，提交产生的 `extract` 立刻"露出来"了。
断言改成"只断言本次 retry 新增的"。

### 21.9 明确没做的

1. **不自动重试失败任务**。`retry_failed()` 存在但要用户点。
   自动重试会让"一直失败的任务"变成无限循环，把日志和配额都占满。
2. **不做跨素材并发**。当前是"一条素材跑完再跑下一条"，这是 CPU 推理的
   正确选择（见 queue.py 顶部注释）。多素材并发要等有 GPU 再说。
3. **僵尸阈值不做成配置项**。30 分钟是"最长素材 × 8 倍余量"推出来的，
   用户没有信息去调它；做成开关只会让人误设。

---

## 二十二、批次 5 实施记录：OCR 触发条件（v70au，2026-11-26，已实施）

### 22.1 计划要求 vs 实际情况

计划书要求「拿一个 PPT 讲解视频跑一遍，日志里能看到触发原因」。
但动手第一件事是**查生产代码和研究文档是否一致** —— 结果发现不一致。

### 22.2 真 bug：`mid_chars` 统计的是行数

研究阶段（`_probe_ocr_content.py`）算的是字符：

```python
mid_chars += sum(len(b[0]) for b in m_lines)   # 字符，正确
mid_lines += len(m_lines)
```

生产代码（`probe_text_density`）写成了：

```python
mid_total += 1                    # 一行 +1
"mid_chars": mid_total / n        # 字段叫 chars，值是行数
```

阈值 `sparse_mid_chars = 60` 按字符标定 → 实际语义变成
「一屏中部要有 60 行文字」。一屏最多约 30 行，**这条判据从上线起
一次都没命中过**。

**为什么一直没发现**：另一个判据 `edge_lines >= 8` 在桌面录屏上是
18~28，光靠它就触发了。症状只出现在「边缘干净、中部字多」的视频上
（全屏 PPT、网页正文截图），恰好是这条判据本来要救的场景。

### 22.3 22 个样本重新校准（原来的 5 个太少）

用 **17 个 PS 教学 + 5 个口播** 重跑，**直接调生产代码**（不再用独立脚本，
避免口径再次分家）：

| 判据 | 教学 min | 教学 max | 口播 min | 口播 max | 分离度 |
|---|---|---|---|---|---|
| `edge_lines` | 18.2 | 28.8 | 0.0 | 1.8 | **完全分离** |
| `mid_lines` | **12.0** | 33.2 | 0.8 | **8.2** | **完全分离** |
| `mid_chars` | 33.0 | 209.5 | 4.0 | **99.2** | **重叠 66.2** |

**结论**：
- 主判据 `edge_lines >= 8` 保留（17/17 命中、0/5 误杀）
- 辅助判据从 `mid_chars >= 60` 换成 **`mid_lines >= 10`**（取 12.0 与 8.2 的中点）
- `mid_chars` **不再参与判定**，只作为日志信息（它会被"一行超长水印"骗）

在 22 个样本上：**教学 17/17 命中，口播 0/5 误杀。**

### 22.4 一个值得说的样本

旧判据在某个口播视频上判「跑」（因为中部有 99.2 字的单行水印），
新判据判「跳过」。看起来旧判据更敏感，但看了实际内容：

```
144s：#include <cstdlib> / using namespace std; / const int debug_mode
216s：VideoTutor / Request API / Bug Report / Create Video Now
```

这是一个**软件演示视频**（展示 AI 生成教学视频的产品），屏幕上确实
有代码和网页界面 —— 它本来就**该跑 OCR**。

所以那个"误杀"其实是判据偏保守，代价很小（这类视频 ASR 有内容，
漏掉屏幕文字不影响主流程）。**这类混合类型视频靠静态阈值分不干净**，
不必为了一个样本把阈值放松到会误判口播的程度。

### 22.5 顺手改的日志

原来判定日志只有一句「跳过：画面文字太少」，用户问"这个视频为什么
没跑 OCR"时看不出差多少。现在三个数字全打：

```
[ocr] 女性素体画法 触发：边缘行数 18.2 ≥ 8（桌面上有标签栏/任务栏）
[ocr] 口播-e3341add 跳过：边缘 0.0 < 8 且中部行数 2.2 < 10（中部 12 字）
```

`_log_ocr_skip` 改名为 `_log_ocr_decision`（触发时也记），旧名保留做别名。
另外删掉了 `_maybe_enqueue_ocr` 里那句重复的「文字太少」——
`_screen_has_text` 已经打出完整原因，再记一句只会让每个视频出现两行
一模一样的结论。

### 22.6 改动清单

| 文件 | 改什么 |
|---|---|
| `services/ocr_service.py` | `mid_chars` 改成真正的字符数；新增 `mid_lines`；`empty` 也带上 `mid_lines`（原来 KeyError） |
| `core/config.py` | 新增 `sparse_mid_lines = 10.0`；`sparse_mid_chars` 降级为"仅日志" |
| `workers/pipeline.py` | 判定改用 `mid_lines`；日志打三个数字；`_log_ocr_skip` → `_log_ocr_decision` |
| `tests/_calibrate_ocr_threshold.py` | **新增**：22 样本批量标定（直接调生产代码） |
| `tests/_probe_ocr_density_v2.py` | **新增**：行/字两种口径交叉校验 |
| `docs/OCR_THRESHOLD_STUDY.md` | §7 记录口径 bug、§8 记录重新校准 |

### 22.7 验证

- 单测 `tests/test_v70au_ocr_density.py`（11 项）：
  - **`mid_chars` 必须是字符数**（30 字 vs 3 行的直接断言）
  - `mid_chars != mid_lines`（两者相等说明抄错了）
  - 边缘/中部边界（0.12 / 0.88）
  - 多帧取平均、空识别不除零、视频不存在时字段齐全
  - **判定必须用 `mid_lines`**（读源码断言，防止退回用字符数）
- 全量：`838 passed, 2 skipped`
- 标定：22 个真实样本，教学 17/17、口播 0/5
- 真机 `tests/_check_v70au_ocr_trigger.py`（5/5，真实教学视频）：
  上传 → ASR → **`jobs` 里出现 `ocr:running`** → 判定真的触发了

### 22.8 明确没做的

1. **不解决"混合类型"分不干净**（软件演示、边讲边操作）。
   静态阈值判不出来，那是结构性问题。真要解决是「让用户手动对单个
   视频触发 OCR」，不是继续调阈值。
2. **不加帧数**。4 帧已经要 6~152 秒，加到 8 帧会让采集慢一倍。
   漏掉"只有某 30 秒有文字"的情况是目前接受的代价。
3. **阈值不做成界面可调**。两个数字需要配「为什么是这个值」才敢改，
   放界面上只会让人乱试。想改就改 config.toml。

---

## 二十三、批次 2 实施记录：普通搜索接向量召回（v70av，2026-11-26，已实施）

### 23.1 为什么之前评估后放弃了，这次为什么又能做

§9 的结论是「价值成立，但有一个阻塞项」。这次用户明确要求走**轻量路径**，
所以先把阻塞项拆开看：

| 环节 | 原来走哪 | 耗时 | 这次用不用 |
|---|---|---|---|
| 提炼检索词 + 3 条改写（本地 9B） | `smart_search_service._extract_terms` | **20~25 秒** | ❌ 不用 |
| 多路召回合并 | `smart_search_service._vector_recall` | 2~3ms | ✅ 复用思路 |
| 特征融合重排 | `rerank.py` | 微秒级 | ✅ 直接用 |
| ONNX 编码（含模型加载） | `embedding_service.encode` | 冷启 640ms / 后续 1ms | ✅ 后台预热 |

**去掉大模型改写这一步，整条路就只剩 10ms 以内。** 这就是"轻量路径"的全部含义。

### 23.2 三个文件的实际改动

| 文件 | 改了什么 | 为什么 |
|---|---|---|
| `services/search_service.py` | 加 `_vector_scores` / `_fuse` / `_vector_only_candidates` / `_allowed_paths` | 双路召回 + 融合 |
| `services/embedding_service.py` | `load_all_vectors` 加快照缓存、加 `search_vector_batch` | 每次搜索都读全表不能接受 |
| `services/rerank.py` | 支持 `vec_sim`、修 bm25 负分 | 量纲 + 一个真 bug |
| `core/config.py` | `[search]` 三个开关 | 能退回去 |

### 23.3 关键决策：取并集，不是"给 BM25 结果重排"

这是最容易做错的一步。只把 BM25 的结果丢进 rerank 也能跑通、
也能"看起来更好"，但**向量召回的全部价值就没了** —— §9.1 实测的两个
纯语义用例，BM25 一条都没命中，重排再准也变不出来。

实测对照（真实库，`min_score=0.5`）：

| 查询 | 纯 BM25 首条 | 融合后首条 |
|---|---|---|
| 餐厅生意不好怎么办 | 这是我的3位 ✗ | **翻台检查**（score 0.34，engine=vector） |
| 效率太低怎么改进 | 这是我的3位 | 这是我的3位 → 翻台检查第 2 |
| 翻台 | 翻台检查 | 翻台检查（不变） |
| 赵长鹏 | 43c0017 | 43c0017（不变） |

`diag` 里能直接看出这次是怎么召回的：

```json
{"lexical_only": 1, "vector_only": 2, "both": 1, "vector_used": true}
```

### 23.4 修掉的真 bug：bm25 是负分

`rerank.py` 里原来有这么一段：

```python
if engine == "keyword" and not (tag_hit or part_hit or t_hit):
    body_hit = max(body_hit, min(1.0, raw / 8))    # raw 是 bm25 → 负的
```

SQLite 的 `bm25()` 返回**负值**（越小越相关）。`raw/8` 于是算出负数，
`body_hit` 变负分把整条候选压下去 —— 现象是「关键词明明命中，
排序却排在纯语义命中的后面」。现在夹到 `[0,1]`。

同源问题还有一处：原来只能从 `score` 反推相似度（`score/10`），
而普通搜索那一路的 score 已经是余弦本身，直接套会把 0.62 算成 0.062。
现在候选里带 `vec_sim`，rerank 有就用真的，没有才猜。

### 23.5 向量快照缓存：失效判据必须三个

```python
(max(rowid), COUNT(*), MAX(updated_at))
```

三个缺一不可，每个对应一种改法：

| 漏哪个 | 会漏掉什么 |
|---|---|
| `max(rowid)` | 删最后一行再插一行，max 不变 |
| `COUNT(*)` | `save_vector` 走 UPSERT，行数不变 |
| `MAX(updated_at)` | 重新生成向量后仍用旧快照 |

`updated_at` 只到秒，同一秒内连改两篇会漏 → `save_vector` 里另外显式
`invalidate_vector_cache()` 兜底。

### 23.6 分页：窗口取 `offset + limit`

第一版只融合"当前页"，结果第 2 页会**重复**第 1 页的语义条目
（向量补位每次都一样）。改成 BM25 侧取回整个窗口、融合后再切片。
实测 `page1 ∩ page2 = ∅`，`total` 稳定。

### 23.7 顺带修掉一个"模型下了但用不上"的 bug

核对用户真实配置时发现：

```
data/models/bge-small-zh/    ← 三个文件齐全（24MB onnx + tokenizer + config）
config.toml: model_dir = ""  ← 空的
```

`start_embedding` 的收尾只调 `get_embedding_service().reset()`，
而 reset 只是"下次重探"，重探读的还是那个空的 `model_dir`。
**下载地址和启用地址不是同一个地方** —— 于是模型下了也永远走 hash 兜底，
表现是「智能检索能用但很笨」「批次 2 的语义召回完全不生效」。

已修：下载完成后把 `_embed_root()/mid` 写进 `ai.embedding.model_dir` 并 reload。
用户机器上也把这一行补上了（`config.toml.bak-v70av-pre` 是备份）。

> **这条值得单独记**：它是"功能假实现"的典型 —— 界面上「嵌入模型」
> 显示已缓存、代码里 reset 也调了、日志没有任何错误，
> 但 `backend` 一直是 `hash`。判断真伪只能看 `backend` 这个字段。

### 23.8 验证

- 单测 `tests/test_v70av_vector_recall.py`（12 项）：
  - `vec_sim` 优先于 `score/10`
  - bm25 负分不产出负的 `rerank_score`
  - 快照缓存命中/版本号三项齐全
  - 白名单与 BM25 口径一致（层级/归档/标签/分区）
  - embedding 不可用 / `vector_recall=False` → 返回空、响应形态不变
  - **向量独有条目必须进结果**（"只重排"这种错法唯一能被抓住的地方）
  - 分页两页不重叠
- 单测 `tests/test_v70av_embedding_enable.py`（3 项）：下载后回写 model_dir
- 全量：**853 passed, 2 skipped**
- 界面实测 `tests/_check_v70av_search_ui.py`（5/5）：
  真实浏览器 → 搜「餐厅生意不好怎么办」→ 结果行带「语义」标记、
  翻台那条排第一、无报错 toast
  截图：`docs/shots-v70av/search-semantic.png`

### 23.9 明确没做的

1. **不接 sqlite-vec**。200 条候选的暴力余弦在毫秒级，向量快照也缓存了。
   真到几万篇再说。
2. **不跨全库重排**。窗口就是 `offset+limit`，翻到很后面时语义补位会变少。
   个人库搜索通常只看前 20 条，这个代价换"毫秒级"是值的。
3. **不自动调 `vector_min_score`**。0.46 是按 bge-small-zh + 5 篇实测定的
   （正例最低 0.498 / 负例最高 0.429 的分离带中点）；
   换 bge-m3 时分布整体偏高（同类正例 0.62 起），要手动上调到 0.55 以上。
   配置项存在就是为了这个。
4. **不改「智能检索」按钮**。它继续走本地大模型那条 20 秒的路，
   和搜索框是两种使用场景，不该合并。

---

## 二十四、批次 2 严格验收（v70av，2026-11-26）

> 用户要求「还是一样，严格要求」。这一轮不是"看一眼效果"，是逐项签字。

### 24.1 门禁全绿（含清掉历史债）

| 检查 | 结果 |
|---|---|
| `ruff check .` | **All checks passed**（此前 24 项历史错误，已全部清零） |
| `mypy app` | no issues found in 116 files |
| `pytest tests -q` | **854 passed, 2 skipped** |
| `eslint src` / `tsc --noEmit` | 0 问题 |
| 结构红线 + mjs + 渲染 | 15 passed |
| 采集链路实例测试 | 14/14 |
| 黑盒矩阵 | 38/38 |
| 错误路径黑盒 | 14/14 |

**清掉的历史债**（24 项，都在 `tests/` 老脚本里，与本批次功能无关，
但门禁跑的是 `ruff check .`，不修就一直红）：

- 8 处文件末尾缺换行、4 处 import 未排序、1 处行尾空格、1 处 Yoda 条件
- 4 处 `pytest.raises(Exception)` → 改成 **具体异常类型**
  （`FrozenInstanceError` / `TOMLDecodeError` / `RuntimeError`）
- 1 处未使用变量、1 处未使用循环变量、1 处 `zip` 缺 `strict`、3 处 `%` 格式化

> `pytest.raises(Exception)` 那 4 处值得单独说：写 `Exception` 时，
> 如果被测代码改成因为**别的原因**抛错（比如属性名拼错），用例照样绿。
> 改成具体类型后，断言才真的在验证"因为不可变而失败"。

### 24.2 阈值 0.50 → 0.46（这轮最重要的发现）

严格验收一开始就抓到一条真问题：

```
「怎么管理下属」→ 首条虽然对，但 diag.vector_used = false
```

首条对是因为 BM25 命中了标签「管理」，**语义根本没参与**。
查实际余弦：

| | 最高余弦 |
|---|---|
| 正例最弱（怎么管理下属 → 团队工资档位） | **0.498** |
| 负例最强（量子色动力学的重整化 → 无关笔记） | **0.429** |

0.50 恰好卡在正例之上（差 0.002）。这就是「阈值卡在正例边缘」的
典型症状：**测试全绿、界面能看，实际漏召回**。

改成 0.46（分离带 0.429~0.498 的中点 0.463）。并加了一条
**标定不变量测试**：

```python
assert NEGATIVE_MAX < SearchConfig().vector_min_score < POSITIVE_MIN
```

它守的不是某个数字，而是"下限必须落在分离带内"这个规则 ——
以后有人凭感觉调到正例区间，这条会立刻红。

### 24.3 严格验收脚本：`tests/_verify_v70av_strict.py`

57 项，7 个维度。**每一条都写成了能失败的形式**，这一点比覆盖面更重要：

| 维度 | 项数 | 判据 |
|---|---|---|
| 环境 | 1 | `backend` 非 hash（否则结论无效，直接退 2） |
| 语义召回 | 10 | 字面零重叠的必须见 `vector_only>=1`；有重叠的看"首条带真实向量分" |
| 阈值标定 | 2 | 最弱正例 0.498 必须被召回、最强负例 0.429 必须被挡 |
| 精确词 | 16 | 8 组词各验"命中"+"首条不是纯语义弱相关" |
| 可见性 | 4 | 标签/分区筛选下，语义相近但不符条件的**不得混入** |
| 分页 | 8 | 查询必须能召回 ≥2 条、第 2 页非空、两两无交集、并集不丢 |
| 边界 | 9 | 空串/空白/单字/符号/超长/不存在词/emoji/英文/换行 全不 500 |
| 回退 | 5 | **真起第二个进程**把 `vector_recall=false` 跑起来验 |
| 性能 | 2 | HTTP 往返 ≤300ms、融合 ≤100ms |

### 24.4 写验收脚本时自己踩的四个坑（都是"假绿"）

1. **配置被提前缓存** → `backend=hash`，脚本自己提示"结论无效"。
   `_check_v67_ui` 间接 import 了 `app.core.config`，配置在那瞬间就按
   **真实** home 建好并缓存。必须把 `os.environ` 设到**所有 app 模块
   import 之前**。
2. **判据写错** → 第一版要求所有语义查询都"向量独有"，但「炒股怎么
   控制风险」同时被 BM25 命中（「风险」字面），`both=1` 是**正确行为**。
   判据改成"首条带真实向量分"。
3. **断言恒真** → `all(...) or not titles`：列表为空时恒真。
   改成"某个具体标题不得出现"。
4. **用例空转** → 分页用 `total=1` 的查询，第 2/3 页是空的，
   "两页无交集"恒真。改成一个能召回 2 条的查询，并**额外断言第 2 页非空**。

> 这四个坑的共性：**断言在"什么都没发生"时也是绿的**。
> 写验收脚本比写功能更容易假绿，因为没有人会去质疑一个通过的用例。

### 24.5 待办

- 阈值 0.46 已在源码、示例配置、用户真实配置三处同步。
- 库规模变大（几百篇以上）后负例最高分会抬升，**需要重标一次**。
  重标方法：跑 `tests/_verify_v70av_strict.py` 第 2 节，它会直接告诉你
  正例最低/负例最高的实际位置。

---

## 二十五、原创区阅读态渲染图片（v70av，2026-11-26，已实施）

### 25.1 用户报的现象

截图：原创稿内容框里显示一行源码

```
1  ![[assets/屏幕截图_2026-11-21_125732.png]]
2
```

图片不出来，只是一行字。

### 25.2 根因不是后端

第一反应是"取图接口坏了"，但先验了一遍：

```
GET /api/upload/file?path=assets/屏幕截图_...png
→ 200 · image/png · 4397 字节 · PNG 魔数正确
```

后端完全正常。**问题在前端不渲染**：

| 环节 | 状态 |
|---|---|
| 文件存盘 `<vault>/assets/xxx.png` | ✅ |
| `/api/upload/file` 能读到 | ✅ |
| `renderMarkdown` 能把 `![[..]]` 转成 `<img>` | ✅（阅读页一直在用） |
| **原创区阅读态走的是 `RawTextBlock`** | ❌ 逐行纯文本 + 行号 |

`RawTextBlock` 是你 2026-11-18 明确要求的「阅读模式含行号且不可编辑」——
转写稿几百行，没有行号没法按行讨论。所以它本身没错，
只是**原创稿这个场景需要的是另一套渲染**。

### 25.3 修法：加开关，只给原创区

`ContentEditor` 加 `renderImages`（默认 **false**）：

```vue
<!-- 阅读态 A：渲染 Markdown（含 ![[图片]]）—— 仅原创区 -->
<div v-if="!editing && renderImages" class="ce-md" :style="{ maxHeight }">
  <div class="ce-md-body" v-html="renderedHtml"></div>
</div>
<!-- 阅读态 B：带行号的只读框（审阅区/加工区保持原样） -->
<RawTextBlock v-else-if="!editing" ... />
```

只有 `OriginalView.vue` 打开它。审阅区、加工区两处 `ContentEditor`
**一个字符都没动** —— 那里是转写稿，行号比图片重要。

`v-html` 的安全性由 `renderMarkdown` 保证（先 `escapeHtml` 再套标签，
链接白名单只放行 http(s)/mailto/站内路径），该约定写在
`utils/markdown.js` 的文件头，并有单测守着。

### 25.4 三个连带修正

1. **模式提示跟着变**：`阅读模式 · 带行号 · 不可编辑` 在原创区已不成立，
   改成 `阅读模式 · 渲染图片 · 不可编辑`。不改就是误导。
2. **隐藏「详情」按钮**：`FullTextModal` 是按行号渲染的纯文本，
   在渲染模式下点它等于"看图又变回源码"，自相矛盾。
   内容框本身可滚动、图片直接可见，全屏看源码没有价值。
3. **图片样式**：`max-width: 100%` + `height: auto`，窄图不放大（避免糊）。

### 25.5 验证：三层 + 反向

| 层 | 判据 | 结果 |
|---|---|---|
| 后端 | 200 + `image/png` + PNG 魔数 | ✅ |
| DOM | `.ce-md-body img` 存在 **且 `naturalWidth > 0`** | ✅ 160px |
| 视觉 | 截图里红色方块真的画出来 | ✅ `docs/shots-v70av/orig-area-image.png` |
| 反向 | 采集区没有启用渲染分支（仍有行号） | ✅ |

> **`naturalWidth > 0` 这一条不能省**。只断言"img 标签存在"会假绿 ——
> 标签在但 `src` 404 时，DOM 里照样有一个 `<img>`。

脚本：`tests/_check_v70av_orig_image.py`（13/13），
单测：`tests/test_v70av_orig_image.py`（5 项）。

### 25.6 写验证脚本时踩的三个假绿

1. **验错页面**：第一版去 `/note/xxx`（阅读页）验图片 —— 那是 `NoteView`
   自己的渲染，改的 `ContentEditor` 根本没被测到。
2. **`execCommand` 注入假成功**：返回 `true`，稿子还是 0 字（Vditor 不认）。
3. **改 `contenteditable.textContent` 也不行**：派发了 input 事件，
   但进不了 Vditor 内部状态。
   Vditor 实例**没有挂在 DOM 上**（实测 `.vditor` 的 `ownKeys` 为空），
   拿不到 `setValue`。

最终用 **localStorage 草稿**（`sb:orig-draft`）做前置条件 + 刷新页面，
走的是产品本来就有的"恢复未保存草稿"路径 —— 前置条件真实，
验的仍然是"阅读态怎么渲染"。

### 25.7 顺带发现（未修，记录）

`MyNotesPanel` 的列表项 `.mn-row` **没有点击事件**，只能点 ✕ 删除。
用户的创作稿在侧栏里点不开 —— 这是个易用性缺陷，但不在本次范围内，
且改动会涉及"点了之后原创区该不该覆盖当前草稿"的产品决策，先记着。

---

## 二十六、转写中的标题 + 提示一致性（v70ax，2026-11-27，已实施）

用户报两条：

1. 截图里三个同时转写的条目：「只有第一个转写的有文件名」
2. 「系统提示和软件内提示不同步/有时差/有功能上的重合」

### 26.1 第一条：真相比"只有第一个有名字"更糟

截图上是 `转写中 aeca` / `转写中 0219` / `转写中 cf94`。
**三个都只显示了 4 位哈希** —— 不是"只有第一个有名字"，
而是"三个都没名字、只有一串对不上任何东西的十六进制"。

根因在 `title_hint` 第 4 步兜底：

```python
tail = name.replace(".", "")[-4:]      # 旧写法
return f"（转写中 {tail}）"
```

转写中这一刻：
- `title` 是内容哈希（平台导出的文件名就是哈希）
- 正文还是占位 `（等待本地视频转写）`
- 但 **`source_name` 和 `audio_ms` 本来都有值，却没被用上**

改成按**信息量**挑区分符：

| 优先级 | 用什么 | 例子 |
|---|---|---|
| ① | 可读的原始文件名 | `录屏2026-11-27` |
| ② | 时长 | `（转写中 12:34）` |
| ③ | 哈希**前** 8 位 | `（转写中 3de65a1a）` |

为什么是**前** 8 位而不是后 4 位：用户在资源管理器里看到的是
`3de65a1abd71...mp4`，前 8 位能对上；后 4 位对不上任何他看得见的东西。
8 位也够区分 —— 内容哈希前 8 位撞车在实际库里几乎不可能。

实测（三条真实条目）：

```
before:  （转写中 aeca）（转写中 0219）（转写中 cf94）
after :  （转写中 12:34）（转写中 0:59）（转写中 2:06）
```

### 26.2 顺带修掉两个「标题变差」的真 bug

1. **过短文件名盖住正文首句**：`source_name = "x.mp4"` 时
   标题变成 `x`，比正文首句还没信息量。现在要求去扩展名后 ≥4 字符。
2. **截断的哈希判不出来**：`3de65a1a...` 里的 `...` 被当扩展名剥掉，
   `3de…` 这种短的判不出哈希 → 展示层把一个省略号哈希当成
   "用户起的好名字"原样返回。

### 26.3 第二条：两类不同步叠在一起

| 问题 | 表现 | 根因 |
|---|---|---|
| **漏发** | 软件里提示了，右下角没有 | `_notify_done` **定义了但从未调用** |
| **重复** | 两边同时跳 | 失败/ASR 完成两处不判"人在不在看" |

对齐规则（用户选择"只在后台时发"）：

> **人在看软件 → 只发软件内 toast；窗口在后台 → 才发系统通知。**

实现：
- 后端 `notifier.user_is_watching()` + `mark_attention()`
- 前端 `useAttention` 每 15 秒（+ `visibilitychange` 立刻）上报
  `POST /api/system/attention`
- 后端 45 秒收不到心跳就判"不在看"（连丢两次才过期）

**为什么用前端心跳而不是后端猜窗口焦点**：webview 的焦点状态在后端
拿不到（`GetForegroundWindow` 只能拿到别的程序的句柄）。而
`document.visibilityState` 在前端是准确的 —— 切标签、最小化立刻变 hidden。

**为什么必须有过期**：用户直接关掉窗口后，`_last_attention` 会永远停在
"可见"，之后所有系统通知都被静默吞掉 —— 那比不实现还糟。

`force=True` 只给 AI 主链降级用：它常发生在用户正在别的页面操作时，
而那条 toast 弹在角落很容易被忽略，却直接影响后续所有总结质量。

### 26.4 一个列名陷阱（我踩了，两条老用例立刻红）

给 `list_pending` 加时长字段时，我把**输出字段名** `duration_ms`
直接写进了 SELECT：

```
sqlite3.OperationalError: no such column: duration_ms
```

数据库里叫 **`audio_ms`**，`workbench_service.status()` 组装输出时
才把它改名成 `duration_ms`。三处调用点都要用 `audio_ms`。

> 教训：加字段前先 `PRAGMA table_info(items)` 看一眼，别信输出字段名。

### 26.5 验证

- 单测 `tests/test_v70ax_hint_notify.py`（16 项）：
  - 时长格式化（含 >1 小时的 `1:35:00`）
  - 三条转写中条目**互不相同**
  - 短文件名不让位、截断哈希能识别、可读标题不改
  - `notify()` 在看时不发 / `force` 绕过 / 心跳过期
  - `_notify_done` 真的被调用（这条守的是"只定义不调用"那个 bug）
  - `list_pending` 用 `audio_ms` 列
- 换脚本 `_check_v70ax_hint_notify.py`（13/13）、`_check_v70ax_hint_ui.py`（6/6）
- 全量 **873 passed, 2 skipped**（中途一度因 `duration_ms` 列名红 2 条）
- 界面实测截图：`docs/shots-v70av/pending-titles.png`

### 26.6 写界面实测时踩的假绿

第一版把状态钉成 `extracting` **再启动服务** —— worker 一启动就把
不存在的文件判成 `extract_failed`，界面显示「采集失败」，验的不是
"转写中"那一刻。改成**服务起来之后再改状态**，并接受两种措辞
（worker 可能在轮询间隙改判）——关键判据是"区分符是时长而不是哈希"。

---

## 二十七、vault 配置被清空事故 + 工具栏顺序（v70ay，2026-11-27）

### 27.1 用户报的现象，以及它为什么"逻辑上不可能"

截图：`1 待审阅` / `3 未归类`，审阅区写「还没有待审阅的素材」，
但下方原文框有 1436 字。

这三者**逻辑互斥**：

```
current = files.find(...) || files[0] || null
files   = items
```

`items` 空 → `current` 必空 → 原文框必空。但原文有 1436 字，
说明 `current` 有值，那 `items` 就不该空。

### 27.2 排查过程（三次都"验不出来"，说明方向错了）

| 尝试 | 结果 |
|---|---|
| 查库 | 4 条都在、都有 `inbox_path`、文件也都存在 |
| 打接口 | `review-queue` 返回 4 条 |
| 隔离库跑界面 | 4 个胶囊正常显示 |
| 真实库跑界面 | 4 个胶囊正常显示 |
| 高频采样 100 次（400ms） | 接口与 DOM 始终一致，空态一次没出现 |

**全都正常** —— 但用户现场就是空的。这说明问题不在代码逻辑，
而在**运行环境**。

### 27.3 真凶：`config.toml` 里 `[vault] path = ""`

翻日志看到 vault 路径变化：

```
11:20:07  vault=D:/.../ChaoNaoKu            ← 正常
11:22:24  vault=D:/.../SecondBrain/vault    ← 空了
```

再看配置：`path = ""`。

**根因链**：

```python
vault_path = Path(_get(toml_data, "vault.path", str(_default_vault_dir())))
```

1. `_get` 见**键存在**就返回它的值 —— 值是空串，于是返回 `""`（不给默认）
2. `Path("")` → `.`（当前目录）
3. `.is_absolute()` 为 False → `(PROJECT_ROOT / ".").resolve()` = `PROJECT_ROOT`
4. **程序把自己的安装目录当成了用户的库**

用户的 6 篇笔记一直在 `ChaoNaoKu` 里，一篇没丢 —— 是"视图指错了地方"，
不是"数据没了"。但这个观感上和丢库没区别。

### 27.4 修法：三道防线

**① 空值走回退，不用 `_get` 的 fallback**

```python
vault_raw = str(_get(toml_data, "vault.path", "") or "").strip()
vault_path = (
    Path(vault_raw).expanduser() if vault_raw else _last_known_vault_or_default()
)
```

**② 记住上次有效的 vault**（`~/.secondbrain/last-vault.txt`）
配置被清空时回退到它，而不是空目录。回退顺序：
上次有效 → `data/vault` → 用户目录默认。

**③ `set_runtime(vault_path=...)` 拒绝无效值**
要求**绝对路径 + 目录真实存在**，否则保持原值并记 warning。
vault 是数据根，指错等于让用户以为库丢了，代价太大。

### 27.5 测试（9 项，都验过"能失败"）

`tests/test_v70ay_vault_guard.py`：

- 空配置 + `data/vault` 不存在 → **不能**落进代码树
- 有 `last-vault.txt` → 回退到它
- 没有 → 回退到用户目录
- `set_runtime` 拒绝：空 / 相对路径 / 不存在的目录
- `set_runtime` 接受合法路径（别把功能一起禁了）
- 真实 vault 里有笔记（守"数据没丢"）

**其中 3 条我一开始写成了恒真**：

```
assert vault != BACKEND_DIR.parent.resolve()
```

回滚到事故版本后它**照样绿** —— 因为测试里 mock 掉了
`_default_vault_dir`，永远不等于那个具体目录。
改成"vault 不能是任何代码目录的子路径"后才有判别力：

```python
assert not vault.is_relative_to(code_root)
```

回滚验证：事故版下 2 条红，修好后全绿。

> 又一次印证那条经验：**断言在"什么都没发生"时也是绿的**。
> 写完必须故意破坏一次看它会不会红。

### 27.6 第二条：多选/全选挪到重命名左边

用户：「多选/全选改为靠在重命名左边」。

`ReviewToolbar.vue` 里多选/全选从 `rv-ops-left` 挪到 `rv-ops-right`、
放在 `<slot name="right" />` **之前** —— 而调用方的右段插槽里
第一项就是「重命名」。

改后顺序（截图确认）：

```
排版模板  应用排版          …      多选  重命名  审阅通过（A 层）
└──── 左段（调用方插） ────┘      └──── 右段 ────┘
```

两处（采集区审阅 / 加工区核准）共用同一组件，一起变了 ——
这正是当初抽这个组件的目的。

### 27.7 交付验证

**用真实库 + 部署产物**（不是隔离库）：

| 项 | 结果 |
|---|---|
| vault 指向 `ChaoNaoKu` | ✅ |
| vault 没落在安装目录 | ✅ |
| review-queue 4 条、界面 4 个胶囊 | ✅ |
| 空态消失 | ✅ |
| 多选在右段、靠重命名左边 | ✅ |
| 左段不再有多选 | ✅ |

全量 **884 passed, 2 skipped**。

### 27.8 待查

`config.toml` 的 `[vault] path` 到底是谁写空的，**没查到**。
现有代码里没有任何 `set_toml_value(..., "vault", "path", ...)` 调用 ——
说明是"整份配置被重写"而不是"单键被改"。
最可能是某次测试脚本在 `SECOND_BRAIN_CONFIG` 未设的情况下
走了 `active_config_path()`，把真实配置当成了自己的目标。

防线③（拒绝无效值）能挡住"写空"，但挡不住"整份覆盖"。
建议后续给 `active_config_path()` 加断言：测试进程里如果指向真实
home，直接抛错。

### 27.9 根治：在写入口拦，而不是在读入口拦

事故的根因是"某次测试把真实配置当成了自己的目标"。我先试过在
`active_config_path()`（读路径）里抛错，结果**22 个用例 + 44 个 error
立刻红** —— 证明这些用例本来真的会碰真实配置。

但那是个错的拦截点：`active_config_path()` 是纯读函数，很多用例
只读一下就触发。拦那里会逼着人去放宽护栏。**危险的是写。**

所以改在 `set_toml_value`（唯一的单键写入口）拦：

```python
if os.environ.get("PYTEST_CURRENT_TEST") and _is_deployed_config(path):
    raise RuntimeError(...)
```

`_is_deployed_config()` 的判定（宁可误判为"是"）：
- 临时目录下 → 不是
- 源码树里 → 不是
- 其余（部署目录/用户目录）→ **是**

误判成"真实"只会让某个测试红一次；反过来会静默改掉用户数据。
两者代价差太多，所以口径故意偏严。

**加完立刻全绿**（889 passed），说明既没漏拦也没误伤。

### 27.10 顺带修掉一个我自己造的污染

调试期间我把**源码树路径**写进了 `~/.secondbrain/last-vault.txt`，
于是后续所有"配置为空"的回退都落到了代码目录 —— 正好复刻了事故现象。
测试立刻红了一条（`test_empty_vault_path_never_lands_in_code_tree`）。

修法：
- `_remember_vault_path` 拒绝记源码树/临时目录/不存在的目录
- `_last_known_vault_or_default` 读到污染值时**不信任**，走默认
- 清掉被污染的文件

> 这条很值得记：**我加的"记忆"机制本身成了新的污染源**。
> 任何"记住上次状态"的设计，都要防住"上次那个状态是错的"。

---

## 二十八、三个问题的真凶：配置一直没读到（v70az，2026-11-27）

用户报三条，查下来**前两条同一个根因**：

1. 系统弹窗在软件中也弹
2. B 站字幕「怎么都是转写」
3. 审阅区「4 篇」与任务栏「9 待审阅」上下对不上

### 28.1 真凶：程序读的是 `~/.secondbrain/`，不是 `SecondBrain/config/`

启动日志只有 `vault:` 一行，**不写配置来源**。我加了日志之后立刻看到：

```
config:  D:/.../SecondBrain/config/config.toml（存在=True）   ← 现在
secrets: D:/.../SecondBrain/config/secrets.json（存在=True）
```

修之前实际读的是：

| | 程序实际用的 | 用户配的 |
|---|---|---|
| config | `~/.secondbrain/config.toml`（`vault path = ""`） | `SecondBrain/config/config.toml` |
| secrets | `~/.secondbrain/secrets.json`（**1 个键**：web_token） | `SecondBrain/config/secrets.json`（**7 个键**） |

后果（全部**静默**，不报错）：

| 现象 | 原因 |
|---|---|
| 库是空的 | `vault path` 读不到 → 走回退 |
| B 站字幕永远取不到 | `bilibili_cookie` 读不到 → 匿名请求恒定空字幕 |
| AI 用不了 | `ark_api_key` 读不到 |
| 系统通知前台也弹 | 心跳没跑（另有 bug，见 28.3） |

### 28.2 我在这上面绕错的一圈（值得记）

我以为打包后 `PROJECT_ROOT` 指向 `_internal/`，于是写了
`_deploy_root() = PROJECT_ROOT.parent` —— **错了**。

`_detect_project_root()` 在 frozen 时返回的本来就是
`Path(sys.executable).parent`（exe 同级）。再 `.parent` 就指到了
`Systems666/`，配置更找不到。

现在 `_deploy_root()` 直接返回 `PROJECT_ROOT`，并留注释说明这个坑。
`test_v70az_config_paths.py` 里两条测试一起守：
`_deploy_root() == PROJECT_ROOT` 且 `_detect_project_root()` frozen 时是 exe 目录。

> 教训：**"我以为它指向哪"必须用一行 print 验证**，不能靠推断。
> 这次绕错让多花了一整轮打包部署。

### 28.3 心跳的 real bug：生命周期钩子注册在 onMounted 里

`startAttentionHeartbeat()` 内部用 `onMounted` / `onBeforeUnmount` 注册，
但调用点在 App.vue 的 `onMounted` 里 —— **组件已挂载后再注册钩子不会执行**。

证据：日志里 `POST /api/system/attention` **只有 4 条**（01:02 那次的），
之后一片空白。后端因此永远认为"用户不在看"→ 通知照发。

修：把 `stopAttention = startAttentionHeartbeat()` 挪到 setup 顶层。

验证：20 秒内上报次数从 6 涨到 10（心跳间隔 15 秒）→ 确实在跑了。

**顺带加了可观测性**：上报失败打 `console.warn`（原来完全静默）。
这个心跳静默失败的后果就是"前台也弹通知"，而它此前不报错也不打日志。

### 28.4 B 站字幕模块：完整实现，之前是配置问题

用修好的 Cookie 实测：

| BV | has_subtitle | 字幕 |
|---|---|---|
| BV15dVW6FEZq | **True** | **2853 字** |
| BV1Sbx46tEJH | False | 该视频本身没字幕 → 走转写 |
| BV1WViiYqEAQ | False | 同上 |

所以模块没问题。用户看到的"全是转写"是因为 Cookie 没读到。

### 28.5 顺带修的三处

**① `_subtitle_source_hint` 读错 Cookie 位置**
我第一版写 `getattr(cfg.collect, "bilibili_cookie", "")` —— config.toml
里根本没这个键（Cookie 在 `secrets.json`），于是**明明配了 Cookie 也被告知
"未配置"**，提示完全反了。改用 `_read_cookie("bilibili")`。

**② 转写完成时"为什么没走字幕"的说明会丢**
走 ASR 时 A 层正文一开始写空、字幕只暂存 `items.raw_text`，
转写完成后 `raw_text` 被纯转写文本覆盖 → 适配器写的那句说明消失。
现在 `_subtitle_source_hint` 在正文顶部重新生成（只对 B 站、只在没配
Cookie 时说，别的平台本来就只走转写，加了是噪声）。

**③ 设置页「优先读字幕」的提示缺前提**
原文案「平台字幕可用时直接用，最快」——用户以为选了就能读字幕。改成
「B 站需先在「登录态」里配 Cookie（匿名拿不到字幕）」。

### 28.6 第三个问题：上下对不上

截图里「4 篇」vs「9 待审阅」。用真实库实测：

```
review-queue=9  stats.review=9  界面胶囊=9  徽标="9 篇"
```

**三处完全一致** —— 那张截图是 v70ay 之前的旧版本（多选/全选还在左边
就是证据）。不是代码问题。

### 28.7 交付验证（真实库 + 部署产物）

| 项 | 结果 |
|---|---|
| bilibili cookie | configured=**True** chars=**472**（原 False/0） |
| douyin cookie | configured=**True** chars=**1224**（原 False/0） |
| kuaishou cookie | configured=**True** chars=**539**（原 False/0） |
| 启动日志 | `config: ...config.toml（存在=True）secrets: ...（存在=True）` |
| review-queue vs stats.review | **9 = 9** |
| 心跳 | 20 秒内 6 → 10 次 |
| B 站字幕实测 | BV15dVW6FEZq → 2853 字 |

全量 **895 passed, 2 skipped**。

### 28.8 这次排查的元教训

**三个问题、两个根因、一个共同点：程序不知道自己在用哪份配置。**

症状分散（库空 / 字幕没 / 通知弹 / 数字对不上），看起来是四个独立 bug，
实际全指向"配置来源"。而**启动日志不写这件事**，让每次排查都要从零猜。

现在启动就把 config/secrets 的路径和存在性打出来。这一行的价值
远大于它占的那点日志空间。

---

## 二十九、字数两处不一致 + 保留音频按输入禁用（v70bb，2026-11-27）

用户两个问题：

1. 截图：「待审阅 · 未入 A 层 **2911 字**」/ 「原文 **473 字**」——问字幕取到了但内容为空，怎么还有这么多字数，而且比原文多得多
2. 「当粘贴的是链接，是否无法保留音频，如是则禁用【保留音频】」

### 29.1 那两个数字属于**不同条目**

2911 是 id=3「怎么做，才能立刻掌控自己的时间？」的 `raw_length`；
473 是 id=4/id=6 的正文长度。

**两条独立的异步链路**：

| 位置 | 取值 | 来源 |
|---|---|---|
| 元信息「2911 字」 | `current.raw_length` | 列表接口（3 秒轮询） |
| 原文框「473 字」 | `ContentEditor` 自算 | `/items/{id}/content` |

只要有一次"列表已切到新条目、详情还是旧的"，两个数字就会属于不同条目。

实测（v70ba 版本，慢点 + 快点各一轮）：**0 次串条** —— 说明用户看到的是
更早版本的残留。但**这个设计本身就脆弱**，两条链路天生容易分叉。

**修法**：元信息改用 `shownCharCount` —— 有正文时取 `detailBody` 的长度，
与原文框**同一个字符串**；没有正文时回退 `raw_length`。

改名"同源"之后实测 5 条全部 **差=0**（原来差最大到 2438）。

> 取舍：`detailBody` 比 `raw_text` 多几十字（md 的标题行、`## 字幕/正文全文`
> 结构行），所以数字会比列表里略大。**同源一致**比"与数据库字段严格相等"更重要 ——
> 用户看的是"这两个数字对不对得上"。

### 29.2 「保留音频」确实有明确的不适用场景

后端 `should_transcribe()`：

```python
if collect_audio and media_available:   # 有媒体直链才走
    return True
```

| 输入 | 有音频可归档 |
|---|---|
| 本地文件 | ✅ |
| B站/抖音/快手/小红书链接 | ✅（能拿直链） |
| **纯文章链接**（公众号/知乎/普通网页） | ❌ |

第三类勾了也什么都不会发生。用户说得对 —— 那就该禁用。

实现：`audioUsable` 按输入判断（有本地待上传文件，或链接里含视频站域名），
绑定到 `:disabled`，禁用时 `opacity: 0.45` + `cursor: not-allowed`，
`title` 说明原因。

**默认不预判**：输入框为空时保持可点 —— 用户还没输入就置灰会显得"功能坏了"。

### 29.3 顺带发现并修了「空字幕被当成有效字幕」

用户第一句「字幕取到了但内容为空」其实是**另一个更严重的问题**：

B 站对**没有口播**的视频（纯音乐/纯画面）也会给一份 AI 字幕，内容是
重复的 `♪ 音乐 ♪`。而程序只要非空就当有效 → 不走 ASR → 正文等于空的。

实测三条不同视频的正文**完全一样**：

```
UP主：达尔文散人
简介：大道至简，悟者大成。
♪ 音乐 ♪   × 13
```

去噪后有效字节只剩 77~131 —— 用户看到"三条一模一样"以为是界面串条，
其实是**内容真的都是音乐符号**。

修法：`_subtitle_is_noise()` 去掉音乐符号/填充词/标点后，
有效字符 < 30 视为没字幕，返回空串交给 ASR。

> 宁可多转写一次，也不要给用户一份"音乐符号合集"。

### 29.4 验证

- 单测 `test_v70bb_audio_disable.py`（8 项）：后端 `should_transcribe` 各分支、
  前端域名清单覆盖、`:disabled` 真的绑上
- 单测 `test_v70ba_subtitle_noise.py`（7 项）：纯音乐/正常口播/填充词/混合内容
- 换脚本 `_verify_v70bb.py`（6/6）：真实库 5 条**差=0**；纯文章禁用、
  B站/抖音可点、清空不预判

全量 **916 passed, 2 skipped**。
