// 通过临时 <a> 触发浏览器下载（字幕、思维导图等客户端产物）
export function triggerDownload(blob, filename) {
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  document.body.appendChild(a)
  a.click()
  document.body.removeChild(a)
  // 立即 revoke 会让 Firefox/Safari 取消尚未开始的下载，延迟释放更稳妥
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

export function getSafeFilename(title) {
  return (title || '视频').replace(/[\\/*?:"<>|]/g, '_').substring(0, 80)
}
