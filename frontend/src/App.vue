<template>
  <div class="min-h-screen flex flex-col bg-bg-main">
    <AppHeader
      :user="currentUser"
      @login="showAuthModal('login')"
      @register="showAuthModal('register')"
      @logout="handleLogout"
      @open-vip="handleOpenVip"
      @open-user-center="userCenterVisible = true"
    />
    <main class="flex-1">
      <HeroSection
        @parse="handleParse"
        @batch="openBatch"
        @playlist="handlePlaylist"
        :loading="loading"
        :playlist-loading="playlistLoading"
        :compact="!!videoData"
        :showSlogan="!videoData || demoMode"
      />
      <!-- 视频信息 + AI 总结：左右双栏同屏布局 -->
      <section v-if="videoData" class="py-4 sm:py-6 bg-white">
        <div class="max-w-7xl mx-auto px-4 sm:px-6">
          <div class="flex flex-col lg:flex-row gap-6">
            <!-- 左栏：视频信息 -->
            <div class="w-full lg:w-2/5 lg:flex-shrink-0">
              <VideoResult
                :video="videoData"
                :video-url="currentUrl"
                :summarizing="summarizing"
                @download="handleDownload"
                @summarize="handleSummarize"
              />
            </div>
            <!-- 右栏：AI 总结 -->
            <div class="w-full lg:w-3/5 min-w-0">
              <VideoSummary
                :videoUrl="currentUrl"
                :videoTitle="videoData.title"
                :user="currentUser"
                :key="summaryKey"
                @loading-change="handleSummarizeLoadingChange"
                @need-login="handleNeedLogin"
                @need-vip="handleNeedVip"
              />
            </div>
          </div>
        </div>
      </section>
      <FeatureSection />
      <HowToSection />
      <ComparisonSection />
      <PricingSection :user="currentUser" @open-vip="handleOpenVip" @need-login="showAuthModal('login')" />
      <PlatformSection />
    </main>
    <AppFooter />

    <!-- 支付成功/取消提示 -->
    <Teleport to="body">
      <div v-if="paymentToast" class="fixed top-20 left-1/2 -translate-x-1/2 z-[200] animate-toast-in">
        <div :class="[
          'flex items-center gap-3 px-6 py-4 rounded-2xl shadow-xl border',
          paymentToastClass
        ]">
          <svg v-if="paymentToast === 'success'" class="w-5 h-5 text-green-500" fill="none" stroke="currentColor" viewBox="0 0 24 24">
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 12l2 2 4-4m6 2a9 9 0 11-18 0 9 9 0 0118 0z" />
          </svg>
          <svg v-else-if="paymentToast === 'processing'" class="w-5 h-5 text-blue-500 animate-spin" fill="none" viewBox="0 0 24 24">
            <circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4"></circle>
            <path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z"></path>
          </svg>
          <svg v-else class="w-5 h-5" :class="paymentToast === 'failed' ? 'text-red-500' : 'text-orange-500'" fill="none" stroke="currentColor" viewBox="0 0 24 24">
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 9v2m0 4h.01m-6.938 4h13.856c1.54 0 2.502-1.667 1.732-2.5L13.732 4c-.77-.833-1.964-.833-2.732 0L4.082 16.5c-.77.833.192 2.5 1.732 2.5z" />
          </svg>
          <span class="font-medium text-sm">{{ paymentToastText }}</span>
        </div>
      </div>
    </Teleport>

    <!-- 下载进度浮层：SSE 旁路流驱动，展示准备/下载/合并三态 -->
    <DownloadProgress :tasks="downloadTasks" @dismiss="removeTask" />

    <AuthModal
      :visible="authModalVisible"
      :initialMode="authModalMode"
      @close="authModalVisible = false"
      @success="handleAuthSuccess"
    />

    <UserCenterModal
      :visible="userCenterVisible"
      :user="currentUser"
      @close="userCenterVisible = false"
      @open-vip="userCenterVisible = false; handleOpenVip()"
      @updated="currentUser = $event"
      @replay="handleReplayHistory"
    />

    <BatchDownloadModal :visible="batchVisible" :initial-urls="batchInitialUrls" @close="closeBatch" />
  </div>
</template>

