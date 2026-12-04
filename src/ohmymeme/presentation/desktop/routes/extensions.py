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
    InvokeBody,
    JsonBody,
    SelectBody,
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


class Host(Protocol):
    config: Config
    settings: Settings

    def list_plugins(self) -> JsonValue: ...
    def object_stores(self) -> JsonValue: ...
    def select_connection(self, connection: dict[str, JsonValue]) -> JsonValue: ...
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
    def start_task(
        self, plugin_id: str, action_id: str, arguments: dict[str, JsonValue]
    ) -> JsonValue: ...
    def invoke(
        self, plugin_id: str, action_id: str, arguments: dict[str, JsonValue]
    ) -> JsonValue: ...
    def get_task(self, task_id: str) -> JsonValue: ...
    def cancel_task(self, task_id: str) -> JsonValue: ...
    def settings_read(self, plugin_id: str) -> dict[str, JsonValue]: ...
    def status(self, plugin_id: str) -> dict[str, JsonValue]: ...


class Container(Protocol):
    extensions: Host | None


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
    if host is None:
        return

    def json_object() -> dict[str, JsonValue]:
        # JSON 请求必须是对象，不能将 false/null 或数组当作空设置写入。
        return JsonBody.model_validate(bottle.request.json, strict=True).root

    def reply(callback: Callable[P, R]) -> Callable[P, R | dict[str, JsonValue]]:
        # 统一失败形状，不回传异常中的参数或配置值。
        request_model, result_model = HTTP_CONTRACTS[callback.__name__]

        @wraps(callback)
        def checked(*args: P.args, **kwargs: P.kwargs) -> R | dict[str, JsonValue]:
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
                    "release_preview_changed",
                    "release_ref_mismatch",
                }
                code = (
                    "busy"
                    if str(error) == "plugin_busy"
                    else reason if reason in allowed else "invalid_request"
                )
                bottle.response.status = 409 if code == "busy" else 400
            return cast(
                dict[str, JsonValue],
                BridgeEnvelope.model_validate(
                    {
                        "ok": False,
                        "status": "error",
                        "error": {
                            "code": code,
                            "message": "Extension request failed",
                            "retryable": code == "busy",
                            "details": {},
                        },
                    }
                ).model_dump(mode="json", exclude_unset=True),
            )

        return checked

    @app.route("/api/extensions")
    @reply
    def extensions() -> dict[str, JsonValue]:
        # 列表只做静态发现，不启动 worker。
        return {"api_version": 3, "plugins": host.list_plugins()}

    @app.route("/api/extensions/connections")
    @reply
    def connections() -> dict[str, JsonValue]:
        # GET 只投影磁盘与配置状态，不迁移设置、不启动服务。
        return {
            "ok": True,
            "connections": host.object_stores(),
            "selected": host.config.get("sync_connection"),
        }

    @app.route("/api/extensions/connections", method="POST")
    @reply
    def select_connection() -> dict[str, JsonValue]:
        # 选择即保存公共连接引用，不向基础 Config 写插件字段。
        payload = SelectBody.model_validate(bottle.request.json, strict=True)
        connection = payload.connection.model_dump(mode="json", exclude_unset=True)
        return {"ok": True, "selected": host.select_connection(connection)}

    @app.route("/api/extensions/connections/migrate", method="POST")
    @reply
    def migrate_connection() -> dict[str, JsonValue]:
        # 迁移是独立的显式写操作，别名来自插件声明而非宿主分支。
        if json_object():
            raise ValueError("invalid_request")
        return {"ok": True, "selected": host.resolve_connection()}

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
        action_id = payload.action
        _, _, descriptor = host.descriptor(plugin_id)
        action = next(
            (row for row in descriptor["actions"] if row["id"] == action_id), None
        )
        if action is None:
            raise ValueError("action_not_declared")
        arguments = payload.arguments
        if action["execution"] == "task":
            result = host.start_task(plugin_id, action_id, arguments)
        else:
            result = host.invoke(plugin_id, action_id, arguments)
        return {"ok": True, "result": result}

    @app.route("/api/extensions/tasks/<task_id>")
    @reply
    def task(task_id: str) -> dict[str, JsonValue]:
        # 任务查询不会重新运行入口。
        return {"ok": True, "task": host.get_task(task_id)}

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
        connections,
        select_connection,
        migrate_connection,
        install,
        discover_github,
        inspect_github,
        install_github,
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
