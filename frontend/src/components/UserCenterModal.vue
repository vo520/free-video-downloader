<template>
  <Teleport to="body">
    <div v-if="visible" class="fixed inset-0 z-[100] flex items-center justify-center" @click.self="$emit('close')">
      <div class="absolute inset-0 bg-black/40 backdrop-blur-sm" @click="$emit('close')"></div>
      <div class="relative bg-white rounded-2xl shadow-2xl w-full max-w-lg mx-4 overflow-hidden animate-modal-in">
        <!-- Header -->
        <div class="px-7 pt-7 pb-4">
          <div class="flex items-center justify-between mb-1">
            <h2 class="text-xl font-bold text-text-primary">个人中心</h2>
            <button @click="$emit('close')" class="p-1 rounded-lg hover:bg-gray-100 transition-colors cursor-pointer">
              <svg class="w-5 h-5 text-text-muted" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M6 18L18 6M6 6l12 12" />
              </svg>
            </button>
          </div>
          <p class="text-sm text-text-secondary">账号权益与订单记录</p>
        </div>

        <div class="px-7 pb-7 max-h-[72vh] overflow-y-auto">
          <!-- 账号信息 -->
          <div class="rounded-2xl border border-border p-5 flex items-start gap-4">
            <div class="w-12 h-12 rounded-full bg-gradient-to-br from-primary to-blue-600 flex items-center justify-center text-white text-lg font-semibold flex-shrink-0">
              {{ (current?.email || '?')[0].toUpperCase() }}
            </div>
            <div class="min-w-0 flex-1">
              <p class="text-sm font-medium text-text-primary truncate">{{ current?.email || '未登录' }}</p>
              <div class="mt-1 flex flex-wrap items-center gap-2">
                <span
                  class="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-xs font-semibold"
                  :class="current?.is_vip ? 'bg-gradient-to-r from-yellow-400 to-orange-400 text-white' : 'bg-gray-100 text-text-secondary'"
                >
                  {{ current?.is_vip ? 'VIP 会员' : '免费用户' }}
                </span>
                <span v-if="current?.is_vip && current?.vip_expire_at" class="text-xs text-text-muted">
                  到期 {{ formatDate(current.vip_expire_at) }}
                </span>
              </div>
              <!-- 今日剩余 AI 次数 -->
              <p class="mt-3 text-sm text-text-secondary">
                <template v-if="current?.is_vip">AI 总结次数：<span class="text-primary font-semibold">不限</span></template>
                <template v-else-if="typeof current?.summary_remaining === 'number'">
                  今日剩余 AI 次数：<span class="text-primary font-semibold">{{ current.summary_remaining }}</span>
                  <span class="text-text-muted"> / {{ current.daily_limit ?? 3 }}</span>
                </template>
                <template v-else>AI 次数：加载中…</template>
              </p>
              <p v-if="!current?.is_vip" class="mt-1 text-xs text-text-muted">每日 0 点（东八区）重置</p>
            </div>
          </div>

          <div v-if="!current?.is_vip" class="mt-4">
            <button
              @click="$emit('open-vip')"
              class="w-full h-10 rounded-full bg-primary text-white text-sm font-semibold hover:bg-blue-600 transition-colors shadow-sm cursor-pointer"
            >
              开通 VIP · 解锁无限次 AI 总结
            </button>
          </div>

          <!-- 订单记录 -->
          <div class="mt-6">
            <div class="flex items-center justify-between mb-3">
              <h3 class="text-sm font-semibold text-text-primary">订单记录</h3>
              <span v-if="!loading && orders.length" class="text-xs text-text-muted">最近 {{ orders.length }} 条</span>
            </div>

            <div v-if="loading" class="py-8 text-center text-sm text-text-muted">加载中…</div>

            <div v-else-if="error" class="py-6 text-center">
              <p class="text-sm text-red-600">{{ error }}</p>
              <button @click="load" class="mt-2 text-xs text-primary hover:underline cursor-pointer">重试</button>
            </div>

            <div v-else-if="!orders.length" class="py-8 text-center text-sm text-text-muted">
              暂无订单记录
            </div>

            <ul v-else class="space-y-2">
              <li
                v-for="order in orders"
                :key="order.order_no"
                class="rounded-xl border border-border px-4 py-3 flex items-center justify-between gap-3"
              >
                <div class="min-w-0">
                  <p class="text-sm text-text-primary font-medium">
                    {{ planLabel(order.plan_type) }} · <span :class="statusClass(order.status)">{{ statusLabel(order.status) }}</span>
                  </p>
                  <p class="text-xs text-text-muted mt-0.5 truncate">
                    {{ order.order_no }} · {{ formatDateTime(order.paid_at || order.created_at) }}
                  </p>
                </div>
                <span class="text-sm font-semibold text-text-primary flex-shrink-0">{{ formatAmount(order) }}</span>
              </li>
            </ul>
          </div>

          <!-- 最近记录 -->
          <div class="mt-6">
            <div class="flex items-center justify-between mb-3">
              <h3 class="text-sm font-semibold text-text-primary">最近记录</h3>
              <span v-if="!loading && history.length" class="text-xs text-text-muted">最近 {{ history.length }} 条</span>
            </div>

            <div v-if="loading" class="py-8 text-center text-sm text-text-muted">加载中…</div>
            <div v-else-if="error" class="py-6 text-center">
              <p class="text-sm text-red-600">记录加载失败</p>
              <button @click="load" class="mt-2 text-xs text-primary hover:underline cursor-pointer">重试</button>
            </div>
            <div v-else-if="!history.length" class="py-8 text-center text-sm text-text-muted">暂无记录</div>

            <ul v-else class="space-y-2">
              <li
                v-for="item in history"
                :key="item.id"
                class="rounded-xl border border-border px-4 py-3 flex items-center justify-between gap-3"
              >
                <div class="min-w-0">
                  <p class="text-sm text-text-primary font-medium truncate">
                    <span
                      class="inline-block px-1.5 py-0.5 rounded text-[11px] font-semibold mr-1.5 align-middle"
                      :class="kindMeta(item.kind).cls"
                    >{{ kindMeta(item.kind).label }}</span>
                    {{ item.title || hostOf(item.url) || item.url }}
                  </p>
                  <p class="text-xs text-text-muted mt-0.5 truncate">{{ hostOf(item.url) }} · {{ formatDateTime(item.created_at) }}</p>
                </div>
                <div class="flex items-center gap-2 flex-shrink-0">
                  <a
                    :href="item.url"
                    target="_blank"
                    rel="noopener noreferrer"
                    class="text-xs text-text-secondary hover:text-primary transition-colors"
                  >打开</a>
                  <button
                    @click="$emit('replay', item.url)"
                    class="text-xs text-primary font-medium hover:underline cursor-pointer"
                  >解析</button>
                </div>
              </li>
            </ul>
          </div>
        </div>
      </div>
    </div>
  </Teleport>
