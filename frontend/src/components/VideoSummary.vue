<template>
  <div class="bg-white rounded-2xl border border-border shadow-lg overflow-hidden h-full flex flex-col">
        <!-- 标签页导航 -->
        <div class="flex border-b border-border-light">
          <button
            v-for="tab in tabs"
            :key="tab.key"
            @click="activeTab = tab.key"
            :class="[
              'flex items-center gap-2 px-5 py-3.5 text-sm font-medium transition-all relative cursor-pointer',
              activeTab === tab.key
                ? 'text-primary'
                : 'text-text-secondary hover:text-text-primary'
            ]"
          >
            <span>{{ tab.icon }}</span>
            <span>{{ tab.label }}</span>
            <div
              v-if="activeTab === tab.key"
              class="absolute bottom-0 left-0 right-0 h-0.5 bg-primary"
            ></div>
          </button>
        </div>

        <!-- 内容区域 -->
        <div class="p-5 sm:p-6 min-h-[400px] flex-1 overflow-y-auto">
          <!-- 加载状态 -->
          <div v-if="loading && !summaryText && activeTab === 'summary'" class="flex flex-col items-center justify-center py-16">
            <div class="w-12 h-12 border-4 border-primary/20 border-t-primary rounded-full animate-spin mb-4"></div>
            <p class="text-text-secondary text-sm">{{ loadingMessage }}</p>
          </div>

          <!-- 总结摘要 Tab -->
          <div v-show="activeTab === 'summary'">
            <div
              v-if="summaryText"
              class="prose prose-slate prose-sm max-w-none summary-prose"
              v-html="renderedSummary"
            ></div>
            <div v-if="loading && summaryText" class="mt-2 inline-flex items-center gap-1.5 text-xs text-text-muted">
              <span class="w-1.5 h-1.5 bg-primary rounded-full animate-pulse"></span>
              AI 正在生成中...
            </div>
            <!-- 免费用户剩余次数提示 -->
            <div v-if="quotaInfo && quotaInfo.remaining >= 0 && !loading" class="mt-4 p-3 rounded-xl bg-blue-50 border border-blue-100 flex items-center justify-between">
              <span class="text-sm text-blue-700">
                今日剩余 AI 次数：<strong>{{ quotaInfo.remaining }}</strong> / {{ quotaInfo.limit }}
              </span>
              <button v-if="quotaInfo.remaining <= 1" @click="emit('need-vip')" class="text-xs font-medium text-primary hover:underline cursor-pointer">
                升级 VIP 无限使用
              </button>
            </div>

            <!-- 公开分享 -->
            <div v-if="summaryText && !loading" class="mt-4 pt-4 border-t border-border-light">
              <div class="flex items-center gap-3">
                <button
                  @click="handleShare"
                  :disabled="sharing || !!shareUrl"
                  class="inline-flex items-center gap-1.5 text-xs text-primary hover:text-primary-dark transition-colors cursor-pointer px-2.5 py-1.5 rounded-lg hover:bg-primary-light disabled:opacity-50 disabled:cursor-not-allowed"
                >
                  <svg v-if="sharing" class="animate-spin w-3.5 h-3.5" fill="none" viewBox="0 0 24 24">
                    <circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4"></circle>
                    <path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z"></path>
                  </svg>
                  <svg v-else class="w-3.5 h-3.5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                    <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M8.684 13.342a3 3 0 000 4.243l-1.79 1.79a3 3 0 004.243-4.243m3.184-4.243a3 3 0 000-4.243l1.79-1.79a3 3 0 10-4.243 4.243m-3.184 4.243l4.243-4.243" />
                  </svg>
                  {{ sharing ? '生成分享页…' : (shareUrl ? '已生成分享页' : '分享这篇总结') }}
                </button>
                <span v-if="shareError" class="text-xs text-red-500">{{ shareError }}</span>
              </div>
              <div v-if="shareUrl" class="mt-2 flex items-center gap-2">
                <input
                  :value="shareUrl"
                  readonly
                  class="flex-1 min-w-0 h-8 px-3 rounded-lg border border-border bg-bg-section text-xs text-text-secondary focus:outline-none"
                />
                <button @click="copyShareUrl" class="flex-shrink-0 text-xs text-primary hover:text-primary-dark cursor-pointer">
                  {{ shareCopied ? '已复制' : '复制链接' }}
                </button>
                <a :href="shareUrl" target="_blank" rel="noopener" class="flex-shrink-0 text-xs text-primary hover:text-primary-dark">打开</a>
              </div>
            </div>
          </div>

          <!-- 字幕文本 Tab -->
          <div v-show="activeTab === 'subtitle'">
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
                    @click="handleTranslate"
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
                    @click="translatedSegments = []"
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
              <p class="text-sm">该视频暂无可用字幕</p>
            </div>
            <div v-else class="flex flex-col items-center justify-center py-16">
              <div class="w-10 h-10 border-4 border-primary/20 border-t-primary rounded-full animate-spin mb-3"></div>
              <p class="text-text-muted text-sm">正在提取字幕...</p>
            </div>
          </div>

          <!-- 思维导图 Tab -->
          <div v-show="activeTab === 'mindmap'">
            <div v-if="mindmapMarkdown" class="relative">
              <!-- 工具栏 -->
              <div class="flex items-center justify-end gap-2 mb-3">
                <button
                  @click="downloadMindmapPng"
                  class="flex items-center gap-1.5 text-xs px-3 py-1.5 rounded-lg text-primary hover:bg-primary-light transition-colors cursor-pointer"
                  title="下载 PNG 图片"
                >
                  <svg class="w-3.5 h-3.5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                    <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 16v1a3 3 0 003 3h10a3 3 0 003-3v-1m-4-4l-4 4m0 0l-4-4m4 4V4" />
                  </svg>
                  PNG
                </button>
                <button
                  @click="downloadMindmapSvg"
                  class="flex items-center gap-1.5 text-xs px-3 py-1.5 rounded-lg text-primary hover:bg-primary-light transition-colors cursor-pointer"
                  title="下载 SVG 矢量图"
                >
                  <svg class="w-3.5 h-3.5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                    <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 16v1a3 3 0 003 3h10a3 3 0 003-3v-1m-4-4l-4 4m0 0l-4-4m4 4V4" />
                  </svg>
                  SVG
                </button>
                <button
                  @click="toggleFullscreen"
                  class="flex items-center gap-1.5 text-xs px-3 py-1.5 rounded-lg text-primary hover:bg-primary-light transition-colors cursor-pointer"
                  :title="isFullscreen ? '退出全屏' : '全屏展示'"
                >
                  <svg v-if="!isFullscreen" class="w-3.5 h-3.5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                    <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 8V4m0 0h4M4 4l5 5m11-1V4m0 0h-4m4 0l-5 5M4 16v4m0 0h4m-4 0l5-5m11 5l-5-5m5 5v-4m0 4h-4" />
                  </svg>
                  <svg v-else class="w-3.5 h-3.5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                    <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 9V4.5M9 9H4.5M9 9L3.75 3.75M9 15v4.5M9 15H4.5M9 15l-5.25 5.25M15 9h4.5M15 9V4.5M15 9l5.25-5.25M15 15h4.5M15 15v4.5m0-4.5l5.25 5.25" />
                  </svg>
                  {{ isFullscreen ? '退出全屏' : '全屏' }}
                </button>
              </div>
              <div
                ref="mindmapContainer"
                class="mindmap-wrapper w-full border border-border-light rounded-xl bg-white overflow-hidden"
                :class="isFullscreen ? 'mindmap-fullscreen' : 'min-h-[500px]'"
              >
                <svg ref="mindmapSvg" class="w-full h-full" :style="isFullscreen ? 'height: 100%' : 'min-height: 500px'"></svg>
                <!-- 全屏模式下的退出按钮 -->
                <button
                  v-if="isFullscreen"
                  @click="toggleFullscreen"
                  class="fixed top-4 right-4 z-50 flex items-center gap-1.5 px-4 py-2 rounded-lg bg-white/90 backdrop-blur shadow-lg text-sm text-text-primary hover:bg-white transition-colors cursor-pointer border border-border-light"
                >
                  <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                    <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M6 18L18 6M6 6l12 12" />
                  </svg>
                  退出全屏
                </button>
              </div>
            </div>
            <div v-else-if="loading" class="flex flex-col items-center justify-center py-16">
              <div class="w-10 h-10 border-4 border-primary/20 border-t-primary rounded-full animate-spin mb-3"></div>
              <p class="text-text-muted text-sm">正在生成思维导图...</p>
            </div>
            <div v-else class="flex flex-col items-center justify-center py-16 text-text-muted">
              <svg class="w-12 h-12 mb-3 opacity-40" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5" d="M4 6a2 2 0 012-2h2a2 2 0 012 2v2a2 2 0 01-2 2H6a2 2 0 01-2-2V6z" />
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5" d="M14 6a2 2 0 012-2h2a2 2 0 012 2v2a2 2 0 01-2 2h-2a2 2 0 01-2-2V6z" />
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5" d="M4 16a2 2 0 012-2h2a2 2 0 012 2v2a2 2 0 01-2 2H6a2 2 0 01-2-2v-2z" />
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5" d="M14 16a2 2 0 012-2h2a2 2 0 012 2v2a2 2 0 01-2 2h-2a2 2 0 01-2-2v-2z" />
              </svg>
              <p class="text-sm">请先生成总结以查看思维导图</p>
            </div>
          </div>

          <!-- AI 问答 Tab -->
          <div v-show="activeTab === 'qa'">
            <div class="space-y-4">
              <!-- 对话列表 -->
              <div
                ref="chatContainer"
                class="space-y-4 max-h-[400px] overflow-y-auto pr-1"
              >
                <div v-if="chatMessages.length === 0" class="flex flex-col items-center justify-center py-12 text-text-muted">
                  <svg class="w-12 h-12 mb-3 opacity-40" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                    <path stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5" d="M8 12h.01M12 12h.01M16 12h.01M21 12c0 4.418-4.03 8-9 8a9.863 9.863 0 01-4.255-.949L3 20l1.395-3.72C3.512 15.042 3 13.574 3 12c0-4.418 4.03-8 9-8s9 3.582 9 8z" />
                  </svg>
                  <p class="text-sm mb-1">向 AI 提问关于这个视频的任何问题</p>
                  <p class="text-xs">例如："这个视频的核心观点是什么？"</p>
                </div>
                <div
                  v-for="(msg, idx) in chatMessages"
                  :key="idx"
                  :class="[
                    'flex',
                    msg.role === 'user' ? 'justify-end' : 'justify-start'
                  ]"
                >
                  <div
                    :class="[
                      'max-w-[80%] px-4 py-2.5 rounded-2xl text-sm leading-relaxed',
                      msg.role === 'user'
                        ? 'bg-primary text-white rounded-br-md'
                        : 'bg-bg-section text-text-primary rounded-bl-md border border-border-light'
                    ]"
                  >
                    <div v-if="msg.role === 'assistant'" class="chat-prose prose prose-slate prose-sm max-w-none" v-html="renderMarkdown(msg.content)"></div>
                    <span v-else>{{ msg.content }}</span>
                    <span
                      v-if="msg.role === 'assistant' && msg.loading"
                      class="inline-block w-1.5 h-4 bg-primary/60 rounded-sm animate-pulse ml-0.5 align-text-bottom"
                    ></span>
                  </div>
                </div>
              </div>

              <!-- 输入区域 -->
              <div class="flex gap-2 pt-3 border-t border-border-light">
                <input
                  v-model="chatInput"
                  @keydown.enter="onChatEnter"
                  type="text"
                  placeholder="输入你的问题..."
                  class="flex-1 h-11 px-4 rounded-xl border border-border bg-white text-sm text-text-primary placeholder:text-text-muted focus:outline-none focus:ring-2 focus:ring-primary/30 focus:border-primary transition-all"
                  :disabled="chatLoading"
                />
                <button
                  @click="sendQuestion"
                  :disabled="!chatInput.trim() || chatLoading"
                  class="h-11 px-5 rounded-xl bg-primary hover:bg-primary-dark text-white text-sm font-medium transition-all disabled:opacity-50 disabled:cursor-not-allowed cursor-pointer flex items-center gap-1.5"
                >
                  <svg v-if="chatLoading" class="animate-spin w-4 h-4" fill="none" viewBox="0 0 24 24">
                    <circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4"></circle>
                    <path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z"></path>
                  </svg>
                  <svg v-else class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                    <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 19l9 2-9-18-9 18 9-2zm0 0v-8" />
                  </svg>
                  发送
                </button>
              </div>
            </div>
          </div>
        </div>
  </div>