<script setup>
import { ref, reactive, computed, onMounted, onBeforeUnmount, defineAsyncComponent } from 'vue'
import AppHeader from './components/AppHeader.vue'
import HeroSection from './components/HeroSection.vue'
import FeatureSection from './components/FeatureSection.vue'
import HowToSection from './components/HowToSection.vue'
import ComparisonSection from './components/ComparisonSection.vue'
import PricingSection from './components/PricingSection.vue'
import PlatformSection from './components/PlatformSection.vue'
import AppFooter from './components/AppFooter.vue'
import AuthModal from './components/AuthModal.vue'
import UserCenterModal from './components/UserCenterModal.vue'
import BatchDownloadModal from './components/BatchDownloadModal.vue'
import DownloadProgress from './components/DownloadProgress.vue'
// 视频信息与 AI 总结仅在解析成功后挂载，拆成异步块，避免 markmap/marked 等大依赖进入首屏
const VideoResult = defineAsyncComponent(() => import('./components/VideoResult.vue'))
const VideoSummary = defineAsyncComponent(() => import('./components/VideoSummary.vue'))
import { parseVideo, parsePlaylist } from './api/video.js'
import { getSavedUser, fetchMe, logout as logoutApi, isLoggedIn } from './api/auth.js'
import { createCheckoutSession, getOrders } from './api/payment.js'
import { addHistory } from './api/history.js'

const demoMode = ref(false)
let enterCount = 0
let enterTimer = null

function onKeyDown(e) {
  if (e.key === 'Enter' && !e.target.matches('input, textarea, [contenteditable]')) {
    enterCount++
    clearTimeout(enterTimer)
    if (enterCount >= 3) {
      demoMode.value = !demoMode.value
      enterCount = 0
    } else {
      enterTimer = setTimeout(() => { enterCount = 0 }, 800)
    }
  }
}

onMounted(() => {
  document.addEventListener('keydown', onKeyDown)
  restoreUser()
  checkPaymentResult()
})
onBeforeUnmount(() => {
  document.removeEventListener('keydown', onKeyDown)
  progressStreams.forEach(es => es.close())
  progressStreams.clear()
  downloadTasks.forEach(t => clearTimeout(t.armTimer))
})

// ===== 用户状态管理 =====
const currentUser = ref(null)
const authModalVisible = ref(false)
const authModalMode = ref('login')
const userCenterVisible = ref(false)
const batchVisible = ref(false)
const batchInitialUrls = ref([])
const playlistLoading = ref(false)

function showAuthModal(mode = 'login') {
  authModalMode.value = mode
  authModalVisible.value = true
}

// 总结面板因未登录中断时置位，登录成功后只重跑这一次，避免无谓重置
let loginRetryPending = false

function handleNeedLogin(options) {
  // 只有总结流程因未登录中断时才在登录后重跑；翻译/问答/分享只需登录，
  // 若也置位会在登录后重置整个面板并额外消耗一次总结额度
  loginRetryPending = !!(options && options.retrySummary)
  // 局部接口已判定登录失效并清理 Token 时，同步复位用户态，避免头部仍显示已登录
  if (!isLoggedIn()) currentUser.value = null
  showAuthModal('login')
}

function handleNeedVip() {
  handleOpenVip()
}

function handleAuthSuccess(user) {
  currentUser.value = user
  // 仅在因未登录导致总结中断时重跑，避免登录后重置用户当前所在的 Tab / 问答记录
  const shouldRetry = loginRetryPending && !!videoData.value
  loginRetryPending = false
  if (shouldRetry) summaryKey.value++
}

function handleLogout() {
  logoutApi()
  currentUser.value = null
  // 登出后清空中断重试标记，避免下次登录时误触发总结重跑
  loginRetryPending = false
}

async function restoreUser() {
  if (!isLoggedIn()) return
  const saved = getSavedUser()
  if (saved) currentUser.value = saved
  try {
    currentUser.value = await fetchMe()
  } catch (err) {
    // 仅鉴权失效时登出；网络抖动保留本地登录态
    if (err?.response?.status === 401) {
      handleLogout()
    }
  }
}

// ===== VIP 购买 =====
const vipLoading = ref(false)
// 支付是整页跳转，跳转前暂存当前视频，支付成功回跳后自动恢复解析与总结
const VIP_RETURN_KEY = 'vip_return_video'

