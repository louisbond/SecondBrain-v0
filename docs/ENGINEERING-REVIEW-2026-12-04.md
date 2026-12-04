# 软件工程视角评估报告（2026-12-04）

> 目的：不问「有没有 bug」，而是问「这个软件的结构和健康度能不能长期维护」。
> 方法：两路只读审查（架构与依赖健康度 / 质量体系与可观测性）+ 量化数据核对。
> 范围：`D:/AllDocument666/Systems666/_new_repo/secondbrain` 源码快照。

---

## 〇、量化基线（实测，非估计）

| 指标 | 数值 | 说明 |
|---|---|---|
| 后端生产代码 | 124 文件 / 47,072 行 | `backend/app/**/*.py` |
| 前端生产代码 | 184 文件 / 41,169 行 | `frontend/src/**/*.{vue,js,css}` |
| 合计 | 约 8.9 万行 | 不含测试、dist、虚拟环境 |
| 注释行占比 | 14%（12,558 / 89,398） | 健康区间 |
| TODO / FIXME / HACK | 0 | 没有遗留待办标记 |
| 正规测试 | 123 个 `test_*.py` | 门禁主力 |
| 临时验证脚本 | 113 个（`_check_` 68 / `_verify_` 35 / `_probe_` 10） | 不进门禁，靠手动跑 |
| 含 `read_text` 的测试 | 72 / 123（59%） | 纯源码字符串断言占比偏高 |
| 门禁项数 | 22 项（`--ci` 12 / `--quick` 17 / `--e2e` 5） | 分层已按平台能力切开 |
| 后端 `except: pass` | 39 处 | 前端静默 catch 为 0 |
| 后端最长函数 | `_build` 377 行（`config.py:1449`） | 前端有 700 行红线，后端无函数长度约束 |

### 最大的 10 个源文件

| 行数 | 文件 |
|---:|---|
| 3047 | `backend/app/api/routes/settings.py` |
| 2274 | `backend/app/workers/pipeline.py` |
| 1943 | `backend/app/core/config.py` |
| 1869 | `backend/app/workers/queue.py` |
| 1696 | `backend/app/services/ingest_service.py` |
| 1418 | `backend/app/api/routes/items.py` |
| 1279 | `backend/app/providers/ai_service.py` |
| 1151 | `backend/app/api/routes/workbench.py` |
| 1131 | `backend/app/services/notes_service.py` |
| 975 | `backend/app/services/ocr_service.py` |

### 我核对时已发现的具体问题（待与两路审查合并）

1. **分层违规**：`backend/app/services/notes_service.py:775` 反向 import
   `app.api.routes.items._related_files` —— 底层 service 依赖上层 route。
2. **后端无函数长度红线**：`config.py:_build` 377 行、`pipeline.py:_handle_asr_impl`
   295 行、`settings.py:get_components` 285 行，前端却有严格的 700 行文件上限。
3. **服务层互相 import 41 处**：`services/asr_service → media_service`、
   `services/graph_service → index_service` 等，属于同层横向依赖，需要看是否成环。
4. **契约保障靠静态解析**：`frontend_contract_test.py` 解析前端源码 payload 字段与
   Pydantic 模型比对，能挡住字段漂移，但不是运行时验证。
5. **状态白名单前端 9 处副本**：`extract_failed`/`ai_failed` 组合散落多处，
   虽已有 `REVIEWABLE` 单一源，但副本仍在。

### 循环依赖核实（不能一概而论）

自动扫描找到 3 组模块级双向依赖、3 组目录级环。逐一看过源码后要区分：

- **多数是函数内局部 import，刻意打破启动环**，属于合理做法：
  - `services/index_service ↔ services/partition_service`：双方都在函数内 import，
    启动时不成环。
  - `services/ingest/dispatch ↔ workers/queue`：`dispatch` 局部 import queue；
    `queue.py:48` 顶部 import dispatch 并保留同名导出兼容老路径。
  - `api/routes/items ↔ services/notes_service`：`items.py:1292` 局部 import service（正常方向）。
- **真问题只有一处**：`services/notes_service.py:775` 在函数内反向 import
  `app.api.routes.items._related_files` —— 底层 service 依赖上层 route，
  且依赖的是**私有函数**（下划线开头）。route 层一旦重构，service 会静默坏掉。
  修法：把 `_related_files` 下沉到 core 或 services 的公共模块，两边都 import 它。

---

## 一、架构与依赖健康度

（两路审查结果待补）

---

## 二、质量体系与可观测性

（两路审查结果待补）

---

## 三、改进优先级

（待两路结果汇总后填写）