</template>

<script setup>
import { ref, computed, watch, nextTick, onMounted, onBeforeUnmount } from 'vue'
import { marked } from 'marked'
import DOMPurify from 'dompurify'
import { Transformer } from 'markmap-lib'
import { Markmap } from 'markmap-view'
import { summarizeVideo, chatWithVideo, translateSubtitle, createShare } from '../api/summarize.js'
import { removeToken } from '../api/auth.js'

const props = defineProps({
  videoUrl: { type: String, required: true },
  videoTitle: { type: String, default: '' },
  user: { type: Object, default: null },
})
const emit = defineEmits(['loading-change', 'need-login', 'need-vip'])

const tabs = [
  { key: 'summary', label: '总结摘要', icon: '📝' },
  { key: 'subtitle', label: '字幕文本', icon: '📄' },
  { key: 'mindmap', label: '思维导图', icon: '🧠' },
  { key: 'qa', label: 'AI 问答', icon: '💬' },
]

const activeTab = ref('summary')
const loading = ref(false)
const loadingMessage = ref('正在提取视频字幕...')

const summaryText = ref('')
const subtitleData = ref({ segments: [], has_subtitle: false })
const subtitleExpanded = ref(false)
const mindmapMarkdown = ref('')
const mindmapSvg = ref(null)
const mindmapContainer = ref(null)
let markmapInstance = null

