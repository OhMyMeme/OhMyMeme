// 旧宿主没有色板时保留包内默认主题，只接受当前父窗口的 SDK3 颜色。
window.addEventListener('message', function applyTheme(event) {
  if (event.source !== parent || event.data?.type !== 'init' || event.data.sdk !== 3) return
  window.removeEventListener('message', applyTheme)
  // 只测量正文，避免视口高度阻止短表单收缩。
  if (typeof ResizeObserver === 'function' && !document.body.querySelector('.form-body')) {
    let lastHeight = 0
    new ResizeObserver(() => {
      const height = Math.ceil(document.body.getBoundingClientRect().height)
      if (height > 0 && height !== lastHeight) {
        parent.postMessage({ type: 'ui.resize', sdk: 3, height }, '*')
        lastHeight = height
      }
    }).observe(document.body)
  }
  const colors = event.data.theme?.colors
  if (!colors || typeof colors !== 'object') return
  for (const [name, value] of Object.entries(colors)) {
    if (/^--(gray|blue|red|green)-([1-9]|1[0-2])$/.test(name) && typeof value === 'string' && /^#[\da-f]{6}$/i.test(value)) {
      document.documentElement.style.setProperty(name, value)
    }
  }
})
