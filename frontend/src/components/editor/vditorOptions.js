/**
 * Vditor 的构造选项（v67 从 MarkdownEditor 抽出）。
 *
 * 抽出的原因：MarkdownEditor.vue 顶到 500 行棘轮上限，而这段是
 * **一次性的静态配置 + 三个回调桩**，跟组件生命周期没关系。
 * 和 `vditorSetup.js`（主题/斜杠表）是邻居，但职责不同：
 * 那个管"长什么样"，这个管"怎么构造一个编辑器实例"。
 */

import { CONTENT_THEME_PATH, SLASH, VEDITOR_CDN, chromeTheme } from './vditorSetup'
import { TOOLBAR_FULL, createToolItems } from '../../composables/useEditorTools'

// v71ad：20 项清单与自定义按钮实现都在 composables/useEditorTools.js。
// `ordered` 是 Vditor 3.11 不认识的名字（会抛 TypeError），已换成 `ordered-list`。

/** `/` 斜杠命令的补全项。纯函数，抽出来便于单独测。 */
function slashHint(key) {
  const needle = String(key || '').toLowerCase()
  return SLASH.filter(
    (it) => !needle || it.key.toLowerCase().includes(needle) || it.value.includes(needle)
  ).map((it) => ({
    value: it.value,
    html: `<span class="sb-slash">${it.key}</span>`
  }))
}

/**
 * 构造 Vditor 的 options 对象。
 *
 * @param {object} p
 * @param {boolean} p.compact      紧凑模式：不要工具栏
 * @param {boolean} p.readonly     只读
 * @param {string}  p.mode         当前模式（ir / sv / preview）
 * @param {string}  p.minHeight    最小高度
 * @param {string}  p.placeholder  占位文案
 * @param {'dark'|'light'} p.theme 站点主题
 * @param {Array<string|object>} [p.toolbar] 工具栏档位（默认完整 20 项）
 * @param {object}  p.handlers     { onInput, onAfter, tools }
 */
export function buildVditorOptions(p) {
  const TOOLS = createToolItems(p.handlers.tools)
  return {
    height: p.compact ? 'auto' : '100%',
    minHeight: p.minHeight,
    // 'preview' 一律用 'sv' 起步（Vditor 3.11 没有 preview 模式，
    // 直接传会落进 sv 分支且让 Undo 模块访问不存在的 this['preview']）。
    mode: p.readonly || p.mode === 'preview' ? 'sv' : p.mode,
    theme: chromeTheme(p.theme),
    placeholder: p.placeholder,
    cache: { enable: false },
    cdn: VEDITOR_CDN,
    preview: {
      theme: { current: p.theme, path: CONTENT_THEME_PATH },
      /*
       * v71j（用户 2026-11-29）：「实时模式下左边不显示内容」。
       *
       * ## 根因（CDP 实测，不是猜的）
       *
       * Vditor 默认 `preview.mode = 'both'` —— **ir 模式也会把
       * `.vditor-sv` 那一栏打开**，和 `.vditor-ir` 左右并排：
       *
       *     实测「切源码再切回实时」：
       *       .vditor-sv  display=block  w=518  textLen=0   ← 空的源码栏
       *       .vditor-ir  display=block  w=499  textLen=21  ← 真内容被挤到右边
       *
       * 用户看到的就是"左半边空的、右边有内容"。字一直在 ir 里，
       * 只是被一栏空的 sv 占了左半屏。
       *
       * ## 为什么以前没暴露
       *
       * 以前 `rebuild()` 末尾调 `fresh.setPreviewMode('editor')` 想"只留编辑区"。
       * 但看 `ts/ui/setPreviewMode.ts` 的实现，`'editor'` 分支是：
       *
       *     vditor.sv.element.style.display = "block";   // ← 无条件打开 sv！
       *     vditor.preview.element.style.display = "none";
       *
       * 它的语义是「**源码模式下**不要预览分栏」，不是"隐藏 sv"。
       * 而 `setEditMode` 的 ir 分支本来已经 `sv.style.display='none'` ——
       * 我们自己那一下又把它打开了。**修 A 造成 B**。
       *
       * ## 现在
       *
       * 在**构造时**就把 mode 定成 `'editor'`（`setEditMode` 会据它决定
       * 是否打开预览栏），并删掉运行时那次 `setPreviewMode` 调用。
       * ir 模式就只剩 ir 一栏，sv / preview 都保持 none。
       *
       * 注意：这个选项只影响"预览栏是否与编辑器并排"，不影响
       * `applyPreviewOnly`（阅读模式自己管子节点显隐）。
       */
      mode: 'editor',
      /*
       * v71g（用户 2026-11-28）：「编辑模式中的这个没用，去掉」。
       *
       * 截图里那排 Desktop / Tablet / Mobile/Wechat / 旋转 / 知 是
       * Vditor 的**预览宽度切换**（`preview.actions`）。它模拟的是
       * "这段内容在手机/平板上看起来怎样"，对纯 markdown 笔记没有意义 ——
       * 笔记是给自己看的，不涉及响应式排版。
       *
       * 空数组 = 整排不渲染（Vditor 内部 `case "desktop"/"tablet"...`
       * 那段不会执行到）。
       */
      actions: [],
      // v71ad：==高亮== 的阅读态渲染开关（按钮在 useEditorTools 里自己写）
      markdown: { mark: true }
    },
    toolbar: p.compact || p.readonly ? [] : (p.toolbar || TOOLBAR_FULL).map((t) => TOOLS[t] || t),
    counter: { enable: false },
    outline: { enable: false, position: 'left' },
    hint: {
      delay: 80,
      extend: [{ key: '/', hint: slashHint, format: (value) => value }]
    },
    input: p.handlers.onInput,
    after: p.handlers.onAfter
  }
}
