import os
import tempfile
import zipfile
from collections.abc import Callable
from functools import wraps
from pathlib import Path
from typing import (
    BinaryIO,
    Literal,
    ParamSpec,
    Protocol,
    TypedDict,
    TypeVar,
    cast,
    overload,
)
from urllib.parse import quote

from ohmymeme_plugin_sdk.ui_policy import validate_ui_html
from pydantic import BaseModel, ValidationError
from pydantic_core import PydanticSerializationError

from ohmymeme.application.library.errors import RemoteMutationBusyError
from ohmymeme.application.operations.contracts import OperationBusyError
from ohmymeme.presentation.contracts.bridge import BridgeEnvelope, JsonValue
from ohmymeme.presentation.contracts.http import (
    HTTP_CONTRACTS,
    ActivateBody,
    EnabledBody,
    GithubInspectBody,
    GithubInstallBody,
    GithubTokenBody,
    InvokeBody,
    JsonBody,
    RepositoryDiscoverBody,
    RepositoryInspectBody,
    RepositoryInstallBody,
    RepositoryPreviewBody,
    RepositorySaveBody,
    RepositorySelectBody,
    SearchResultsBody,
    SyncPolicyBody,
)

P = ParamSpec("P")
R = TypeVar("R")


class RouteDecorator(Protocol):
    def __call__(self, callback: Callable[P, R]) -> object: ...


class App(Protocol):
    def route(self, path: str, method: str = "GET") -> RouteDecorator: ...


class Request(Protocol):
    json: object
    content_length: int
    body: BinaryIO


class Response(Protocol):
    status: int


class AssetResponse(Protocol):
    def set_header(self, name: str, value: str) -> None: ...


class Bottle(Protocol):
    request: Request
    response: Response

    def HTTPResponse(self, *, body: bytes, content_type: str) -> AssetResponse: ...
    def static_file(self, filename: str, *, root: str) -> AssetResponse: ...


class Config(Protocol):
    data_dir: Path

    def get(self, key: str) -> JsonValue: ...


class Settings(Protocol):
    def write(
        self, plugin_id: str, schema: JsonValue, values: dict[str, JsonValue]
    ) -> JsonValue: ...


class Action(TypedDict):
    id: str
    execution: str


class View(TypedDict, total=False):
    kind: str
    assets_root: str


class Contribution(TypedDict, total=False):
    view: View


class DescriptorSettings(TypedDict):
    schema: dict[str, JsonValue]


class Descriptor(TypedDict):
    actions: list[Action]
    settings: DescriptorSettings
    contributes: list[Contribution]


class Repositories(Protocol):
    def list(self) -> dict[str, JsonValue]: ...
    def preview(self, url: str) -> dict[str, JsonValue]: ...
    def save(
        self, url: str, preview: str, repository_id: str | None
    ) -> dict[str, JsonValue]: ...
    def remove(self, repository_id: str) -> None: ...
    def token_status(self) -> dict[str, JsonValue]: ...
    def update_token(self, token: str | None) -> dict[str, JsonValue]: ...
    def discover(self, repository_id: str, force: bool) -> dict[str, JsonValue]: ...
    def inspect(
        self, repository_id: str, plugin_id: str, version: str
    ) -> dict[str, JsonValue]: ...
    def install(
        self,
        repository_id: str,
        plugin_id: str,
        version: str,
        preview: str,
        confirm_source: bool,
    ) -> dict[str, JsonValue]: ...


