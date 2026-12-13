# 插件仓库索引 v1

发布方将 `index.json` 放在公开 GitHub 仓库默认分支根目录。仓库地址接受 `https://github.com/owner/repository`、可选 `.git` 和末尾 `/`。地址按 GitHub 仓库身份去重。宿主经 GitHub Contents API 获取索引，经该仓库的 Release API 校验和下载平台附件。

索引包含 `schema_version: 1`、`repository: {name, url}` 和 `plugins`。每个插件 ID 只出现一次，指定当前可发现版本、名称、说明和 SDK `engines.host_api` 兼容范围。每个平台指定 `{tag, ref, name, sha256}`，分别为 sidecar 平台标签、Release 标签、平台 ZIP 附件名和完整 ZIP 的 SHA-256。附件名采用 `OhMyMeme-extension-{id}-v{version}-{tag}.zip`。无匹配平台时仍显示条目。空 `assets` 可用于展示尚未提供平台 ZIP 的插件。

平台 ZIP 可交付 `runtime.payloads` 的离线库存，或通过 `runtime.environment` 声明托管代码及依赖。两种模式均核对所选平台、包 ID 与版本。托管包还要求宿主具备已配置的托管运行时，候选环境构建和发布使用公共安装器。

## 管理接口

结构由 [JSON Schema](../schemas/plugin-repository/index.schema.json) 定义。宿主另校验仓库地址身份、插件 ID 和平台标签的唯一性、具体 Release 标签、附件名的字段对应关系，以及 SDK 版本范围的语义。[合成示例](../schemas/plugin-repository/index.example.json) 使用占位摘要，发布时填入实际平台 ZIP 的摘要。

路由使用 `/api/extensions/repositories` 前缀和公共 HTTP 信封。成功字段位于 `data`。

- `GET` 返回 `{repositories}`，条目为 `{id, url, name, builtin}`。
- `POST /preview` 接收 `{url}`，返回 `{repository, plugins, preview}`。
- `POST` 接收 `{url, preview, repository_id?}`，保存新增仓库或编辑现有仓库，返回 `{repository}`。
- `POST /remove` 接收 `{repository_id}`，返回 `{ok: true}`。已安装版本及其来源记录继续保留。
- `POST /discover` 接收 `{repository_id}`，返回 `{repository, plugins}`。每项包含 `{id, name, description, version, engine, compatible, reason, asset}`，当前平台附件投影为 `{tag, ref, name}` 或 `null`。
- `POST /inspect` 接收 `{repository_id, plugin_id, version}`，返回 `{repository, plugin, asset, preview, requires_source_confirmation}`。此处 `asset` 还包含 `size`。
- `POST /install` 接收 `{repository_id, plugin_id, version, preview, confirm_source?}`，返回 `{ok: true, plugin, version}`。收到 `requires_source_confirmation: true` 后，界面应取得用户确认，再提交 `confirm_source: true`。

仓库预览和安装确认分别绑定当前索引快照以及选中的 Release 附件。失败后可重新发现或预览。安装记录随版本保存在已有安装状态，来源移除后可据记录识别旧版。

## 已安装版本与来源接管

已有活动版本可比较时，候选版本必须严格更高，确认来源也遵守此规则。当前活动版本缺少已验证的索引来源、来自其他仓库，或版本为空或无法按 SDK 版本规则比较时，仓库预览返回 `requires_source_confirmation: true`。例如旧版本 `nightly` 可以通过显式确认接管。安装成功后，新的活动版本记录所选索引仓库，历史版本保留各自的来源。提交事务复核预览时的活动修订、来源及版本。

「查找官方插件」通过 `POST /api/extensions/github/discover` 查询独立插件仓库 `OhMyMeme/OhMyMeme-Plugins` 的最新稳定 Release。`POST /api/extensions/github/install` 支持首装，也支持来源明确记录为同一仓库的 `github-release` 且版本严格更高的升级。通过索引安装的版本保留索引摘要校验，升级时应选择索引仓库并预览，按提示确认来源。直装入口的 `release_preview_changed` 和 `github_request_failed` 保持 HTTP 400，`retryable` 为 `false`。索引接口将 Release 预览冲突报告为可重试的 HTTP 409，将 GitHub 请求失败报告为可重试的 HTTP 400。
