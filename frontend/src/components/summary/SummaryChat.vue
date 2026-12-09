<template>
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
          <div v-if="msg.role === 'assistant'" class="chat-prose prose prose-slate prose-sm max-w-none" v-html="msg.html || ''"></div>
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
        maxlength="2000"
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
</template>

<script setup>
import { ref, nextTick, onBeforeUnmount } from 'vue'
import { chatWithVideo } from '../../api/summarize.js'
import { removeToken } from '../../api/auth.js'
import { renderMarkdown } from '../../composables/useSummary.js'

const props = defineProps({
  videoUrl: { type: String, required: true },
})
const emit = defineEmits(['need-login', 'need-vip', 'quota'])

const chatMessages = ref([])
const chatInput = ref('')
const chatLoading = ref(false)
const chatContainer = ref(null)

let chatController = null

// 流式回答渲染节流：每个 token 都重新 marked + 净化会随文本增长重复解析整段内容
let answerRenderTimer = null
let pendingAnswerMsg = null

function scheduleAnswerRender(msg) {
  pendingAnswerMsg = msg
  if (answerRenderTimer) return
  answerRenderTimer = setTimeout(() => {
    answerRenderTimer = null
    if (pendingAnswerMsg) {
      pendingAnswerMsg.html = renderMarkdown(pendingAnswerMsg.content)
      pendingAnswerMsg = null
    }
  }, 120)
}

function finalizeAnswerRender(msg) {
  if (answerRenderTimer) {
    clearTimeout(answerRenderTimer)
    answerRenderTimer = null
  }
  pendingAnswerMsg = null
  msg.html = renderMarkdown(msg.content || '')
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
          scheduleAnswerRender(aiReply)
          scrollChatToBottom()
        },
        quota: (data) => {
          emit('quota', data)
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
    // 结束（含错误分支追加的 ❌ 提示）时立即渲染最终内容，不依赖节流定时器
    finalizeAnswerRender(aiReply)
  }
}

function onChatEnter(e) {
  // 中文输入法组合态下回车用于确认候选词，此时不能发送，也不能 preventDefault 打断候选
  if (e.isComposing) return
  e.preventDefault()
  sendQuestion()
}

function scrollChatToBottom() {
  nextTick(() => {
    if (chatContainer.value) {
      chatContainer.value.scrollTop = chatContainer.value.scrollHeight
    }
  })
}

onBeforeUnmount(() => {
  if (chatController) chatController.abort()
  if (answerRenderTimer) {
    clearTimeout(answerRenderTimer)
    answerRenderTimer = null
  }
  pendingAnswerMsg = null
})
</script>

<style scoped>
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
</style>