class Host(Protocol):
    config: Config
    settings: Settings
    repositories: Repositories | None

    def list_plugins(self) -> JsonValue: ...
    def object_stores(self) -> JsonValue: ...
    def save_sync_policy(
        self,
        plugin_id: str,
        service_id: str,
        generation: int,
        policy: dict[str, JsonValue],
    ) -> JsonValue: ...
    def resolve_connection(self) -> JsonValue: ...
    def install_zip(self, path: str) -> dict[str, JsonValue]: ...
    def discover_github(self) -> dict[str, JsonValue]: ...
    def inspect_github(
        self, repo: str | None, ref: str | None, plugin_id: str
    ) -> dict[str, JsonValue]: ...
    def install_github(
        self,
        repo: str | None,
        ref: str | None,
        plugin_id: str,
        asset_name: str,
        *,
        preview: str | None = None,
    ) -> dict[str, JsonValue]: ...
    def uninstall(self, plugin_id: str) -> object: ...
    def activate(self, plugin_id: str, revision: str) -> JsonValue: ...
    def set_enabled(self, plugin_id: str, enabled: bool) -> JsonValue: ...
    def descriptor(self, plugin_id: str) -> tuple[object, Path, Descriptor]: ...
    def invoke_action(
        self,
        plugin_id: str,
        action_id: str,
        arguments: dict[str, JsonValue],
        *,
        expected_generation: int | None = None,
    ) -> JsonValue: ...
    def get_task(self, task_id: str) -> JsonValue: ...
    def cancel_task(self, task_id: str) -> JsonValue: ...
    def settings_read(self, plugin_id: str) -> dict[str, JsonValue]: ...
    def status(self, plugin_id: str) -> dict[str, JsonValue]: ...


class SearchRow(TypedDict):
    id: int
    name: str
    filename: str


class LibraryReader(Protocol):
    def query_memes_metadata(self, *, ids: list[int]) -> dict[str, object]: ...


class Container(Protocol):
    extensions: Host | None
    db: LibraryReader


class Owner(Protocol):
    _container: Container | None
    _port: object

    @overload
    def __getattribute__(self, name: Literal["_container"]) -> Container | None: ...
    @overload
    def __getattribute__(self, name: Literal["_port"]) -> object: ...
    @overload
    def __getattribute__(self, name: str) -> object: ...


class InvalidAssetError(ValueError):
    pass


