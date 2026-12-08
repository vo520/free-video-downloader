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
