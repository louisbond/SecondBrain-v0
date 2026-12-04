/**
 * 编辑器的「插入文件」（v67）。
 *
 * 用户要求：「所有的编辑模式里都要有插入文件的功能」。
 * 以前只有「粘贴图片」和「拖拽图片」两条隐式路径，想插一个 PDF / docx
 * 完全没办法 —— 粘贴框只认 image/*，拖拽也只收图片。
 *
 * 现在给每个编辑态一个显式入口：
 *   · 图片 → `![[assets/x.png]]`（嵌入，直接显示）
 *   · 其它 → `[[assets/files/x.pdf]]`（链接，点击打开）
 *
 * 分流判定与落点都在后端 `/api/upload`（按扩展名），前端不重复实现规则，
 * 只看返回的 `embed`：这样以后加一种允许的扩展名，前端不用改。
 *
 * 为什么抽成 composable：MarkdownEditor.vue 已经顶到 500 行棘轮上限，
 * `useImageDrop.js` 就是同一次拆出来的先例。
 */

import { ref } from 'vue'
import { uploadApi } from '../api/client'

/**
 * @param {object} opts
 * @param {() => any} opts.editor  取当前 Vditor 实例（插入前才取，避免拿到旧引用）
 * @param {() => void} opts.onChanged  内容变了要通知父组件（v-model 同步）
 * @param {(msg: string) => void} opts.onError  失败提示
 */
export function useFileInsert({ editor, onChanged, onError }) {
  /** 隐藏的 <input type="file">，靠工具栏按钮 click() 触发 */
  const fileEl = ref(null)
  const uploading = ref(false)

  /** 打开系统文件选择器。 */
  function pick() {
    fileEl.value?.click()
  }

  /** 选完文件 → 上传 → 插到光标处（前后留换行，别把句子截断）。 */
  async function onChosen(e) {
    const file = (e.target.files || [])[0]
    // 立刻清空：否则选同一个文件第二次不会触发 change
    e.target.value = ''
    if (!file) return

    uploading.value = true
    try {
      const res = await uploadApi.screenshot(file)
      const embed = res.embed || `[[${res.relative}]]`
      editor()?.insertValue(`\n${embed}\n`)
      onChanged?.()
    } catch (err) {
      onError?.('插入文件失败：' + (err?.message || err))
    } finally {
      uploading.value = false
    }
  }

  return { fileEl, uploading, pick, onChosen }
}
