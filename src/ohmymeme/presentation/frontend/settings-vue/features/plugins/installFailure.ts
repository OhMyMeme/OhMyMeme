// 安装失败原因码到中文说明的稳定映射；未列出的原因原样显示，不猜测后端行为。
const failureText: Record<string, string> = {
  invalid_package: '插件 ZIP 无效或已损坏，请重新获取。',
  repository_source_confirmation_required: '请在插件列表选择目标仓库，预览升级并确认安装来源。',
  payload_build_required: '插件缺少当前平台的完整 payload，请向插件作者获取完整平台包。',
  cancelled: '安装已取消。',
}

// 空原因不是安装成功，仍给出通用失败文案。
export function installFailureText(reason: unknown): string {
  const code = typeof reason === 'string' ? reason.trim() : ''
  return code ? failureText[code] ?? code : '安装失败'
}
