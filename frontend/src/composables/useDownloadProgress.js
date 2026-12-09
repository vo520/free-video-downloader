import { reactive } from 'vue'

// ===== 下载进度（SSE 旁路流：文件仍走浏览器原生下载） =====
// 模块级共享状态：App 与批量下载弹窗共用同一份任务列表，由全局 DownloadProgress 统一渲染
const downloadTasks = reactive([])
const progressStreams = new Map()
let downloadTaskSeq = 0

function removeTask(id) {
  const i = downloadTasks.findIndex((t) => t.id === id)
  if (i >= 0) downloadTasks.splice(i, 1)
}

function settleTask(t, status, message) {
  if (t.settled) return
  t.settled = true
  t.status = status
  if (message) t.message = message
  clearTimeout(t.armTimer)
  progressStreams.get(t.id)?.close()
  progressStreams.delete(t.id)
  // 终态卡片停留 5s 后自动消失
  setTimeout(() => removeTask(t.id), 5000)
}

// 后端 pt 只接受 UUID 格式；非安全上下文的浏览器没有 randomUUID，
// 用 getRandomValues 生成等价格式，避免 422 把下载请求本身打回
export function createProgressToken() {
  if (globalThis.crypto?.randomUUID) return crypto.randomUUID()
  const bytes = crypto.getRandomValues(new Uint8Array(16))
  bytes[6] = (bytes[6] & 0x0f) | 0x40
  bytes[8] = (bytes[8] & 0x3f) | 0x80
  const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('')
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`
}

export function startDownloadProgress(pt, fallbackTitle) {
  const t = reactive({
    id: `${pt}-${++downloadTaskSeq}`,
    pt,
    stage: 'preparing',
    percent: 0,
    determinate: false,
    message: '',
    title: fallbackTitle,
    status: 'active',
    settled: false,
    armTimer: null,
  })
  downloadTasks.push(t)
  // 60s 无任何事件视为流已死：报错收口，避免卡片永久转圈
  const arm = () => {
    clearTimeout(t.armTimer)
    t.armTimer = setTimeout(() => settleTask(t, 'failed', '进度连接中断'), 60000)
  }
  arm()
  const es = new EventSource(`/api/download/progress?pt=${encodeURIComponent(pt)}`)
  progressStreams.set(t.id, es)
  es.addEventListener('progress', (ev) => {
    arm()
    let data
    try { data = JSON.parse(ev.data) } catch { return }
    if (data.stage) t.stage = data.stage
    // 总大小未知时后端只推 stage（percent 保持 0），0 不视为可确定进度
    if (typeof data.percent === 'number' && data.percent > 0) { t.percent = data.percent; t.determinate = true }
    if (data.message) t.message = data.message
    if (data.stage === 'done') settleTask(t, 'success')
    else if (data.stage === 'error') settleTask(t, 'failed', data.message)
  })
  es.onerror = () => {
    // 正常终态已在 settle 中关流；走到这里说明连接异常断开
    settleTask(t, 'failed', '进度连接中断')
  }
}

// 关闭全部进度流并清空任务（仅在应用卸载时调用）
function dispose() {
  progressStreams.forEach((es) => es.close())
  progressStreams.clear()
  downloadTasks.forEach((t) => clearTimeout(t.armTimer))
  downloadTasks.splice(0, downloadTasks.length)
}

export function useDownloadProgress() {
  return { downloadTasks, createProgressToken, startDownloadProgress, removeTask, dispose }
}
