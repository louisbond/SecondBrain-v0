<script setup>
/**
 * 设置 · 系统组（v42 从 SettingsView.vue 拆出）。
 *
 * 状态与动作来自注入上下文，本组件只负责渲染与绑定。
 *
 * v0.7.5：网络卡片改成「能直接照着做」。之前只显示 127.0.0.1:7688，
 * 用户拿手机输这个地址必然失败 —— 回环地址在手机上指向手机自己。
 * 现在直接给出局域网 IP、可复制的带 token 链接，以及防火墙/重启提示。
 */
import { computed, inject } from 'vue'
import { useSettings } from '../../composables/useSettings'

const { settings, autostart, toggleLan, restartService, toggleAutostart, setNeverSleep, shutdown } =
  useSettings()
const toast = inject('toast')
const firewallCmd = computed(() => {
  const port = settings.value?.web?.actual_port || settings.value?.web?.port || 7688
  return `netsh advfirewall firewall add rule name="SecondBrain LAN" dir=in action=allow protocol=TCP localport=${port}`
})

/** 剪贴板：LAN 下是 http:// 非安全上下文，navigator.clipboard 不可用，要有兜底。 */
async function copyText(text, label) {
  if (!text) return
  let ok
  try {
    await navigator.clipboard.writeText(text)
    ok = true
  } catch {
    const el = document.createElement('textarea')
    el.value = text
    el.style.position = 'fixed'
    el.style.opacity = '0'
    document.body.appendChild(el)
    el.select()
    try {
      ok = document.execCommand('copy')
    } catch {
      ok = false
    }
    el.remove()
  }
  toast?.(ok ? `已复制${label || ''}` : `复制失败，请手动选中：${text}`, ok ? 'success' : 'error')
}
</script>

