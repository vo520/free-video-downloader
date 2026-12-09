import { ref, computed, watch } from 'vue'
import { marked } from 'marked'
import DOMPurify from 'dompurify'
import { summarizeVideo, translateSubtitle, createShare } from '../api/summarize.js'
import { removeToken } from '../api/auth.js'
import { toast } from '../utils/toast.js'

marked.setOptions({
  breaks: true,
  gfm: true,
})

// 模型输出与字幕内容不可信，渲染前必须净化，防止 XSS
export function renderMarkdown(text) {
  if (!text) return ''
  return DOMPurify.sanitize(marked.parse(text))
}

// 总结面板状态机：总结流（中断/幂等/额度保护）、字幕翻译、公开分享
export function useSummary({ props, emit }) {
  const loading = ref(false)
  const loadingMessage = ref('正在提取视频字幕...')
  const summaryText = ref('')
  const mindmapMarkdown = ref('')
  const subtitleData = ref({ segments: [], has_subtitle: false })
  const quotaInfo = ref(null)
  // 当前面板是否在回放历史存档（未拉取字幕，也不占用模型额度）
  const fromSaved = computed(() => !!props.initialSummary)

  // 字幕翻译：按原字幕语言自动选择反向目标语言
  const translating = ref(false)
  const translatedSegments = ref([])

  // 公开分享
  const sharing = ref(false)
  const shareUrl = ref('')
  const shareError = ref('')
  const shareCopied = ref(false)

  // 流式 token 逐个追加，节流后再整体渲染，避免每个 token 都做一次全量 marked + 净化
  let summaryRenderTimer = null
  const renderedSummary = ref('')
  watch(summaryText, () => {
    if (summaryRenderTimer) return
    summaryRenderTimer = setTimeout(() => {
      summaryRenderTimer = null
      renderedSummary.value = renderMarkdown(summaryText.value)
    }, 120)
  })

  const translateTarget = computed(() => {
    // ASR 返回的语言可能是 chinese/english 这类全称，不能只判断 zh 前缀
    const lang = (subtitleData.value.language || '').toLowerCase()
    const isChinese = lang.startsWith('zh') || lang.startsWith('chinese') || lang.startsWith('mandarin')
    return isChinese ? 'en' : 'zh'
  })
  const translateTargetLabel = computed(() => (translateTarget.value === 'en' ? '英文' : '中文'))

  // 组件卸载或重新发起时中断未完成的 SSE 连接，避免断开后仍继续生成消耗额度
  let summarizeController = null

  watch(loading, (val) => {
    emit('loading-change', val)
  })

  async function startSummarize() {
    if (summarizeController) summarizeController.abort()
    summarizeController = new AbortController()
    const signal = summarizeController.signal

    loading.value = true
    summaryText.value = ''
    mindmapMarkdown.value = ''
    quotaInfo.value = null
    translatedSegments.value = []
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
            toast(parsed.message || '总结失败')
          } catch (e) {
            toast('总结失败: ' + data)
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
        toast('总结请求失败: ' + err.message)
      }
    } finally {
      // SSE 断流时可能收不到 done/error，兜底复位，避免 loading 永久卡住
      loading.value = false
      if (signal.aborted) aborted = true
      if (!aborted && !settled && !summaryText.value) {
        toast('连接中断，请重试')
      }
    }
  }

  async function handleTranslate() {
    if (translating.value) return
    const target = translateTarget.value
    translating.value = true
    try {
      const data = await translateSubtitle(props.videoUrl, target, { title: props.videoTitle })
      translatedSegments.value = data?.segments || []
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
        toast(err.message || '翻译失败，请稍后重试')
      }
    } finally {
      translating.value = false
    }
  }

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

  // 子组件（AI 问答）回报的额度变化
  function syncQuota(data) {
    try { quotaInfo.value = JSON.parse(data) } catch {}
  }

  // 首次挂载：历史存档直接渲染，否则发起总结
  function init() {
    if (props.initialSummary) {
      // 命中历史存档：直接渲染已持久化的总结与导图，跳过模型调用
      summaryText.value = props.initialSummary
      renderedSummary.value = renderMarkdown(props.initialSummary)
      if (props.initialMindmap) mindmapMarkdown.value = props.initialMindmap
      loading.value = false
      // 回放存档不发起总结，不会触发 loading 变化；显式同步父级，避免沿用上一段流式的“总结中”状态
      emit('loading-change', false)
    } else {
      startSummarize()
    }
  }

  function dispose() {
    if (summarizeController) summarizeController.abort()
    if (summaryRenderTimer) {
      clearTimeout(summaryRenderTimer)
      summaryRenderTimer = null
    }
  }

  return {
    loading, loadingMessage, summaryText, mindmapMarkdown, renderedSummary,
    subtitleData, quotaInfo, fromSaved,
    translating, translatedSegments, translateTargetLabel,
    sharing, shareUrl, shareError, shareCopied,
    startSummarize, handleTranslate, handleShare, copyShareUrl, syncQuota, init, dispose,
  }
}
