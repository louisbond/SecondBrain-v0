import { ref } from 'vue'

/**
 * 上传失败的跨模块登记处（v72c）。
 *
 * 为什么单独一个文件：HTTP 400/429 的上传根本没建 item，后端
 * `/api/workbench/status` 的 `stats.fail` 数不到它们 —— 用户明明刚传失败
 * 一个 135MB 文件，顶部任务条却显示全 0。这里让 useMediaUpload 写、
 * useGlobalTasks 读，两边不互相 import 整块逻辑。
 */
const uploadFailures = ref([])

/** 登记失败（同名只留最新一条，最多 20 条防内存膨胀）。 */
export function reportUploadFailure(name, detail) {
  uploadFailures.value = [
    {
      name: String(name || '未命名文件'),
      detail: String(detail || '').slice(0, 200),
      at: Date.now()
    },
    ...uploadFailures.value.filter((f) => f.name !== name)
  ].slice(0, 20)
}

/** 上传成功后清掉同名失败，避免改完又传成功还挂着红点。 */
export function clearUploadFailure(name) {
  uploadFailures.value = uploadFailures.value.filter((f) => f.name !== name)
}

/** 失败项伪装成 item，供任务条浮层复用现有渲染。 */
export function failureItems() {
  return uploadFailures.value.map((f) => ({
    id: `upload-${f.at}`,
    title: f.name,
    status: 'upload_failed',
    state: 'fail',
    error_reason: f.detail
  }))
}

export { uploadFailures }
