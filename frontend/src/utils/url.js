// 链接归一化解析结果：全站唯一规则来源
// 历史教训：单条解析（HeroSection）与批量解析（BatchDownloadModal）曾各写一套清洗规则，
// 规则漂移会导致前后端 URL 比对不同步，必须收敛到本文件。

// 与后端 url_guard 对齐：分享文案常紧贴链接（如“看这个https://x.com/a真的好看”），
// 遇到 CJK 字符即视为链接结束
const CJK_PATTERN = /[\u3000-\u303f\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af\uff00-\uffef]/
// 右括号 -> 左括号：仅当 URL 内左括号不足以配对时才剥掉末尾右括号，
// 避免误伤 https://en.wikipedia.org/wiki/A_(b) 这类本身含合法括号的链接
const BRACKET_PAIRS = { ')': '(', ']': '[', '>': '<' }

function stripTrailingBrackets(u) {
  while (u && BRACKET_PAIRS[u[u.length - 1]]) {
    const open = BRACKET_PAIRS[u[u.length - 1]]
    const close = u[u.length - 1]
    if (u.split(open).length >= u.split(close).length) break
    u = u.slice(0, -1)
  }
  return u
}

/**
 * 归一化单条链接：
 * 1. 遇到 CJK 字符即截断（分享文案正文不属于链接）
 * 2. 剥离尾部 ASCII 标点、引号；括号按配对规则剥离
 * 3. 裸域名 bilibili.com 补全为 www.bilibili.com（不触碰 m.bilibili.com，
 *    避免字符串拼接把 m.bilibili.com 改成 m.www.bilibili.com）
 * 4. 移除尾部 &t= 时间戳（时间参数不属于解析键，保留会造成缓存键漂移）
 * 非标准链接原样返回，交给后端判断。
 */
export function normalizeUrl(raw) {
  let u = String(raw || '').trim()
  const cjkAt = u.search(CJK_PATTERN)
  if (cjkAt >= 0) u = u.slice(0, cjkAt)

  u = u.replace(/[.,;!?"'`]+$/, '')
  u = stripTrailingBrackets(u)
  u = u.replace(/[.,;!?"'`]+$/, '')
  if (!u) return ''

  try {
    const parsed = new URL(u)
    if (parsed.hostname === 'bilibili.com') {
      parsed.hostname = 'www.bilibili.com'
      u = parsed.toString()
    }
  } catch {
    // 非标准 URL 保持原样交给后端判断
  }

  if (u.includes('?')) {
    u = u.replace(/[?&]t=\d+$/, '')
  }

  return u
}

/**
 * 从分享文案中提取第一条链接并归一化；未匹配到链接时返回原文（交由后端给出错误提示）。
 */
export function extractFirstUrl(text) {
  const t = String(text || '').trim()
  const match = t.match(/https?:\/\/[^\s]+/i)
  if (!match) return t
  return normalizeUrl(match[0])
}

/**
 * 从粘贴文本中提取全部链接（归一化、去重、截断），供批量下载使用。
 * 先按 CJK 字符切段，避免“链接1，链接2”这类中文标点粘连被当成一个链接而丢失。
 */
export function extractUrls(text, max = 10) {
  const segments = String(text || '').split(CJK_PATTERN)
  const seen = new Set()
  const result = []
  for (const seg of segments) {
    for (const m of seg.match(/https?:\/\/[^\s]+/gi) || []) {
      const u = normalizeUrl(m)
      if (!u || seen.has(u)) continue
      seen.add(u)
      result.push(u)
      if (result.length >= max) return result
    }
  }
  return result
}
