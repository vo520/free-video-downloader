import axios from 'axios'

const api = axios.create({
  baseURL: '/api',
  timeout: 120000,
})

// 解析结果短缓存：同一链接 10 分钟内复用元数据，减少重复解析请求与匿名限流消耗。
// 仅缓存解析结果，下载仍由 /api/download 实时解析，不受链接临时失效影响。
const PARSE_CACHE_TTL = 10 * 60 * 1000
const PARSE_CACHE_MAX = 30
const parseCache = new Map()

export async function parseVideo(url) {
  const key = String(url || '')
  const hit = parseCache.get(key)
  if (hit && Date.now() - hit.at < PARSE_CACHE_TTL) {
    // 命中后移到队尾，超限时优先淘汰最久未使用的条目
    parseCache.delete(key)
    parseCache.set(key, hit)
    return hit.data
  }
  if (hit) parseCache.delete(key)

  const { data } = await api.post('/parse', { url })
  if (data?.success && data?.data) {
    parseCache.set(key, { at: Date.now(), data })
    while (parseCache.size > PARSE_CACHE_MAX) {
      parseCache.delete(parseCache.keys().next().value)
    }
  }
  return data
}

export async function parsePlaylist(url, limit = 10) {
  const { data } = await api.post('/parse/playlist', { url, limit })
  return data
}

export async function getDirectUrl(url, formatId, { signal } = {}) {
  const { data } = await api.post('/direct-url', { url, format_id: formatId }, { signal })
  return data
}