const chatMessages = ref([])
const chatInput = ref('')
const chatLoading = ref(false)
const chatContainer = ref(null)

const renderedSummary = ref('')

// 思维导图全屏状态
const isFullscreen = ref(false)

// 字幕下载下拉菜单
const showSubtitleDropdown = ref(false)
const subtitleDropdownRef = ref(null)

// 字幕翻译：按原字幕语言自动选择反向目标语言
const translating = ref(false)
const translatedSegments = ref([])
const translatedLang = ref('')

// 公开分享
const sharing = ref(false)
const shareUrl = ref('')
const shareError = ref('')
const shareCopied = ref(false)

const subtitleLabel = computed(() => {
  const type = subtitleData.value.subtitle_type
  if (type === 'manual') return '人工字幕'
  if (type === 'asr') return '语音转写'
  return '自动字幕'
})

const translateTarget = computed(() => {
  // ASR 返回的语言可能是 chinese/english 这类全称，不能只判断 zh 前缀
  const lang = (subtitleData.value.language || '').toLowerCase()
  const isChinese = lang.startsWith('zh') || lang.startsWith('chinese') || lang.startsWith('mandarin')
  return isChinese ? 'en' : 'zh'
})
const translateTargetLabel = computed(() => (translateTarget.value === 'en' ? '英文' : '中文'))

