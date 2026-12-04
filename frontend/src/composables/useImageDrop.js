/**
 * 编辑器的图片粘贴 / 拖拽（v48 抽出）。
 *
 * 抽出的原因：MarkdownEditor.vue 顶到 500 行硬上限。
 * 逻辑本身没变 —— 粘贴或拖入图片时上传，插进正文里。
 */
export function useImageDrop({ upload, onError }) {
  async function uploadImage(file) {
    try {
      await upload(file)
    } catch (err) {
      onError?.(`图片上传失败：${err?.message || err}`)
    }
  }

  function onPaste(e) {
    const items = e.clipboardData?.items
    if (!items) return
    for (const item of items) {
      if (item.type?.startsWith('image/')) {
        const file = item.getAsFile()
        if (file) {
          e.preventDefault()
          uploadImage(file)
        }
        return
      }
    }
  }

  function onDrop(e) {
    const file = e.dataTransfer?.files?.[0]
    if (file && file.type?.startsWith('image/')) {
      e.preventDefault()
      uploadImage(file)
    }
  }

  return { onPaste, onDrop }
}
