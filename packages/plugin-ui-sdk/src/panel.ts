import { createLibrary, Renderer, type DefinedComponent, type OpenUIError } from '@openuidev/vue-lang'
import { darkTheme, NConfigProvider, NMessageProvider, NNotificationProvider, zhCN, dateZhCN, type GlobalThemeOverrides } from 'naive-ui'
import { createApp, defineComponent, h, onScopeDispose, provide, ref, shallowRef, type Component } from 'vue'
import { naiveThemeOverrides } from '../../../src/ohmymeme/presentation/frontend/shared/naive-theme.js'
import { createFrameClient, THEME_VERSION, type FrameClient, type FrameInit, type JsonObject, type ThemeSnapshot } from './client.js'
import { panelKey } from './context.js'

export const UI_SDK_VERSION = '0.1.0'

export function createPanelLibrary(...components: DefinedComponent<any>[]) {
  return createLibrary({ root: 'Stack', components })
}

export interface PanelOptions {
  source: string
  library: ReturnType<typeof createPanelLibrary>
  client?: FrameClient
  extensions?: Readonly<Record<string, Component>>
  initialState?(init: FrameInit): Record<string, unknown>
  onStateUpdate?(state: Record<string, unknown>): void
  onResult?(action: string, result: unknown): void
  onAction?(action: string, args: JsonObject, client: FrameClient): Promise<unknown>
  providers?: { message?: boolean; notification?: boolean }
}

export interface CustomHtmlProps {
  data: JsonObject
  client: FrameClient
}

export interface DataTableCellProps {
  data: JsonObject
  index: number
}

export function resolveTheme(snapshot: ThemeSnapshot): GlobalThemeOverrides | undefined {
  if (snapshot.colorScheme === 'light' && !Object.keys(snapshot.tokens ?? {}).length) return undefined
  const base = snapshot.colorScheme === 'dark' ? naiveThemeOverrides : undefined
  const tokens = snapshot.tokens ?? {}
  const common = { ...base?.common }
  const button: NonNullable<GlobalThemeOverrides['Button']> = { ...base?.Button }
  const input: NonNullable<GlobalThemeOverrides['Input']> = { ...base?.Input }
  if (tokens['--blue-9']) {
    common.primaryColor = common.primaryColorSuppl = button.colorPrimary = button.colorFocusPrimary = tokens['--blue-9']
    input.borderHover = input.borderFocus = `1px solid ${tokens['--blue-9']}`
  }
  if (tokens['--blue-10']) common.primaryColorHover = common.primaryColorPressed = button.colorHoverPrimary = button.colorPressedPrimary = tokens['--blue-10']
  if (tokens['--gray-1']) {
    common.bodyColor = common.inputColor = input.color = input.colorFocus = tokens['--gray-1']
    button.textColorPrimary = button.textColorHoverPrimary = button.textColorFocusPrimary = button.textColorPressedPrimary = tokens['--gray-1']
  }
  if (tokens['--gray-2']) common.cardColor = common.modalColor = common.tableColor = tokens['--gray-2']
  if (tokens['--gray-3']) common.popoverColor = tokens['--gray-3']
  if (tokens['--gray-6']) {
    common.borderColor = common.dividerColor = tokens['--gray-6']
    input.border = `1px solid ${tokens['--gray-6']}`
  }
  if (tokens['--gray-11']) common.textColor3 = tokens['--gray-11']
  if (tokens['--gray-12']) common.textColorBase = common.textColor1 = common.textColor2 = tokens['--gray-12']
  if (tokens['--red-9']) common.errorColor = tokens['--red-9']
  if (tokens['--red-10']) common.errorColorHover = common.errorColorPressed = tokens['--red-10']
  return { common, Button: button, Input: input }
}

export function mountPanel(target: HTMLElement, options: PanelOptions) {
  const client = options.client ?? createFrameClient()
  const extensions = Object.assign(Object.create(null), options.extensions) as Readonly<Record<string, Component>>
  const app = createApp(defineComponent({
    setup() {
      const theme = shallowRef<ThemeSnapshot>({ version: THEME_VERSION, colorScheme: 'dark' })
      const overlay = ref<HTMLElement | null>(null)
      const errors = shallowRef<OpenUIError[]>([])
      const error = ref('')
      const initFailure = ref('')
      const initialState = shallowRef<Record<string, unknown>>()
      let active = true
      const showError = (reason: unknown) => { if (active) error.value = reason instanceof Error ? reason.message : String(reason) }
      const stopTheme = client.onTheme(value => { theme.value = value })
      void client.ready.then(init => {
        if (active) initialState.value = options.initialState?.(init) ?? {}
      }).catch(reason => {
        if (active) initFailure.value = reason instanceof Error ? reason.message : String(reason)
      })
      onScopeDispose(() => { active = false; stopTheme(); client.close() })
      provide(panelKey, {
        client, extensions, overlay: () => overlay.value, error: showError,
        async run(action, args) {
          error.value = ''
          const result = await (options.onAction ? options.onAction(action, args, client) : client.call(action, args))
          if (active) options.onResult?.(action, result)
          return result
        },
      })
      function content() {
        if (initFailure.value) return [h('p', { role: 'alert' }, `${initFailure.value} 请从宿主重新打开插件界面。`)]
        return [error.value && h('p', { role: 'alert' }, [error.value, ' ', h('button', {
            type: 'button', onClick: () => { error.value = '' },
          }, '关闭提示')]),
          errors.value.length > 0 && h('ul', { role: 'alert' }, errors.value.map(item => h('li', item.message))),
          initialState.value ? h(Renderer, {
            response: options.source, library: options.library, initialState: initialState.value, isStreaming: false,
            onError: (next: OpenUIError[]) => { errors.value = next }, onStateUpdate: options.onStateUpdate,
          }) : !error.value && h('p', { role: 'status' }, '正在连接 OhMyMeme…'),
        ]
      }
      return () => h(NConfigProvider, {
        class: 'oom-panel', 'data-scheme': theme.value.colorScheme, 'data-reduced-motion': theme.value.reducedMotion || undefined,
        style: { ...theme.value.tokens, '--oom-panel-text': theme.value.tokens?.['--gray-12'],
          '--oom-panel-background': theme.value.tokens?.['--gray-1'] },
        theme: theme.value.colorScheme === 'dark' ? darkTheme : null,
        themeOverrides: resolveTheme(theme.value), locale: zhCN, dateLocale: dateZhCN,
      }, { default: () => {
        const withNotifications = () => options.providers?.notification && overlay.value
          ? h(NNotificationProvider, { to: overlay.value }, { default: content }) : content()
        return [h('div', { class: 'oom-overlay', ref: overlay }), options.providers?.message && overlay.value
          ? h(NMessageProvider, { to: overlay.value }, { default: withNotifications }) : withNotifications()]
      } })
    },
  }))
  app.mount(target)
  return () => app.unmount()
}
