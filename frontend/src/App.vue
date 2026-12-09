<template>
  <div class="min-h-screen flex flex-col bg-bg-main">
    <ToastHost />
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
        @batch="batchInitialUrls = []; batchVisible = true"
        @playlist="handlePlaylist"
        :loading="loading"
        :playlist-loading="playlistLoading"
        :compact="!!videoData"
        :showSlogan="!videoData"
        :error="heroError"
        @clear-error="heroError = false"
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
                :downloading="downloading"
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
                :initial-summary="currentSavedSummary?.summary || ''"
                :initial-mindmap="currentSavedSummary?.mindmap || ''"
                :key="summaryKey"
                @loading-change="summarizing = $event"
                @need-login="handleNeedLogin"
                @need-vip="handleOpenVip"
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
    <PaymentToast :type="paymentToast" />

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

    <BatchDownloadModal :visible="batchVisible" :initial-urls="batchInitialUrls" @close="batchVisible = false; batchInitialUrls = []" />
  </div>
</template>

<script setup>
import { ref, computed, onMounted, onBeforeUnmount, defineAsyncComponent } from 'vue'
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
import ToastHost from './components/ToastHost.vue'
import PaymentToast from './components/PaymentToast.vue'
// 视频信息与 AI 总结仅在解析成功后挂载，拆成异步块，避免 markmap/marked 等大依赖进入首屏
const VideoResult = defineAsyncComponent(() => import('./components/VideoResult.vue'))
const VideoSummary = defineAsyncComponent(() => import('./components/VideoSummary.vue'))
import { parseVideo, parsePlaylist } from './api/video.js'
import { getSavedUser, fetchMe, logout as logoutApi, isLoggedIn } from './api/auth.js'
import { createCheckoutSession } from './api/payment.js'
import { addHistory, getSavedSummary } from './api/history.js'
import { normalizeUrl, extractFirstUrl } from './utils/url.js'
import { apiErrorMessage } from './utils/error.js'
import { toast } from './utils/toast.js'
import { useDownloadProgress } from './composables/useDownloadProgress.js'
import { usePaymentReturn } from './composables/usePaymentReturn.js'

const { downloadTasks, createProgressToken, startDownloadProgress, removeTask, dispose: disposeProgress } = useDownloadProgress()

onMounted(() => {
  restoreUser()
  checkPaymentResult()
})
onBeforeUnmount(() => {
  disposeProgress()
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

async function handleOpenVip() {
  if (vipLoading.value) return
  if (!isLoggedIn()) {
    showAuthModal('login')
    return
  }
  vipLoading.value = true
  try {
    const { checkout_url } = await createCheckoutSession('monthly')
    if (videoData.value && currentUrl.value) saveVipReturnUrl(currentUrl.value)
    window.location.href = checkout_url
  } catch (err) {
    vipLoading.value = false
    const msg = apiErrorMessage(err, '创建支付失败')
    toast(msg)
  }
}

// ===== 支付结果处理 =====
// 回跳后轮询订单确认到账并同步用户态，成功后经 onPaid 恢复购买前的视频
const { paymentToast, saveVipReturnUrl, checkPaymentResult } = usePaymentReturn({
  currentUser,
  onPaid: (returnUrl) => handleParse(returnUrl),
})

// ===== 视频功能 =====
const loading = ref(false)
// 解析失败时给 Hero 输入框加红色描边，用户重新输入即清除
const heroError = ref(false)
const videoData = ref(null)
const currentUrl = ref('')
const summaryKey = ref(0)
// 已持久化的历史总结：按 URL 缓存，命中时 VideoSummary 直接展示、不再调用模型
const savedSummaryMap = ref({})
const currentSavedSummary = computed(() => savedSummaryMap.value[currentUrl.value] || null)
// 解析请求序号：只接受最后一次请求的结果，避免慢响应覆盖新视频
let parseSeq = 0
// 历史回放序号：取存档是异步的，期间用户发起新解析或再次回放时丢弃旧结果
let replaySeq = 0
const summarizing = ref(false)
// 存在未终态的下载任务时，主下载按钮进入 loading/disabled
const downloading = computed(() => downloadTasks.some((t) => !t.settled))

// 清除某 URL 的历史总结存档：手动重新总结或普通解析时，确保真正调用模型刷新
function clearSavedSummary(url) {
  if (!url || !savedSummaryMap.value[url]) return
  const next = { ...savedSummaryMap.value }
  delete next[url]
  savedSummaryMap.value = next
}

function handleSummarize() {
  clearSavedSummary(currentUrl.value)
  summaryKey.value++
}

async function handleParse(url, keepSaved = false) {
  // 新解析开始即作废仍在取存档的回放，避免旧回放稍后反过来覆盖当前视频
  replaySeq++
  // 入口可能收到整段分享文案（含中文前缀），用 extractFirstUrl 提取而非直接归一化
  url = extractFirstUrl(url)
  if (!url) return
  // 普通解析（搜索/重试）不套用历史存档，避免展示旧结果而不刷新
  if (!keepSaved) clearSavedSummary(url)
  const seq = ++parseSeq
  loading.value = true
  heroError.value = false
  videoData.value = null
  currentUrl.value = url
  try {
    const res = await parseVideo(url)
    if (seq !== parseSeq) return
    if (res.success) {
      videoData.value = res.data
      summaryKey.value++
    } else {
      heroError.value = true
      toast('解析失败：' + (res.error || '未知错误'))
    }
  } catch (err) {
    if (seq !== parseSeq) return
    heroError.value = true
    const msg = apiErrorMessage(err, '未知错误')
    toast('解析失败：' + msg)
  } finally {
    if (seq === parseSeq) loading.value = false
  }
}

// 合集解析：拿到条目链接后预填进批量下载弹窗，复用其解析、选格式、批量下载流程
async function handlePlaylist(url) {
  url = extractFirstUrl(url)
  if (!url || playlistLoading.value) return
  playlistLoading.value = true
  try {
    const res = await parsePlaylist(url, 10)
    const items = res?.data?.items || []
    if (!res?.success || !items.length) {
      toast('合集解析失败：' + (res?.error || '未识别到可用视频'))
      return
    }
    batchInitialUrls.value = items.map((it) => it.url).filter(Boolean)
    batchVisible.value = true
  } catch (err) {
    const msg = apiErrorMessage(err, '合集解析失败')
    toast('合集解析失败：' + msg)
  } finally {
    playlistLoading.value = false
  }
}

async function handleReplayHistory(url) {
  if (!url) return
  userCenterVisible.value = false
  const target = normalizeUrl(url)
  if (!target) return
  // 当前页已是该视频：直接复用已解析数据与已生成的总结，避免重复解析和重新调用模型（省 token/算力）
  if (videoData.value && target === currentUrl.value) return
  // 先取已持久化的总结正文：命中则解析视频信息后直接展示存档，彻底不碰模型
  const seq = ++replaySeq
  const saved = await getSavedSummary(target)
  if (seq !== replaySeq) return
  const next = { ...savedSummaryMap.value }
  if (saved && saved.summary) next[target] = saved
  else delete next[target]
  savedSummaryMap.value = next
  handleParse(target, true)
}

let lastDownloadAt = {}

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
