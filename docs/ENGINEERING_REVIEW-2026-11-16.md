# SecondBrain 工程评估（2026-11-16）

评估对象：`secondbrain/`（v0.11.x，本地单体应用：FastAPI + Vue 3 + SQLite + Markdown vault）
评估方式：代码度量 + 测试套件实跑 + 本次变更的实测数据，不做主观印象判断。

---

## 0. 本次变更（评估的起点）

| 项 | 内容 |
|---|---|
| 新增后端 | `app/services/stats_service.py`（117 行）、`app/api/routes/stats.py` |
| 新增接口 | `GET /api/stats/overview?days=7`（只读，窗口夹取 [1,90]） |
| 新增前端 | `views/StatsView.vue`（207 行，页面壳）+ 4 个子组件（`components/stats/`） |
| 修复 bug 1 | `quick_note` 同秒内连续写两条 → `items.source_url` 唯一键冲突 → 500 |
| 修复 bug 2 | `_is_api()` 判带斜杠路径，而 SPA 兜底传入的 `full_path` 无斜杠 → 所有拼错的 `/api/*` 返回 200 + HTML |
| 白盒测试 | 29 例，`stats_service.py` 分支覆盖 **100%**（118 语句 / 34 分支，0 漏） |
| 黑盒测试 | 34 例，只走 HTTP 契约：等价类、边界、不变量、并发、错误方法 |
| 全量回归 | **204 passed, 1 skipped, 2 failed**（2 个失败均为既有结构债，见 P1-1） |

两个 bug 都是既有代码里就存在的：第一个由黑盒用例（连续造 3 条数据）暴露，
第二个由黑盒用例（未知子路径应 404）暴露。这恰好说明黑盒测试的价值——
白盒 100% 覆盖也发现不了「路由兜底判错了路径形态」。

---

## 1. 总体结论

**这是一个「能交付的个人工具」，还不是「能协作的产品」。**
工程底子在同类个人项目里属于上游：分层清楚、真相源明确（md）、有降级、有打包、
前端甚至用测试锁住了文件膨胀。差距集中在三处：**没有 CI 门禁**、
**后端缺少与前端同等的规模约束**、**跨模块口径没有单一出处**。

| 维度 | 评分 | 主要依据 |
|---|---|---|
| 分层与架构 | 7 / 10 | `api → services → core/adapters/providers` 单向依赖清晰；但存在 1000 行的 config 与 975 行的 pipeline |
| 模块内聚 | 6 / 10 | `config.py` 1001 行、`pipeline.py` 975 行承担多种职责 |
| 接口设计 | 6 / 10 | 124 个端点，RESTful 命名一致；但无版本前缀，错误形态混用（`detail` / `{ok:false}`） |
| 数据一致性 | 7 / 10 | md 为真相源、SQLite 可重建，有 reindex 兜底；但同一概念存在两套口径（见 P0-2） |
| 可测试性 | 6 / 10 | 204 个用例、隔离夹具做得很好；但金字塔倒置，单测少、集成重 |
| 可维护性 | 7 / 10 | 前端有 500 行棘轮 + 页面壳 160 行约束，做法专业；后端无同等约束 |
| 可交付性 | 8 / 10 | 前端产物内嵌、PyInstaller 单目录、双击即用，已闭环 |
| 文档 | 7 / 10 | README / 使用说明 / USER_GUIDE 齐全；缺 API 契约与 ADR |
| 安全 | 6 / 10 | LAN token + `hmac.compare_digest`、路径穿越已修；token 明文存配置、无限速 |

---

## 2. 度量证据

| 指标 | 数值 |
|---|---|
| 后端应用代码 | 75 文件 / 20,170 行 |
| 后端测试代码 | 16 文件 / 6,594 行（测试/实现 ≈ 0.33） |
| 前端源码 | 47 文件 / 12,196 行 |
| API 端点 | 124 |
| 依赖数量 | 47（`requirements.txt`） |
| 最大后端文件 | `core/config.py` 1001、`workers/pipeline.py` 975、`api/routes/settings.py` 927、`services/ingest_service.py` 921 |
| 超限前端文件 | `OriginalView.vue` 672、`useReview.js` 586、`ParseSection.vue` 562、`HomeView.vue` 536、`Graph3D.vue` 503 |

---

## 3. 问题清单

### P0 —— 会直接产生错误结果或挡住交付

**P0-1 没有 CI 门禁。**
204 个用例只能靠人手动跑。`frontend_structure_test` 已经红了（5 个文件超限），
说明「本地能跑但不挡提交」的约束等于没有约束。
→ 一条 GitHub Actions（`pytest` + `npm run build` + 结构测试）即可，成本半天。

**P0-2 同一概念两套口径。**
本次就撞上了：卡片「入库（B 层）」数的是 `notes.reviewed_at`，
「已入库 N 条」数的是 `items.status='reviewed'`，同屏显示「入库 4 / 已入库 0 条」。
同类风险还有「采集数」与「素材总数」的边界定义（是否含失败）。
→ 建 `app/services/metrics.py`（或 `core/definitions.py`），把每个指标写成
一个具名函数 + 一句注释，所有展示层只调用它，不允许各页面自己写 SQL。

**P0-3 `quick_note` 的唯一键依赖秒级时间戳。**
同一秒写两条 → 500。已修（加随机后缀），但同类「用时间戳当唯一标识」的写法
需要在全仓复查一遍（`source_url`、文件名、周报路径）。

### P1 —— 影响长期可维护性

**P1-1 前端结构债（测试已红）。**
5 个文件 > 500 行，`WorkbenchView.vue` 166 > 160。
→ 建议顺序：`OriginalView`（672，收益最大）→ `useReview` → `ParseSection` → `HomeView` → `Graph3D`。
拆法已经在仓库里验证过（v41/v42 拆过 4 个视图），照抄即可。