<template>
  <div class="settings-group">
    <!-- 网络 -->
    <div class="card">
      <div class="card-title"><span>⊕</span> 网络</div>
      <div class="row wrap">
        <label class="row" style="margin: 0; cursor: pointer">
          <input
            type="checkbox"
            :checked="settings.web.allow_lan"
            style="width: auto"
            @change="toggleLan"
          />
          允许局域网访问（默认关闭；开启时强制 token 校验）
        </label>
        <div class="spacer" style="flex: 1"></div>
        <span class="badge"
          >本机 127.0.0.1:{{ settings.web.actual_port || settings.web.port }}</span
        >
      </div>

      <div
        v-if="settings.web.port_mismatch && settings.web.actual_port !== settings.web.port"
        class="alert warn"
        style="margin-top: 8px"
      >
        端口被占用，已顺延到 {{ settings.web.actual_port }}（配置里是 {{ settings.web.port }}）。
        手机必须用新端口的地址。
      </div>

      <div v-if="settings.web.restart_required" class="alert warn" style="margin-top: 8px">
        配置已改为允许局域网，但当前仍监听 127.0.0.1。
        <button class="btn sm" @click="restartService">立即重启</button>
      </div>

      <div class="lan-box">
        <div class="field-label">手机 / 其他设备访问地址（同一个 Wi-Fi）</div>
        <div class="row wrap">
          <code class="mono url">{{ settings.web.lan_url || '未检测到局域网 IP' }}</code>
          <button
            class="btn sm"
            :disabled="!settings.web.lan_url"
            @click="copyText(settings.web.lan_url, '地址')"
          >
            复制
          </button>
        </div>

        <!-- v47：黄框警告改成普通灰字 —— 这是使用提示，不是错误 -->
        <div class="hint dim">
          手机访问要用上面这个 192.168.x.x / 10.x.x.x 地址；127.0.0.1 只指向设备自己。
        </div>

        <div
          v-if="settings.web.allow_lan && settings.web.share_url"
          class="row wrap"
          style="margin-top: 8px"
        >
          <button class="btn sm" @click="copyText(settings.web.share_url, '手机链接')">
            一键复制带 token 的手机链接（推荐）
          </button>
          <code class="mono dim" style="font-size: calc(10.5px * var(--fs-scale, 1))">
            {{ settings.web.share_url.replace(/token=.*/, 'token=…') }}
          </code>
          <button class="btn ghost sm" @click="copyText(settings.web.lan_url, '纯地址')">
            复制纯地址（不带 token）
          </button>
        </div>

        <details class="lan-help" style="margin-top: 10px">
          <summary class="dim">手机连不上？按顺序排查 4 步</summary>
          <div class="hint dim" style="margin-top: 6px">
            ① 手机和电脑在同一个 Wi-Fi（不要用访客网络，关闭 AP 隔离）。<br />
            ② 用上面的
            <b>局域网 IP + 实际端口 {{ settings.web.actual_port || settings.web.port }}</b
            >， 不要输 127.0.0.1；端口被占顺延后要用新端口；多网卡/VPN 可换其他 IP 试。<br />
            ③ Windows 防火墙允许 <b>SecondBrain.exe</b> 通过「专用网络」，或管理员 PowerShell
            执行：<br />
            <code class="mono">{{ firewallCmd }}</code>
            <button class="btn ghost sm" @click="copyText(firewallCmd, '防火墙命令')">
              复制命令
            </button>
            <br />④ 360 / 腾讯管家 / 火绒等安全软件同样放行；改完 LAN
            必须点「立即重启」并重新注册开机自启。
          </div>
        </details>
      </div>

      <div class="hint dim" style="margin-top: 8px">
        批量任务运行时建议接通电源，并让电源策略保持不休眠。
      </div>
    </div>

    <!-- 开机自启 & 电源 / 程序服务：低频操作收进折叠，网络卡保持首屏 -->
    <details class="sys-more">
      <summary>开机自启、电源与程序服务 ▾</summary>
      <!-- 开机自启 & 电源 -->
      <div class="card">
        <div class="card-title"><span>⏻</span> 开机自启与电源</div>
        <div class="row">
          <span class="muted">开机自启：</span>
          <span class="badge" :class="autostart?.autostart?.installed ? 'ok' : ''">
            {{ autostart?.autostart?.installed ? '已注册' : '未注册' }}
          </span>
          <div class="spacer" style="flex: 1"></div>
          <button class="btn" @click="toggleAutostart">
            {{ autostart?.autostart?.installed ? '注销开机自启' : '注册开机自启' }}
          </button>
        </div>
        <div class="hint dim" style="margin-top: 8px">
          {{
            autostart?.power?.message || '休眠或关机时服务下线，转写队列会暂停（唤醒后自动续跑）。'
          }}
        </div>
        <div class="row wrap" style="margin-top: 8px">
          <button class="btn sm" @click="setNeverSleep">设置为接通电源时不睡眠</button>
          <span class="dim" style="font-size: calc(11.5px * var(--fs-scale, 1))">
            {{ (autostart?.power?.howto || []).join('；') }}
          </span>
        </div>
      </div>

      <!-- 程序服务：这里说的「服务」是 SecondBrain 自己的后台进程，不是数据库 -->
      <div class="card">
        <div class="card-title"><span>⏹</span> 程序服务</div>
        <div class="row wrap">
          <button class="btn danger" @click="shutdown">关闭程序服务</button>
        </div>

        <details class="card-note">
          <summary>数据库文件（SQLite）</summary>
          <div class="mono" style="margin-top: 4px; word-break: break-all">
            {{ settings.paths.db_path }}
          </div>
        </details>
      </div>
    </details>
  </div>
</template>

<style scoped>
.sys-more {
  margin-top: 2px;
}
.sys-more > summary {
  cursor: pointer;
  font-size: calc(12px * var(--fs-scale, 1));
  color: var(--text-dim);
  padding: 4px 0;
}
.sys-more .card {
  margin-top: 10px;
}
.card-note summary {
  cursor: pointer;
  font-weight: 600;
}
.lan-box {
  margin-top: 12px;
  padding: 12px;
  border-radius: var(--radius-md);
  background: var(--bg-elevated, rgba(255, 255, 255, 0.03));
  border: 1px solid var(--border, rgba(255, 255, 255, 0.08));
}

.field-label {
  font-size: calc(12px * var(--fs-scale, 1));
  color: var(--text-2, #a0a6b8);
  margin-bottom: 6px;
}

.url {
  flex: 1 1 220px;
  min-width: 0;
  font-size: calc(13px * var(--fs-scale, 1));
  color: var(--accent, #6c8cff);
  word-break: break-all;
  user-select: all;
}

.hint {
  margin-top: 8px;
  font-size: calc(11.5px * var(--fs-scale, 1));
  line-height: 1.6;
  color: var(--text-dim, #6b7387);
}

.danger-hint {
  color: var(--warn);
}

.ok-hint {
  color: var(--ok, #34d399);
}

.card-note {
  margin-top: 12px;
  padding-top: 10px;
  border-top: 1px dashed var(--line, #33353d);
  font-size: calc(11.5px * var(--fs-scale, 1));
  line-height: 1.75;
  color: var(--text-dim, #9a9daa);
}
</style>
