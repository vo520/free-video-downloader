<template>
  <Teleport to="body">
    <div
      v-if="visible"
      class="fixed inset-0 z-[100] flex items-center justify-center"
      @click.self="$emit('close')"
    >
      <div class="absolute inset-0 bg-black/40 backdrop-blur-sm" @click="$emit('close')"></div>
      <div
        class="relative bg-white rounded-2xl shadow-2xl w-full mx-4 overflow-hidden animate-modal-in"
        :class="maxWidth"
      >
        <slot />
      </div>
    </div>
  </Teleport>
</template>

<script>
// 模块级共享计数：多个弹窗实例共用同一把 body 滚动锁。
// 必须写在普通 script 顶层才是模块级变量；<script setup> 内的顶层变量是每个实例独立的。
const scrollLock = { count: 0 }
</script>

<script setup>
import { watch, onBeforeUnmount } from 'vue'

const props = defineProps({
  visible: Boolean,
  // 面板宽度（Tailwind 类），按弹窗内容选型：md/lg/2xl
  maxWidth: { type: String, default: 'max-w-md' },
})
const emit = defineEmits(['close'])

function onKeydown(e) {
  if (e.key === 'Escape' && props.visible) emit('close')
}

// 记录当前实例是否已持有锁，避免 watch 重复触发时重复加减计数
let opened = false

function syncScrollLock(visible) {
  if (visible === opened) return
  opened = visible
  scrollLock.count = Math.max(0, scrollLock.count + (visible ? 1 : -1))
  document.body.style.overflow = scrollLock.count > 0 ? 'hidden' : ''
}

// 打开时锁 body 滚动并监听 Esc，关闭/卸载时恢复
watch(
  () => props.visible,
  (v) => {
    syncScrollLock(v)
    window.removeEventListener('keydown', onKeydown)
    if (v) window.addEventListener('keydown', onKeydown)
  },
)

onBeforeUnmount(() => {
  syncScrollLock(false)
  window.removeEventListener('keydown', onKeydown)
})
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
