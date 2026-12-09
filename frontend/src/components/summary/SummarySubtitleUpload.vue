<template>
  <div>
    <div v-if="subtitleData.segments && subtitleData.segments.length > 0">
      <div class="flex items-center justify-between mb-4">
        <div class="text-sm text-text-secondary">
          共 {{ subtitleData.segments.length }} 条字幕
          <span v-if="subtitleData.language" class="ml-2 px-2 py-0.5 bg-primary-light text-primary rounded-full text-xs">
            {{ subtitleLabel }} · {{ subtitleData.language }}
          </span>
        </div>
        <div class="flex items-center gap-3">
          <!-- 字幕翻译 -->
          <button
            v-if="!translatedSegments.length"
            @click="$emit('translate')"
            :disabled="translating || loading"
            class="flex items-center gap-1.5 text-xs text-primary hover:text-primary-dark transition-colors cursor-pointer px-2.5 py-1.5 rounded-lg hover:bg-primary-light disabled:opacity-50 disabled:cursor-not-allowed"
          >
            <svg v-if="translating" class="animate-spin w-3.5 h-3.5" fill="none" viewBox="0 0 24 24">
              <circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4"></circle>
              <path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z"></path>
            </svg>
            <svg v-else class="w-3.5 h-3.5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
              <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M3 5h12M9 3v2m1.048 9.5A18.022 18.022 0 016.412 9m6.088 9h7M11 21l5-10 5 10M12.751 5C11.783 10.77 8.07 15.61 3 18.129" />
            </svg>
            {{ translating ? '翻译中…' : `翻译成${translateTargetLabel}` }}
          </button>
          <button
            v-else
            @click="$emit('clear-translations')"
            class="text-xs text-text-secondary hover:text-primary transition-colors cursor-pointer px-2.5 py-1.5 rounded-lg hover:bg-bg-section"
          >
            隐藏译文
          </button>

          <!-- 下载字幕按钮 -->
          <div class="relative" ref="subtitleDropdownRef">
            <button
              @click="showSubtitleDropdown = !showSubtitleDropdown"
              class="flex items-center gap-1.5 text-xs text-primary hover:text-primary-dark transition-colors cursor-pointer px-2.5 py-1.5 rounded-lg hover:bg-primary-light"
            >
              <svg class="w-3.5 h-3.5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 16v1a3 3 0 003 3h10a3 3 0 003-3v-1m-4-4l-4 4m0 0l-4-4m4 4V4" />
              </svg>
              下载字幕
              <svg class="w-3 h-3 transition-transform" :class="showSubtitleDropdown ? 'rotate-180' : ''" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M19 9l-7 7-7-7" />
              </svg>
            </button>
            <div
              v-if="showSubtitleDropdown"
              class="absolute right-0 top-full mt-1 bg-white rounded-lg shadow-lg border border-border-light py-1 z-10 min-w-[120px]"
            >
              <button
                v-for="fmt in subtitleFormats"
                :key="fmt.key"
                @click="downloadSubtitle(fmt.key)"
                class="w-full text-left px-3 py-2 text-xs text-text-primary hover:bg-bg-section transition-colors cursor-pointer flex items-center justify-between"
              >
                <span>{{ fmt.label }}</span>
                <span class="text-text-muted">.{{ fmt.ext }}</span>
              </button>
            </div>
          </div>
          <button
            @click="subtitleExpanded = !subtitleExpanded"
            class="text-xs text-primary hover:text-primary-dark transition-colors cursor-pointer"
          >
            {{ subtitleExpanded ? '收起' : '展开全部' }}
          </button>
        </div>
      </div>
      <div
        :class="['space-y-1 overflow-y-auto', subtitleExpanded ? 'max-h-none' : 'max-h-[500px]']"
      >
        <div
          v-for="(seg, idx) in subtitleData.segments"
          :key="idx"
          class="flex gap-3 py-2 px-3 rounded-lg hover:bg-bg-section transition-colors group"
        >
          <span class="flex-shrink-0 text-xs text-primary font-mono pt-0.5 min-w-[60px]">
            {{ formatTime(seg.start) }}
          </span>
          <div class="min-w-0">
            <span class="block text-sm text-text-primary leading-relaxed">{{ seg.text }}</span>
            <span
              v-if="translatedSegments[idx] && translatedSegments[idx].text"
              class="block text-sm text-primary/80 leading-relaxed mt-1"
            >{{ translatedSegments[idx].text }}</span>
          </div>
        </div>
      </div>
    </div>
    <div v-else-if="!loading" class="flex flex-col items-center justify-center py-16 text-text-muted">
      <svg class="w-12 h-12 mb-3 opacity-40" fill="none" stroke="currentColor" viewBox="0 0 24 24">
        <path stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5" d="M9 12h6m-6 4h6m2 5H7a2 2 0 01-2-2V5a2 2 0 012-2h5.586a1 1 0 01.707.293l5.414 5.414a1 1 0 01.293.707V19a2 2 0 01-2 2z" />
      </svg>
      <p class="text-sm">{{ fromSaved ? '历史总结回放未加载字幕，点击左侧「AI 总结」可重新生成' : '该视频暂无可用字幕' }}</p>
    </div>
    <div v-else class="flex flex-col items-center justify-center py-16">
      <div class="w-10 h-10 border-4 border-primary/20 border-t-primary rounded-full animate-spin mb-3"></div>
      <p class="text-text-muted text-sm">正在提取字幕...</p>
    </div>
  </div>
