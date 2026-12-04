# SecondBrain 改造清单（分批实施）

> 生成时间：2026-11-25 23:30
> 依据：**逐项读源码核实过**，不含推断。每条都带文件路径与行号，可直接开工。
> 分批原则：**每批可独立验证、可独立回滚**；一批改完跑门禁再动下一批。

---

## 零、先纠正我上一轮说错的三处

这三条必须先讲，否则按错的规划去改会白费功夫。

| 我上一轮说的 | 实际情况（已核实） |
|---|---|
| 「`unicode61` 对中文是错的，你的 bigram 是绕过」 | **错**。你的架构是「`fts_payload()` 用 jieba+bigram 预切分 → 空格连接 → `unicode61` 按空格切」，**完全正确**。实测「这是」命中 11 条。 |
| 「建议换 `trigram` 分词器」 | **撤回**。实测 trigram 下「翻台」「神经」2 字查询全部 0 条（trigram 需 ≥3 字符）。中文 2 字词是主流，不能用。 |
| 「你有 `rerank_service` 可用于融合」 | **不存在这个文件**。实际是 `app/services/rerank.py`（221 行），已被 `smart_search_service` 调用。 |

**另外**：混合检索并非完全缺失 —— `smart_search_service` 已经做了「多词改写召回 + 向量 + rerank 融合」。缺的是**普通 `search()` 只走 BM25**，两条路没打通。详见批次 2。

---

## 一、现状核实表

改之前先确认要改的东西真的长这样。

| 模块 | 实测状态 | 证据 |
|---|---|---|
| FTS 分词 | 预切分 + unicode61，**正确** | `core/tokenizer.py:59-115`、`fts_payload()` |
| 单字中文过滤 | 已修（v70ad） | `tokenizer.py:_is_single_cjk` |
| **单字数字未过滤** | **真 bug**：`我的3位` → `"3"* OR "我的"*` | 实测，见批次 1 |
| 普通搜索 | **只用 BM25**，无向量 | `search_service.py:110` 仅 `bm25(notes_fts,...)` |
| 智能搜索 | 多路召回 + `rerank.py` 融合，**已可用** | `smart_search_service.py:486-490` |
| 向量检索 | `load_all_vectors()` **全量载入内存** | `embedding_service.py:348-356` |
| 转写时间戳 | **有落盘**（JSON），但**没进 md 正文** | `media_service.py:502`；md 里只有纯文本 |
| 分块 chunk | **无此概念** | 全库 grep 无业务用途命中 |
| 队列配额 | **无上限、无排队位置** | `queue.py:53-57` 只有 `pool_workers=2/asr_workers=1` |
| OCR 触发 | `auto_trigger="asr_empty"` **仅在 ASR 全空时** | `config.py:396` |
| `ingest_service.py` | **1522 行**（第二大 865 行的 1.76 倍） | `wc -l` |
| 前端超红线 | 4 个文件 >500 行，9 个接近 | 见批次 7 |
| `capabilities` 接口 | **不存在** | grep 无 `app/api/routes` 命中 |
| 全库导出 | **不存在**，只有单条导出 | `items.py:168` 仅 `/{item_id}/export` |
| 软删除 | 表有 `archived` 字段但**未用于删除** | `db.py:74` |
| B站字幕 | 有完整分级（字幕→yt-dlp→ASR） | `adapters/bilibili.py:110-160` |

---

## 二、批次划分总览

