<template>
  <BaseModal :visible="visible" max-width="max-w-2xl" @close="$emit('close')">
        <!-- Header -->
        <div class="px-7 pt-7 pb-4">
          <div class="flex items-center justify-between mb-1">
            <h2 class="text-xl font-bold text-text-primary">批量下载</h2>
            <button @click="$emit('close')" class="p-1 rounded-lg hover:bg-gray-100 transition-colors cursor-pointer">
              <svg class="w-5 h-5 text-text-muted" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M6 18L18 6M6 6l12 12" />
              </svg>
            </button>
          </div>
          <p class="text-sm text-text-secondary">每行粘贴一个链接或分享文案，最多 {{ MAX_URLS }} 个，依次解析后批量下载</p>
        </div>

        <div class="px-7 pb-7 max-h-[72vh] overflow-y-auto">
          <!-- 链接输入 -->
          <textarea
            v-model="rawText"
            :disabled="parsing"
            rows="4"
            placeholder="每行一个链接，例如：&#10;https://www.youtube.com/watch?v=...&#10;https://www.bilibili.com/video/BV..."
            class="w-full px-4 py-3 rounded-xl border border-border bg-white text-sm text-text-primary placeholder:text-text-muted focus:outline-none focus:ring-2 focus:ring-primary/30 focus:border-primary transition-all resize-y disabled:opacity-60"
          ></textarea>

          <div class="mt-3 flex items-center justify-between gap-3">
            <span class="text-xs text-text-muted">
              {{ parsedCount ? `已识别 ${parsedCount}/${MAX_URLS} 个链接` : '未识别到链接' }}
            </span>
            <div class="flex items-center gap-2">
              <button
                v-if="items.length"
                @click="reset"
                :disabled="parsing || downloadingAll"
                class="h-9 px-4 rounded-full border border-border text-sm text-text-secondary hover:text-primary hover:border-primary/50 transition-colors cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
              >
                清空
              </button>
              <button
                @click="startParse"
                :disabled="parsing || downloadingAll || !parsedCount"
                class="inline-flex items-center gap-1.5 h-9 px-5 rounded-full bg-primary hover:bg-primary-dark text-white text-sm font-medium transition-colors shadow-sm cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
              >
                <svg v-if="parsing" class="animate-spin w-4 h-4" fill="none" viewBox="0 0 24 24">
                  <circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4"></circle>
                  <path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z"></path>
                </svg>
                {{ parsing ? `解析中 ${parseProgress}` : '开始解析' }}
              </button>
            </div>
          </div>

          <!-- 解析结果 -->
          <ul v-if="items.length" class="mt-5 space-y-2.5">
            <li
              v-for="(item, idx) in items"
              :key="item.url"
              class="flex items-center gap-3 p-3 rounded-xl border transition-colors"
              :class="item.status === 'error' ? 'border-red-100 bg-red-50/40' : 'border-border-light'"
            >
              <!-- 缩略图 / 状态图标 -->
              <div class="w-16 h-10 rounded-lg overflow-hidden bg-gray-100 flex-shrink-0 flex items-center justify-center">
                <img
                  v-if="item.data?.thumbnail"
                  :src="'/api/proxy/thumbnail?url=' + encodeURIComponent(item.data.thumbnail)"
                  class="w-full h-full object-cover"
                  alt=""
                  @error="(e) => e.target.style.display = 'none'"
                />
                <svg v-else-if="item.status === 'parsing'" class="animate-spin w-4 h-4 text-primary" fill="none" viewBox="0 0 24 24">
                  <circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4"></circle>
                  <path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z"></path>
                </svg>
                <svg v-else class="w-5 h-5 text-text-muted" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                  <path stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5" d="M15 10l4.553-2.276A1 1 0 0121 8.618v6.764a1 1 0 01-1.447.894L15 14M5 18h8a2 2 0 002-2V8a2 2 0 00-2-2H5a2 2 0 00-2 2v8a2 2 0 002 2z" />
                </svg>
              </div>

              <!-- 信息 -->
              <div class="min-w-0 flex-1">
                <p class="text-sm font-medium text-text-primary truncate">
                  {{ item.data?.title || item.url }}
                </p>
                <p v-if="item.status === 'error'" class="text-xs text-red-600 truncate">{{ item.error || '解析失败' }}</p>
                <p v-else-if="item.data" class="text-xs text-text-muted truncate">
                  {{ item.data.platform }}<span v-if="item.data.uploader"> · {{ item.data.uploader }}</span>
                </p>
                <p v-else class="text-xs text-text-muted truncate">{{ item.status === 'parsing' ? '正在解析…' : '等待解析' }}</p>
              </div>

              <!-- 格式选择 + 下载 -->
              <template v-if="item.data">
                <select
                  v-model="item.formatId"
                  class="h-8 max-w-[150px] px-2 rounded-lg border border-border text-xs text-text-primary bg-white focus:outline-none focus:ring-2 focus:ring-primary/30 focus:border-primary cursor-pointer"
                >
                  <option v-for="fmt in item.data.formats || []" :key="fmt.format_id" :value="fmt.format_id">
                    {{ fmt.label }}
                  </option>
                </select>
                <button
                  @click="downloadItem(item)"
                  :disabled="downloadingAll"
                  class="flex-shrink-0 inline-flex items-center gap-1 h-8 px-3.5 rounded-full bg-primary hover:bg-primary-dark text-white text-xs font-medium transition-colors cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
                >
                  <svg class="w-3.5 h-3.5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                    <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 16v1a3 3 0 003 3h10a3 3 0 003-3v-1m-4-4l-4 4m0 0l-4-4m4 4V4" />
                  </svg>
                  下载
                </button>
              </template>
              <span v-else class="flex-shrink-0 text-xs text-text-muted w-[92px] text-right">
                {{ item.status === 'parsing' ? '解析中' : (item.status === 'error' ? '失败' : '等待') }}
              </span>
            </li>
          </ul>

          <!-- 批量下载 -->
          <div v-if="readyItems.length" class="mt-5">
            <button
              @click="downloadAll"
              :disabled="downloadingAll"
              class="w-full inline-flex items-center justify-center gap-2 h-11 rounded-full bg-primary hover:bg-primary-dark text-white font-medium text-sm transition-all shadow-sm disabled:opacity-60 disabled:cursor-not-allowed cursor-pointer"
            >
              <svg v-if="downloadingAll" class="animate-spin w-4 h-4" fill="none" viewBox="0 0 24 24">
                <circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4"></circle>
                <path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z"></path>
              </svg>
              <svg v-else class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 16v1a3 3 0 003 3h10a3 3 0 003-3v-1m-4-4l-4 4m0 0l-4-4m4 4V4" />
              </svg>
              {{ downloadingAll ? `正在发起下载 ${downloadProgress}` : `全部下载（${readyItems.length} 个）` }}
            </button>
            <p class="mt-2 text-xs text-text-muted text-center">批量下载由浏览器逐个保存文件，首次可能提示「允许下载多个文件」</p>
          </div>
        </div>
  </BaseModal>
