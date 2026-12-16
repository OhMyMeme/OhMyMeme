let focusTarget: HTMLElement | null = null

// 保存打开弹窗前的焦点。
export function rememberFocus() {
  focusTarget = document.activeElement instanceof HTMLElement ? document.activeElement : null
}

// 仅在原节点仍连接时恢复焦点。
export function restoreFocus() {
  const el = focusTarget
  focusTarget = null
  if (el && el.isConnected) el.focus()
}

// 将 Tab 键限制在弹窗内。
export function trapTabFocus(box: HTMLElement | null, e: KeyboardEvent) {
  if (e.key !== 'Tab' || !box) return
  const items = box.querySelectorAll<HTMLElement>(':is(button, input, select, textarea, [tabindex]):not(:disabled, [aria-disabled="true"], [tabindex="-1"])')
  if (!items.length) return
  const first = items[0]
  const last = items[items.length - 1]
  const active = document.activeElement
  if (e.shiftKey && (active === first || !box.contains(active))) {
    e.preventDefault(); last?.focus()
  } else if (!e.shiftKey && (active === last || !box.contains(active))) {
    e.preventDefault(); first?.focus()
  }
}
