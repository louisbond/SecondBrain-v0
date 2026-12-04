<script setup>
/**
 * 能力卡（批次 8）—— 这台机器现在能做什么。
 *
 * 为什么单独一张卡而不是塞进自检卡：
 *  · 自检卡（`/api/diagnostics`）回答「**现在有没有出问题**」，
 *    要跑 DNS/代理/Web 探测，几十秒，还得手动点；
 *  · 这张卡回答「**能不能用、不能用是为什么**」，进程内判断，毫秒级。
 *
 * 两者最容易混的是 OCR：自检卡的「组件就绪」只说明包在，
 * 这里会额外带出引擎初始化失败的原文（打包漏 config.yaml 时就是这样静默失效的）。
 *
 * 只读，不修数据；「⟳」重探一次（装完组件不用重启程序）。
 */
import { computed } from 'vue'
import { useCapabilities } from '../../composables/useCapabilities'

const { caps, refresh, fetchedAt } = useCapabilities()

/*
 * ---------------- v71j：每行标注「实测 / 仅配置」----------------
 *
 * 用户 2026-11-29：「能力卡片感觉不稳定，和摆设差不多」。
 *
 * 他的判断是对的，而且原因不是界面不好看，是**这张卡在撒谎**：
 * 七行全是同一个绿点，看起来"都验过了、现在都能用"，实际上只有一半
 * 是真的探测过。看后端 `app/services/capabilities.py` 的模块注释就清楚：
 *
 *   · ASR       → 真 import faster-whisper；模型在不在真查文件系统   [实测]
 *   · vault     → 真去写一下目录                                      [实测]
 *   · config    → 真解析 config.toml                                  [实测]
 *   · OCR       → **不初始化引擎**（要 1~2 秒），只看包能不能 import
 *                 + 历史上有没有 engine_error                        [仅配置]
 *   · embedding → 只看 `backend != 'hash'`，**不加载模型**            [仅配置]
 *   · LLM       → 只看有没有档案和 base_url，**不做连通性测试**
 *                 （要 3~10 秒，还会唤醒本地模型）                    [仅配置]
 *   · 队列      → 前端写死 `true`，从没探测过                          [占位]
 *
 * 所以「OCR 绿色」只代表"包装上了"，不代表此刻能识别图；「AI 接口绿色」
 * 只代表"填了配置"，不代表接口通。用户遇到"显示可用但一点就报错"，
 * 自然觉得这张卡是摆设。
 *
 * 现在每行带一个来源标签，让"我验过了"和"我只看了配置"在视觉上分开。
 * 这比把每行都改成真探测更诚实也更快 —— 真跑一次 LLM 连通性要 10 秒，
 * 放进这个毫秒级卡片里会让整张卡变慢 10 秒。
 */
const SOURCE_LABEL = {
  live: '实测',
  config: '仅配置',
  stub: '未探测'
}