function takeVipReturnUrl() {
  try {
    const raw = sessionStorage.getItem(VIP_RETURN_KEY)
    sessionStorage.removeItem(VIP_RETURN_KEY)
    if (!raw) return ''
    const { url } = JSON.parse(raw)
    return typeof url === 'string' ? url : ''
  } catch {
    return ''
  }
}

async function handleOpenVip() {
  if (vipLoading.value) return
  if (!isLoggedIn()) {
    showAuthModal('login')
    return
  }
  vipLoading.value = true
  try {
    const { checkout_url } = await createCheckoutSession('monthly')
    if (videoData.value && currentUrl.value) {
      try {
        sessionStorage.setItem(VIP_RETURN_KEY, JSON.stringify({ url: currentUrl.value }))
      } catch {}
    }
    window.location.href = checkout_url
  } catch (err) {
    vipLoading.value = false
    const msg = err.response?.data?.detail || err.message || '创建支付失败'
    alert(typeof msg === 'string' ? msg : JSON.stringify(msg))
  }
}

// ===== 支付结果处理 =====
const paymentToast = ref(null)

const paymentToastClass = computed(() => {
  if (paymentToast.value === 'success') return 'bg-green-50 border-green-200 text-green-800'
  if (paymentToast.value === 'processing') return 'bg-blue-50 border-blue-200 text-blue-800'
  if (paymentToast.value === 'failed') return 'bg-red-50 border-red-200 text-red-800'
  return 'bg-orange-50 border-orange-200 text-orange-800'
})

const paymentToastText = computed(() => {
  if (paymentToast.value === 'success') return 'VIP 开通成功！已为你激活全部高级功能'
  if (paymentToast.value === 'processing') return '支付成功，正在确认订单...'
  if (paymentToast.value === 'failed') return '订单支付未完成，请重新尝试开通'
  if (paymentToast.value === 'pending') return '支付已完成，VIP 稍后自动开通，请稍后刷新查看'
  return '支付已取消，你可以随时再次开通'
})

async function checkPaymentResult() {
  const params = new URLSearchParams(window.location.search)
  const payment = params.get('payment')
  const orderNo = params.get('order_no') || ''
  if (payment !== 'success' && payment !== 'cancel') return
  window.history.replaceState({}, '', window.location.pathname)

  if (payment === 'cancel') {
    sessionStorage.removeItem(VIP_RETURN_KEY)
    paymentToast.value = 'cancel'
    setTimeout(() => { paymentToast.value = null }, 5000)
    return
  }

  paymentToast.value = 'processing'
  if (!isLoggedIn()) {
    setTimeout(() => { paymentToast.value = null }, 5000)
    return
  }

  // Stripe webhook 可能晚于浏览器回跳，轮询本次订单状态确认是否已到账。
  // 续费用户回跳时 is_vip 本就为 true，只看权益会误报成功，必须优先按 order_no 判断
  for (let i = 0; i < 5; i++) {
    try {
      const [me, orders] = await Promise.all([
        fetchMe(),
        orderNo ? getOrders() : Promise.resolve(null),
      ])
      currentUser.value = me
      const order = orders?.find((o) => o.order_no === orderNo)
      if (order && ['failed', 'expired', 'rejected'].includes(order.status)) {
        sessionStorage.removeItem(VIP_RETURN_KEY)
        paymentToast.value = 'failed'
        setTimeout(() => { paymentToast.value = null }, 6000)
        return
      }
      // 有订单号时以订单状态为准；无订单号（如手动带参访问）退回权益判断
      if (order ? order.status === 'paid' : !!me?.is_vip) {
        paymentToast.value = 'success'
        // 支付成功回跳：恢复购买前正在查看的视频，自动重新解析并生成总结
        const returnUrl = takeVipReturnUrl()
        if (returnUrl) handleParse(returnUrl)
        setTimeout(() => { paymentToast.value = null }, 5000)
        return
      }
    } catch {}
    await new Promise((resolve) => setTimeout(resolve, 1500))
  }

  // 轮询超时：webhook 可能仍在处理中，提示稍后刷新
  paymentToast.value = 'pending'
  setTimeout(() => { paymentToast.value = null }, 6000)
}

