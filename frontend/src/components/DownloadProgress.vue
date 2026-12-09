<template>
  <Teleport to="body">
    <div class="fixed bottom-6 left-1/2 -translate-x-1/2 z-[200] flex flex-col gap-2 w-[min(92vw,26rem)]">
      <transition-group name="dp">
        <div
          v-for="t in visible"
          :key="t.id"
          :class="['flex items-start gap-3 px-4 py-3 rounded-2xl shadow-xl border', cardClass(t)]"
        >
          <span class="w-5 h-5 mt-0.5 flex-shrink-0">
            <!-- 进行中：旋转环 -->
            <svg v-if="t.status === 'active'" class="w-5 h-5 text-primary animate-spin" fill="none" viewBox="0 0 24 24">
              <circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4"></circle>
              <path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4z"></path>
            </svg>
            <!-- 成功：对勾 -->
            <svg v-else-if="t.status === 'success'" class="w-5 h-5 text-success" fill="none" stroke="currentColor" viewBox="0 0 24 24">
              <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2.5" d="M5 13l4 4L19 7" />
            </svg>
            <!-- 失败：叉号 -->
            <svg v-else class="w-5 h-5 text-error" fill="none" stroke="currentColor" viewBox="0 0 24 24">
              <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2.5" d="M6 18L18 6M6 6l12 12" />
            </svg>
          </span>

          <div class="min-w-0 flex-1">
            <p :class="['text-sm font-medium truncate', titleClass(t)]">{{ title(t) }}</p>
            <p v-if="t.status === 'failed'" class="text-xs text-text-secondary mt-0.5">{{ t.message || '下载失败，请稍后再试' }}</p>
            <div
              v-else-if="t.status === 'active'"
              class="mt-2 h-1.5 rounded-full overflow-hidden"
              :class="t.determinate ? 'bg-primary-light' : 'bg-border-light'"
            >
              <div
                v-if="t.determinate"
                class="h-full rounded-full bg-primary transition-[width] duration-300 ease-out"
                :style="{ width: t.percent + '%' }"
              ></div>
              <!-- 总大小未知：不确定进度条 -->
              <div v-else class="dp-indeterminate h-full rounded-full bg-primary"></div>
            </div>
          </div>

          <button
            v-if="t.status !== 'active'"
            class="w-6 h-6 flex-shrink-0 text-text-muted hover:text-text-secondary transition-colors"
            aria-label="关闭"
            @click="$emit('dismiss', t.id)"
          >
            <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
              <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M6 18L18 6M6 6l12 12" />
            </svg>
          </button>
        </div>
      </transition-group>
    </div>
  </Teleport>
</template>

<script setup>
import { computed } from 'vue'

const props = defineProps({
  // 每项：{ id, stage, percent, determinate, message, status: 'active'|'success'|'failed' }
  tasks: { type: Array, default: () => [] },
})
const emit = defineEmits(['dismiss'])

// 最多同屏 3 条，其余收起
const visible = computed(() => props.tasks.slice(-3))

const STAGE_TEXT = {
  preparing: '正在准备…',
  downloading: '下载中',
  muxing: '正在合并音视频…',
  sending: '即将开始保存…',
}

function title(t) {
  if (t.status === 'success') return '下载已开始保存'
  if (t.status === 'failed') return '下载失败'
  if (t.stage === 'downloading' && t.determinate) return `下载中 ${t.percent}%`
  return STAGE_TEXT[t.stage] || '处理中…'
}

function titleClass(t) {
  if (t.status === 'success') return 'text-success'
  if (t.status === 'failed') return 'text-error'
  return 'text-text-primary'
}

function cardClass(t) {
  if (t.status === 'success') return 'border-success/30 bg-white'
  if (t.status === 'failed') return 'border-error/30 bg-white'
  return 'border-border bg-white'
}
</script>

<style scoped>
.dp-indeterminate {
  width: 40%;
  animation: dp-slide 1.2s ease-in-out infinite;
}
@keyframes dp-slide {
  0% { transform: translateX(-100%); }
  100% { transform: translateX(250%); }
}
.dp-enter-active,
.dp-leave-active {
  transition: all 0.3s ease;
}
.dp-enter-from,
.dp-leave-to {
  opacity: 0;
  transform: translateY(12px);
}
</style>
