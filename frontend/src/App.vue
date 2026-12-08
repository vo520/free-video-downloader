<template>
  <div class="min-h-screen flex flex-col bg-bg-main">
    <AppHeader
      :user="currentUser"
      @login="showAuthModal('login')"
      @register="showAuthModal('register')"
      @logout="handleLogout"
      @open-vip="handleOpenVip"
    />
    <main class="flex-1">
      <HeroSection
        @parse="handleParse"
        :loading="loading"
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
          <svg v-else class="w-5 h-5 text-orange-500" fill="none" stroke="currentColor" viewBox="0 0 24 24">
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 9v2m0 4h.01m-6.938 4h13.856c1.54 0 2.502-1.667 1.732-2.5L13.732 4c-.77-.833-1.964-.833-2.732 0L4.082 16.5c-.77.833.192 2.5 1.732 2.5z" />
          </svg>
          <span class="font-medium text-sm">{{ paymentToastText }}</span>
        </div>
      </div>
    </Teleport>

    <AuthModal
      :visible="authModalVisible"
      :initialMode="authModalMode"
      @close="authModalVisible = false"
      @success="handleAuthSuccess"
    />
  </div>
</template>

<script setup>
import { ref, computed, onMounted, onBeforeUnmount } from 'vue'
import AppHeader from './components/AppHeader.vue'
import HeroSection from './components/HeroSection.vue'
import VideoResult from './components/VideoResult.vue'
import VideoSummary from './components/VideoSummary.vue'
import FeatureSection from './components/FeatureSection.vue'
import HowToSection from './components/HowToSection.vue'
import ComparisonSection from './components/ComparisonSection.vue'
import PricingSection from './components/PricingSection.vue'
import PlatformSection from './components/PlatformSection.vue'
import AppFooter from './components/AppFooter.vue'
import AuthModal from './components/AuthModal.vue'
import { parseVideo } from './api/video.js'
import { getSavedUser, fetchMe, logout as logoutApi, isLoggedIn } from './api/auth.js'
import { createCheckoutSession } from './api/payment.js'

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
onBeforeUnmount(() => { document.removeEventListener('keydown', onKeyDown) })

// ===== 用户状态管理 =====
const currentUser = ref(null)
const authModalVisible = ref(false)
const authModalMode = ref('login')

function showAuthModal(mode = 'login') {
  authModalMode.value = mode
  authModalVisible.value = true
}

// 总结面板因未登录/未开通 VIP 中断时置位，成功后只重跑这一次，避免无谓重置
let loginRetryPending = false
let vipRetryPending = false

function handleNeedLogin() {
  loginRetryPending = true
  showAuthModal('login')
}

function handleNeedVip() {
  vipRetryPending = true
  handleOpenVip()
}

function handleAuthSuccess(user) {
  currentUser.value = user
  // 仅在因未登录导致总结中断时重跑，避免登录后重置用户当前所在的 Tab / 问答记录
  if (videoData.value && loginRetryPending) {
    loginRetryPending = false
    summaryKey.value++
  }
}

function handleLogout() {
  logoutApi()
  currentUser.value = null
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

async function handleOpenVip() {
  if (vipLoading.value) return
  if (!isLoggedIn()) {
    showAuthModal('login')
    return
  }
  vipLoading.value = true
  try {
    const { checkout_url } = await createCheckoutSession('monthly')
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
  return 'bg-orange-50 border-orange-200 text-orange-800'
})

const paymentToastText = computed(() => {
  if (paymentToast.value === 'success') return 'VIP 开通成功！已为你激活全部高级功能'
  if (paymentToast.value === 'processing') return '支付成功，正在确认订单...'
  if (paymentToast.value === 'pending') return '支付已完成，VIP 稍后自动开通，请稍后刷新查看'
  return '支付已取消，你可以随时再次开通'
})

async function checkPaymentResult() {
  const params = new URLSearchParams(window.location.search)
  const payment = params.get('payment')
  if (payment !== 'success' && payment !== 'cancel') return
  window.history.replaceState({}, '', window.location.pathname)

  if (payment === 'cancel') {
    paymentToast.value = 'cancel'
    setTimeout(() => { paymentToast.value = null }, 5000)
    return
  }

  paymentToast.value = 'processing'
  if (!isLoggedIn()) {
    setTimeout(() => { paymentToast.value = null }, 5000)
    return
  }

  // Stripe webhook 可能晚于浏览器回跳，轮询几次确认 VIP 是否已到账
  for (let i = 0; i < 5; i++) {
    try {
      const me = await fetchMe()
      currentUser.value = me
      if (me?.is_vip) {
        paymentToast.value = 'success'
        // 仅当此前因额度/VIP 限制中断过总结时才重跑，避免重置当前 Tab
        if (videoData.value && vipRetryPending) {
          vipRetryPending = false
          summaryKey.value++
        }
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

function handleDownload(formatId) {
  if (!formatId) return
  const params = new URLSearchParams({ url: currentUrl.value, format_id: formatId })
  // 交给浏览器原生下载，避免把整段视频读入前端内存
  const a = document.createElement('a')
  a.href = `/api/download?${params.toString()}`
  // 新标签页打开：成功时附件直接下载，失败时错误 JSON 不会顶掉当前页面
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