| 批次 | 主题 | 优先级 | 改动量 | 风险 | 状态 |
|---|---|---|---|---|---|
| **1** | 搜索查询构造（数字污染 + AND 优先降级） | P0 | 小 | 低 | ✅ 已上线 |
| **2** | 普通搜索接入向量 + RRF 融合 | P0 | 中 | 中 | ⏸ 已实测，暂缓（见 CHANGELOG §9） |
| **3** | 转写时间轴进 md 正文 | P0 | 中 | 低 | ✅ 已上线（见 CHANGELOG §10） |
| **4** | 队列配额 + 排队位置可见 | P1 | 中 | 低 | ✅ 已上线（见 CHANGELOG §11） |
| **5** | OCR 触发条件放宽 | P1 | 小 | 低 | ✅ 已上线（§22，22 样本校准） |
| **6** | 拆 `ingest_service.py` | P1 | 大 | **高** | ✅ 四步全部完成（§16/§17/§20/§21） |
| **7** | 前端孪生组件抽公共 | P2 | 中 | 低 | ✅ 已上线（§15） |
| **8** | `capabilities` 接口 + 失败原因绑定 | P2 | 中 | 低 | ✅ 已上线（8.1 §12 / 8.2 §13） |
| **9** | 软删除宽限期 | P3 | 中 | 中 | ✅ 已上线（§14，改用回收站方案） |

建议顺序：**1 → 3 → 5 → 2 → 4 → 8 → 7 → 6 → 9**

先做「小改动、立竿见影」的（1/3/5），再碰检索融合（2），最后才动大重构（6）。

---

## 批次 1：搜索查询构造

### 1.1 单字数字/英文未过滤（真 bug）

**现象**（实测输出）：

```
查询「我的3位」
tokens: ['我', '的', '3', '位', '我的']
MATCH : "3"* OR "我的"*
```

单字中文「我」「的」「位」被过滤了，但**单字数字「3」漏了**。`"3"*` 做前缀匹配会命中所有含 3 的文档——和当初「的」污染是同一个 bug，只是换了字符类别。

**改哪里**：`backend/app/core/tokenizer.py` 的 `_is_single_cjk()`

```python
# 现在
def _is_single_cjk(tok: str) -> bool:
    return len(tok) == 1 and bool(_CJK_RE.match(tok))

# 改成：单字（中文 or 数字 or 单个字母）都不单独参与 OR
_NOISE_SINGLE = re.compile(r"^[\u4e00-\u9fff\u3400-\u4dbf0-9a-zA-Z]$")

def _is_noise_token(tok: str) -> bool:
    """单字噪声 token：单个中文/数字/字母。

    单字做前缀匹配几乎等于全库匹配 —— 「的」会中所有含「的」的文档，
    「3」会中所有含 3 的文档。两者是同一个 bug 的不同表现。
    """
    return bool(_NOISE_SINGLE.match(tok))
```

同时保留「用户只输入一个字时必须保留」的兜底逻辑（`build_match_query` 里已有 `if effective: tokens = effective`）。

**注意边界**：`zzz`、`qqq` 这类 3 字母词**不能过滤**（是用户真实意图）。只过滤长度 == 1 的。

### 1.2 AND 优先、不足才降级 OR

**依据**：对比脚本实测（见 `backend/tests/_compare_tokenizers.py`）

| 查询 | OR（现状） | AND（候选） |
|---|---|---|
| 老板翻台 | 3 条（含无关的「这是我的3位」） | **1 条（精准）** |
| zzz不存在的词qqq | 1 条（噪声） | **0 条** |
| 我的3位 | 2 条 | **0 条** ← 需降级兜底 |

**改哪里**：`tokenizer.py` 新增一个返回「双表达式」的构造器，**不改 `build_match_query` 签名**（避免影响 20 处调用）。

```python
@dataclass(frozen=True)
class MatchPlan:
    """两级 MATCH 表达式：先 strict(AND)，结果不足再 loose(OR)。"""
    strict: str   # "tok1"* AND "tok2"*
    loose: str    # "tok1"* OR "tok2"*
```

**调用侧**：`search_service.search()` 里

```python
plan = build_match_plan(q)
rows = _run(plan.strict)
degraded = False
if len(rows) < 3 and plan.loose != plan.strict:
    rows = _run(plan.loose)
    degraded = True      # 回给前端，让用户知道这次是放宽过的
```

