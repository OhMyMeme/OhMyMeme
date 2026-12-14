// 安装失败原因码到中文说明的稳定映射；未列出的原因原样显示，不猜测后端行为。
const failureText: Record<string, string> = {
  invalid_package: '插件 ZIP 无效或已损坏，请重新获取。',
  repository_source_confirmation_required: '请在插件列表选择目标仓库，点击「升级」并确认安装来源。',
  payload_build_required: '插件缺少当前平台的完整 payload，请向插件作者获取完整平台包。',
  repository_platform_unavailable: '仓库未提供当前平台的 ZIP',
  repository_python_abi_mismatch: '仓库提供了当前平台的 ZIP，但其 Python ABI 与独立运行时不匹配',
  runtime_missing: '当前安装缺少插件所需的独立 Python 运行时',
  runtime_invalid: '当前安装的独立 Python 运行时不可用',
  incompatible_host: '当前宿主版本不兼容',
  cancelled: '安装已取消。',
  permission_required: '未确认插件权限，安装已停止。',
  dialog_unavailable: '无法打开权限窗口，请重启应用后重试。',
}

// 空原因不是安装成功，仍给出通用失败文案。
export function installFailureText(reason: unknown): string {
  const code = typeof reason === 'string' ? reason.trim() : ''
  return code ? failureText[code] ?? code : '安装失败'
}
