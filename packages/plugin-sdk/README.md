# 插件 SDK 2

独立分发包 `ohmymeme-plugin-sdk==2.0.0`，Python ≥3.12，仅标准库。
本文描述纯契约层，不提供解释器或宿主实现，不加载任何具体来源。
worker、RPC 和 bootstrap 由独立 runtime 实现消费这些契约。

## 描述符

`normalize_descriptor(document, root=None)` 返回独立 dict；字段 schema 支持
内联对象或插件根下的相对 JSON 文件，解析后在原字段展开为对象。
`load_descriptor(root)` 读取该根的 `plugin.json`。文件 schema 必须提供 root。
返回值 `raw_document` 是未补字段、未展开 schema 的原始数据副本；安装持久化
应保存它，而不是把解析结果再作为原描述符。SDK 不负责保存原始 JSON 字节。
省略 services/contributes/resources/migrations 时解析结果补空数组，不改原文。

`descriptor_schema()` 返回随包 `plugin.schema.json` 的结构约束；解析器额外
检查 schema 子集、task 条件、唯一 ID、包内路径及贡献动作引用。
`runtime.payloads` 只描述已构建 payload，不下载/安装依赖，也不探测可运行性。
引擎区间必须包含 API2。入口 group 为 `ohmymeme.plugins.v2`，name 等于插件
ID，value 为 `module:create_plugin`。所有声明路径为包内 POSIX 相对路径。

动作 execution 为 request 或 task。task 必须声明 cancellable、concurrency
（single/parallel）及 resources；资源暂仅 library.read/library.write/config.write。
uses 是 `service-name@positive-version` 列表，不是可直接执行的 Python 名称。
服务暂只声明 object-store 协议版本 1：id/protocol/version/open_schema/uses。
贡献槽位只支持 imports/settings/menus，view 只支持 iframe；actions 引用本插件
的已声明动作。resources 支持本地 id/path/sha256 声明，migrations 支持
legacy-flat-config-v1 的 source/target/secret 映射规则；解析不执行迁移或下载。
未知格式、字段和服务协议明确拒绝。当前独立执行器只提供 single，parallel
虽能表达于契约但执行器明确拒绝，不能假装并发执行已受支持。

## 字段 schema

`validate_value(value, schema)` 原样返回合法值，不补默认值或做类型转换。
`apply_defaults(schema, values)` 在深副本上补默认值，再验证结果，返回新 dict。
可选父对象没有显式 default 时不会凭空创建；已有对象和数组项递归补默认值。

支持 type（含 nullable 类型列表）、enum、properties、required、
additionalProperties（boolean 或 schema）、items、min/maxLength、pattern、
min/maxItems、min/maxProperties、minimum/maximum、exclusiveMinimum/Maximum、
default、title、description、x-secret。`$schema` 只允许 2020-12 URI 作为标记，
不表示支持其全部词汇。`pattern` 使用 Python re.search，不承诺完整 ECMA 正则。
所有 `$ref`（包括本地）、组合词汇、format、未知关键词和非有限 JSON 值拒绝。
boolean 不作为 integer/number；enum 递归按具体类型比较（1、1.0、true 不同）。
x-secret 仅为声明标记，SDK 不承担宿主的加密存储和传输脱敏。

## 注册和上下文

```python
registrar = Registrar(descriptor["actions"], descriptor["services"])
plugin.register(registrar)
registrar.freeze()
result = registrar.dispatch("import", context, arguments)
```

`action(id, handler)` 绑定 `handler(context, arguments)`；
`service(id, factory)` 绑定 `factory(context, arguments)`；
`open_service(id, context, arguments)` 调用冻结工厂，返回服务实例。
注册必须恰好覆盖声明，无遗漏/重复/额外项，不使用任意 getattr 分发。
描述符声明带 schema 时校验输入/结果；也可用纯 ID 集合注册，由调用方校验。
服务实例的方法契约及其关闭由运行时负责，SDK 不做任意方法反射执行。

`PluginContext(task_id, call, report=None, log=None, cancelled=None, uses=())`
注入回调，不持有宿主对象。call 回调签名为
`call(service, method, arguments, timeout=None)`，context 会检查 uses 和取消状态，
复制 JSON 输入输出。report 接收进度 dict，log 接收 level/message；
cancelled 回调必须返回 bool。`check_cancelled()` 抛 `TaskCancelled`。
report/log 在取消后仍可用于报告清理结果；宿主必须独立复核任务作用域、权限、
排空和脱敏，不能把 SDK 的本地检查当恶意插件沙箱。

真实图库消费由宿主 ExtensionHost/HostServices 实现：动作调用
`context.call("library.import@1", "import_batch", {"items": [...]})`，
宿主校验 task staging 后接入现有导入服务。SDK 的 `ImportResult(...).as_dict()`
只投影 imported_ids/rejected，绝不反向 import 宿主或 Pillow。

## 单元测试

仓库根执行 `mise exec -- python -m pytest packages/plugin-sdk/tests -q`。
包内 conftest 只在当前 pytest 进程临时加入本包 src，不改环境变量、用户环境
或宿主导入路径。测试只覆盖 SDK 契约，不代表宿主真实图库提交或 worker 验收。
