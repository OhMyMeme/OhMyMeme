import { NAlert } from 'naive-ui'
import { defineComponent, h, ref } from 'vue'
import { ActionButton, Card, CustomHtml, Form, FormItem, Input, InputNumber, Select, Stack, createPanelLibrary, mountPanel, type FrameClient } from '@ohmymeme/plugin-ui-sdk'

export const source = `
$endpoint = ""
$port = 443
$protocol = "https"
$secret = ""
root = Stack([card])
card = Card({title: "连接设置"}, {default: [form]})
form = Form({labelPlacement: "top"}, {default: [FormItem({label: "服务器地址"}, {default: [endpoint]}), FormItem({label: "端口"}, {default: [port]}), FormItem({label: "协议"}, {default: [protocol]}), FormItem({label: "访问密码"}, {default: [secret]}), save, CustomHtml("connectionResult")]})
endpoint = Input("endpoint", $endpoint, {placeholder: "https://example.com", maxlength: 2048, "aria-label": "服务器地址"})
port = InputNumber("port", $port, {min: 1, max: 65535, "aria-label": "端口"})
protocol = Select("protocol", $protocol, {"aria-label": "协议", options: [{label: "HTTPS", value: "https"}, {label: "HTTP", value: "http"}]})
secret = Input("secret", $secret, {type: "password", "aria-label": "访问密码"})
save = ActionButton("测试连接", "test-connection", {endpoint: $endpoint, port: $port, protocol: $protocol, password: $secret}, false, "primary")
`

const library = createPanelLibrary(Stack, Card, Form, FormItem, Input, InputNumber, Select, ActionButton, CustomHtml)

export function mount(target: HTMLElement, client?: FrameClient) {
  const status = ref('')
  return mountPanel(target, { source, library, client,
    initialState: ({ settings }) => ({
      $endpoint: typeof settings.endpoint === 'string' ? settings.endpoint : '',
      $port: typeof settings.port === 'number' ? settings.port : 443,
      $protocol: settings.protocol === 'http' ? 'http' : 'https',
    }),
    onAction: async (action, args, bridge) => {
      status.value = ''
      const result = await bridge.call<{ ok?: boolean }>(action, args)
      if (result?.ok !== true) throw new Error('连接测试失败，请检查地址和凭据。')
      status.value = '连接成功'
      return result
    },
    extensions: { connectionResult: defineComponent({ setup: () => () => status.value
      ? h(NAlert, { type: 'success', role: 'status' }, { default: () => status.value }) : null }) },
  })
}