</template>

<script setup>
import { ref, computed, watch, onBeforeUnmount } from 'vue'
import { parseVideo } from '../api/video'
import { isLoggedIn } from '../api/auth'
import { addHistory } from '../api/history'
import { extractUrls } from '../utils/url.js'
import { apiErrorMessage } from '../utils/error.js'
import { createProgressToken, startDownloadProgress } from '../composables/useDownloadProgress.js'
import BaseModal from './BaseModal.vue'

const props = defineProps({
  visible: Boolean,
  // 合集解析回填的条目链接；打开弹窗时预填进输入框，复用现有解析与下载流程
  initialUrls: { type: Array, default: () => [] },
})
defineEmits(['close'])

const MAX_URLS = 10

const rawText = ref('')
const items = ref([])
const parsing = ref(false)
const downloadingAll = ref(false)
const parsedCount = ref(0)
const parseProgress = ref('')
const downloadProgress = ref('')
let seq = 0
// 批量下载的任务令牌：关闭/重开/重新开始都会递增，旧任务醒来后据此退出，避免重复下载
let downloadSeq = 0

const readyItems = computed(() => items.value.filter((it) => it.data))
const downloadedIframes = []
// iframe 兜底回收定时器：附件下载不一定会触发 load，不回收会让隐藏 iframe 越积越多
const iframeTimers = new Set()
// 同一链接 + 画质在 2s 内重复触发直接忽略，避免连点产生重复下载与重复历史
const lastDownloadAt = {}

function reset() {
  seq++ // 终止进行中的解析
  downloadSeq++ // 终止进行中的批量下载
  items.value = []
  rawText.value = ''
  parsing.value = false
  parsedCount.value = 0
  parseProgress.value = ''
  downloadingAll.value = false
  downloadProgress.value = ''
}

// 输入时实时统计识别到的链接数量，不触发解析
watch(rawText, () => {
  parsedCount.value = extractUrls(rawText.value).length
})