const subtitleFormats = computed(() => {
  const formats = [
    { key: 'srt', label: 'SRT 字幕', ext: 'srt' },
    { key: 'vtt', label: 'VTT 字幕', ext: 'vtt' },
    { key: 'txt', label: '纯文本', ext: 'txt' },
  ]
  if (translatedSegments.value.length) {
    formats.push(
      { key: 'trans_srt', label: '译文 SRT', ext: 'srt' },
      { key: 'trans_vtt', label: '译文 VTT', ext: 'vtt' },
    )
  }
  return formats
})

// 配置 marked
marked.setOptions({
  breaks: true,
  gfm: true,
})

watch(loading, (val) => {
  emit('loading-change', val)
})

// 流式 token 逐个追加，节流后再整体渲染，避免每个 token 都做一次全量 marked + 净化
let summaryRenderTimer = null
watch(summaryText, () => {
  if (summaryRenderTimer) return
  summaryRenderTimer = setTimeout(() => {
    summaryRenderTimer = null
    renderedSummary.value = renderMarkdown(summaryText.value)
  }, 120)
})

watch(mindmapMarkdown, async (val) => {
  if (val) {
    await nextTick()
    renderMindmap(val)
  }
})

// 思维导图在隐藏标签页内生成时容器尺寸为 0，初次适配会按 0 计算；
// 切回导图标签后重新 fit，避免图形过小或错位
watch(activeTab, async (val) => {
  if (val !== 'mindmap' || !markmapInstance) return
  await nextTick()
  markmapInstance.fit()
})

function renderMarkdown(text) {
  if (!text) return ''
  // 模型输出与字幕内容不可信，渲染前必须净化，防止 XSS
  return DOMPurify.sanitize(marked.parse(text))
}

function renderMindmap(md) {
  if (!mindmapSvg.value) return
  try {
    // 重新渲染前销毁旧实例，避免 resize 监听与 DOM 引用累积
    if (markmapInstance) {
      try {
        markmapInstance.destroy()
      } catch (e) {
        // 实例已失效
      }
      markmapInstance = null
    }
    mindmapSvg.value.innerHTML = ''
    const transformer = new Transformer()
    const { root } = transformer.transform(md)
    markmapInstance = Markmap.create(mindmapSvg.value, { autoFit: true }, root)
  } catch (e) {
    console.warn('思维导图渲染失败:', e)
  }
}

function formatTime(seconds) {
  const h = Math.floor(seconds / 3600)
  const m = Math.floor((seconds % 3600) / 60)
  const s = Math.floor(seconds % 60)
  if (h > 0) return `${h}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`
  return `${m}:${String(s).padStart(2, '0')}`
}

// ===== 思维导图全屏 =====
function toggleFullscreen() {
  if (!mindmapContainer.value) return

  if (!isFullscreen.value) {
    if (mindmapContainer.value.requestFullscreen) {
      mindmapContainer.value.requestFullscreen()
    } else if (mindmapContainer.value.webkitRequestFullscreen) {
      mindmapContainer.value.webkitRequestFullscreen()
    }
  } else {
    if (document.exitFullscreen) {
      document.exitFullscreen()
    } else if (document.webkitExitFullscreen) {
      document.webkitExitFullscreen()
    }
  }
}

function onFullscreenChange() {
  isFullscreen.value = !!document.fullscreenElement
  nextTick(() => {
    if (markmapInstance) {
      markmapInstance.fit()
    }
  })
}

// ===== 构建可导出的纯 SVG（将 foreignObject 替换为 text） =====
function buildExportableSvg() {
  if (!mindmapSvg.value) return null

  const cloned = mindmapSvg.value.cloneNode(true)

  cloned.querySelectorAll('[transform]').forEach(el => {
    const t = el.getAttribute('transform')
    if (t && t.includes('NaN')) {
      el.setAttribute('transform', 'translate(0,0) scale(1)')
    }
  })

  cloned.querySelectorAll('foreignObject').forEach(fo => {
    // markmap 的多行节点由多个 <div> 组成，直接 textContent 会把各行拼成一段
    const lines = Array.from(fo.querySelectorAll('div'))
      .filter(d => !d.querySelector('div'))
      .map(d => (d.textContent || '').trim())
      .filter(Boolean)
    const textContent = lines.length ? lines.join(' ') : (fo.textContent?.trim() || '')
    if (!textContent) { fo.remove(); return }

    const x = parseFloat(fo.getAttribute('x')) || 0
    const y = parseFloat(fo.getAttribute('y')) || 0
    const h = parseFloat(fo.getAttribute('height')) || 20

    const textEl = document.createElementNS('http://www.w3.org/2000/svg', 'text')
    textEl.setAttribute('x', String(x + 4))
    textEl.setAttribute('y', String(y + h / 2 + 5))
    textEl.setAttribute('font-size', '14')
    textEl.setAttribute('font-family', 'sans-serif')
    textEl.setAttribute('fill', '#333')
    textEl.setAttribute('dominant-baseline', 'middle')
    textEl.textContent = textContent

    fo.parentNode.replaceChild(textEl, fo)
  })

  return cloned
}

