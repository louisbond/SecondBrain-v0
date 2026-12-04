<script setup>
/**
 * 常规设置（v0.13 精简：配置类入口下放到采集区 / 看板）。
 *
 * v0.13（v45 用户要求）：
 *   · 「平台适配能力」→ 迁到看板（`components/stats/AdapterPanel.vue`）
 *   · 「AI 链路 / API 密钥」→ v73 回到本页「本地与解析」组
 *     （组件写好了却一直没人挂载，用户根本找不到入口）
 *   · 「总结模型档案 / 识别设置 / 转写模型」→ 迁到采集区（`workbench/CollectSettings.vue`）
 *   · 「个人创作 / 面向接口模板」→ 迁到采集区（同上）
 *
 * 这里只剩**系统级**设置：索引维护、Vault 目录、网络 / 自启与电源 / 服务。
 * 判断标准：与「怎么用这个知识库」相关的配置都跟着使用场景走，
 * 只有「程序装在哪、怎么起、索引怎么修」才留在设置里。
 */
import { provideSettings } from '../../composables/useSettings'
import SettingsStorage from '../settings/SettingsStorage.vue'
import SettingsSystem from '../settings/SettingsSystem.vue'
import LocalModelPanel from '../../components/stats/LocalModelPanel.vue'
import AiChainPanel from '../../components/stats/AiChainPanel.vue'
import CookiePanel from '../../components/settings/CookiePanel.vue'
import VaultPanel from './VaultPanel.vue'

// SettingsStorage / SettingsSystem 内部用 useSettings()，必须有上层 provide
const { settings } = provideSettings()
</script>

<template>
  <div class="general-stack">
    <!--
      v49：不再挂「提示词与模板」三页签 —— 用户明确指出常规设置里
      不需要「解析 / 个人创作 / 面向接口」，这些都在各自使用页面改：
        · 解析模板    → 加工区「创作要求」的模板列表（增删 + 粘贴正文）
        · 个人创作模板 → 原创区的空模板行（增删）
        · 面向接口提示词 → 采集区「排版提示词」（基础排版走规则，
          自定义提示词走模型，作用一致且位置更贴近使用场景）
    -->

    <!--
      v68：本地模型设置（原在看板）迁到这里。

      ## v71x（用户 2026-11-30 第二次）

      先说明链路分工：**创作走 API，其余（标签建议/智能检索/报表）走
      本机 ollama** —— 用户原话是「时间长点没关系（但得让人看到进度）」，
      不是要一刀切停用。

      所以这块恢复渲染 `LocalModelPanel`：ollama 实测是好的
      （qwen3.5-9b 已装、能正常推理，35 token / 19.5 秒）。
      之前"用不了"的真因是**前端 30 秒超时**，不是模型坏了。

      进度已补齐（`AIService._with_activity`），慢任务能在顶栏看到
      「AI 处理中 · 生成标签建议 ↻ 00:45」。

      v72b：低频高级设置收进折叠组，默认只展开第一组；组件全部保留挂载。
    -->
    <details class="cfg-group" open>
      <summary>本地与解析</summary>
      <div class="cfg-group-body">
        <LocalModelPanel />
        <!-- v73：AI 链路 / 密钥面板写好后一直没挂载，现在回到设置页 -->
        <AiChainPanel />
        <!--
          v70（用户 2026-11-22）：「常规设置加个配置 cookie 的，解决拿不到字幕
          的问题，最好方便点，例如能扫码导入的」。
          B 站匿名请求拿不到字幕列表 → 之前所有视频只能走语音转写。
        -->
        <CookiePanel />
      </div>
    </details>

    <details class="cfg-group">
      <summary>数据与索引</summary>
      <div class="cfg-group-body">
        <!-- 存量笔记索引（scan / 批量补 AI），原来只有后端没有界面 -->
        <VaultPanel />
        <!-- settings 未加载时 SettingsStorage 会直接读 settings.vault 抛错 -->
        <SettingsStorage v-if="settings" />
        <div v-else class="card dim" style="font-size: calc(12.5px * var(--fs-scale, 1))">正在加载系统配置…</div>
      </div>
    </details>

    <details class="cfg-group">
      <summary>系统与服务</summary>
      <div class="cfg-group-body">
        <SettingsSystem v-if="settings" />
        <div v-else class="card dim" style="font-size: calc(12.5px * var(--fs-scale, 1))">正在加载系统配置…</div>
      </div>
    </details>
  </div>
</template>

<style scoped>
/* v72b：低频设置分组折叠，避免常规设置一页堆十张卡 */
.cfg-group {
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  padding: 8px 10px;
}
.cfg-group > summary {
  cursor: pointer;
  font-size: calc(12.5px * var(--fs-scale, 1));
  font-weight: 600;
  color: var(--text-dim);
  padding: 2px 0;
}
.cfg-group-body {
  display: flex;
  flex-direction: column;
  gap: 14px;
  margin-top: 10px;
}
.general-stack {
  display: flex;
  flex-direction: column;
  gap: 14px;
}
</style>