**验收**：
- 「老板翻台」→ 1 条，不含「这是我的3位」
- 「我的3位」→ 仍有结果（走降级 OR）
- 「zzz不存在的词qqq」→ 0 条
- 现有 551 项 pytest 全过

**风险**：AND 会让部分「记得模糊」的查询变 0 条 —— 靠降级兜底。

> ⚠️ **实施时用真实库纠正了阈值**：原估 3 是错的。
> 实测「这是我」AND 命中 1 条精准、OR 命中 3 条含无关；
> 「老板翻台」AND 1 条、OR 2 条。阈值 3 会把精准结果降级成噪声，
> 恰好抵消本改动。**最终定为 1**（只在 AND 完全没命中时才降级）。

---

## 批次 2：普通搜索接入向量 + RRF 融合

> **✅ 已实施（2026-11-26，v70av）**：走的是「轻量路径」—— 不复用
> `smart_search_service` 的 LLM 改写（20~25s），只用它的
> `search_vector` 思路 + `rerank.py`。详见 `CHANGELOG_PLAN.md` §23。
> 与下面原计划的四处差异：
> 1. **不用 RRF**，直接用已有的 `rerank.py`（下面的决策是对的，照做了）；
> 2. 向量分**取并集**而不是只重排 —— 只重排等于向量不参与召回，价值全丢；
> 3. 新增 `search_vector_batch()`：普通搜索已有标题/层级，不该 N+1 再查一遍；
> 4. 顺带修掉「嵌入模型下载后不写 `model_dir`」—— 模型下了但永远走 hash 兜底，
>    不修的话本批次对用户完全不生效。

### 现状

```python
# search_service.py:110 —— 只有 BM25，没有向量
"bm25(notes_fts, ?, ?, ?, ?, ?, ?, ?, ?) AS score"
```

而 `smart_search_service` 已经有一套完整融合（多词改写 → 向量 → `rerank.py` 加权）。**两套并存，用户点「搜索」和「智能检索」得到的结果质量差距很大。**

### 改法（不要重写，复用现成的）

**关键决策：不引入 RRF，直接用已有的 `rerank.py`。**

理由：`rerank.py` 已经是加权融合（向量 0.45 / 标题 0.25 / 标签 0.12 / 分区 0.10 / 正文 0.08），比 RRF 更适合你的场景——**RRF 只看排名，不看特征**；你已经把标签、分区、层级先验都算进去了，浪费掉可惜。

**具体做法**：

1. `search_service.search()` 内部并行跑两路：
   - BM25（现有，加批次 1 的 AND 优先）
   - `embedding_service.search_vector()`（限制 top 200）
2. 两路结果按 `note_path` 合并成候选集
3. 交给 `rerank()` 打分排序
4. 响应加诊断字段（见下）

```python
# search_service.py 伪代码
kw = self._bm25(plan)              # 现有
vec = embedding.search_vector(q, top_k=200)   # 新增
cands = merge_by_path(kw, vec)
ranked = rerank(q, cands, tags=..., partitions=...)
```

### 必须同时修的隐患：`load_all_vectors()` 全量载入

```python
# embedding_service.py:348
def load_all_vectors(self):
    rows = self.db.query("SELECT note_path, vector FROM embeddings")  # 全表
```

1000 篇 × 512 维 × 4 字节 ≈ 2MB，还能撑；但**每次搜索都全表读 + 全量反序列化**，随笔记数线性变慢。

**先加一层缓存**（不必上 `sqlite-vec`）：

```python
# 进程内缓存，按 embeddings 表的 max(rowid) 判断是否失效
@lru_cache(maxsize=1)
def _vector_snapshot(self, version: int): ...
```

### 响应加诊断（照抄 fidx 的 `source_mix`）

```json
{
  "results": [...],
  "diag": {
    "lexical_only": 2,
    "vector_only": 3,
    "both": 1,
    "degraded": false
  }
}
```

**价值**：调权重时有据可依，也能一眼看出「这条是靠语义找出来的」。