function serializeSvg(svgEl) {
  const serializer = new XMLSerializer()
  let svgString = serializer.serializeToString(svgEl)

  if (!svgString.includes('xmlns=')) {
    svgString = svgString.replace('<svg', '<svg xmlns="http://www.w3.org/2000/svg"')
  }

  const styles = document.querySelectorAll('style')
  let markmapCss = ''
  styles.forEach(s => {
    if (s.textContent.includes('.markmap')) {
      markmapCss += s.textContent
    }
  })
  if (markmapCss) {
    svgString = svgString.replace('>', `><defs><style>${markmapCss}</style></defs>`)
  }

  return svgString
}

// ===== 获取思维导图完整内容边界（不受用户缩放/平移影响） =====
function getContentBBox() {
  const svgEl = mindmapSvg.value
  const gRoot = svgEl.querySelector('g')
  if (gRoot) {
    try {
      const bbox = gRoot.getBBox()
      if (bbox.width > 0 && bbox.height > 0) {
        const transform = gRoot.getAttribute('transform') || ''
        const translateMatch = transform.match(/translate\(\s*([-\d.e]+)\s*[,\s]\s*([-\d.e]+)\s*\)/)
        const scaleMatch = transform.match(/scale\(\s*([-\d.e]+)/)
        const tx = translateMatch ? parseFloat(translateMatch[1]) : 0
        const ty = translateMatch ? parseFloat(translateMatch[2]) : 0
        const sc = scaleMatch ? parseFloat(scaleMatch[1]) : 1
        return {
          x: bbox.x * sc + tx,
          y: bbox.y * sc + ty,
          width: bbox.width * sc,
          height: bbox.height * sc,
        }
      }
    } catch {}
  }
  try {
    const bbox = svgEl.getBBox()
    if (bbox.width > 0 && bbox.height > 0) return bbox
  } catch {}
  return { x: 0, y: 0, width: 800, height: 600 }
}

// ===== 为导出 SVG 设置完整内容的 viewBox =====
function setFullViewBox(svgClone) {
  const dims = getContentBBox()
  const padding = 60
  const vx = dims.x - padding
  const vy = dims.y - padding
  const vw = dims.width + padding * 2
  const vh = dims.height + padding * 2
  svgClone.setAttribute('viewBox', `${vx} ${vy} ${vw} ${vh}`)
  svgClone.setAttribute('width', String(vw))
  svgClone.setAttribute('height', String(vh))
  return { vw, vh }
}

// ===== 思维导图下载 PNG（4K 超清，完整内容） =====
async function downloadMindmapPng() {
  if (!mindmapSvg.value) return

  const exportSvg = buildExportableSvg()
  if (!exportSvg) return

  const { vw, vh } = setFullViewBox(exportSvg)
  // 限制画布单边尺寸：超大思维导图按比例缩小，避免分配数百 MB 画布导致页面崩溃
  const MAX_CANVAS_SIDE = 4096
  const scale = Math.min(
    Math.max(4, Math.ceil(3840 / vw)),
    MAX_CANVAS_SIDE / Math.max(1, vw),
    MAX_CANVAS_SIDE / Math.max(1, vh),
  )

  let svgString = serializeSvg(exportSvg)

  const canvas = document.createElement('canvas')
  canvas.width = vw * scale
  canvas.height = vh * scale
  const ctx = canvas.getContext('2d')
  ctx.fillStyle = '#ffffff'
  ctx.fillRect(0, 0, canvas.width, canvas.height)

  const img = new Image()
  const blob = new Blob([svgString], { type: 'image/svg+xml;charset=utf-8' })
  const url = URL.createObjectURL(blob)

  return new Promise((resolve) => {
    img.onload = () => {
      ctx.drawImage(img, 0, 0, canvas.width, canvas.height)
      URL.revokeObjectURL(url)
      canvas.toBlob((pngBlob) => {
        if (pngBlob) {
          triggerDownload(pngBlob, getSafeFilename() + ' - 思维导图.png')
        }
        resolve()
      }, 'image/png')
    }
    img.onerror = () => {
      URL.revokeObjectURL(url)
      alert('PNG 导出失败，请使用 SVG 下载')
      resolve()
    }
    img.src = url
  })
}

// ===== 思维导图下载 SVG（完整内容，不受视口影响） =====
function downloadMindmapSvg() {
  if (!mindmapSvg.value) return

  const cloned = mindmapSvg.value.cloneNode(true)
  cloned.querySelectorAll('[transform]').forEach(el => {
    const t = el.getAttribute('transform')
    if (t && t.includes('NaN')) {
      el.setAttribute('transform', 'translate(0,0) scale(1)')
    }
  })

  setFullViewBox(cloned)

  const svgString = serializeSvg(cloned)
  const blob = new Blob([svgString], { type: 'image/svg+xml;charset=utf-8' })
  triggerDownload(blob, getSafeFilename() + ' - 思维导图.svg')
}

// ===== 字幕翻译 =====
async function handleTranslate() {
  if (translating.value) return
  const target = translateTarget.value
  translating.value = true
  try {
    const data = await translateSubtitle(props.videoUrl, target, { title: props.videoTitle })
    translatedSegments.value = data?.segments || []
    translatedLang.value = data?.target_language || target
    if (typeof data?.remaining === 'number' && data.remaining >= 0) {
      quotaInfo.value = { remaining: data.remaining, limit: data.limit ?? 3 }
    }
  } catch (err) {
    if (err.status === 401) {
      removeToken()
      emit('need-login')
    } else if (err.needVip) {
      emit('need-vip')
    } else {
      alert(err.message || '翻译失败，请稍后重试')
    }
  } finally {
    translating.value = false
  }
}

// ===== 公开分享 =====
async function handleShare() {
  if (sharing.value || shareUrl.value) return
  sharing.value = true
  shareError.value = ''
  try {
    const data = await createShare(props.videoUrl, props.videoTitle)
    shareUrl.value = `${window.location.origin}${data.path}`
    await copyShareUrl()
  } catch (err) {
    if (err.status === 401) {
      removeToken()
      emit('need-login')
    } else {
      shareError.value = err.message || '生成分享页失败，请稍后重试'
    }
  } finally {
    sharing.value = false
  }
}

async function copyShareUrl() {
  if (!shareUrl.value) return
  try {
    await navigator.clipboard.writeText(shareUrl.value)
    shareCopied.value = true
    setTimeout(() => { shareCopied.value = false }, 2000)
  } catch (e) {
    // 剪贴板不可用时保留输入框供手动复制
  }
}

// ===== 字幕文件下载 =====
function downloadSubtitle(format) {
  showSubtitleDropdown.value = false
  const isTranslated = format === 'trans_srt' || format === 'trans_vtt'
  const segments = isTranslated ? translatedSegments.value : subtitleData.value.segments
  if (!segments || segments.length === 0) return

  let content = ''
  let ext = format
  const filename = getSafeFilename()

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
  triggerDownload(blob, `${filename} - ${translatedLang.value && isTranslated ? '译文字幕' : '字幕'}.${ext}`)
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

// ===== 通用工具函数 =====
function getSafeFilename() {
  return (props.videoTitle || '视频').replace(/[\\/*?:"<>|]/g, '_').substring(0, 80)
}

function triggerDownload(blob, filename) {
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  document.body.appendChild(a)
  a.click()
  document.body.removeChild(a)
  // 立即 revoke 会让 Firefox/Safari 取消尚未开始的下载，延迟释放更稳妥
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

function handleClickOutside(e) {
  if (subtitleDropdownRef.value && !subtitleDropdownRef.value.contains(e.target)) {
    showSubtitleDropdown.value = false
  }
}

const quotaInfo = ref(null)

// 组件卸载或重新发起时中断未完成的 SSE 连接，避免断开后仍继续生成消耗额度
let summarizeController = null
let chatController = null

async function startSummarize() {
  if (summarizeController) summarizeController.abort()
  summarizeController = new AbortController()
  const signal = summarizeController.signal

  loading.value = true
  summaryText.value = ''
  mindmapMarkdown.value = ''
  quotaInfo.value = null
  translatedSegments.value = []
  translatedLang.value = ''
  shareUrl.value = ''
  shareError.value = ''
  loadingMessage.value = '正在提取视频字幕...'

  let settled = false
  let aborted = false
  try {
    await summarizeVideo(props.videoUrl, 'zh', {
      status: (data) => {
        try {
          const parsed = JSON.parse(data)
          if (parsed.message) loadingMessage.value = parsed.message
        } catch (e) { /* ignore parse error */ }
      },
      subtitle: (data) => {
        try {
          subtitleData.value = JSON.parse(data)
          if (subtitleData.value.has_subtitle) {
            loadingMessage.value = 'AI 正在分析视频内容...'
          }
        } catch (e) { /* ignore parse error */ }
      },
      summary: (data) => {
        try { summaryText.value += JSON.parse(data) } catch { summaryText.value += data }
      },
      mindmap: (data) => {
        try {
          const parsed = JSON.parse(data)
          mindmapMarkdown.value = parsed.markdown || ''
        } catch (e) { /* ignore parse error */ }
      },
      quota: (data) => {
        try { quotaInfo.value = JSON.parse(data) } catch {}
      },
      done: () => {
        settled = true
        loading.value = false
      },
      error: (data) => {
        settled = true
        loading.value = false
        try {
          const parsed = JSON.parse(data)
          if (parsed.need_login) {
            // 总结流程中断，登录成功后需要自动重跑
            emit('need-login', { retrySummary: true })
            return
          }
          if (parsed.need_vip) {
            emit('need-vip')
            return
          }
          alert(parsed.message || '总结失败')
        } catch (e) {
          alert('总结失败: ' + data)
        }
      },
    }, { signal, title: props.videoTitle || '' })
  } catch (err) {
    settled = true
    if (err.name === 'AbortError') {
      aborted = true
    } else if (err.status === 401) {
      // 携带的 Token 已失效：清理本地登录态并提示重新登录（总结中断，登录后重跑）
      removeToken()
      emit('need-login', { retrySummary: true })
    } else {
      alert('总结请求失败: ' + err.message)
    }
  } finally {
    // SSE 断流时可能收不到 done/error，兜底复位，避免 loading 永久卡住
    loading.value = false
    if (signal.aborted) aborted = true
    if (!aborted && !settled && !summaryText.value) {
      alert('连接中断，请重试')
    }
  }
}

