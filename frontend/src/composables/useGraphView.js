/**
 * 整合区「知识图谱」的状态与加载（v69d 从 HomeView 抽出）。
 *
 * 抽出的原因：HomeView 加完颜色组后 516 行，超了前端 500 行棘轮。
 * 这一块是自洽的（图谱数据 + 选中节点 + 显示参数），
 * 与文件树 / 搜索只通过 `activeNotePath` 这一个 ref 交互。
 *
 * @param {object} deps
 * @param {import('vue').Ref<string>} deps.activeNotePath 当前聚焦的笔记路径（与文件树共用）
 * @param {(msg: string, type?: string) => void} deps.toast
 */
import { computed, ref } from 'vue'

import { workbenchApi } from '../api/client'
import { usePersisted } from './usePersisted'

/**
 * 图谱显示参数的默认值。
 *
 * v69f：这里**全部持久化**（用户要求「所有的设置都应该具有上一次改动的记忆，
 * 不受软件重启影响」）。以前注释写的是"纯前端参数不落库，下次进页面回默认"
 * —— 那是当时的取舍，现在按用户口径改掉：调过的过滤/颜色组/滑块都记住。
 */
const DEFAULT_VIEW = {
  q: '',
  showTags: true,
  showAttachments: true,
  showOrphans: true,
  arrows: true,
  textOpacity: 0.85,
  labelScale: 1,
  nodeScale: 1,
  linkWidth: 1,
  repel: 1,
  linkDist: 1,
  playToken: 0,
  // v69d：颜色组（见 components/graph/ColorGroups.vue）
  colorGroups: [],
  partitionColors: []
}

export function useGraphView({ activeNotePath, toast }) {
  const graph = ref({ nodes: [], edges: [], stats: {} })
  const loadingGraph = ref(false)

  /**
   * 图谱显示参数（持久化）。
   *
   * `playToken` 是唯一例外：它只是"播放动画"的计数器，
   * 存下来会让下次进页面自动触发一次动画（用户没点也动，像 bug）。
   * 所以保存时把它排除掉 —— 见下面的 persistOpts。
   */
  const graphView = usePersisted('graph.view', DEFAULT_VIEW, {
    validate: (v) => !!v && typeof v === 'object' && !Array.isArray(v),
    // 落盘前剔除 playToken（读取时补回 0）
    omit: ['playToken']
  })
  graphView.value.playToken = 0

  /**
   * 库里实际存在的分区路径（颜色组「按分区上色」的选项来源）。
   *
   * 从图谱节点里取而不是再打一个接口：图谱本来就带着 partition 节点，
   * 多打一次 `/api/vocab` 会多一次串行等待，而这里只用来列色块。
   * 排序后返回，保证每次打开面板的顺序一致。
   */
  const graphPartitions = computed(() =>
    (graph.value.nodes || [])
      .filter((n) => n.kind === 'partition' && n.path)
      .map((n) => String(n.path))
      .sort((a, b) => a.localeCompare(b, 'zh'))
  )

  async function loadGraph() {
    loadingGraph.value = true
    try {
      // 走 api client（统一超时 + LAN token + 错误归一）。
      // 以前是裸 fetch：401/500 时把 `{detail: ...}` 当成图谱数据，
      // Graph3D 拿到空数组，页面只显示「暂无图谱数据」，没人知道是请求失败。
      const g = await workbenchApi.graph(400)
      graph.value = { nodes: g.nodes || [], edges: g.edges || [], stats: g.stats || {} }
    } catch (e) {
      toast('图谱加载失败：' + e.message, 'error')
    } finally {
      loadingGraph.value = false
    }
  }

  /**
   * 点图谱节点：联动右侧文件树（展开 + 高亮 + 滚动），不跳走页面。
   *
   * v71z：这个函数现在由 HomeView 直接调 `openNote` 走路由了，
   * 但保留它是因为「单击节点 → 文件树跟着跳」这个联动仍然需要。
   * `graphSel` 那个「已选中」提示条已删（它只在这里赋值，等于永不显示）。
   */
  function openGraphNode(node) {
    if (!node) return
    if ((node.kind === 'note' || node.kind === 'manuscript') && node.path) {
      activeNotePath.value = node.path
    }
  }

  return {
    graph,
    loadingGraph,
    graphView,
    graphPartitions,
    loadGraph,
    openGraphNode
  }
}
