// 安装失败原因码到中文说明的稳定映射；未列出的原因原样显示，不猜测后端行为。
const failureText: Record<string, string> = {
  invalid_package: '插件 ZIP 无效或已损坏，请重新获取。',
  build_required: '此插件缺少当前平台的预编译依赖。可勾选‘允许运行构建脚本’后重试，或向插件作者索取完整平台包。',
  wheel_missing: '依赖包不在插件内，也未能从镜像找到。',
  hash_mismatch: '依赖包校验失败，已拒绝，请换镜像或检查插件。',
  tag_mismatch: '依赖包与当前平台不匹配。',
  wheel_unsafe: '依赖包内容不安全，已拒绝。',
  network_failed: '无法连接依赖镜像，请检查网络或更换镜像源。',
  lock_invalid: '插件依赖锁无效。',
  cancelled: '安装已取消。',
  target_exists: '依赖目录已存在，请重试。',
}

// 空原因不是安装成功，仍给出通用失败文案。
export function installFailureText(reason: unknown): string {
  const code = typeof reason === 'string' ? reason.trim() : ''
  return code ? failureText[code] ?? code : '安装失败'
}
