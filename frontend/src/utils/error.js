// 统一提取后端错误信息：detail 为字符串或 { error } 对象，兜底 err.message，最后用 fallback
export function apiErrorMessage(err, fallback = '操作失败') {
  const detail = err?.response?.data?.detail
  if (typeof detail === 'string' && detail) return detail
  if (typeof detail?.error === 'string' && detail.error) return detail.error
  if (typeof err?.message === 'string' && err.message) return err.message
  return fallback
}