**P1-2 后端没有规模约束。**
`config.py` 1001 行混了：数据类定义、TOML 解析、默认值、迁移、路径解析。
→ 拆成 `core/config/{schema,loader,paths,migrate}.py`，对外仍导出同一个 `get_config()`。
`pipeline.py` 975 行按 job kind 拆 `workers/handlers/{extract,asr,ai,embed}.py`，
`pipeline.py` 只留「取任务 → 分发 → 落状态」。

**P1-3 测试金字塔倒置。**
集成测试（起真实 uvicorn）占多数，纯函数/纯服务测试少。
后果：单次全量 13 秒（还行），但定位失败要靠日志，不能靠断言。
→ 新代码按本次的做法：纯逻辑先抽成可注入的纯函数/服务（`StatsService(db=..., graph_builder=...)`），
单元测试直接覆盖分支，HTTP 只测契约。

**P1-4 错误响应形态不统一。**
有的端点 `raise HTTPException(detail=...)`，有的返回 `{"ok": false, "error": ...}`，
客户端要写两套判断。
→ 约定：**HTTP 状态码表达成败，body 只放业务数据**；需要部分成功时用
`{"ok": true, "failed": [...]}` 并在文档里写明。不要全局套 `{code,msg,data}`（见第 5 节）。

### P2 —— 打磨项

- **P2-1 观测性缺口**：`jobs` 表只有 `created_at/updated_at`，没有 `started_at/finished_at`，
  算不出真实处理耗时（本次原计划做「AI 平均耗时」卡片，因此改为「AI 参与率」）。
  加两列即可，代价极小。
- **P2-2 打包产物无自检**：`secondbrain.spec` 存在，但没有「打完之后跑一次 health」的脚本。
- **P2-3 文档缺 API 契约**：124 个端点只能读代码。FastAPI 自带 `/docs`，
  但发布包里是否暴露、要不要关掉，需要明确。
- **P2-4 token 明文**：`secrets.json` 明文存 LAN token，本机个人工具可接受，
  但应在设置页提示「开启 LAN 后同网段可访问」。

---

## 4. 改进路线

**两周内（把「能跑」变成「不会退化」）**
1. 加 CI：pytest + `npm run build` + 结构测试（P0-1）
2. 建 `metrics.py` 统一指标口径，先收编 stats / recap / workbench 三处（P0-2）
3. 拆掉 5 个超限文件，让结构测试转绿（P1-1）

**一个月内（把「大文件」变成「可改的模块」）**
4. 拆 `config.py` 与 `pipeline.py`（P1-2）
5. 统一错误形态，补一页 API 契约说明（P1-4 / P2-3）
6. `jobs` 表加时间列，补上真实耗时指标（P2-1）

**季度（可选）**
7. 打包后自检脚本 + 发布前 checklist（P2-2）
8. 若要多人协作再考虑 `/api/v1` 前缀与鉴权分层；单人本地场景不必提前做

---

## 5. 明确不建议做的

| 想法 | 为什么不做 |
|---|---|
| 全局统一响应体 `{code,msg,data}` | 124 个端点 + 全部前端调用点都要改，收益只是「看起来规范」；现有「HTTP 状态码 + detail」已够用 |
| 抄参考项目的角色/权限表 | 单机单用户，`userid/role/token` 三角色是纯负债；现有 LAN token 更贴合 |
| 引入消息队列 / 微服务 | SQLite 队列 + 单进程 worker 已满足「关机再开接着跑」，加中间件只增加部署门槛 |
| 补 Excel 导入导出 | md 本身就是开放格式，导出成 xlsx 反而降低可移植性 |
| 为了覆盖率而写测试 | 覆盖率是副产品，不是目标；本次 100% 分支覆盖是因为模块小、分支可枚举，不是硬凑 |

---

## 6. 附：本次测试设计摘要

白盒（`tests/stats_path_test.py`）按控制流路径枚举：

| 函数 | 路径数 | 覆盖方式 |
|---|---|---|
| `clamp_window` | 4 | 非数字 / 下越界 / 上越界 / 合规（含边界 1、90） |
| `ratio` | 2 | 分母 ≤ 0 / > 0 |
| `delta` | 3 | 上期 > 0 / 上期 0 且本期有值 / 双 0 |
| `series` | 2 | 当天有数据 / 无数据（另测脏日期跳过） |
| `group_status` | 3 | 已登记 / 未登记 / 空状态 |
| `_graph_stats` | 4 | 默认成功 / 默认导入失败 / 注入失败 / 返回缺字段 |
| `overview` | 2 | 空库 / 有数据（环比、分档、序列对账） |

黑盒（`tests/stats_blackbox_test.py`）按契约分类：

| 类别 | 用例 |
|---|---|
| 等价类 + 边界 | 缺省 / 1 / 7 / 30 / 90 / 0 / -1 / 91 / 999 / 超长整数 |
| 非法输入 | `abc`、`7.5`、空串、`1e2`、`null`、`0x10` → 必须 422 |
| 契约结构 | 顶层字段、类型、ISO 日期、序列连续、环比区间不重叠 |
| 跨字段不变量 | 序列求和 = 卡片值；分档求和 = 素材总数；待补 ≤ 笔记总数；delta 语义 |
| 只读特性 | 连续两次响应完全一致；5 并发全部 200 且结果一致；90 天窗口中位耗时 < 5s |
| 错误猜测 | POST/DELETE → 405；未知子路径 → 404；尾斜杠不 500 |
| 集成回归 | 本机免 token；`/stats` 返回 SPA；health / status / aggregate / recap 仍 200 |