// ===== 视频功能 =====
const loading = ref(false)
const videoData = ref(null)
const currentUrl = ref('')
const summaryKey = ref(0)
// 解析请求序号：只接受最后一次请求的结果，避免慢响应覆盖新视频
let parseSeq = 0
const summarizing = ref(false)

function handleSummarize() {
  summaryKey.value++
}

function handleSummarizeLoadingChange(isLoading) {
  summarizing.value = isLoading
}

async function handleParse(url) {
  const seq = ++parseSeq
  loading.value = true
  videoData.value = null
  currentUrl.value = url
  try {
    const res = await parseVideo(url)
    if (seq !== parseSeq) return
    if (res.success) {
      videoData.value = res.data
      summaryKey.value++
    } else {
      alert('解析失败：' + (res.error || '未知错误'))
    }
  } catch (err) {
    if (seq !== parseSeq) return
    const msg = err.response?.data?.detail?.error || err.response?.data?.detail || err.message
    alert('解析失败：' + msg)
  } finally {
    if (seq === parseSeq) loading.value = false
  }
}

function openBatch() {
  batchInitialUrls.value = []
  batchVisible.value = true
}

function closeBatch() {
  batchVisible.value = false
  batchInitialUrls.value = []
}

// 合集解析：拿到条目链接后预填进批量下载弹窗，复用其解析、选格式、批量下载流程
async function handlePlaylist(url) {
  if (playlistLoading.value) return
  playlistLoading.value = true
  try {
    const res = await parsePlaylist(url, 10)
    const items = res?.data?.items || []
    if (!res?.success || !items.length) {
      alert('合集解析失败：' + (res?.error || '未识别到可用视频'))
      return
    }
    batchInitialUrls.value = items.map((it) => it.url).filter(Boolean)
    batchVisible.value = true
  } catch (err) {
    const detail = err.response?.data?.detail
    const msg = (typeof detail === 'string' ? detail : detail?.error) || err.message || '合集解析失败'
    alert('合集解析失败：' + msg)
  } finally {
    playlistLoading.value = false
  }
}

function handleReplayHistory(url) {
  if (!url) return
  userCenterVisible.value = false
  handleParse(url)
}

// ===== 下载进度（SSE 旁路流：文件仍走浏览器原生下载） =====
const downloadTasks = reactive([])
const progressStreams = new Map()
let downloadTaskSeq = 0
let lastDownloadAt = {}

function removeTask(id) {
  const i = downloadTasks.findIndex(t => t.id === id)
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
function createProgressToken() {
  if (globalThis.crypto?.randomUUID) return crypto.randomUUID()
  const bytes = crypto.getRandomValues(new Uint8Array(16))
  bytes[6] = (bytes[6] & 0x0f) | 0x40
  bytes[8] = (bytes[8] & 0x3f) | 0x80
  const hex = Array.from(bytes, b => b.toString(16).padStart(2, '0')).join('')
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`
}

function startDownloadProgress(pt, fallbackTitle) {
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

function handleDownload(formatId) {
  if (!formatId) return
  // 同一画质连点会重复触发服务端下载，短暂冷却拦截；切换画质不受影响
  const now = Date.now()
  if (now - (lastDownloadAt[formatId] || 0) < 2000) return
  lastDownloadAt[formatId] = now

  // 记录下载历史：失败不影响实际下载
  if (isLoggedIn()) {
    addHistory('download', currentUrl.value, videoData.value?.title || '').catch(() => {})
  }
  const pt = createProgressToken()
  const params = new URLSearchParams({ url: currentUrl.value, format_id: formatId, pt })
  // 先开进度流再触发下载：注册表会给未注册 pt 10s 宽限，顺序安全
  startDownloadProgress(pt, videoData.value?.title || '')
  // 交给浏览器原生下载，避免把整段视频读入前端内存
  const a = document.createElement('a')
  a.href = `/api/download?${params.toString()}`
  // 新标签页打开：成功时附件直接下载，失败时错误页不会顶掉当前页面
  a.target = '_blank'
  a.rel = 'noopener'
  document.body.appendChild(a)
  a.click()
  a.remove()
}
</script>

<style>
@keyframes toast-in {
  from { opacity: 0; transform: translate(-50%, -10px); }
  to { opacity: 1; transform: translate(-50%, 0); }
}
.animate-toast-in {
  animation: toast-in 0.3s ease-out;
}
</style>
