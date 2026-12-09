<template>
  <div class="bg-white rounded-2xl border border-border shadow-lg overflow-hidden h-full flex flex-col">
        <!-- 标签页导航：窄屏可横向滚动，激活态统一为 primary 文字 + 底部指示条 -->
        <div class="flex border-b border-border-light overflow-x-auto">
          <button
            v-for="tab in tabs"
            :key="tab.key"
            @click="activeTab = tab.key"
            :class="[
              'flex items-center gap-2 px-3 sm:px-5 py-3.5 text-sm transition-all relative whitespace-nowrap cursor-pointer',
              activeTab === tab.key
                ? 'text-primary font-semibold'
                : 'font-medium text-text-secondary hover:text-text-primary hover:bg-gray-50'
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
            <!-- 空态：尚未生成总结 -->
            <div
              v-if="!summaryText && !loading"
              class="flex flex-col items-center justify-center py-16 text-center"
            >
              <svg class="w-12 h-12 mb-3 text-text-muted opacity-40" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"
                  d="M9 12h6m-6 4h6m2 5H7a2 2 0 01-2-2V5a2 2 0 012-2h5.586a1 1 0 01.707.293l5.414 5.414a1 1 0 01.293.707V19a2 2 0 01-2 2z" />
              </svg>
              <p class="text-sm text-text-secondary mb-1">还没有生成总结</p>
              <p class="text-xs text-text-muted">点击左侧视频卡片中的「AI 总结」开始生成</p>
            </div>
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
            <SummarySubtitleUpload
              :subtitle-data="subtitleData"
              :video-title="videoTitle"
              :loading="loading"
              :from-saved="fromSaved"
              :translating="translating"
              :translated-segments="translatedSegments"
              :translate-target-label="translateTargetLabel"
              @translate="handleTranslate"
              @clear-translations="translatedSegments = []"
            />
          </div>

          <!-- 思维导图 Tab：按需挂载，markmap 依赖体积大，拆成独立异步块 -->
          <div v-if="activeTab === 'mindmap'">
            <SummaryMindmap
              :markdown="mindmapMarkdown"
              :loading="loading"
              :active="activeTab === 'mindmap'"
              :video-title="videoTitle"
            />
          </div>

          <!-- AI 问答 Tab -->
          <div v-show="activeTab === 'qa'">
            <SummaryChat
              :video-url="videoUrl"
              @need-login="emit('need-login', $event)"
              @need-vip="emit('need-vip')"
              @quota="syncQuota"
            />
          </div>
        </div>
  </div>
</template>

<script setup>
import { ref, onMounted, onBeforeUnmount, defineAsyncComponent, h } from 'vue'
import { useSummary } from '../composables/useSummary.js'
import SummarySubtitleUpload from './summary/SummarySubtitleUpload.vue'
import SummaryChat from './summary/SummaryChat.vue'

// markmap 及其 d3 依赖体积较大：只有打开思维导图标签时才加载该异步块
const SummaryMindmap = defineAsyncComponent({
  loader: () => import('./summary/SummaryMindmap.vue'),
  // 首次加载期间给出占位，避免标签页短暂空白
  loadingComponent: {
    render: () =>
      h(
        'div',
        { class: 'flex items-center justify-center py-16 text-sm text-text-muted' },
        '正在加载思维导图模块...'
      ),
  },
})

const props = defineProps({
  videoUrl: { type: String, required: true },
  videoTitle: { type: String, default: '' },
  user: { type: Object, default: null },
  // 历史存档：非空时直接展示，跳过模型调用
  initialSummary: { type: String, default: '' },
  initialMindmap: { type: String, default: '' },
})
const emit = defineEmits(['loading-change', 'need-login', 'need-vip'])

const {
  loading, loadingMessage, summaryText, mindmapMarkdown, renderedSummary,
  subtitleData, quotaInfo, fromSaved,
  translating, translatedSegments, translateTargetLabel,
  sharing, shareUrl, shareError, shareCopied,
  handleTranslate, handleShare, copyShareUrl, syncQuota, init, dispose,
} = useSummary({ props, emit })

const tabs = [
  { key: 'summary', label: '总结摘要', icon: '📝' },
  { key: 'subtitle', label: '字幕文本', icon: '📄' },
  { key: 'mindmap', label: '思维导图', icon: '🧠' },
  { key: 'qa', label: 'AI 问答', icon: '💬' },
]

const activeTab = ref('summary')

onMounted(init)

onBeforeUnmount(() => {
  dispose()
  // 中断的流不会再触发 loading 变化（watcher 已随组件销毁），显式复位父级“总结中”状态
  emit('loading-change', false)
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
</style>