function onChatEnter(e) {
  // 中文输入法组合态下回车用于确认候选词，此时不能发送，也不能 preventDefault 打断候选
  if (e.isComposing) return
  e.preventDefault()
  sendQuestion()
}

async function sendQuestion() {
  const question = chatInput.value.trim()
  if (!question || chatLoading.value) return

  if (chatController) chatController.abort()
  chatController = new AbortController()
  const signal = chatController.signal

  chatInput.value = ''
  // 收集最近几轮有效问答作为上下文，让追问（如"第二点展开说说"）能接上
  const priorMessages = chatMessages.value.slice()
  const history = []
  for (let i = 0; i < priorMessages.length - 1; i++) {
    const msg = priorMessages[i]
    if (msg.role !== 'user') continue
    const reply = priorMessages[i + 1]
    if (reply && reply.role === 'assistant' && reply.content && !reply.content.includes('❌')) {
      history.push({ question: msg.content.slice(0, 500), answer: reply.content.slice(0, 1200) })
      i++
    }
  }
  chatMessages.value.push({ role: 'user', content: question })

  const aiMessage = { role: 'assistant', content: '', loading: true }
  chatMessages.value.push(aiMessage)
  // 从数组取回响应式代理再修改；直接改原始对象不会触发视图更新，流式内容会一直到结束才出现
  const aiReply = chatMessages.value[chatMessages.value.length - 1]
  chatLoading.value = true

  await nextTick()
  scrollChatToBottom()

  let settled = false
  let aborted = false
  try {
    await chatWithVideo(
      props.videoUrl,
      question,
      {
        answer: (data) => {
          try { aiReply.content += JSON.parse(data) } catch { aiReply.content += data }
          scrollChatToBottom()
        },
        quota: (data) => {
          try { quotaInfo.value = JSON.parse(data) } catch {}
        },
        done: () => {
          settled = true
          aiReply.loading = false
          chatLoading.value = false
        },
        error: (data) => {
          settled = true
          aiReply.loading = false
          chatLoading.value = false
          let message = '回答失败'
          let needLogin = false
          let needVip = false
          try {
            const parsed = JSON.parse(data)
            message = parsed.message || message
            needLogin = !!parsed.need_login
            needVip = !!parsed.need_vip
          } catch (e) { /* 非 JSON 错误体 */ }
          // 已经流式输出部分内容时保留，只在末尾追加错误提示，避免整段回答被覆盖
          aiReply.content = aiReply.content
            ? `${aiReply.content}\n\n❌ ${message}`
            : `❌ ${message}`
          if (needLogin) emit('need-login')
          if (needVip) emit('need-vip')
        },
      },
      { signal },
      history.slice(-3)
    )
  } catch (err) {
    settled = true
    if (err.name === 'AbortError') {
      aborted = true
    } else if (err.status === 401) {
      removeToken()
      aiReply.content = '❌ 登录已过期，请重新登录'
      emit('need-login')
    } else {
      aiReply.content = '❌ 请求失败: ' + err.message
    }
  } finally {
    // SSE 断流时可能收不到 done/error，兜底复位，避免 chatLoading 永久卡住
    aiReply.loading = false
    chatLoading.value = false
    if (signal.aborted) aborted = true
    if (!aborted && !settled && !aiReply.content) {
      aiReply.content = '❌ 连接中断，请重试'
    }
  }
}