// 关闭弹窗即终止未完成的解析与批量下载（组件常驻，仅内容随 visible 隐藏，不会触发卸载）
watch(
  () => props.visible,
  (v) => {
    if (v) {
      // 合集解析回填：打开弹窗时把条目链接预填进输入框，清掉上一次的解析结果
      if (props.initialUrls.length) {
        rawText.value = props.initialUrls.slice(0, MAX_URLS).join('\n')
        items.value = []
      }
      return
    }
    seq++
    downloadSeq++
    parsing.value = false
    parseProgress.value = ''
    downloadingAll.value = false
    downloadProgress.value = ''
  },
)

async function startParse() {
  const urls = extractUrls(rawText.value)
  if (!urls.length) return
  const current = ++seq
  parsing.value = true
  items.value = urls.map((url) => ({ url, status: 'pending', data: null, error: '', formatId: '' }))
  for (let i = 0; i < items.value.length; i++) {
    if (current !== seq) return
    const item = items.value[i]
    item.status = 'parsing'
    parseProgress.value = `${i + 1}/${items.value.length}`
    try {
      const res = await parseVideo(item.url)
      if (current !== seq) return
      if (res?.success && res.data) {
        item.data = res.data
        item.formatId = res.data.formats?.[0]?.format_id || ''
        item.status = 'ready'
      } else {
        item.status = 'error'
        item.error = res?.error || '解析失败'
      }
    } catch (err) {
      if (current !== seq) return
      item.status = 'error'
      item.error = apiErrorMessage(err, '解析失败')
    }
  }
  if (current === seq) {
    parsing.value = false
    parseProgress.value = ''
  }
}

function triggerDownload(url, formatId, title) {
  // 隐藏 iframe 触发下载：附件响应不会替换当前页面，失败时的 JSON 也只落在不可见 iframe 内
  const params = new URLSearchParams({ url, format_id: formatId })
  // 附带 pt 并订阅 SSE，任务进度统一展示在全局 DownloadProgress 卡片
  const pt = createProgressToken()
  params.set('pt', pt)
  startDownloadProgress(pt, title)
  const iframe = document.createElement('iframe')
  iframe.style.display = 'none'
  let timer = null
  // 响应结束后立即回收，避免同一次会话里反复批量下载导致隐藏 iframe 持续累积
  const cleanup = () => {
    iframe.remove()
    const idx = downloadedIframes.indexOf(iframe)
    if (idx >= 0) downloadedIframes.splice(idx, 1)
    if (timer) {
      clearTimeout(timer)
      iframeTimers.delete(timer)
      timer = null
    }
  }
  iframe.addEventListener('load', cleanup)
  iframe.src = `/api/download?${params.toString()}`
  document.body.appendChild(iframe)
  downloadedIframes.push(iframe)
  // 附件响应可能不触发 load，兜底 60s 后同样回收，防止 iframe 永久驻留
  timer = setTimeout(cleanup, 60000)
  iframeTimers.add(timer)
}

function downloadItem(item) {
  if (!item?.data) return
  const formatId = item.formatId || item.data.formats?.[0]?.format_id || ''
  if (!formatId) return
  // 与单条下载一致的连点冷却：重复触发会重复下载并重复写历史
  const key = `${item.url}|${formatId}`
  const now = Date.now()
  if (now - (lastDownloadAt[key] || 0) < 2000) return
  lastDownloadAt[key] = now
  if (isLoggedIn()) {
    addHistory('download', item.url, item.data.title || '').catch(() => {})
  }
  triggerDownload(item.url, formatId, item.data.title || item.url)
}

async function downloadAll() {
  if (downloadingAll.value || !readyItems.value.length) return
  const current = ++downloadSeq
  downloadingAll.value = true
  const list = readyItems.value
  for (let i = 0; i < list.length; i++) {
    // 弹窗关闭、重新开始或上一轮任务未退干净时停止，避免新旧任务叠加重复下载
    if (current !== downloadSeq) return
    downloadProgress.value = `${i + 1}/${list.length}`
    downloadItem(list[i])
    // 错开发起，避免浏览器把后续下载当作弹窗/自动下载拦截
    if (i < list.length - 1) {
      await new Promise((resolve) => setTimeout(resolve, 1500))
    }
  }
  downloadingAll.value = false
  downloadProgress.value = ''
}

// 组件卸载时清理 iframe，并终止尚未执行的逐个解析（关闭弹窗的中断见 visible 监听）
onBeforeUnmount(() => {
  seq++
  downloadSeq++
  downloadedIframes.forEach((el) => el.remove())
  iframeTimers.forEach((t) => clearTimeout(t))
  iframeTimers.clear()
})
</script>

