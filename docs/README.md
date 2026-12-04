# docs 目录索引

> 2026-12-03 整理。这里历史上积累了 36 个文件，很多是**一次性计划/审查记录**，
> 完成后没有删。为避免后来者误把历史方案当现行设计，按用途分类如下。

## 当前有效（先读这些）

| 文件 | 用途 |
|---|---|
| `REVIEW-2026-12-03.md` | **最新全面审查报告**：94 条发现、优先级路线图、已完成情况 |
| `USER_GUIDE.md` | 用户使用说明（README 指向它） |
| `MANUAL-2026-11-20.md` | 操作手册（与 USER_GUIDE 有重叠，两者需进一步合并） |
| `OCR_THRESHOLD_STUDY.md` | OCR 阈值标定结论（仍被引用） |
| `assets/`、`prototype/` | 文档资源与原型，不要删 |

## 历史归档（**仅作考古，不要按它们改代码**）

### 版本计划（v58–v65）
`V58_FIX_PLAN-2026-11-20.md`、`V60_PLAN-2026-11-20.md` … `V65_PLAN-2026-11-20.md`、
`CHANGELOG_PLAN.md`、`REFACTOR_PLAN.md`

> 注意：`backend/app/core/config.py:532` 等代码注释仍引用 `CHANGELOG_PLAN.md` 批次 1，
> 这些引用是**历史依据**，说明某个设计当初为什么这么定，不是"按它执行"。

### 前端重构系列（2026-11-16/17）
`ENGINEERING_REVIEW-2026-11-16.md`、`FRONTEND_AUDIT-2026-11-16.md`、
`FRONTEND_REDESIGN_PLAN-2026-11-17.md`、`FRONTEND_VARIANTS-2026-11-17.md`、
`MODULE_FUSION-2026-11-17.md`、`PHASE_A_EXEC_PLAN-2026-11-17.md`、
`SNAPANY_INSPIRED_PLAN-2026-11-17.md`（已明确标注被取代）、
`VIDEO_NOTES_REBUILD_PLAN-2026-11-17.md`、`VTN_CONFIG_INTEGRATION_PLAN-2026-11-17.md`

### 配置/内联改造
`INLINE_CONFIG_REBUILD_PLAN-2026-11-18.md`
（`frontend/src/api/client.js:357,530` 的注释引用它，保留）

### 交接与问题记录
`v69d-handoff-2026-11-22.md`、`v69f-handoff-2026-11-22.md`、
`v69h-handoff-2026-11-22.md`、`v69i-improvements.md`、`v69k-handoff-2026-11-22.md`、
`AUDIT-2026-11-24.md`、`IO_FORENSICS-2026-11-25.md`

### 测试数据与截图
`_baseline_ocr.json`、`_baseline_ocr_v2.json`、`_ocr_calibration.json`、
`shots-v70ai/`、`shots-v70av/`

## 为什么不物理移动到 archive/ 子目录

代码注释和 README 里有多处 `docs/xxx.md` 的路径引用（见上文标注）。
移动会静默破坏这些引用，收益却只是目录好看。等这些引用清理完再物理归档。

## 维护建议

- 新写的设计文档在头部标注**状态**：`当前有效` / `已实施` / `已废弃`。
- 一次性计划完成后改名为 `*-DONE.md` 或移入本索引的"历史归档"表，别留在根目录。
- `USER_GUIDE.md` 与 `MANUAL-2026-11-20.md` 内容重叠，下次文档整理时合并。