function scrollChatToBottom() {
  nextTick(() => {
    if (chatContainer.value) {
      chatContainer.value.scrollTop = chatContainer.value.scrollHeight
    }
  })
}

onMounted(() => {
  startSummarize()
  document.addEventListener('fullscreenchange', onFullscreenChange)
  document.addEventListener('webkitfullscreenchange', onFullscreenChange)
  document.addEventListener('click', handleClickOutside)
})

onBeforeUnmount(() => {
  if (summarizeController) summarizeController.abort()
  if (chatController) chatController.abort()
  if (summaryRenderTimer) {
    clearTimeout(summaryRenderTimer)
    summaryRenderTimer = null
  }
  if (markmapInstance) {
    try {
      markmapInstance.destroy()
    } catch (e) {
      // 忽略销毁异常，保证卸载流程继续
    }
    markmapInstance = null
  }
  document.removeEventListener('fullscreenchange', onFullscreenChange)
  document.removeEventListener('webkitfullscreenchange', onFullscreenChange)
  document.removeEventListener('click', handleClickOutside)
})
</script>

<style scoped>
/* 总结摘要 Markdown 排版定制 */
.summary-prose :deep(h1) {
  font-size: 1.25rem;
  font-weight: 700;
  margin-top: 1.5rem;
  margin-bottom: 0.75rem;
  color: var(--color-text-primary);
  padding-bottom: 0.5rem;
  border-bottom: 2px solid var(--color-primary-light);
}
.summary-prose :deep(h2) {
  font-size: 1.125rem;
  font-weight: 700;
  margin-top: 1.5rem;
  margin-bottom: 0.75rem;
  color: var(--color-text-primary);
  padding-bottom: 0.5rem;
  border-bottom: 1px solid var(--color-border-light);
}
.summary-prose :deep(h3) {
  font-size: 1rem;
  font-weight: 600;
  margin-top: 1.25rem;
  margin-bottom: 0.5rem;
  color: var(--color-text-primary);
}
.summary-prose :deep(p) {
  margin-bottom: 0.75rem;
  line-height: 1.8;
  color: var(--color-text-primary);
}
.summary-prose :deep(ul), .summary-prose :deep(ol) {
  margin-bottom: 0.75rem;
  padding-left: 1.5rem;
}
.summary-prose :deep(li) {
  margin-bottom: 0.35rem;
  line-height: 1.8;
}
.summary-prose :deep(li::marker) {
  color: var(--color-primary);
}
.summary-prose :deep(strong) {
  color: var(--color-text-primary);
  font-weight: 600;
}
.summary-prose :deep(hr) {
  margin: 1.5rem 0;
  border-color: var(--color-border-light);
}
.summary-prose :deep(blockquote) {
  border-left: 3px solid var(--color-primary);
  padding-left: 1rem;
  color: var(--color-text-secondary);
  font-style: normal;
  margin: 1rem 0;
  background: var(--color-bg-section);
  border-radius: 0 8px 8px 0;
  padding: 0.75rem 1rem;
}
.summary-prose :deep(code) {
  background: var(--color-bg-section);
  padding: 0.15rem 0.4rem;
  border-radius: 4px;
  font-size: 0.85em;
  color: var(--color-primary-dark);
  font-weight: 500;
}
.summary-prose :deep(pre) {
  background: #1e293b;
  color: #e2e8f0;
  border-radius: 8px;
  padding: 1rem;
  overflow-x: auto;
  margin: 1rem 0;
}
.summary-prose :deep(pre code) {
  background: none;
  padding: 0;
  color: inherit;
  font-weight: normal;
}
.summary-prose :deep(table) {
  width: 100%;
  border-collapse: collapse;
  margin: 1rem 0;
  font-size: 0.875rem;
}
.summary-prose :deep(th) {
  background: var(--color-bg-section);
  padding: 0.5rem 0.75rem;
  text-align: left;
  font-weight: 600;
  border-bottom: 2px solid var(--color-border);
}
.summary-prose :deep(td) {
  padding: 0.5rem 0.75rem;
  border-bottom: 1px solid var(--color-border-light);
}
.summary-prose :deep(a) {
  color: var(--color-primary);
  text-decoration: none;
}
.summary-prose :deep(a:hover) {
  text-decoration: underline;
}