</template>

<script setup>
import { ref, computed, watch } from 'vue'
import { fetchMe } from '../api/auth'
import { getOrders } from '../api/payment'
import { getHistory } from '../api/history'

const props = defineProps({
  visible: Boolean,
  user: { type: Object, default: null },
})

const emit = defineEmits(['close', 'open-vip', 'updated', 'replay'])

const loading = ref(false)
const error = ref('')
const orders = ref([])
const history = ref([])
const profile = ref(null)

const current = computed(() => profile.value || props.user)

watch(() => props.visible, (val) => {
  if (val) {
    profile.value = null
    load()
  }
})

async function load() {
  loading.value = true
  error.value = ''
  try {
    // 并行拉取最新权益、订单与历史记录，保证展示的是最新状态
    const [me, list, records] = await Promise.all([
      fetchMe(),
      getOrders(),
      getHistory({ limit: 10 }),
    ])
    profile.value = me
    orders.value = list || []
    history.value = records || []
    emit('updated', me)
  } catch (err) {
    const msg = err.response?.data?.detail || err.message || '加载失败'
    error.value = typeof msg === 'string' ? msg : '加载失败'
  } finally {
    loading.value = false
  }
}

const STATUS_LABELS = {
  pending: '待支付',
  paid: '已支付',
  failed: '支付失败',
  expired: '已过期',
  rejected: '已取消',
}

const STATUS_CLASSES = {
  pending: 'text-orange-600',
  paid: 'text-green-600',
  failed: 'text-red-600',
  expired: 'text-text-muted',
  rejected: 'text-text-muted',
}

const KIND_META = {
  summary: { label: '总结', cls: 'bg-primary-light text-primary' },
  translate: { label: '翻译', cls: 'bg-blue-50 text-blue-600' },
  download: { label: '下载', cls: 'bg-gray-100 text-text-secondary' },
}

function kindMeta(kind) {
  return KIND_META[kind] || KIND_META.download
}

function statusLabel(status) {
  return STATUS_LABELS[status] || status || '未知'
}

function statusClass(status) {
  return STATUS_CLASSES[status] || 'text-text-secondary'
}

function hostOf(url) {
  try {
    return new URL(url).hostname.replace(/^www\./, '')
  } catch {
    return ''
  }
}

function planLabel(planType) {
  if (planType === 'yearly') return '年卡 VIP'
  if (planType === 'monthly') return '月卡 VIP'
  return planType || 'VIP'
}

function formatAmount(order) {
  const symbol = order.currency === 'usd' ? '$' : '¥'
  const amount = typeof order.amount === 'number' ? order.amount / 100 : 0
  return `${symbol}${amount.toFixed(2).replace(/\.?0+$/, '')}`
}

// SQLite 的 datetime('now') 返回 UTC 且不带时区，补上 Z 才能按本地时间展示
function toDate(value) {
  if (!value) return null
  const normalized = value.includes('T') ? value : value.replace(' ', 'T') + 'Z'
  const date = new Date(normalized)
  return Number.isNaN(date.getTime()) ? null : date
}

function pad(n) {
  return String(n).padStart(2, '0')
}

function formatDate(value) {
  const d = toDate(value)
  if (!d) return ''
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
}

function formatDateTime(value) {
  const d = toDate(value)
  if (!d) return ''
  return `${formatDate(value)} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}
</script>

<style scoped>
@keyframes modal-in {
  from { opacity: 0; transform: scale(0.95) translateY(10px); }
  to { opacity: 1; transform: scale(1) translateY(0); }
}
.animate-modal-in {
  animation: modal-in 0.2s ease-out;
}
</style>