const items = computed(() => {
  const d = caps.value
  if (!d) return []
  const rows = []
  /**
   * @param {string} key
   * @param {string} label
   * @param {boolean} ok
   * @param {string} detail
   * @param {string} [hint]
   * @param {'live'|'config'|'stub'} [source] 这一行的结论是怎么来的
   */
  const add = (key, label, ok, detail, hint = '', source = 'config') => {
    rows.push({
      key,
      label,
      ok: Boolean(ok),
      detail: detail || (ok ? '' : '不可用'),
      hint,
      source
    })
  }

  /*
   * 配置本身放在**第一位**：它回答的是「你改的设置到底生效了没有」，
   * 比任何单项能力都更根本。
   *
   * 为什么必须有这一行：`config.toml` 一旦语法错误，原来的行为是
   * **整份配置回退默认值**，界面上只字不提 —— 用户会看到"我明明把
   * 采集上限改成 4 了，怎么还是 50"，然后怀疑软件有 bug。
   * 2026-11-26 我自己就被这个坑了半天。
   */
  const cfg = d.config || {}
  if (cfg.problems && cfg.problems.length) {
    add('config', '配置文件', false, cfg.reason, cfg.path, 'live')
  } else if (cfg.ok) {
    add('config', '配置文件', true, '语法正常，设置已生效', '', 'live')
  }

  add(
    'asr',
    '语音转写',
    d.asr?.available,
    d.asr?.available
      ? `${d.asr.model} · 同时 ${d.asr.workers} 个${d.asr.model_local ? '' : ' · 模型未下载'}`
      : d.asr?.reason,
    d.asr?.hint,
    // ASR：真 import 了 faster-whisper，模型在不在也真查了文件系统
    'live'
  )
  add(
    'ocr',
    '画面文字',
    d.ocr?.available,
    d.ocr?.available ? `${d.ocr.engine} · ${d.ocr.auto_trigger}` : d.ocr?.reason,
    // OCR：后端**不主动初始化引擎**（要读模型 1~2 秒），只判"包在不在"
    // + 历史 engine_error。绿色只说明包装上了，首次真识别仍可能失败。
    'config'
  )
  add(
    'embedding',
    '语义检索',
    d.embedding?.available,
    d.embedding?.available ? `${d.embedding.backend} · ${d.embedding.dim} 维` : d.embedding?.reason,
    // 语义检索：只看 backend != 'hash'，**不加载模型**验证能否算向量
    'config'
  )
  add(
    'llm',
    'AI 接口',
    d.llm?.configured,
    d.llm?.configured ? `${d.llm.profiles} 个档案 · ${d.llm.provider}` : d.llm?.reason,
    // AI 接口：只看有没有档案和 base_url，**不做连通性测试**
    // （要 3~10 秒，且会唤醒本地 ollama）。绿色 = 配置填了，不代表接口通。
    'config'
  )
  add(
    'vault',
    '笔记库',
    d.vault?.writable,
    d.vault?.writable ? `可写 · ${d.vault.path}` : d.vault?.reason,
    // 笔记库：真去写一下目录，能写才是真的可用
    'live'
  )
  const q = d.queue || {}
  add(
    'queue',
    '任务队列',
    true,
    `上限 ${q.limit || '不限'} 个素材 · 当前排队 ${q.pending_items || 0} 个`,
    // 这一行原本写死 `true`，**从来没被探测过**，永远绿 ——
    // 队列真挂了（worker 线程死掉）这里也照样显示"可用"。
    // 现在如实标成「未探测」，它只是个计数窗口。
    'stub'
  )
  return rows
})

const badCount = computed(() => items.value.filter((i) => !i.ok).length)

/** 探测时间距今多久（分钟）。没有时间戳 → null。 */
const probeText = computed(() => {
  const t = Number(fetchedAt.value || 0)
  if (!t) return ''
  const mins = Math.floor((Date.now() - t) / 60000)
  if (mins < 1) return '刚刚探测'
  if (mins < 60) return `${mins} 分钟前探测`
  const h = Math.floor(mins / 60)
  return h < 24 ? `${h} 小时前探测` : `${Math.floor(h / 24)} 天前探测`
})

/**
 * 结果是否已经过期（>10 分钟）。
 *
 * 后端把那 4 个"仅配置"的判定结果缓存 30 秒，前端更久（拉到就不重拉）。
 * 超过 10 分钟的数字已经不能代表现在，界面上要说出来 —— 否则用户
 * 装完组件看到还是红色，会以为"重新探测按钮坏了"。
 */
const probeStale = computed(() => {
  const t = Number(fetchedAt.value || 0)
  return Boolean(t) && Date.now() - t > 10 * 60 * 1000
})
</script>