**验收**：
- 搜「餐厅生意好」能找到讲「翻台」的笔记（纯 BM25 找不到，向量能找到）
- 搜「赵长鹏」结果与现在一致（精确词不能被语义带偏）
- 单次搜索耗时 < 未改前的 3 倍

**风险**：向量检索需要加载 ONNX 模型，**第一次调用会卡 2~5 秒**。必须做「懒加载 + 后台预热」，否则用户第一次搜索会以为卡死。

---

## 批次 3：转写时间轴进 md 正文

> **✅ 已实施（2026-11-26，v70ai）**：实际做法见 `CHANGELOG_PLAN.md` §10。
> 与下面原计划的三处差异：
> 1. 用 `- [mm:ss]` 列表，不用裸行 —— 裸行在 markdown 预览里会被合并成一段；
> 2. **不写** `<details>` 折叠纯文本 —— 索引时剥离时间码即可，md 不必存两份；
> 3. 新增 `splice_section` 统一三处写路径 —— 否则 OCR 补字会静默抹掉时间轴。

### 现状（这是个真实的信息损失）

```
✅ media_service.py:502  save_segments() 已把带时间戳的分段存成 JSON
❌ 但 md 正文里只有纯文本拼接，没有时间信息
```

真实 md 长这样：

```markdown
## 字幕/正文全文
22岁中国小伙大三措学,平常拿到赵长鹏的8000万天使投资...
他叫赵凯,一个安徽富阳小城走出来的00后...
```

**丢了时间维度意味着**：
- AI 总结不能说「第 12:35 处提到…」
- 没法点回原视频位置
- 长视频检索定位不到段落

### 改法

`<data>/vault/01_Inbox/*.md` 的正文改为带时间戳的形式：

```markdown
## 字幕/正文全文

[00:00] 22岁中国小伙大三措学,平常拿到赵长鹏的8000万天使投资
[00:08] 他叫赵凯,一个安徽富阳小城走出来的00后

<details>
<summary>纯文本（供检索复制）</summary>

22岁中国小伙大三措学,平常拿到赵长鹏的8000万天使投资 他叫赵凯...

</details>
```

### 关键约束（踩过的坑）

1. **`raw_length` 与 FTS 索引都会变**。`fts_payload()` 必须继续用**纯文本**版本，否则 `[00:00]` 这种会进索引变成噪声 token。
2. **已有 md 不回填**。只对新采集生效，老数据保持不变（避免大批量重写导致 IO 灾难）。
3. **需要给 `write_inbox` 加开关**：`[asr] timestamp_body = true`，默认 true，出问题能关。

### 改哪些文件

| 文件 | 改什么 |
|---|---|
| `services/ingest_service.py:832` | 正文组装处（`## 字幕/正文全文\n{text}`）加时间戳前缀 |
| `workers/pipeline.py:786` | 调用 `save_segments` 后，把 segments 传进 `write_inbox` |
| `core/tokenizer.py` | `fts_payload` 过滤掉 `[mm:ss]` 前缀（保险起见） |
| `core/config.py` | 加 `timestamp_body` 配置项 |

> 注：**没有** `pipeline_service.py` —— 转写落盘在 `workers/pipeline.py`，
> 正文拼装在 `services/ingest_service.py` 的 `_render_body`（约 832 行）。

**验收**：新采集一条视频，md 里有时间戳；搜索正文里的词仍能命中（说明 FTS 用的是纯文本）；`raw_length` 不等于带时间戳的长度（证明两者分离）。

---

## 批次 4：队列配额 + 排队位置可见

### 现状

```python
# queue.py:53-57
self.pool_workers = 2
self.asr_workers = 1
self._pool = ThreadPoolExecutor(max_workers=self.pool_workers, ...)
```

**没有入队上限。** 用户导入 100 个素材，全部无条件入队，前端只能看到「6/10」，**不知道每个排第几、要等多久**。

