/**
 * 设置页上下文（v42 从 SettingsView.vue 抽出的组合式函数）。
 *
 * 拆分前 577 行：三组卡片的状态、十几个设置动作、模板全挤在一起。
 * 现在动作集中在这里，ai/storage/system 三组模板各成一个子组件。
 *
 * 管理区按组嵌入 `<SettingsView embedded group="ai" />` 时，
 * 每个实例各自 provide 一份上下文 —— 与拆分前每个实例各自 load 一次等价。
 */
import { ref, onMounted, inject, provide, watch } from 'vue'
import { askConfirm } from './useConfirm'
import { healthApi, settingsApi, setToken } from '../api/client'

const SETTINGS_KEY = Symbol('SETTINGS_KEY')

function createContext() {
  const toast = inject('toast')
  const refreshSignal = inject('refreshSignal')

  const settings = ref(null)
  const busy = ref(false)
  const newVaultPath = ref('')
  const autostart = ref(null)
  async function loadSettingsOnly() {
    try {
      settings.value = await settingsApi.get()
      const fresh = settings.value.vault.path
      // v58：窗口聚焦/切页会触发刷新。若用户正在输入框里改路径
      //（未提交），不能把他的输入冲掉 —— 只在新值仍是旧值时同步。
      if (!newVaultPath.value || newVaultPath.value === settings.value.vault.path) {
        newVaultPath.value = fresh
      }
    } catch {
      /* 静默：全局刷新失败不该弹窗 */
    }
  }

  /**
   * 并发加载设置页要用的四份数据（v71o，2026-11-30）。
   *
   * ## 原来为什么慢
   *
   * 四个 `await` 串行排队：
   *
   *   settings  64ms  → providers 1244ms → autostart 99ms → aiKey 1.7ms
   *
   * 总耗时是所有请求之和（约 1.4 秒以上），而 `providers` 这一个就占了九成。
   * 用户感受到的是"点设置，表单一块一块地蹦出来"。
   *
   * ## 改法
   *
   * 用 `Promise.allSettled` 并发：总耗时从**求和**变成**取最大值**。
   * 四个请求互不依赖，没有理由排队。
   *
   * `allSettled` 而不是 `all`：任何一个失败都不该让其它三个白拉。
   * 这本来就是原代码的意图（每个 try 各自 catch），只是串行时做不到 ——
   * 前面慢的会拖住后面快的，失败还会打断后续。
   */
  async function load() {
    // v58：只剩两份数据。原来还并发拉 providers（1.2 秒慢请求）与
    // aiKey（老单接口配置，已废弃），去掉后设置页明显更快。
    const [settingsRes, autostartRes] = await Promise.allSettled([
      settingsApi.get(),
      settingsApi.autostart()
    ])

    // 设置本体是唯一"失败要告诉用户"的 —— 它是整页表单的数据源，
    // 拿不到就什么都填不了。autostart 是补充信息，静默降级即可。
    if (settingsRes.status === 'fulfilled') {
      settings.value = settingsRes.value
      const fresh = settingsRes.value.vault.path
      if (!newVaultPath.value || newVaultPath.value === fresh) {
        newVaultPath.value = fresh
      }
    } else {
      toast('加载设置失败：' + (settingsRes.reason?.message || settingsRes.reason), 'error')
    }

    autostart.value = autostartRes.status === 'fulfilled' ? autostartRes.value : null
  }

  async function toggleAutostart() {
    const installed = autostart.value?.autostart?.installed
    try {
      const r = installed
        ? await settingsApi.disableAutostart()
        : await settingsApi.enableAutostart()
      toast(r.message || (installed ? '已注销开机自启' : '已注册开机自启'), 'success')
      await load()
    } catch (e) {
      toast(e.detail || e.message || '操作失败', 'error')
    }
  }

  async function setNeverSleep() {
    try {
      const r = await settingsApi.neverSleep()
      toast(r.message || '已设置', 'success')
    } catch (e) {
      toast(e.detail || e.message || '设置失败（可能需要管理员权限）', 'warn')
    }
  }

  async function toggleLan() {
    const enable = !settings.value.web.allow_lan
    try {
      const r = await settingsApi.setLan(enable)
      if (r.token) {
        setToken(r.token)
        toast('LAN 已开启，token 已保存到本地', 'success')
      } else {
        setToken('')
        toast('LAN 已关闭', 'success')
      }
      if (r.warning) toast(r.warning, 'warn')
      await load()
    } catch (e) {
      toast('操作失败：' + e.message, 'error')
    }
  }

  /** v72：LAN 开关写入配置后必须重启才真正改绑 0.0.0.0 */
  async function restartService() {
    const go = await askConfirm({
      title: '立即重启服务',
      lines: ['将保存设置并重启服务（约 3–5 秒）。', '重启期间手机和本机会短暂无法访问。'],
      okText: '确认重启',
      danger: true
    })
    if (!go) return
    try {
      await settingsApi.restart()
      toast('正在重启…', 'info')
      for (let i = 0; i < 30; i += 1) {
        await new Promise((r) => setTimeout(r, 1000))
        try {
          const h = await healthApi.get()
          if (h?.port) {
            await load()
            toast(`重启完成，手机地址：http://${h.lan_ip || h.host}:${h.port}`, 'success')
            return
          }
        } catch {
          /* 旧进程已退出，继续等新进程 */
        }
      }
      toast('自动重启未完成，请手动关闭程序后重新打开', 'error')
    } catch (e) {
      toast('自动重启失败：' + (e.message || e), 'error')
    }
  }

  async function changeVault() {
    try {
      const r = await settingsApi.setVault(newVaultPath.value)
      // v73：后端已写盘并提示需重启 —— 把这句话传到用户眼前，
      // 否则他会以为当前会话切完就万事大吉
      toast(r?.warning || 'vault 路径已更新', 'success')
      await loadVaults()
      await load()
    } catch (e) {
      toast('更新失败：' + e.message, 'error')
    }
  }

  // v71ac：最近库列表（下拉切换）+ 系统文件夹选择器
  const vaultList = ref([])

  const pickingFolder = ref(false)
  async function loadVaults() {
    try {
      const d = await settingsApi.recentVaults()
      vaultList.value = d.paths || []
      if (!newVaultPath.value && d.current) newVaultPath.value = d.current
    } catch {
      vaultList.value = newVaultPath.value ? [newVaultPath.value] : []
    }
  }
  async function pickVaultFolder() {
    pickingFolder.value = true
    try {
      const d = await settingsApi.pickFolder()
      if (d.cancelled) return
      if (!d.ok) throw new Error(d.error || '选择失败')
      newVaultPath.value = d.path
      await changeVault()
    } catch (e) {
      toast('选择文件夹失败：' + e.message, 'error')
    } finally {
      pickingFolder.value = false
    }
  }

  // v58 / T2.3：这三个全库操作改为后台 job，接口立即返回
  // `{ok, queued, job_id}`，进度看顶栏任务条 —— 不再让 HTTP 挂几分钟。
  function maintenanceToast(name, r) {
    toast(
      r.queued === false
        ? `${name}已在队列中（${r.note || '不重复排队'}）`
        : `${name}已在后台执行，进度见顶栏任务条`,
      r.queued === false ? 'warn' : 'success'
    )
  }

  async function reindex() {
    try {
      maintenanceToast('索引重建', await settingsApi.reindex())
    } catch (e) {
      toast('重建失败：' + e.message, 'error')
    }
  }

  async function scan() {
    try {
      maintenanceToast('存量扫描', await settingsApi.scan())
    } catch (e) {
      toast('扫描失败：' + e.message, 'error')
    }
  }

  async function rebuildEmbeddings() {
    try {
      maintenanceToast('向量重建', await settingsApi.rebuildEmbeddings())
    } catch (e) {
      toast('重建失败：' + e.message, 'error')
    }
  }

  async function shutdown() {
    const okStop = await askConfirm({
      title: '关闭服务',
      lines: ['确认关闭 SecondBrain 服务？', '关闭后界面将无法访问，需重新启动程序。'],
      danger: true
    })
    if (!okStop) return
    try {
      await settingsApi.shutdown()
      toast('服务已关闭', 'success')
    } catch (e) {
      toast('关闭失败：' + e.message, 'error')
    }
  }

  // 全局刷新信号（窗口聚焦 / 切页）→ 只重载设置本体
  watch(refreshSignal, () => {
    loadSettingsOnly()
  })

  onMounted(load)

  return {
    settings,
    busy,
    newVaultPath,
    autostart,
    loadSettingsOnly,
    load,
    toggleAutostart,
    setNeverSleep,
    toggleLan,
    restartService,
    changeVault,
    vaultList,
    pickingFolder,
    loadVaults,
    pickVaultFolder,
    reindex,
    scan,
    rebuildEmbeddings,
    shutdown
  }
}

/** 由页面在 setup 顶层调用：创建上下文并下发给子组件。 */
export function provideSettings() {
  const ctx = createContext()
  provide(SETTINGS_KEY, ctx)
  return ctx
}

/** 子组件调用；漏了 provide 立刻报错，不静默拿到 undefined。 */
export function useSettings() {
  const ctx = inject(SETTINGS_KEY, null)
  if (!ctx) throw new Error('useSettings() 必须在 provideSettings() 的子组件中调用')
  return ctx
}
