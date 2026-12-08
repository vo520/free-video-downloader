import axios from 'axios'

const api = axios.create({
  baseURL: '/api',
  timeout: 120000,
})

export async function parseVideo(url) {
  const { data } = await api.post('/parse', { url })
  return data
}

export async function getDirectUrl(url, formatId, { signal } = {}) {
  const { data } = await api.post('/direct-url', { url, format_id: formatId }, { signal })
  return data
}
