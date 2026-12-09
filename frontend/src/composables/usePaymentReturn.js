import { ref } from 'vue'
import { isLoggedIn, fetchMe } from '../api/auth.js'
import { getOrders } from '../api/payment.js'

// 支付是整页跳转，跳转前暂存当前视频，支付成功回跳后自动恢复解析与总结
const VIP_RETURN_KEY = 'vip_return_video'

export function usePaymentReturn({ currentUser, onPaid }) {
  const paymentToast = ref(null)

  function dismissToast(delay) {
    setTimeout(() => { paymentToast.value = null }, delay)
  }

  function saveVipReturnUrl(url) {
    try {
      sessionStorage.setItem(VIP_RETURN_KEY, JSON.stringify({ url }))
    } catch {}
  }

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

  async function checkPaymentResult() {
    const params = new URLSearchParams(window.location.search)
    const payment = params.get('payment')
    const orderNo = params.get('order_no') || ''
    if (payment !== 'success' && payment !== 'cancel') return
    window.history.replaceState({}, '', window.location.pathname)

    if (payment === 'cancel') {
      sessionStorage.removeItem(VIP_RETURN_KEY)
      paymentToast.value = 'cancel'
      dismissToast(5000)
      return
    }

    paymentToast.value = 'processing'
    if (!isLoggedIn()) {
      dismissToast(5000)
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
          dismissToast(6000)
          return
        }
        // 有订单号时以订单状态为准；无订单号（如手动带参访问）退回权益判断
        if (order ? order.status === 'paid' : !!me?.is_vip) {
          paymentToast.value = 'success'
          // 支付成功回跳：恢复购买前正在查看的视频，自动重新解析并生成总结
          const returnUrl = takeVipReturnUrl()
          if (returnUrl) onPaid(returnUrl)
          dismissToast(5000)
          return
        }
      } catch {}
      // 最后一次查询后不再等待，否则超时提示会被额外拖延 1.5s
      if (i < 4) await new Promise((resolve) => setTimeout(resolve, 1500))
    }

    // 轮询超时：webhook 可能仍在处理中，提示稍后刷新
    paymentToast.value = 'pending'
    dismissToast(6000)
  }

  return { paymentToast, saveVipReturnUrl, checkPaymentResult }
}
