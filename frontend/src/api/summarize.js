/**
 * AI 视频总结 API 封装
 * 使用原生 fetch + ReadableStream 处理 SSE 流式响应
 */

import { getToken } from './auth'

async function handleSSEStream(response, callbacks) {
  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  let currentEvent = ''
  let dataLines = []
  let hasData = false

  function dispatch() {
    if (hasData && currentEvent) {
      const handler = callbacks[currentEvent]
      if (handler) handler(dataLines.join('\n'))
    }
    dataLines = []
    hasData = false
    currentEvent = ''
  }

  function handleLine(rawLine) {
    // 兼容服务端使用 \r\n 换行的 SSE
    const line = rawLine.endsWith('\r') ? rawLine.slice(0, -1) : rawLine
    if (line === '') {
      dispatch()
      return
    }

    if (line.startsWith(':')) return

    const colonIdx = line.indexOf(':')
    if (colonIdx < 0) return

    const field = line.slice(0, colonIdx)
    let val = line.slice(colonIdx + 1)
    if (val.startsWith(' ')) val = val.slice(1)

    if (field === 'event') {
      currentEvent = val
    } else if (field === 'data') {
      hasData = true
      dataLines.push(val)
    }
  }

  try {
    while (true) {
      const { done, value } = await reader.read()
      if (done) break

      buffer += decoder.decode(value, { stream: true })
      const lines = buffer.split('\n')
      buffer = lines.pop() || ''

      for (const rawLine of lines) handleLine(rawLine)
    }
    // 服务端尾部未带换行时，把残留内容也作为最后一行处理
    buffer += decoder.decode()
    if (buffer) handleLine(buffer)
    dispatch()
  } finally {
    // 提前退出（异常/回调中断）时主动释放连接，避免流悬挂
    try {
      await reader.cancel()
    } catch (e) {
      // 流已关闭
    }
  }
}

function authHeaders() {
  const token = getToken()
  const headers = { 'Content-Type': 'application/json' }
  if (token) headers['Authorization'] = `Bearer ${token}`
  return headers
}

async function ensureOk(response) {
  if (response.ok) return
  let detail = ''
  try {
    const data = await response.json()
    detail = data.detail || data.message || ''
  } catch (e) {
    // 非 JSON 错误响应
  }
  const error = new Error(typeof detail === 'string' && detail ? detail : `请求失败: ${response.status}`)
  // 保留 HTTP 状态码，调用方可据此区分登录过期与普通错误
  error.status = response.status
  throw error
}

export async function summarizeVideo(url, language = 'zh', callbacks = {}, options = {}) {
  const response = await fetch('/api/summarize', {
    method: 'POST',
    headers: authHeaders(),
    // title 仅用于服务端历史记录展示
    body: JSON.stringify({ url, language, title: options.title || '' }),
    signal: options.signal,
  })

  await ensureOk(response)
  await handleSSEStream(response, callbacks)
}

export async function translateSubtitle(url, targetLanguage = 'zh', options = {}) {
  const response = await fetch('/api/translate', {
    method: 'POST',
    headers: authHeaders(),
    body: JSON.stringify({
      url,
      target_language: targetLanguage,
      title: options.title || '',
    }),
    signal: options.signal,
  })

  if (!response.ok) {
    let detail = ''
    try {
      const data = await response.json()
      detail = data.detail || data.message || ''
    } catch (e) {
      // 非 JSON 错误响应
    }
    const error = new Error(
      typeof detail === 'string' && detail
        ? detail
        : (detail && detail.message) || `翻译失败: ${response.status}`
    )
    error.status = response.status
    error.needVip = !!(detail && typeof detail === 'object' && detail.need_vip)
    throw error
  }

  const data = await response.json()
  return data.data
}

export async function createShare(url, title = '') {
  const response = await fetch('/api/share', {
    method: 'POST',
    headers: authHeaders(),
    body: JSON.stringify({ url, title }),
  })

  if (!response.ok) {
    let detail = ''
    try {
      const data = await response.json()
      detail = data.detail || data.message || ''
    } catch (e) {
      // 非 JSON 错误响应
    }
    const error = new Error(
      typeof detail === 'string' && detail ? detail : `分享失败: ${response.status}`
    )
    error.status = response.status
    throw error
  }

  const data = await response.json()
  return data.data
}

export async function chatWithVideo(url, question, callbacks = {}, options = {}, history = []) {
  const response = await fetch('/api/chat', {
    method: 'POST',
    headers: authHeaders(),
    // 字幕由服务端缓存/抓取，客户端不再上传，避免接口被当作通用模型代理
    body: JSON.stringify({ url, question, history }),
    signal: options.signal,
  })

  await ensureOk(response)
  await handleSSEStream(response, callbacks)
}
