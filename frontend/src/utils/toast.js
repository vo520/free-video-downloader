// 极简全局 toast：业务代码调 toast(msg, type)，ToastHost.vue 负责渲染
const listeners = new Set()

export function toast(message, type = 'error') {
  listeners.forEach((fn) => fn(String(message), type))
}

export function onToast(fn) {
  listeners.add(fn)
  return () => listeners.delete(fn)
}
