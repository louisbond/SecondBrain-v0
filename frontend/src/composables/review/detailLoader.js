/**
 * 正文加载（v70c 从 useWorkbenchReview.js 抽出）。
 *
 * 抽出的原因：本功能加完后 useWorkbenchReview.js 超过 500 行棘轮。
 *
 * ## 这里踩过的坑（用户 2026-11-23 第二次报「审阅区还是没有内容」）
 *
 * 审阅区有两个加载动作：
 *   ① `loadList()`   刷列表（review/reviewPoll.js，3 秒一次）
 *   ② `loadDetail()` 拉当前条目的正文
 *
 * 以前轮询**只做①**。于是素材从 `extracting` 变成 `extracted` 时，
 * 列表和徽标都更新了，右边内容框却还是旧的（空态/占位），
 * 用户必须手动点一下文件名才看得到转写结果 —— 表现就是"文本还是没有显示"。
 *
 * 判定"什么时候该重拉"的纯函数在 review/stageWatch.js（那边不依赖浏览器 API，
 * 可以在 node 里直接测 —— 这条规则错过一次，必须有测试锁住）。
 */

import { ref } from 'vue'
import { itemsApi } from '../../api/client'

/**
 * 造一对 `(detail, loadingDetail, loadedId, loadDetail)`。
 *
 * 为什么用工厂而不是直接 export 函数：正文与加载态是**每个审阅上下文
 * 独一份**的状态，不能做成模块级单例。
 *
 * @param {object} opts
 * @param {import('vue').Ref<string>} opts.err 出错文案写回这个 ref
 */
export function createDetailLoader({ err }) {
  const detail = ref(null)
  const loadingDetail = ref(false)
  /** 已加载正文对应的条目 id：切换条目时才重新拉，避免重复请求。 */
  const loadedId = ref(null)
  // v58：并发加载序号，丢弃迟到响应（同 useReview 的 selectSeq）
  let loadSeq = 0

  async function loadDetail(id) {
    if (!id) {
      loadSeq += 1
      detail.value = null
      loadedId.value = null
      return
    }
    // v70x（用户 2026-11-24）：「文件名要和原文对的上，不然原文区不就成了假的」。
    //
    // 截图实证：选中「22岁中国小伙…」（1734 字），原文框里却是
    // 「鸽子汤为啥都没喝」（656 字，上一条的内容）—— 文件名和正文对不上。
    //
    // 根因：切条目时 detail 还是**上一条**的值，要等 itemsApi.content(id)
    // 返回才替换。这个 await 期间界面就把旧正文当成新条目的正文显示了，
    // 而元信息行（字数/标题）已经切到新条目 → 两个数字打架、内容张冠李戴。
    //
    // 修法：切条目时**立刻把 detail 清空**（配合 loading 态显示「加载中…」），
    // 宁可空白一瞬也不显示错的正文。这是"数据正确性 > 视觉连续性"的取舍：
    // 闪一下可以接受，"给错内容"会让人怀疑整个软件。
    // v58：竞态 token —— 切条目时 +1，迟到响应发现自己不是最新的一次就丢弃。
    // 原来只做了 await 前清空，await 后仍会把 A 的正文写进 B 的选中态，
    // 并把 loadedId 改成 A —— 后续轮询认为正文已是 A 的，不再重拉 B。
    const seq = ++loadSeq
    if (loadedId.value !== id) {
      detail.value = null
      loadedId.value = null
    }
    loadingDetail.value = true
    try {
      const data = await itemsApi.content(id)
      if (seq !== loadSeq) return  // 期间又切了条目，丢弃这次迟到响应
      detail.value = data
      loadedId.value = id
      // v70m：**成功后要清掉上一次的错误**。
      // 以前 err 只会被写、从不被清 —— 读失败一次之后那句红字永久挂在
      // 审阅区上（用户截图里「读取审阅列表失败：条目不存在」就是这么来的），
      // 而且它其实是"读正文"失败，被当成了"读列表"失败。
      err.value = ''
    } catch (e) {
      if (seq !== loadSeq) return  // 迟到的失败也不该写错误态
      // 只有 404（条目真的没了）才值得提示；其他情况让列表那条路去报
      const msg = String(e.message || e).slice(0, 80)
      err.value = msg.includes('条目不存在') ? '' : msg
      detail.value = null
      loadedId.value = null
    } finally {
      if (seq === loadSeq) loadingDetail.value = false
    }
  }

  return { detail, loadingDetail, loadedId, loadDetail }
}
