<template>
  <Teleport to="body">
    <div v-if="type" class="fixed top-20 left-1/2 -translate-x-1/2 z-[200] animate-toast-in">
      <div :class="[
        'flex items-center gap-3 px-6 py-4 rounded-2xl shadow-xl border',
        toastClass
      ]">
        <svg v-if="type === 'success'" class="w-5 h-5 text-green-500" fill="none" stroke="currentColor" viewBox="0 0 24 24">
          <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 12l2 2 4-4m6 2a9 9 0 11-18 0 9 9 0 0118 0z" />
        </svg>
        <svg v-else-if="type === 'processing'" class="w-5 h-5 text-blue-500 animate-spin" fill="none" viewBox="0 0 24 24">
          <circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4"></circle>
          <path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z"></path>
        </svg>
        <svg v-else class="w-5 h-5" :class="type === 'failed' ? 'text-red-500' : 'text-orange-500'" fill="none" stroke="currentColor" viewBox="0 0 24 24">
          <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 9v2m0 4h.01m-6.938 4h13.856c1.54 0 2.502-1.667 1.732-2.5L13.732 4c-.77-.833-1.964-.833-2.732 0L4.082 16.5c-.77.833.192 2.5 1.732 2.5z" />
        </svg>
        <span class="font-medium text-sm">{{ toastText }}</span>
      </div>
    </div>
  </Teleport>
</template>

<script setup>
import { computed } from 'vue'

const props = defineProps({
  // success | processing | failed | pending | cancel，空值不渲染
  type: { type: String, default: '' },
})

const toastClass = computed(() => {
  if (props.type === 'success') return 'bg-green-50 border-green-200 text-green-800'
  if (props.type === 'processing') return 'bg-blue-50 border-blue-200 text-blue-800'
  if (props.type === 'failed') return 'bg-red-50 border-red-200 text-red-800'
  return 'bg-orange-50 border-orange-200 text-orange-800'
})

const toastText = computed(() => {
  if (props.type === 'success') return 'VIP 开通成功！已为你激活全部高级功能'
  if (props.type === 'processing') return '支付成功，正在确认订单...'
  if (props.type === 'failed') return '订单支付未完成，请重新尝试开通'
  if (props.type === 'pending') return '支付已完成，VIP 稍后自动开通，请稍后刷新查看'
  return '支付已取消，你可以随时再次开通'
})
</script>
