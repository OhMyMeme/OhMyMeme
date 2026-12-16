import { describe, expect, it, vi } from 'vitest'

import { rememberFocus, restoreFocus, trapTabFocus } from '../../src/ohmymeme/presentation/frontend/shared/focus'

function makeEvent(shiftKey: boolean): KeyboardEvent {
  const event = new KeyboardEvent('keydown', { key: 'Tab', shiftKey, cancelable: true })
  vi.spyOn(event, 'preventDefault')
  return event
}

describe('trapTabFocus', () => {
  it('wraps forward from the last focusable element to the first', () => {
    document.body.innerHTML = '<div id="box"><button id="a">a</button><button id="b">b</button></div>'
    const box = document.getElementById('box') as HTMLElement
    const first = document.getElementById('a') as HTMLButtonElement
    const last = document.getElementById('b') as HTMLButtonElement
    last.focus()
    const event = makeEvent(false)

    trapTabFocus(box, event)

    expect(event.preventDefault).toHaveBeenCalled()
    expect(document.activeElement).toBe(first)
  })

  it('wraps backward from the first focusable element to the last', () => {
    document.body.innerHTML = '<div id="box"><button id="a">a</button><button id="b">b</button><button disabled>删除</button></div>'
    const box = document.getElementById('box') as HTMLElement
    const first = document.getElementById('a') as HTMLButtonElement
    const last = document.getElementById('b') as HTMLButtonElement
    first.focus()
    const event = makeEvent(true)

    trapTabFocus(box, event)

    expect(event.preventDefault).toHaveBeenCalled()
    expect(document.activeElement).toBe(last)
  })

  it('ignores keys other than Tab', () => {
    document.body.innerHTML = '<div id="box"><button>a</button></div>'
    const box = document.getElementById('box') as HTMLElement
    const event = new KeyboardEvent('keydown', { key: 'Enter', cancelable: true })

    trapTabFocus(box, event)

    expect(event.defaultPrevented).toBe(false)
  })
})

describe('focus restoration', () => {
  it('restores the remembered element and clears the saved target', () => {
    document.body.innerHTML = '<button id="before">before</button><button id="after">after</button>'
    const before = document.getElementById('before') as HTMLButtonElement
    const after = document.getElementById('after') as HTMLButtonElement
    before.focus()
    rememberFocus()
    after.focus()
    restoreFocus()
    expect(document.activeElement).toBe(before)
    after.focus()
    restoreFocus()
    expect(document.activeElement).toBe(after)
  })
})