def register_extension_routes(owner: Owner, app: App, bottle: Bottle) -> None:
    # 路由只认识公共操作，插件动作/字段来自安装描述符。
    try:
        container = owner.__getattribute__("_container")
        host = container.extensions if container is not None else None
    except AttributeError:
        return
    if container is None or host is None:
        return

    def json_object() -> dict[str, JsonValue]:
        # JSON 请求必须是对象，不能将 false/null 或数组当作空设置写入。
        return JsonBody.model_validate(bottle.request.json, strict=True).root

    def reply(
        callback: Callable[P, R], *, repository_errors: bool = False
    ) -> Callable[P, R | dict[str, JsonValue]]:
        # 统一失败形状，不回传异常中的参数或配置值。
        request_model, result_model = HTTP_CONTRACTS[callback.__name__]

        @wraps(callback)
        def checked(*args: P.args, **kwargs: P.kwargs) -> R | dict[str, JsonValue]:
            details: dict[str, JsonValue] = {}
            try:
                if request_model is not None and issubclass(request_model, BaseModel):
                    _ = request_model.model_validate(bottle.request.json, strict=True)
                result = callback(*args, **kwargs)
                if result_model is None:
                    return result
                try:
                    validated = result_model.model_validate(result, strict=True)
                    return cast(
                        dict[str, JsonValue],
                        BridgeEnvelope.model_validate(
                            {
                                "ok": True,
                                "status": "success",
                                "data": validated.model_dump(
                                    mode="json", by_alias=True, exclude_unset=True
                                ),
                                "failures": [],
                            }
                        ).model_dump(mode="json", exclude_unset=True),
                    )
                except (
                    ValidationError,
                    PydanticSerializationError,
                    ValueError,
                    TypeError,
                ):
                    bottle.response.status = 500
                    return cast(
                        dict[str, JsonValue],
                        BridgeEnvelope.model_validate(
                            {
                                "ok": False,
                                "status": "error",
                                "error": {
                                    "code": "contract_violation",
                                    "message": "Extension response rejected",
                                    "retryable": False,
                                    "details": {},
                                },
                            }
                        ).model_dump(mode="json", exclude_unset=True),
                    )
            except KeyError:
                bottle.response.status = 404
                code = "not_found"
            except zipfile.BadZipFile:
                bottle.response.status = 400
                code = "invalid_package"
            except (OperationBusyError, RemoteMutationBusyError):
                bottle.response.status = 409
                code = "busy"
            except InvalidAssetError:
                bottle.response.status = 403
                code = "invalid_asset"
            except (ValueError, RuntimeError, TypeError, OSError) as error:
                reason = getattr(error, "reason", None)
                allowed = {
                    "payload_build_required",
                    "github_source_not_authorized",
                    "invalid_package",
                    "asset_not_in_release",
                    "github_request_failed",
                    "github_rate_limited",
                    "github_token_invalid",
                    "github_token_unavailable",
                    "github_forbidden",
                    "release_preview_changed",
                    "release_ref_mismatch",
                }
                if repository_errors or callback.__name__ == "install_github":
                    allowed.update(
                        {
                            "repository_preview_changed",
                            "repository_source_confirmation_required",
                            "repository_version_not_newer",
                        }
                    )
                if repository_errors:
                    allowed.update(
                        {
                            "asset_digest_mismatch",
                            "asset_size_mismatch",
                            "builtin_repository",
                            "duplicate_repository",
                            "environment_code_missing",
                            "environment_platform_unsupported",
                            "environment_runtime_invalid",
                            "environment_runtime_missing",
                            "github_download_failed",
                            "incompatible_host",
                            "invalid_repo",
                            "invalid_repository_index",
                            "package_identity_mismatch",
                            "repository_identity_mismatch",
                            "repository_index_missing",
                            "repository_not_found",
                            "repository_platform_unavailable",
                            "repository_plugin_not_found",
                            "repository_python_abi_mismatch",
                            "repository_store_invalid",
                            "runtime_invalid",
                            "runtime_missing",
                        }
                    )
                    reason = reason or str(error)
                if callback.__name__ in {
                    "install",
                    "install_github",
                    "install_repository",
                } and str(error) in {"permission_required", "dialog_unavailable"}:
                    reason = str(error)
                    allowed.add(reason)
                if callback.__name__ == "invoke" and str(error) in {
                    "confirmation_pending",
                    "request_timeout",
                    "stale_generation",
                    "user_gesture_required",
                    "worker_timeout",
                }:
                    reason = str(error)
                    allowed.add(reason)
                code = (
                    "busy"
                    if str(error) == "plugin_busy"
                    or (repository_errors and str(error) == "plugin_changing")
                    else reason if reason in allowed else "invalid_request"
                )
                if code == "github_rate_limited":
                    bottle.response.status = 429
                    retry_at = getattr(error, "retry_at", None)
                    if type(retry_at) is int and retry_at > 0:
                        details["retry_at"] = retry_at
                elif repository_errors and code in {
                    "repository_not_found",
                    "repository_plugin_not_found",
                }:
                    bottle.response.status = 404
                elif code in {"busy", "confirmation_pending", "stale_generation"} or (
                    repository_errors
                    and code
                    in {
                        "repository_preview_changed",
                        "release_preview_changed",
                        "repository_source_confirmation_required",
                        "duplicate_repository",
                    }
                ):
                    bottle.response.status = 409
                else:
                    bottle.response.status = 400
            message = {
                "permission_required": "未确认插件权限，安装已停止。",
                "dialog_unavailable": "无法打开权限窗口，请重启应用后重试。",
            }.get(code, "Extension request failed")
            if callback.__name__ == "invoke":
                message = {
                    "busy": "扩展正在处理其他操作，请稍后重试。",
                    "confirmation_pending": "请先处理已打开的确认窗口。",
                    "request_timeout": "扩展请求超时，请稍后重试。",
                    "user_gesture_required": "操作已取消，或当前窗口无法确认交互。",
                    "worker_timeout": "扩展响应超时，请稍后重试。",
                }.get(code, "扩展请求失败，请重试。")
            return cast(
                dict[str, JsonValue],
                BridgeEnvelope.model_validate(
                    {
                        "ok": False,
                        "status": "error",
                        "error": {
                            "code": code,
                            "message": message,
                            "retryable": code
                            in {
                                "busy",
                                "confirmation_pending",
                                "stale_generation",
                                "github_rate_limited",
                                "request_timeout",
                                "worker_timeout",
                            }
                            or (
                                repository_errors
                                and code
                                in {
                                    "github_request_failed",
                                    "github_download_failed",
                                    "repository_preview_changed",
                                    "release_preview_changed",
                                }
                            ),
                            "details": details,
                        },
                    }
                ).model_dump(mode="json", exclude_unset=True),
            )

        return checked

    def repository_reply(
        callback: Callable[P, R],
    ) -> Callable[P, R | dict[str, JsonValue]]:
        # 来源管理的冲突及重试语义独立于旧 GitHub 路由。
        return reply(callback, repository_errors=True)

    @app.route("/api/extensions")
    @reply
    def extensions() -> dict[str, JsonValue]:
        # 列表只做静态发现，不启动 worker。
        return {"api_version": 3, "plugins": host.list_plugins()}

    @app.route("/api/extensions/search-results", method="POST")
    @reply
    def search_results() -> dict[str, JsonValue]:
        # 复用图库可见性过滤，按提供方排名去重，不向页面透传原始记录。
        payload = SearchResultsBody.model_validate(bottle.request.json, strict=True)
        ids = list(dict.fromkeys(payload.ids))
        if not ids:
            return {"ok": True, "items": []}
        page = container.db.query_memes_metadata(ids=ids)
        visible = {row["id"]: row for row in cast(list[SearchRow], page["items"])}
        items: list[JsonValue] = []
        for key in ids:
            if row := visible.get(key):
                items.append(
                    {"id": key, "name": row["name"], "filename": row["filename"]}
                )
        return {"ok": True, "items": items}

    @app.route("/api/extensions/connections")
    @reply
    def connections() -> dict[str, JsonValue]:
        # GET 只投影磁盘与配置状态，不迁移设置、不启动服务。
        return {
            "ok": True,
            "connections": host.object_stores(),
        }

    @app.route("/api/extensions/connections/policy", method="POST")
    @reply
    def save_sync_policy() -> dict[str, JsonValue]:
        # 只保存一个已经核验的服务策略。
        payload = SyncPolicyBody.model_validate(bottle.request.json, strict=True)
        return {
            "ok": True,
            "policy": host.save_sync_policy(
                payload.plugin_id,
                payload.service_id,
                payload.expected_generation,
                payload.policy.model_dump(mode="json"),
            ),
        }

    @app.route("/api/extensions/connections/migrate", method="POST")
    @reply
    def migrate_connection() -> dict[str, JsonValue]:
        # 迁移是独立的显式写操作，别名来自插件声明而非宿主分支。
        if json_object():
            raise ValueError("invalid_request")
        if host.config.get("sync_connection") is None:
            host.resolve_connection()
        return {"ok": True}

    @app.route("/api/extensions/install", method="POST")
    @reply
    def install() -> dict[str, JsonValue]:
        # 实际包验证由公共包存储处理，临时上传始终回收。
        length = int(bottle.request.content_length or 0)
        if length <= 0 or length > 512 * 1024 * 1024:
            raise ValueError("package_size")
        path = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=host.config.data_dir, suffix=".zip", delete=False
            ) as output:
                path = output.name
                remaining = length
                body = bottle.request.body
                while remaining:
                    chunk = body.read(min(1024 * 1024, remaining))
                    if not chunk:
                        raise ValueError("incomplete_package")
                    _ = output.write(chunk)
                    remaining -= len(chunk)
            result = host.install_zip(path)
            return {"ok": True, "plugin": result["id"], "version": result["version"]}
        finally:
            if path:
                os.unlink(path)

    @app.route("/api/extensions/github/discover", method="POST")
    @reply
    def discover_github() -> dict[str, JsonValue]:
        # 显式读取宿主当前 Release，调用方无需填写来源参数。
        return {"ok": True, **host.discover_github()}

    @app.route("/api/extensions/github/inspect", method="POST")
    @reply
    def inspect_github() -> dict[str, JsonValue]:
        # 来源权限和默认应用 tag 统一在宿主，不接受前端下载 URL。
        payload = GithubInspectBody.model_validate(bottle.request.json, strict=True)
        return {
            "ok": True,
            **host.inspect_github(payload.repo, payload.ref, payload.plugin_id),
        }

    @app.route("/api/extensions/github/install", method="POST")
    @reply
    def install_github() -> dict[str, JsonValue]:
        # GithubSource 再次校验 Release 归属；未完成下载不停止当前版本。
        payload = GithubInstallBody.model_validate(bottle.request.json, strict=True)
        spec = host.install_github(
            payload.repo,
            payload.ref,
            payload.plugin_id,
            payload.asset_name,
            preview=payload.preview,
        )
        return {"ok": True, "plugin": spec["id"], "version": spec["version"]}

    def repository_service() -> Repositories:
        # 组合根负责注入持久来源和网络客户端。
        if host is None or host.repositories is None:
            raise KeyError("repositories")
        return host.repositories

    @app.route("/api/extensions/github/token")
    @reply
    def github_token_status() -> dict[str, JsonValue]:
        return repository_service().token_status()

    @app.route("/api/extensions/github/token", method="POST")
    @reply
    def update_github_token() -> dict[str, JsonValue]:
        # 清除与替换必须显式区分，不接受空值清除。
        payload = GithubTokenBody.model_validate(bottle.request.json, strict=True)
        if payload.operation == "clear":
            if "token" in payload.model_fields_set:
                raise ValueError("invalid_request")
        elif not payload.token:
            raise ValueError("invalid_request")
        return repository_service().update_token(payload.token)

    @app.route("/api/extensions/repositories")
    @repository_reply
    def repositories() -> dict[str, JsonValue]:
        return repository_service().list()

    @app.route("/api/extensions/repositories/preview", method="POST")
    @repository_reply
    def preview_repository() -> dict[str, JsonValue]:
        payload = RepositoryPreviewBody.model_validate(bottle.request.json, strict=True)
        return repository_service().preview(payload.url)

    @app.route("/api/extensions/repositories", method="POST")
    @repository_reply
    def save_repository() -> dict[str, JsonValue]:
        payload = RepositorySaveBody.model_validate(bottle.request.json, strict=True)
        return repository_service().save(
            payload.url, payload.preview, payload.repository_id
        )

    @app.route("/api/extensions/repositories/remove", method="POST")
    @repository_reply
    def remove_repository() -> dict[str, JsonValue]:
        payload = RepositorySelectBody.model_validate(bottle.request.json, strict=True)
        repository_service().remove(payload.repository_id)
        return {"ok": True}

    @app.route("/api/extensions/repositories/discover", method="POST")
    @repository_reply
    def discover_repository() -> dict[str, JsonValue]:
        payload = RepositoryDiscoverBody.model_validate(
            bottle.request.json, strict=True
        )
        return repository_service().discover(payload.repository_id, payload.force)

    @app.route("/api/extensions/repositories/inspect", method="POST")
    @repository_reply
    def inspect_repository() -> dict[str, JsonValue]:
        payload = RepositoryInspectBody.model_validate(bottle.request.json, strict=True)
        return repository_service().inspect(
            payload.repository_id, payload.plugin_id, payload.version
        )

    @app.route("/api/extensions/repositories/install", method="POST")
    @repository_reply
    def install_repository() -> dict[str, JsonValue]:
        payload = RepositoryInstallBody.model_validate(bottle.request.json, strict=True)
        spec = repository_service().install(
            payload.repository_id,
            payload.plugin_id,
            payload.version,
            payload.preview,
            payload.confirm_source,
        )
        return {"ok": True, "plugin": spec["id"], "version": spec["version"]}

    @app.route("/api/extensions/<plugin_id>/uninstall", method="POST")
    @reply
    def uninstall(plugin_id: str) -> dict[str, JsonValue]:
        # 卸载实现不清理图库或插件配置。
        _ = host.uninstall(plugin_id)
        return {"ok": True}

    @app.route("/api/extensions/<plugin_id>/activate", method="POST")
    @reply
    def activate(plugin_id: str) -> dict[str, JsonValue]:
        # 切换仅接受已安装版本引用。
        payload = ActivateBody.model_validate(bottle.request.json, strict=True)
        return {"ok": True, "plugin": host.activate(plugin_id, payload.revision)}

    @app.route("/api/extensions/<plugin_id>/enabled", method="POST")
    @reply
    def enabled(plugin_id: str) -> dict[str, JsonValue]:
        # 启停修改为重启后的配置意图，不以按钮切换假报热生效。
        payload = EnabledBody.model_validate(bottle.request.json, strict=True)
        return {"ok": True, "plugin": host.set_enabled(plugin_id, payload.enabled)}

    @app.route("/api/extensions/<plugin_id>/invoke", method="POST")
    @reply
    def invoke(plugin_id: str) -> dict[str, JsonValue]:
        # 输入形状和执行方式都由插件动作声明决定。
        payload = InvokeBody.model_validate(bottle.request.json, strict=True)
        result = host.invoke_action(
            plugin_id,
            payload.action,
            payload.arguments,
            expected_generation=payload.expected_generation,
        )
        return {"ok": True, "result": result}

    @app.route("/api/extensions/tasks/<task_id>")
    @reply
    def task(task_id: str) -> dict[str, JsonValue]:
        # 任务查询不会重新运行入口。
        return {"ok": True, "task": host.get_task(task_id)}

    @app.route("/api/extensions/tasks/<task_id>/logs")
    @reply
    def task_logs(task_id: str) -> dict[str, JsonValue]:
        # 日志查询只读取已登记的任务，不启动 worker 或重新执行动作。
        return {"ok": True, "logs": host.task_logs(task_id)}

    @app.route("/api/extensions/tasks/<task_id>/cancel", method="POST")
    @reply
    def cancel(task_id: str) -> dict[str, JsonValue]:
        # 请求取消而非提前伪造完成。
        return {"ok": True, "task": host.cancel_task(task_id)}

    @app.route("/api/extensions/<plugin_id>/settings")
    @reply
    def settings(plugin_id: str) -> dict[str, JsonValue]:
        # 管理页读取草稿配置，但密钥仅返回是否已配置。
        return {"ok": True, **host.settings_read(plugin_id)}

    @app.route("/api/extensions/<plugin_id>/settings", method="POST")
    @reply
    def save_settings(plugin_id: str) -> dict[str, JsonValue]:
        # 插件设置与基础设置分离，不扩充根 SettingsPatch。
        _, _, descriptor = host.descriptor(plugin_id)
        return {
            "ok": True,
            "values": host.settings.write(
                plugin_id, descriptor["settings"]["schema"], json_object()
            ),
        }

    @app.route("/api/extensions/<plugin_id>/ui/<asset:path>")
    @reply
    def asset(plugin_id: str, asset: str) -> AssetResponse:
        # 静态 UI 的根由声明贡献决定，不接受宿主文件路径。
        status = host.status(plugin_id)
        if not status["can_use"]:
            raise ValueError(status["reason"])
        _, root, descriptor = host.descriptor(plugin_id)
        target = (root / asset).resolve()
        allowed: list[Path] = []
        for contribution in descriptor["contributes"]:
            view = contribution.get("view", {})
            assets_root = view.get("assets_root")
            if view.get("kind") == "iframe" and isinstance(assets_root, str):
                base = (root / assets_root).resolve()
                if base.is_relative_to(root.resolve()):
                    allowed.append(base)
        if not target.is_file() or not any(
            target.is_relative_to(base) for base in allowed
        ):
            raise ValueError("asset_not_declared")
        port = owner.__getattribute__("_port")
        if (
            not isinstance(port, int)
            or isinstance(port, bool)
            or not 1 <= port <= 65535
        ):
            raise ValueError("invalid_origin")
        source = (
            f"http://127.0.0.1:{port}/api/extensions/{quote(plugin_id, safe='')}/ui/"
        )
        hashes = ()
        if target.suffix.lower() in {".html", ".htm"}:
            content = target.read_bytes()
            try:
                hashes = validate_ui_html(content)
            except ValueError as error:
                raise InvalidAssetError from error
            response = bottle.HTTPResponse(
                body=content, content_type="text/html; charset=UTF-8"
            )
        else:
            response = bottle.static_file(
                target.relative_to(root).as_posix(), root=str(root)
            )
        response.set_header(
            "Content-Security-Policy",
            f"default-src 'none'; script-src {source}; "
            + f"style-src {source} {' '.join(hashes)}; img-src {source} data:; "
            + f"font-src {source} data:",
        )
        return response

    _ = (
        extensions,
        search_results,
        connections,
        save_sync_policy,
        migrate_connection,
        install,
        discover_github,
        inspect_github,
        install_github,
        repositories,
        preview_repository,
        save_repository,
        remove_repository,
        discover_repository,
        inspect_repository,
        install_repository,
        uninstall,
        activate,
        enabled,
        invoke,
        task,
        cancel,
        settings,
        save_settings,
        asset,
    )