我今天测试导入 10 个 2 分钟视频，排队转了 10 分钟 —— 用户体感就是「卡住了」。

### 改法

**1. 入队准入**（`queue.py`）

```python
MAX_PENDING = 50   # 配置项，不是硬编码

def submit(self, ...):
    depth = self.pending_count()
    if depth >= MAX_PENDING:
        raise QueueFull(f"队列已满（{depth} 个待处理），请稍后再试")
```

**2. 排队位置**（`workbench_service`）

```json
// /api/workbench/status 新增
"queue": {
  "position": 3,            // 我这个任务排第几
  "ahead": 2,
  "est_wait_s": 240,        // 用历史平均耗时估
  "asr_workers": 1,         // 让用户知道是串行的
  "asr_serial_hint": "语音转写是串行执行的（CPU 限制），当前排队 3 个"
}
```

**3. 前端展示**（`TaskGroupPop.vue`）
把「排队中」从状态文案改成「排队 3/10 · 预计 4 分钟」。

**验收**：导入 10 个素材，每个卡片能显示自己的排队位置；连续导入超过 50 个时，第 51 个明确报「队列已满」而不是静默入队。

**风险**：`MAX_PENDING=50` 可能定得不合适。建议先做成配置项，观察真实使用后再定。

---

## 批次 5：OCR 触发条件放宽

### 现状

```python
# config.py:396
auto_trigger: str = "asr_empty"   # asr_empty | always | off
```

**只有 ASR 完全没转出东西时才跑 OCR。**

**问题**：PPT 讲解、代码演示、软件操作类视频，是「口播少、屏幕字多」。这类 ASR 能转出几十个字（「大家好」「我们来看一下」），OCR **永远不会触发**，但真正的信息都在屏幕上。

### 改法

> ⚠️ **判据已更正（2026-11-25 23:58 实测）**
> 原计划的「ASR 字密度 < 80」**不可用**。详见 `docs/OCR_THRESHOLD_STUDY.md`。
> 实测：22 条口播样本密度下限 **189 字/分**，阈值 80 永远触发不了；
> 而 PS 教学类视频老师全程在讲解，密度也不低 —— 判据方向本身错了。

新增触发档 `sparse`，但**判据换成「屏幕文字密度」**：

```python
auto_trigger: str = "sparse"   # asr_empty | sparse | always | off
```

判定逻辑（采样 4~8 帧 OCR，按 y 分区统计）：

```python
def should_ocr(asr_chars: int, edge_lines: float, mid_chars: float) -> tuple[bool, str]:
    """① ASR 全空 → 跑；② 边缘文字多（桌面录屏）→ 跑；③ 中部文字多 → 跑。"""
    if asr_chars == 0:
        return True, "asr_empty"
    if edge_lines >= 8:      # 标签栏/任务栏/菜单 → 是桌面录屏
        return True, "desktop_recording"
    if mid_chars >= 60:      # 屏幕中部有正文
        return True, "screen_text"
    return False, ""
```

**阈值依据（5 个真实视频实测，5/5 全对）**

| 判据 | 阈值 | 教学类实测 | 口播类实测 |
|---|---|---|---|
| 边缘行数 | `>= 8` | 13.9 / 20.8 | 2.0 / 2.0 / 2.0 |
| 中部字符 | `>= 60` | 42.6 / 77.5 | 23.5 / 43.8 / 22.0 |

**关键**：边缘行数抓的是「是不是桌面录屏」，这才是「需要 OCR」的强特征。
中部字符有重叠（口播 43.8 高于教学 42.6），不能单独用。

**成本**：每帧 OCR 3~11 秒。8 帧 = 20~90 秒预处理。建议降到 4 帧。

**验收**：拿一个 PPT 讲解视频跑一遍，日志里能看到「ASR 密度 45 字/分 < 80，触发 OCR」。

**风险**：OCR 是 CPU 密集操作，触发变多会让队列更慢。**必须和批次 4 一起上线**（有配额保护），单独上会雪上加霜。