/* AI 问答 Markdown 排版（更紧凑） */
.chat-prose :deep(p) {
  margin-bottom: 0.5rem;
  line-height: 1.7;
}
.chat-prose :deep(p:last-child) {
  margin-bottom: 0;
}
.chat-prose :deep(ul), .chat-prose :deep(ol) {
  margin-bottom: 0.5rem;
  padding-left: 1.25rem;
}
.chat-prose :deep(li) {
  margin-bottom: 0.2rem;
  line-height: 1.7;
}
.chat-prose :deep(li::marker) {
  color: var(--color-primary);
}
.chat-prose :deep(code) {
  background: rgba(0,0,0,0.06);
  padding: 0.1rem 0.35rem;
  border-radius: 3px;
  font-size: 0.85em;
}
.chat-prose :deep(blockquote) {
  border-left: 2px solid var(--color-primary);
  padding-left: 0.75rem;
  color: var(--color-text-secondary);
  margin: 0.5rem 0;
}
.chat-prose :deep(strong) {
  font-weight: 600;
}

/* 思维导图：确保 markmap 的 foreignObject 文字正常显示 */
.mindmap-wrapper :deep(.markmap-foreign) {
  display: inline-block !important;
}
.mindmap-wrapper :deep(foreignObject) {
  overflow: visible !important;
}
.mindmap-wrapper :deep(foreignObject div) {
  font: 300 16px/20px sans-serif;
  color: #333;
}

/* 思维导图全屏样式 */
.mindmap-fullscreen {
  position: fixed !important;
  top: 0;
  left: 0;
  right: 0;
  bottom: 0;
  z-index: 40;
  border-radius: 0 !important;
  border: none !important;
  background: #ffffff;
}
</style>
