<template>
  <Teleport to="body">
    <div class="fixed top-4 left-1/2 -translate-x-1/2 z-[200] flex flex-col gap-2 w-[calc(100%-2rem)] max-w-md pointer-events-none">
      <div
        v-for="t in toasts"
        :key="t.id"
        class="pointer-events-auto flex items-start gap-2.5 px-4 py-3 rounded-xl bg-white shadow-lg border border-border-light animate-toast-in"
      >
        <svg
          v-if="t.type === 'error'"
          class="w-4 h-4 text-red-500 flex-shrink-0 mt-0.5"
          fill="none"
          stroke="currentColor"
          viewBox="0 0 24 24"
        >
          <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 8v4m0 4h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z" />
        </svg>
        <svg
          v-else
          class="w-4 h-4 text-success flex-shrink-0 mt-0.5"
          fill="none"
          stroke="currentColor"
          viewBox="0 0 24 24"
        >
          <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M5 13l4 4L19 7" />
        </svg>
        <span class="flex-1 text-sm text-text-primary break-words">{{ t.message }}</span>
        <button
          @click="remove(t.id)"
          class="p-0.5 -m-0.5 rounded hover:bg-gray-100 transition-colors cursor-pointer flex-shrink-0"
          aria-label="关闭提示"
        >
          <svg class="w-3.5 h-3.5 text-text-muted" fill="none" stroke="currentColor" viewBox="0 0 24 24">
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M6 18L18 6M6 6l12 12" />
          </svg>
        </button>
      </div>
    </div>
  </Teleport>
</template>

<script setup>
import { ref, onBeforeUnmount } from 'vue'
import { onToast } from '../utils/toast.js'

const toasts = ref([])
let nextId = 0

function remove(id) {
  toasts.value = toasts.value.filter((t) => t.id !== id)
}

function push(message, type) {
  const id = ++nextId
  toasts.value.push({ id, message, type })
  // 错误停留更久，给用户阅读时间；30 条上限防止堆积
  const ttl = type === 'error' ? 5000 : 3000
  setTimeout(() => remove(id), ttl)
  if (toasts.value.length > 30) toasts.value.splice(0, toasts.value.length - 30)
}

const off = onToast(push)
onBeforeUnmount(off)
</script>

<style scoped>
@keyframes toast-slide {
  from { opacity: 0; transform: translateY(-8px); }
  to { opacity: 1; transform: translateY(0); }
}

.animate-toast-in {
  animation: toast-slide 0.2s ease-out;
}
</style>