---

## 批次 6：拆 `ingest_service.py`（1522 行）

> **🟡 分步进行中（2026-11-26）**
> 第 1 步 `url_parser` 已完成（见 `CHANGELOG_PLAN.md` §16）。
> 第 2 步 `dedupe` 已完成（见 §17）。
> 第 3 步 `writer`（A 层写入）已完成（见 §20）：抽 `inbox_doc` 结构层，
> 并修掉两个真 bug（截图插进 OCR 段、PATCH 改正文清掉一切）。
> 第 4 步 `dispatcher` / `queue` 已完成（见 §21）：投递语义收进
> `dispatch()`，并修掉「配额在采集主路径上从未生效」的漏洞、
> 补上僵尸任务回收。
>
> **批次 6 全部完成。** `ingest_service.py` 从 1532 行变成 1559 行 ——
> **行数几乎没变，这不是失败**：那些行原本就分散在 9 处手写的字符串切片
> 和 13 处入队判断里，抽出来的是**职责**，不是行数。真正减少的是
> 「同一份逻辑有几个副本」：段落标记 9→1 处、入队顺序 13→1 处。
>
> 拆出的四个**职责单一**的模块：
> `ingest/url_parser.py`（解析）、`ingest/dedupe.py`（该不该收）、
> `ingest/inbox_doc.py`（怎么写成 md）、`ingest/dispatch.py`（该排什么任务）。
> **注意：纯函数层 `app/core/parser.py` 早就存在**，这一步实际抽的是
> `IngestService` 里"解析+去重判断"的编排（含 DB 只读查询）。
>
> 顺带发现一处**原有**不一致（本批次没修，已记录）：
> `preview` 不过滤死记录（仍显示"已存在"），而 `submit` 会判活
> （能重新采）。修它属于独立改动。



### 为什么必须拆

它是全项目最大文件，是第二名的 1.76 倍。同时承担 7 件事：

```
URL 解析 / 平台适配调度 / 去重判定 / md 写入 / 队列投递 / 审阅队列查询 / 统计
```

**改任何一处都要通读 1522 行**，这是我今天多次改错的原因之一（改了一边漏另一边）。

### 目标结构

```
services/ingest/
├── __init__.py         只做 re-export，保持 `from ...ingest_service import X` 不变
├── url_parser.py       "链接 → (platform, id)"，纯函数，最好测
├── dedupe.py           "这条是否已存在/相似"
├── dispatcher.py       "派给哪个 adapter"
├── writer.py           "写 A 层 md"（含 write_inbox / promote_inbox）
└── queue.py            "投递任务"
```

**关键**：保留一个 `ingest_service.py` 做 facade，**只 re-export**。这样 20 处调用方完全不用改，可以分批迁移。

### 实施顺序（不要一次拆完）

1. 先抽 `url_parser.py`（纯函数，零风险）→ 跑测试
2. 再抽 `dedupe.py` → 跑测试
3. 再抽 `writer.py`（**最危险**，涉及 A 层写入）→ 跑测试 + 真机验证入库
4. 最后抽 `dispatcher.py` / `queue.py`

**每抽完一个都必须跑**：
```
pytest tests -q                      # 551 项
tests/_verify_v70ae.py               # 搜索真机
tests/_verify_approve_chain.py       # 审阅链路
```

**风险：高。** 这是纯重构，功能不变但极易引入回归。**建议单独一个分支做，不和功能改动混在一起。**

---

## 批次 7：前端孪生组件抽公共

> **✅ 已实施（2026-11-26，v70an）**：抽成
> `components/review/FileNameList.vue` + `ReviewToolbar.vue`，
> CSS 只写一份。两处调用方各减约 140 行。
> 验收用 CDP 量 11 项计算样式，两页完全一致（见 `CHANGELOG_PLAN.md` §15）。
>
> ⚠️ 踩到的两个坑值得记住：
> 1. 折行验证第一次是**假绿** —— 42 字标题在 484px 宽下正好一行放得下，
>    量出来的 27px 是单行。换 110 字才验出 45px（真折两行）。
> 2. 旧测试用 `src.index("排版模板")` 定位，命中了上方注释，
>    断言永远为假。改用类名定位。

