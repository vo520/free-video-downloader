import axios from 'axios'
import { getToken } from './auth'

function authHeaders() {
  const token = getToken()
  return token ? { Authorization: `Bearer ${token}` } : {}
}

export async function getHistory({ kind = '', limit = 20, offset = 0 } = {}) {
  const res = await axios.get('/api/history', {
    params: { kind, limit, offset },
    headers: authHeaders(),
    timeout: 15000,
  })
  return res.data.data || []
}

export async function addHistory(kind, url, title = '') {
  await axios.post('/api/history', { kind, url, title }, {
    headers: authHeaders(),
    timeout: 8000,
  })
}

// 读取该链接已持久化的总结正文；命中即可直接展示，无需再调用模型
export async function getSavedSummary(url) {
  try {
    const res = await axios.get('/api/history/summary', {
      params: { url },
      headers: authHeaders(),
      timeout: 8000,
    })
    const data = res.data?.data
    return data && data.summary ? data : null
  } catch {
    // 未登录或接口异常时静默降级：由回放流程走正常的实时总结
    return null
  }
}
