/**
 * Vault 版本号（v58）。
 *
 * 用户反馈：审阅通过后文件已经写进 vault，但首页的文件列表与知识图谱不刷新，
 * 得手动点「刷新」才看得到。这里用一个全局自增版本号做「入库后通知」：
 * 任何写 vault 的动作（审阅通过 / 排版入库 / 手工新建）调 `bumpVault()`，
 * 关心 vault 的页面 `watch(vaultVersion)` 重新拉数据即可。
 */
import { ref } from 'vue'

export const vaultVersion = ref(0)

export function bumpVault() {
  vaultVersion.value += 1
}