### 现状

```
ReviewSection.vue        619 行   （采集区审阅）
useWorkbenchReview.js    578 行
ReviewCard.vue           534 行   （加工区核准）
CollectSection.vue       524 行
```

前两个和后两个是**「逐项相同」的孪生**——代码里到处是「与采集区审阅同款」的注释。这意味着**同一个 UI 改动要在两处各做一遍**。

我今天就犯过这个错：只改了 `ReviewSection` 的 `.rv-bar--stack`，忘了 `ReviewCard`，结果核准区布局没变。

### 抽什么

```
components/review/
├── ReviewToolbar.vue     操作行（多选/全选/排版模板/应用排版/重命名/通过）
├── FileNameList.vue      文件名胶囊列表（可换行 2 行）
└── useReviewBar.js       两处共用的布局/多选/批量逻辑
```

### 关键约束（血泪教训）

**CSS 顺序不能变错**。今天踩过：

```css
/* 错：--stack 写在前面，被后面的 flex:1 覆盖 */
.rv-bar--stack .rv-names { flex: none; }
.rv-bar .rv-names { flex: 1; }        /* ← 这个赢了 */

/* 对：通用规则在前，覆盖在后 */
.rv-bar .rv-names { flex: 1; }
.rv-bar--stack .rv-names { flex: none; }
```

抽组件时**两处的 `<style scoped>` 必须合并成一份**，不能再各写一遍。否则又是「改一处漏一处」。

**验收**：采集区审阅、加工区核准两处的按钮位置、文件名折行行为**完全一致**（用 `_real_ui_test.py` 量几何坐标对比）。

---

## 批次 8：能力探测 + 失败原因绑定

### 8.1 `/api/capabilities`

**现状**：前端不知道 OCR / 向量 / ASR 是否可用，只能试了才知道。

我今天就撞过：隔离实例跑源码时，页面只显示 `{"message":"SecondBrain 后端已启动，前端尚未构建"}` —— 因为前端产物没复制。用户遇到这种只会一脸懵。

```json
// GET /api/capabilities
{
  "frontend_built": true,
  "asr": { "available": true, "model": "faster-whisper-small", "workers": 1 },
  "ocr": { "available": false, "reason": "未安装 paddleocr" },
  "embedding": { "available": true, "backend": "onnx", "dim": 512 },
  "llm": { "provider": "openai_compat", "configured": true },
  "vault": { "writable": true, "path": "..." }
}
```

**前端用法**：不可用的能力，按钮置灰 + 悬浮提示「需要安装 X」。

### 8.2 失败原因绑定到素材卡

**现状**：`extract_failed` 有 `error_reason` 字段，但界面上没和卡片绑定。

**我今天测试的真实案例**：
```
PermissionError: [WinError 5] 拒绝访问。
'D:\...\cache\incoming\new_34882308.mp4'
```

用户看到这个只会一头雾水。应该显示：

> ❌ 上传失败：文件写入被拒绝
> 路径：`data/cache/incoming/new_34882308.mp4`
> 建议：检查磁盘空间，或该目录是否被其他程序占用
> [重试] [查看详情]

**改法**：`components/StatusStrip.vue:180-190` 已经在状态条里显示 `error_reason`，
但只是笼统文案、且不和具体素材卡绑定。改成在素材卡上挂一个
「失败原因摘要 + 处置建议 + 展开详情」的入口（可复用 `StatusStrip` 的判定逻辑）。

---

## 批次 9：软删除宽限期