<template>
  <div class="card">
    <div class="card-title">
      <span>⊞</span> 能力
      <div class="spacer" style="flex: 1"></div>
      <button class="btn ghost sm" @click="refresh()">⟳ 重新探测</button>
    </div>

    <div v-if="!caps" class="dim" style="font-size: calc(12px * var(--fs-scale, 1))">探测中…</div>

    <template v-else>
      <div v-for="it in items" :key="it.key" class="cap-row" :class="{ bad: !it.ok }">
        <span class="cap-dot" />
        <span class="cap-label">{{ it.label }}</span>
        <span class="cap-detail" :title="it.hint || it.detail">{{ it.detail }}</span>
        <!--
          v71j：来源标签。绿色圆点原本对七行一视同仁，看起来"全都验过了"，
          实际上 OCR / 语义检索 / AI 接口只讀了配置，队列那行根本没探测。
          把来源摆在每行末尾，用户就知道哪几个绿点值得信。
        -->
        <span
          class="cap-src"
          :class="it.source"
          :title="
            it.source === 'live'
              ? '真的探测过（import 了库 / 写了目录 / 解析了配置）'
              : it.source === 'config'
                ? '只看了配置和包是否安装，没有真跑一次 —— 绿色不代表此刻一定能用'
                : '这一项没有探测逻辑，只显示计数'
          "
        >
          {{ SOURCE_LABEL[it.source] }}
        </span>
      </div>

      <div class="card-note">
        <template v-if="!badCount">
          全部可用。带「实测」的项是真的验过；带「仅配置」的只说明配置齐全、
          <strong>不代表此刻真能跑通</strong>（比如 AI 接口没做连通性测试）。
          网络与接口是否通，看下面的「自检」。
        </template>
        <template v-else>
          有 {{ badCount }} 项不可用。它们只影响对应功能，其它功能照常
          （例如语义检索不可用时，关键词搜索仍然正常）。
        </template>
      </div>

      <!--
        v71j：探测时间。这张卡是缓存的（后端 30 秒 + 前端拉一次就不重拉），
        用户装完组件回来看还是旧结果，会以为"重新探测没用"。
        把时间摆出来，过期时明确提示。
      -->
      <div v-if="probeText" class="cap-probe" :class="{ stale: probeStale }">
        {{ probeText }}
      </div>
    </template>
  </div>
</template>

<style scoped>
/* `.card-note` 在设置页是局部样式（SettingsStorage 的 scoped），
   这里得自己写一份 —— 否则那句说明会按正文字号、亮色渲染，
   比周围所有卡片的注释都抢眼。 */
.card-note {
  margin-top: 8px;
  font-size: calc(11.5px * var(--fs-scale, 1));
  line-height: 1.6;
  color: var(--text-dim);
}

.cap-row {
  display: flex;
  align-items: baseline;
  gap: 8px;
  padding: 3px 0;
  font-size: calc(12px * var(--fs-scale, 1));
  border-bottom: 1px dashed var(--line);
}
.cap-row:last-of-type {
  border-bottom: none;
}
.cap-dot {
  flex: none;
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--ok, #4caf7d);
  transform: translateY(-1px);
}
.cap-row.bad .cap-dot {
  background: var(--danger);
}
.cap-label {
  flex: none;
  width: 68px;
  color: var(--text);
}
.cap-detail {
  flex: 1;
  min-width: 0;
  color: var(--text-dim);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.cap-row.bad .cap-detail {
  color: var(--danger);
  white-space: normal;
}

/* 来源标签（v71j）：实测 / 仅配置 / 未探测。
   故意的弱化 —— 它是"这句结论可信度多高"的注脚，不是主体信息。
   「仅配置」用虚线的暗淡色，与「实测」的实线区分得开，
   不需要读文字也能看出"这一行没验过"。 */
.cap-src {
  flex: none;
  font-size: calc(10px * var(--fs-scale, 1));
  line-height: 1.4;
  padding: 0 4px;
  border-radius: var(--radius-xs);
  white-space: nowrap;
  font-variant-numeric: tabular-nums;
}
.cap-src.live {
  color: var(--text-muted);
  border: 1px solid var(--line);
}
/* 仅配置 / 未探测：虚线边框，一眼看出它不是实测 */
.cap-src.config,
.cap-src.stub {
  color: var(--text-muted);
  border: 1px dashed color-mix(in srgb, var(--text-muted) 45%, transparent);
  opacity: 0.85;
}

/* 探测时间（v71j） */
.cap-probe {
  margin-top: 6px;
  font-size: calc(10.5px * var(--fs-scale, 1));
  color: var(--text-muted);
  font-variant-numeric: tabular-nums;
}
/* 过期时用告警色 —— 但不说"过期"，只提示可以重探 */
.cap-probe.stale {
  color: var(--warn);
}
.cap-probe.stale::after {
  content: ' · 结果可能已变化，点「⟳ 重新探测」';
}
</style>
