<script setup>
/**
 * 管理区 → 组件页签（包装 SettingsComponents，保持页签组件自治约定）。
 *
 * 为什么多这一层：ManageView 的页签组件都放在 views/manage/ 下，
 * 且根节点约定为 .manage-section（自带 flex:1 + 内部滚动），
 * 与 SettingsView 里的用法不同，所以这里做一层壳而不是直接复用。
 */
import SettingsComponents from '../settings/SettingsComponents.vue'
</script>

<template>
  <div class="manage-section">
    <SettingsComponents />
  </div>
</template>

<style scoped>
.manage-section {
  flex: 1;
  min-height: 0;
  overflow: auto;
}
</style>