</template>

<script setup>
import { ref, computed, onMounted, onBeforeUnmount } from 'vue'
import { triggerDownload, getSafeFilename } from '../../utils/download.js'

const props = defineProps({
  subtitleData: { type: Object, required: true },
  videoTitle: { type: String, default: '' },
  loading: { type: Boolean, default: false },
  fromSaved: { type: Boolean, default: false },
  translating: { type: Boolean, default: false },
  translatedSegments: { type: Array, default: () => [] },
  translateTargetLabel: { type: String, default: '中文' },
})
defineEmits(['translate', 'clear-translations'])

const subtitleExpanded = ref(false)
const showSubtitleDropdown = ref(false)
const subtitleDropdownRef = ref(null)

const subtitleLabel = computed(() => {
  const type = props.subtitleData.subtitle_type
  if (type === 'manual') return '人工字幕'
  if (type === 'asr') return '语音转写'
  return '自动字幕'
})

const subtitleFormats = computed(() => {
  const formats = [
    { key: 'srt', label: 'SRT 字幕', ext: 'srt' },
    { key: 'vtt', label: 'VTT 字幕', ext: 'vtt' },
    { key: 'txt', label: '纯文本', ext: 'txt' },
  ]
  if (props.translatedSegments.length) {
    formats.push(
      { key: 'trans_srt', label: '译文 SRT', ext: 'srt' },
      { key: 'trans_vtt', label: '译文 VTT', ext: 'vtt' },
    )
  }
  return formats
})

// ===== 字幕文件下载 =====
function downloadSubtitle(format) {
  showSubtitleDropdown.value = false
  const isTranslated = format === 'trans_srt' || format === 'trans_vtt'
  const segments = isTranslated ? props.translatedSegments : props.subtitleData.segments
  if (!segments || segments.length === 0) return

  let content = ''
  let ext = format
  const filename = getSafeFilename(props.videoTitle)

  if (format === 'srt' || format === 'trans_srt') {
    content = segmentsToSrt(segments)
    ext = 'srt'
  } else if (format === 'vtt' || format === 'trans_vtt') {
    content = segmentsToVtt(segments)
    ext = 'vtt'
  } else {
    content = segmentsToTxt(segments)
    ext = 'txt'
  }

  const blob = new Blob([content], { type: 'text/plain;charset=utf-8' })
  triggerDownload(blob, `${filename} - ${isTranslated ? '译文字幕' : '字幕'}.${ext}`)
}

function segmentsToSrt(segments) {
  return segments.map((seg, i) => {
    const start = formatSrtTime(seg.start)
    const end = formatSrtTime(seg.end)
    return `${i + 1}\n${start} --> ${end}\n${seg.text}\n`
  }).join('\n')
}

function segmentsToVtt(segments) {
  const header = 'WEBVTT\n\n'
  const body = segments.map((seg) => {
    const start = formatVttTime(seg.start)
    const end = formatVttTime(seg.end)
    return `${start} --> ${end}\n${seg.text}\n`
  }).join('\n')
  return header + body
}

function segmentsToTxt(segments) {
  return segments.map((seg) => seg.text).join('\n')
}

function splitTimeParts(seconds) {
  // 先换算成整数毫秒，避免 (seconds % 1) * 1000 四舍五入得到 1000
  const totalMs = Math.max(0, Math.round(Number(seconds) * 1000))
  const totalSec = Math.floor(totalMs / 1000)
  return {
    h: Math.floor(totalSec / 3600),
    m: Math.floor((totalSec % 3600) / 60),
    s: totalSec % 60,
    ms: totalMs % 1000,
  }
}

function formatSrtTime(seconds) {
  const { h, m, s, ms } = splitTimeParts(seconds)
  return `${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')},${String(ms).padStart(3, '0')}`
}

function formatVttTime(seconds) {
  const { h, m, s, ms } = splitTimeParts(seconds)
  return `${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}.${String(ms).padStart(3, '0')}`
}

function formatTime(seconds) {
  const h = Math.floor(seconds / 3600)
  const m = Math.floor((seconds % 3600) / 60)
  const s = Math.floor(seconds % 60)
  if (h > 0) return `${h}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`
  return `${m}:${String(s).padStart(2, '0')}`
}

function handleClickOutside(e) {
  if (subtitleDropdownRef.value && !subtitleDropdownRef.value.contains(e.target)) {
    showSubtitleDropdown.value = false
  }
}

onMounted(() => {
  document.addEventListener('click', handleClickOutside)
})

onBeforeUnmount(() => {
  document.removeEventListener('click', handleClickOutside)
})
</script>
