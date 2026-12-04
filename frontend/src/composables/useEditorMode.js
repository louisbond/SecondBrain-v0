/**
 * 编辑器模式切换（v48 抽出）。
 *
 * 抽出的原因：MarkdownEditor.vue 的 script 到了 489 行，超过仓库
 * 500 行单文件硬上限（模板+样式还要占 80 行）。
 *
 * 这里记着 Vditor 3.11 的三个坑（都是实测踩出来的）：
 *
 * 1. **实例上没有 `setMode` 方法** —— 只有 `getCurrentMode()` 与
 *    `setPreviewMode('both'|'editor')`，后者只控制预览区显不显示，
 *    改不了编辑器内核（ir 是富文本，sv 是 CodeMirror 的 markdown 源码，
 *    两套 DOM）。以前调 `ed.setMode(next)` 是 TypeError，被空 catch 吞掉，
 *    按钮 active 变了但界面一点没动 —— 表现就是「模式调节按了没反应」。
 *
 * 2. **`currentMode='preview'` 会让 Undo 模块崩** ——
 *    Undo 里是 `this[vditor.currentMode].undoStack`，而 preview 分支
 *    根本不存在 → `undefined.undoStack`。所以纯阅读一律
 *    「初始化成 sv + 手动隐藏编辑区」，绝不传 mode:'preview'。
 *
 * 3. **destroy 是异步的** —— 直接重建会让新旧两套 DOM 混在一起，
 *    控制台报 undoStack/lastText 未定义。要清空挂载点并等一会儿。
 *
 * 4. **`setPreviewMode` 不能用来自定义显隐**（v71j 实测）——
 *    它的两档 'both' / 'editor' **都会把 `.vditor-sv` 设成
 *    display:block**，语义是"源码模式下要不要挂预览栏"，不是
 *    "隐藏源码栏"。用它在 ir 模式下去纠显隐，结果是一栏空的 sv
 *    与 ir 并排（用户报的「实时模式左边不显示」就是这个）。
 *    显隐一律走 `.vditor-content` 的容器级操作。
 */
import { ref } from 'vue'

export const EDITOR_MODES = [
  { key: 'ir', label: '实时' },
  { key: 'sv', label: '源码' },
  { key: 'preview', label: '阅读' }
]

/**
 * 把编辑器纠正成「纯阅读」：隐藏编辑区，只留渲染结果。
 *
 * Vditor 3.11 没有 preview 模式，只能用它内部元素做最小实现。
 */
export function applyPreviewOnly(ed) {
  const v = ed?.vditor
  if (!v) return
  try {
    /*
     * v71g（用户 2026-11-28）：「源码、阅读没起作用，看起来和实时一样」。
     *
     * ## 原来的写法为什么无效
     *
     * 它只 `display:none` 了 `v.sv.element` / `v.ir.element.parentElement`，
     * 但 Vditor 3.11 的 DOM 结构是：
     *
     *     .vditor-content
     *       ├─ .vditor-sv        ← sv 模式编辑器（CodeMirror）
     *       ├─ .vditor-ir        ← ir 模式编辑器
     *       ├─ .vditor-wysiwyg
     *       └─ .vditor-preview   ← 预览区
     *
     * 只藏内层 `.element` 而外层容器还占着高度 → 留一大片空白，
     * 视觉上"啥也没变"。而且当前模式那一个可能不是 `sv` 也不是 `ir`
     * （`ir` 模式实际渲染在 `wysiwyg` 里），三个都藏了仍然漏。
     *
     * ## 正确做法
     *
     * `setPreviewMode` 是 Vditor 官方 API，但**两档都会把 `.vditor-sv`
     * 设成 display:block**（见 `ts/ui/setPreviewMode.ts`）。拿它表达
     * "纯预览"必然连带打开空的源码栏 —— v71j 实测：切成阅读模式后
     * sv 与 preview 同时 display:block 并排，仍旧"一边空一边有内容"。
     *
     * 所以这里**完全不碰 setPreviewMode**，只在容器级做显隐：
     * 把 `.vditor-content` 下所有非 preview 的直接子节点藏掉，
     * 再显式把 preview 设成 block。
     *
     * 判据用"不是 preview 就藏"而不是"猜哪个是活的"：Vditor 3.11 的
     * 直接子节点有 sv / ir / wysiwyg / preview / outline / upload /
     * hint / tip 八种，白名单必然漏。
     */
    // 1) 容器级隐藏：一次性干掉所有非 preview 的直接子节点
    //    v71j：**不再调 `setPreviewMode('both')` 归一**。它的两档
    //    （'both' / 'editor'）都会把 `.vditor-sv` 设成 display:block，
    //    于是阅读模式下 sv 与 preview 并排 —— 又是一边空一边有内容。
    //    显隐全由下面这段容器级操作负责，不依赖它的副作用。
    const content = v.element?.querySelector?.('.vditor-content')
    if (content) {
      Array.from(content.children).forEach((el) => {
        if (!el.classList?.contains('vditor-preview')) {
          el.style.display = 'none'
        }
      })
      const pv = content.querySelector('.vditor-preview')
      if (pv) pv.style.display = 'block'
    } else if (v.preview?.element) {
      v.preview.element.style.display = 'block'
    }
    // 2) 兜底渲染（预览区内容可能在切模式时还是旧的）
    try {
      v.preview?.render?.(v)
    } catch {
      /* 渲染失败不影响隐藏逻辑 */
    }
  } catch (err) {
    console.warn('[MarkdownEditor] 切换到阅读态失败：', err)
  }
}

/**
 * 模式状态与切换逻辑。
 *
 * @param getEditor  取当前编辑器实例的函数
 * @param rebuild   重建编辑器的函数（(next) => Promise<void>）
 * @param getValue  取当前正文的函数（重建前要先保住内容）
 */
export function useEditorMode({ getEditor, rebuild, getValue }) {
  const mode = ref('ir')
  /** 模式切换中：重建编辑器那几百毫秒，别闪「加载中」 */
  const switching = ref(false)

  async function setMode(next) {
    const ed = getEditor()
    if (!ed || next === mode.value) return
    // 先取当前内容：重建会清空编辑器，不能丢字。
    const val = getValue()
    mode.value = next
    switching.value = true
    try {
      await rebuild(next, val)
    } catch (err) {
      // 不再静默：模式没切成功时把真实原因抛到控制台，
      // 否则「按了没反应」既没有现象也没有线索。
      console.warn('[MarkdownEditor] 模式切换失败：', err)
    } finally {
      switching.value = false
    }
  }

  return { mode, switching, setMode, modes: EDITOR_MODES }
}