> **✅ 已实施（2026-11-26，v70am）**：**没有用 `deleted_at` 字段**。
> 清点后发现有 117 处 `FROM items/notes` 散在 23 个文件里，
> 逐条加 `WHERE deleted_at IS NULL` 必然漏，而漏一处的症状是
> 「删掉的还能搜到」——发现时数据已经脏了。
> 改用「文件搬进 `data/trash` + 行快照」，数据库行照旧硬删，
> **查询一行都不用改**。完整实现在 `CHANGELOG_PLAN.md` §14。
>
> 下面的原计划保留作对照，不要照着做。

### 现状

```python
# db.py:74 有 archived 字段，但删除操作是硬删
```

我今天测试时，脚本误把你的 `id=1` 状态改了（`pending_review` → `raw_ready`）。虽然能改回，但**如果是删除就回不来了**。

### 改法

```sql
ALTER TABLE items ADD COLUMN deleted_at TIMESTAMP NULL;
ALTER TABLE notes ADD COLUMN deleted_at TIMESTAMP NULL;
```

- 删除 = 写 `deleted_at`，所有查询加 `WHERE deleted_at IS NULL`
- 30 天后由定时任务真删（`workers/scheduler.py` 已有调度框架）
- 前端「回收站」页面可恢复

**验收**：删一条 → 列表里消失 → 回收站能看到 → 恢复后回到原状态 → 手动清理后彻底消失。

**风险**：**所有查询都要加 `deleted_at IS NULL`**，漏一处就会出现「已删除的还能搜到」。建议在 `Database.query` 层做一层统一注入，而不是逐条 SQL 改。

---

## 三、每批做完必须跑的验收

### 通用门禁（每批都跑）

```bash
cd backend
../.venv/Scripts/python.exe -m ruff check .
../.venv/Scripts/python.exe -m mypy app
../.venv/Scripts/python.exe -m pytest tests -q          # 551 passed 1 skipped
```

### 涉及前端时加跑

```bash
cd frontend
npx eslint src
npx tsc -p jsconfig.json --noEmit
# 构建必须输出到 %TEMP%（沙箱里 D 盘写文件极慢）
npx vite build --outDir "$TEMP/sb-fe" --emptyOutDir
```

### 涉及真实链路的批次加跑

```bash
tests/_verify_v70ae.py            # 搜索（批次 1/2）
tests/_verify_approve_chain.py    # 审阅链路（批次 6/7）
tests/_real_ui_test.py            # 真实 UI 几何（批次 7）
```

### 交付前（都改完）

```bash
# 1. 前端构建到 TEMP
# 2. 打包也到 TEMP（build_package.py 已改，直接跑）
python scripts/build_package.py
# 3. 只换 EXE（业务代码改动，不动依赖）
# 4. 跑全量真机验证
```

---

## 四、如果要先做一个，做批次 1

**理由**：

1. **改动最小**：只动 `tokenizer.py` 一个文件
2. **收益明确**：「老板翻台」从 3 条噪声变 1 条精准
3. **风险最低**：有降级兜底，最坏情况退化成现在的行为
4. **有现成验证**：`tests/_compare_tokenizers.py` 已经能跑对比

批次 1 做完，你可以立刻感受到「搜索结果变准了」。之后再做批次 3（时间轴），那个是**体验差异最大**的——视频笔记能定位到秒，是这类产品跟纯文本笔记的核心区别。

---

## 五、明确不建议做的

| 想法 | 为什么不做 |
|---|---|
| 换 `trigram` 分词器 | 实测 2 字中文查询全失效，中文 2 字词是主流 |
| 引入 `sqlite-vec` | 你的量级（几百篇）用不上；`load_all_vectors` 加个缓存就够 |
| 上 RRF | 你已有 `rerank.py` 的加权融合，比 RRF 信息更丰富，换掉是倒退 |
| 一次性拆完 `ingest_service` | 1522 行的重构一次做完必然出回归，必须分 4 步 |
| 加 MCP server | 现在连 CLI 都没有，MCP 是给外部 agent 用的，优先级远低于上面这些 |