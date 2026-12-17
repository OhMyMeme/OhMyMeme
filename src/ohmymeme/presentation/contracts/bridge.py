"""Pydantic models for the stable desktop bridge ABI."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Annotated, ClassVar, Literal, Protocol, TypeAlias, cast

from pydantic import BaseModel, ConfigDict, Field, RootModel, TypeAdapter

from ohmymeme.domain.config_defaults import FLOATING_RANGES

type JsonValue = (
    str | int | float | bool | None | list["JsonValue"] | dict[str, "JsonValue"]
)
JsonObject: TypeAlias = dict[str, JsonValue]


class BridgeModel(BaseModel):
    """Base model for immutable, closed bridge payloads."""

    model_config: ClassVar[ConfigDict] = ConfigDict(
        extra="forbid", frozen=True, strict=True
    )


type BridgeInput = JsonValue | BridgeModel


class BridgeAdapter(Protocol):
    def validate_python(
        self, value: object, /, *, strict: bool | None = None
    ) -> JsonValue | BaseModel | list[str] | list[int]: ...

    def json_schema(self) -> dict[str, JsonValue]: ...


class BridgeError(BridgeModel):
    """Structured internal error information."""

    code: str = Field(min_length=1)
    message: str = Field(min_length=1)
    retryable: bool = False
    details: JsonObject = Field(default_factory=dict)


class BridgeInvocation(BridgeModel):
    """A JSON-safe method invocation used by the runtime validator."""

    method: str = Field(min_length=1)
    args: tuple[JsonValue, ...] = ()


class BridgeSuccess(BridgeModel):
    ok: Literal[True]
    status: Literal["success"]
    data: JsonValue
    failures: list[JsonValue] = Field(default_factory=list, max_length=0)


class BridgePartial(BridgeModel):
    ok: Literal[True]
    status: Literal["partial"]
    data: JsonValue
    failures: list[JsonValue] = Field(min_length=1)


class BridgeFailure(BridgeModel):
    ok: Literal[False]
    status: Literal["error"]
    error: BridgeError


class BridgeEnvelope(RootModel[BridgeSuccess | BridgePartial | BridgeFailure]):
    """Mutually exclusive bridge results."""


class JsonValueModel(RootModel[JsonValue]):
    """Schema root for values returned by compatibility methods."""

    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True, strict=True)


class JsonObjectModel(RootModel[JsonObject]):
    """Schema root for open, JSON-compatible bridge dictionaries."""

    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True, strict=True)


class JsonListModel(RootModel[list[JsonValue]]):
    """Schema root for JSON-compatible bridge lists."""

    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True, strict=True)


class JsonBoolModel(RootModel[bool]):
    """Schema root for boolean compatibility results."""

    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True, strict=True)


class JsonStringModel(RootModel[str]):
    """Schema root for string compatibility results."""

    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True, strict=True)


class CollectionDeleteFailure(BridgeModel):
    ok: Literal[False] = Field(title="CollectionDeleteFailed")
    error: str = Field(min_length=1, title="CollectionDeleteError")


class CollectionDeleteSuccess(BridgeModel):
    ok: Literal[True] = Field(title="CollectionDeleteSucceeded")


class CollectionDeletePreview(CollectionDeleteSuccess):
    total: int = Field(ge=0, title="CollectionDeleteTotal")
    unregistered: int = Field(ge=0)
    removed_members: int = Field(ge=0)
    preserved_originals: int = Field(ge=0)
    deleted_files: int = Field(ge=0)
    token: str = Field(min_length=1, title="CollectionDeleteToken")
    has_children: bool


class CollectionDeletePreviewResult(
    RootModel[CollectionDeletePreview | CollectionDeleteFailure]
):
    pass


class CollectionDeleteResult(
    RootModel[CollectionDeleteSuccess | CollectionDeleteFailure]
):
    pass


class PluginBridgeFailure(BridgeModel):
    """Stable error envelope without exception text or input values."""

    ok: Literal[False]
    error: Literal["contract_violation", "extension_error"]


class PluginListSuccess(BridgeModel):
    """Generic extension catalog response."""

    api_version: Literal[3]
    plugins: list[JsonObject]


class PluginInvokeSuccess(BridgeModel):
    """Generic request action response."""

    ok: Literal[True]
    result: JsonValue


class PluginTaskSuccess(BridgeModel):
    """Generic task snapshot response."""

    ok: Literal[True]
    task: JsonObject


class PluginConfigGetSuccess(BridgeModel):
    """Plugin-owned schema and masked draft settings."""

    ok: Literal[True]
    settings_schema: JsonObject = Field(alias="schema")
    values: JsonObject


class PluginConfigPatchSuccess(BridgeModel):
    """Masked settings after a validated update."""

    ok: Literal[True]
    values: JsonObject


class PluginListResponse(RootModel[PluginListSuccess | PluginBridgeFailure]):
    """Extension catalog result envelope."""


class PluginInvokeResponse(RootModel[PluginInvokeSuccess | PluginBridgeFailure]):
    """Extension request result envelope."""


class PluginTaskResponse(RootModel[PluginTaskSuccess | PluginBridgeFailure]):
    """Extension task result envelope."""


class PluginConfigGetResponse(RootModel[PluginConfigGetSuccess | PluginBridgeFailure]):
    """Extension configuration draft envelope."""


class PluginConfigPatchResponse(
    RootModel[PluginConfigPatchSuccess | PluginBridgeFailure]
):
    """Extension configuration update envelope."""


class Meme(BridgeModel):
    """Main-window meme card DTO."""

    id: int
    filename: str
    name: str
    file_hash: str
    from_stego: int | None = None
    width: int
    height: int
    mime_type: str
    is_gif: bool | None = None
    is_animated: bool | None = None
    favorited: bool | None = None
    auto_play_gif: bool | None = None
    hover_to_play: bool | None = None


class MemeInfo(BridgeModel):
    """主图库单张图片详情。"""

    id: int
    filename: str
    file_hash: str
    name: str
    description: str
    tags: list[str]
    groups: list[str]
    width: int
    height: int
    file_size: int
    mime_type: str


class Collection(BridgeModel):
    """Main-window collection tree DTO."""

    id: int
    name: str
    count: int
    parent_id: int | None = None
    children: list["Collection"] = Field(default_factory=list)


class Tag(BridgeModel):
    """Main-window tag DTO."""

    name: str
    count: int


class Page(BridgeModel):
    """Paged query DTO shared by bridge consumers."""

    items: list[JsonValue]
    total: int
    limit: int
    offset: int


class CopyResult(BridgeModel):
    """Historical copy result envelope."""

    ok: bool
    status: Literal["copied", "copy_failed"]


class ImportResult(BridgeModel):
    """Historical import result envelope."""

    ok: bool
    imported: int | None = None
    rejected: int | None = None
    cancelled: bool | None = None
    error: str | None = None


class SyncConnection(BridgeModel):
    """Opaque object-store service reference."""

    plugin_id: str = Field(min_length=1)
    service_id: str = Field(min_length=1)
    arguments: dict[str, JsonValue]


class NoSyncConnection(BridgeModel):
    """Explicitly disabled connection."""


FloatingPosition = Literal["cursor", "remember", "fixed"]
FloatingAction = Literal["paste", "copy", "send"]
FloatingDefault = Literal["recent", "favorites", "all"]
FloatingAnimation = Literal["hover", "always", "never"]
FloatingSize = Annotated[
    int,
    Field(
        ge=FLOATING_RANGES["floating_size"][0], le=FLOATING_RANGES["floating_size"][1]
    ),
]
FloatingOpacity = Annotated[
    int,
    Field(
        ge=FLOATING_RANGES["floating_opacity"][0],
        le=FLOATING_RANGES["floating_opacity"][1],
    ),
]
FloatingDelay = Annotated[
    int,
    Field(
        ge=FLOATING_RANGES["floating_delay"][0], le=FLOATING_RANGES["floating_delay"][1]
    ),
]


class SettingsData(BridgeModel):
    """Complete settings DTO returned to the settings window."""

    version: str
    hotkey: str
    hotkey_show_at_mouse: bool
    disable_auto_hide: bool
    floating_position: FloatingPosition
    floating_action: FloatingAction
    floating_default: FloatingDefault
    floating_hide_outside: bool
    floating_remember_group: bool
    floating_remember_size: bool
    floating_topmost: bool
    floating_size: FloatingSize
    floating_opacity: FloatingOpacity
    floating_bar: bool
    floating_preview: bool
    floating_delay: FloatingDelay
    floating_animation: FloatingAnimation
    auto_start: bool
    silent_start: bool
    language: str
    cache_max_size_mb: int
    thumbnail_size: int
    cache_dir: str
    sync_auto_fetch_index: bool
    sync_auto_sync: bool
    sync_connection: SyncConnection | NoSyncConnection | None
    sync_interval_minutes: int
    sync_delete_remote: bool
    sync_remove_local: bool
    sync_auto_remove_local: bool = False
    sync_hide_upload_warning: bool
    sync_threads: int
    show_upload_progress: bool
    show_upload_done: bool
    show_download_progress: bool
    show_download_done: bool
    copy_resize_mode: int
    copy_resize_max: int
    theme: str
    window_x: int
    window_y: int
    auto_play_gif: bool
    hover_to_play: bool
    show_uncategorized: bool
    record_recent_use: bool
    show_startup_animation: bool
    disabled_plugins: list[str]
    experimental_commands: bool


class SettingsPatch(BridgeModel):
    """Known partial settings input accepted by save_settings."""

    version: str | None = None
    hotkey: str | None = None
    hotkey_show_at_mouse: bool | None = None
    disable_auto_hide: bool | None = None
    floating_position: FloatingPosition | None = None
    floating_action: FloatingAction | None = None
    floating_default: FloatingDefault | None = None
    floating_hide_outside: bool | None = None
    floating_remember_group: bool | None = None
    floating_remember_size: bool | None = None
    floating_topmost: bool | None = None
    floating_size: FloatingSize | None = None
    floating_opacity: FloatingOpacity | None = None
    floating_bar: bool | None = None
    floating_preview: bool | None = None
    floating_delay: FloatingDelay | None = None
    floating_animation: FloatingAnimation | None = None
    auto_start: bool | None = None
    silent_start: bool | None = None
    language: str | None = None
    cache_max_size_mb: int | None = None
    thumbnail_size: int | None = None
    cache_dir: str | None = None
    sync_interval_minutes: int | None = None
    sync_hide_upload_warning: bool | None = None
    show_upload_progress: bool | None = None
    show_upload_done: bool | None = None
    show_download_progress: bool | None = None
    show_download_done: bool | None = None
    copy_resize_mode: int | None = None
    copy_resize_max: int | None = None
    theme: str | None = None
    window_x: int | None = None
    window_y: int | None = None
    auto_play_gif: bool | None = None
    hover_to_play: bool | None = None
    show_uncategorized: bool | None = None
    record_recent_use: bool | None = None
    show_startup_animation: bool | None = None
    disabled_plugins: list[str] | None = None
    experimental_commands: bool | None = None


class ChildCollection(BridgeModel):
    """Minimal child collection DTO returned by the legacy bridge."""

    id: int
    name: str


class SearchCollection(BridgeModel):
    """Collection search DTO returned by the add-to-group dialog."""

    id: int
    name: str
    depth: int


class BridgeInitData(BridgeModel):
    """Initial main-window payload."""

    memes: list[Meme]
    tags: list[str]
    collections: list[Collection]
    show_startup_animation: bool
    startup_bg_color: str
    gallery_sort: JsonObject | None = None


class MemeList(RootModel[list[Meme]]):
    """Validated list of meme DTOs."""


class StringList(RootModel[list[str]]):
    """Validated list of tag strings."""


class CollectionList(RootModel[list[Collection]]):
    """Validated collection tree list."""


class ChildCollectionList(RootModel[list[ChildCollection]]):
    """Validated child collection list."""


class SearchCollectionList(RootModel[list[SearchCollection]]):
    """Validated collection search list."""


class MemePaths(RootModel[dict[str, str]]):
    """Validated filename-to-path map."""


class CollectionMember(BridgeModel):
    """Minimal member DTO compatible with legacy collection responses."""

    id: int
    filename: str | None = None
    name: str | None = None
    file_hash: str | None = None
    width: int | None = None
    height: int | None = None
    mime_type: str | None = None
    from_stego: int | None = None
    is_gif: bool | None = None
    is_animated: bool | None = None
    favorited: bool | None = None
    auto_play_gif: bool | None = None
    hover_to_play: bool | None = None


class CollectionMemberList(RootModel[list[CollectionMember]]):
    """Validated collection member list."""


@dataclass(frozen=True, slots=True)
class MethodSpec:
    """Runtime validation adapters for one public bridge method."""

    result: BridgeAdapter
    legacy_failure: JsonValue | None = None
    arguments: tuple[BridgeAdapter, ...] = ()


class BridgeContractError(ValueError):
    """Raised when a bridge payload violates its generated contract."""

    def __init__(self, method: str, phase: Literal["input", "output"], detail: str):
        self.method: str = method
        self.phase: Literal["input", "output"] = phase
        self.detail: str = detail
        super().__init__(f"bridge {phase} rejected for {method}: {detail}")


_JSON_VALUE: TypeAdapter[JsonValue] = TypeAdapter(JsonValue)
_JSON_LIST = TypeAdapter(list[JsonValue])
_JSON_OBJECT = TypeAdapter(JsonObject)
_BOOL = TypeAdapter(bool)
_INT = TypeAdapter(int)
_STRING = TypeAdapter(str)
_NONE: TypeAdapter[None] = TypeAdapter(type(None))


class BridgeContract:
    """Validate boundary inputs/outputs while preserving legacy sentinels."""

    def __init__(self, specs: Mapping[str, MethodSpec]) -> None:
        self._specs: dict[str, MethodSpec] = dict(specs)

    def validate_input(
        self, method: str, args: Sequence[JsonValue]
    ) -> tuple[BridgeInput, ...]:
        spec = self._specs.get(method)
        if spec is None:
            raise BridgeContractError(method, "input", "unknown method")
        try:
            invocation = BridgeInvocation(method=method, args=tuple(args))
            if len(invocation.args) != len(spec.arguments):
                raise ValueError("argument count mismatch")
            checked = tuple(
                adapter.validate_python(value, strict=True)
                for adapter, value in zip(spec.arguments, invocation.args, strict=True)
            )
            if method in {"sync_push", "sync_pull"} or (
                method == "get_remote_orphans" and checked[0] is True
            ):
                approval = checked[1]
                if not isinstance(approval, str) or not approval.strip():
                    raise ValueError("confirmed sync scope required")
        except ValueError as error:
            raise BridgeContractError(method, "input", str(error)) from error
        return cast(tuple[BridgeInput, ...], checked)

    def validate_output(self, method: str, value: JsonValue) -> JsonValue:
        spec = self._specs.get(method)
        if spec is None:
            raise BridgeContractError(method, "output", "unknown method")
        try:
            validated = spec.result.validate_python(value, strict=True)
        except ValueError as error:
            raise BridgeContractError(method, "output", str(error)) from error
        if isinstance(validated, BaseModel):
            return cast(
                JsonValue,
                validated.model_dump(
                    mode="json",
                    exclude_none=method not in PLUGIN_BRIDGE_SPECS,
                    by_alias=True,
                ),
            )
        return cast(JsonValue, validated)

    @property
    def methods(self) -> tuple[str, ...]:
        return tuple(sorted(self._specs))

    def method_spec(self, method: str) -> MethodSpec:
        return self._specs[method]


def _spec(
    result: BridgeAdapter,
    failure: JsonValue | None = None,
    *arguments: BridgeAdapter,
) -> MethodSpec:
    return MethodSpec(result, failure, tuple(arguments))


def _build_specs(settings_surface: bool = False) -> dict[str, MethodSpec]:
    """Build the stable primitive/result validation table."""
    main_lists = {
        "search_memes",
        "get_tags",
        "get_meme_tags",
        "get_collections",
        "get_child_collections",
        "search_collections",
        "get_collection_members",
    }
    main_bools = {
        "toggle_favorite",
        "is_favorite",
        "rename_meme",
        "set_meme_tags",
        "delete_meme",
        "delete_collection_memes",
        "add_to_collection",
        "add_to_existing_collection",
        "set_collection_members",
        "reorder_memes",
        "reorder_collections",
        "reorder_collection_members",
        "delete_collection",
        "delete_collection_tree",
        "rename_collection",
        "record_meme_use",
        "remove_from_recent",
        "clear_recent",
        "remove_from_collection",
        "rescan_cache",
        "start_download",
        "run_downloaded_installer",
        "import_memes",
        "start_window_drag",
        "start_native_drag",
    }
    main_strings = {"sync_test"}
    settings_strings = {"get_current_version", "sync_test"}
    settings_objects = {
        "backup_get_info",
        "backup_delete",
        "backup_pick_dir",
        "backup_create",
        "backup_pick_zip",
        "backup_restore",
        "backup_restore_listed",
        "backup_progress",
    }
    specs: dict[str, MethodSpec] = {}
    integer = TypeAdapter(int)
    string = TypeAdapter(str)
    boolean = TypeAdapter(bool)
    integer_list = TypeAdapter(list[int])
    string_list_or_none: TypeAdapter[list[str] | None] = TypeAdapter(list[str] | None)
    integer_or_none: TypeAdapter[int | None] = TypeAdapter(int | None)
    boolean_or_none: TypeAdapter[bool | None] = TypeAdapter(bool | None)
    string_or_none: TypeAdapter[str | None] = TypeAdapter(str | None)
    settings_patch = TypeAdapter(SettingsPatch)
    gallery_options: TypeAdapter[JsonObject | None] = TypeAdapter(JsonObject | None)
    empty: tuple[BridgeAdapter, ...] = ()
    argument_map: dict[str, tuple[BridgeAdapter, ...]] = {
        "search_memes": (
            string,
            string_list_or_none,
            integer_or_none,
            integer,
            integer,
            gallery_options,
        ),
        "count_memes": (string, string_list_or_none, integer_or_none, gallery_options),
        "get_meme_tags": (integer,),
        "set_meme_tags": (integer, string_list_or_none),
        "get_meme_path": (integer,),
        "get_meme_paths": (integer_list,),
        "start_native_drag": (integer,),
        "copy_meme": (integer,),
        "toggle_favorite": (integer,),
        "is_favorite": (integer,),
        "rename_meme": (
            integer,
            string,
        ),
        "delete_meme": (integer,),
        "delete_memes": (integer_list,),
        "delete_memes_confirmed": (integer_list, TypeAdapter(list[str])),
        "delete_collection_memes": (integer, integer_list),
        "get_meme_collection_paths": (integer_list,),
        "get_child_collections": (integer,),
        "search_collections": (string,),
        "get_collection_members": (integer,),
        "add_to_collection": (
            integer,
            string,
        ),
        "add_to_existing_collection": (
            integer,
            integer,
        ),
        "set_collection_members": (
            integer,
            integer_list,
        ),
        "set_collection_members_new": (
            string,
            integer_list,
        ),
        "reorder_memes": (integer_list,),
        "reorder_collections": (integer_list,),
        "reorder_collection_members": (
            integer,
            integer_list,
        ),
        "delete_collection": (integer,),
        "delete_collection_tree": (integer, string),
        "rename_collection": (
            integer,
            string,
        ),
        "create_subcollection": (
            string,
            integer,
        ),
        "record_meme_use": (integer,),
        "remove_from_recent": (integer,),
        "remove_from_collection": (
            integer,
            integer,
        ),
        "log": (
            string,
            string,
        ),
        "check_update": (
            boolean,
            boolean,
        ),
        "start_download": (string,),
        "download_update": (string,),
        "download_original_image": (string,),
        "import_folder": (boolean,),
        "set_modal_open": (boolean,),
        "save_settings": (settings_patch,),
        "move_window": (
            integer,
            integer,
        ),
        "start_window_drag": (
            integer,
            integer,
            integer,
        ),
        "resize_main_window": (integer, integer),
        "start_window_resize": (integer, integer, integer),
        "apply_storage_dir": (
            string,
            boolean,
        ),
        "sync_preview": (string, boolean_or_none, string_or_none),
        "sync_push": (boolean_or_none, string_or_none, string_or_none),
        "sync_pull": (boolean_or_none, string_or_none, string_or_none),
        "get_remote_orphans": (boolean, string_or_none, string_or_none),
        "check_sync_status": (string_or_none,),
        "delete_all_cloud": (string_or_none,),
        "sync_test": (string_or_none,),
        "backup_delete": (string,),
        "backup_restore": (string,),
        "backup_restore_listed": (string,),
    }
    for name in main_lists:
        specs[name] = _spec(_JSON_LIST, [], *argument_map.get(name, empty))
    for name in main_bools:
        specs[name] = _spec(_BOOL, False, *argument_map.get(name, empty))
    for name in main_strings | settings_strings:
        specs[name] = _spec(_STRING, "", *argument_map.get(name, empty))
    for name in {
        "count_memes",
        "get_meme_path",
        "get_meme_paths",
        "get_init_data",
        "copy_meme",
        "delete_memes",
        "delete_memes_confirmed",
        "set_collection_members_new",
        "create_subcollection",
        "check_update",
        "get_download_progress",
        "download_update",
        "download_original_image",
        "get_sync_progress",
        "sync_push",
        "sync_pull",
        "run_auto_sync",
        "import_folder",
        "import_from_clipboard",
        "open_settings",
        "get_settings",
        "reset_settings",
        "hide_window",
        "set_modal_open",
    }:
        specs[name] = _spec(_JSON_VALUE, None, *argument_map.get(name, empty))
    for name in {
        "get_settings",
        "refresh_memes",
        "refresh_tags",
        "refresh_collections",
        "reset_settings",
        "export_logs",
        "get_storage_info",
        "pick_storage_dir",
        "apply_storage_dir",
        "import_memes",
        "check_update",
        "get_download_progress",
        "download_update",
        "get_sync_progress",
        "sync_push",
        "sync_pull",
        "sync_preview",
        "delete_all_local",
        "delete_all_cloud",
        "get_remote_orphans",
        "check_sync_status",
    }:
        specs[name] = _spec(_JSON_OBJECT, {"ok": False}, *argument_map.get(name, empty))
    for name in settings_objects:
        specs[name] = _spec(_JSON_OBJECT, {"ok": False}, *argument_map.get(name, empty))
    if not settings_surface:
        specs["get_meme_info"] = _spec(TypeAdapter(MemeInfo), None, integer)
        specs["save_meme_info"] = _spec(
            _BOOL, False, integer, string, string, string, TypeAdapter(list[str])
        )
        specs["batch_add_to_collection"] = _spec(_INT, 0, integer_list, integer)
        specs["batch_move_to_collection"] = _spec(
            _INT, 0, integer_list, integer, integer
        )
        specs["collection_add_progress"] = _spec(_JSON_OBJECT, {})
        specs["save_gallery_sort"] = _spec(_BOOL, False, _JSON_OBJECT)
        specs["animation_index_status"] = _spec(_JSON_OBJECT, {}, boolean)
        for name in {
            "open_project_page",
            "minimize_window",
            "resize_main_window",
            "start_window_resize",
        }:
            specs[name] = _spec(_BOOL, False, *argument_map.get(name, empty))
        specs["preview_collection_delete"] = _spec(
            TypeAdapter(CollectionDeletePreviewResult), None, integer, string
        )
        specs["confirm_collection_delete"] = _spec(
            TypeAdapter(CollectionDeleteResult),
            None,
            integer,
            string,
            string,
            boolean,
        )
    for name in {
        "move_window",
    }:
        specs[name] = _spec(_NONE, None, *argument_map.get(name, empty))
    if settings_surface:
        specs["close_settings"] = _spec(_NONE)
    specs["save_settings"] = _spec(_BOOL, False, *argument_map["save_settings"])
    specs["get_tags"] = _spec(_JSON_LIST, [], *argument_map.get("get_tags", empty))
    specs["get_collections"] = _spec(
        _JSON_LIST, [], *argument_map.get("get_collections", empty)
    )
    specs["clear_recent"] = _spec(
        _BOOL, False, *argument_map.get("clear_recent", empty)
    )
    specs["rescan_cache"] = _spec(
        _BOOL, False, *argument_map.get("rescan_cache", empty)
    )
    specs["log"] = _spec(_NONE, None, *argument_map["log"])
    specs["search_memes"] = _spec(
        TypeAdapter(MemeList), None, *argument_map["search_memes"]
    )
    specs["get_tags"] = _spec(
        TypeAdapter(StringList), None, *argument_map.get("get_tags", empty)
    )
    specs["get_meme_tags"] = _spec(
        TypeAdapter(StringList), None, *argument_map["get_meme_tags"]
    )
    specs["get_meme_collection_paths"] = _spec(
        TypeAdapter(StringList), None, *argument_map["get_meme_collection_paths"]
    )
    specs["get_collections"] = _spec(
        TypeAdapter(CollectionList), None, *argument_map.get("get_collections", empty)
    )
    specs["get_child_collections"] = _spec(
        TypeAdapter(ChildCollectionList), None, *argument_map["get_child_collections"]
    )
    specs["search_collections"] = _spec(
        TypeAdapter(SearchCollectionList), None, *argument_map["search_collections"]
    )
    specs["get_collection_members"] = _spec(
        TypeAdapter(CollectionMemberList),
        None,
        *argument_map["get_collection_members"],
    )
    specs["get_init_data"] = _spec(
        TypeAdapter(BridgeInitData), None, *argument_map.get("get_init_data", empty)
    )
    specs["get_meme_paths"] = _spec(
        TypeAdapter(MemePaths), None, *argument_map["get_meme_paths"]
    )
    specs["copy_meme"] = _spec(
        TypeAdapter(CopyResult), None, *argument_map["copy_meme"]
    )
    specs["count_memes"] = _spec(_INT, 0, *argument_map.get("count_memes", empty))
    specs["get_meme_path"] = _spec(
        _STRING, "", *argument_map.get("get_meme_path", empty)
    )
    specs["open_settings"] = _spec(
        _BOOL, False, *argument_map.get("open_settings", empty)
    )
    for name in {
        "start_download",
        "run_downloaded_installer",
    }:
        specs[name] = _spec(_BOOL, False, *argument_map.get(name, empty))
    for name in {"refresh_memes", "refresh_tags", "refresh_collections"}:
        specs[name] = _spec(_NONE, None, *argument_map.get(name, empty))
    specs.update(PLUGIN_BRIDGE_SPECS)
    return specs


PLUGIN_BRIDGE_SPECS = {
    "plugin_list": _spec(TypeAdapter(PluginListResponse)),
    "plugin_invoke": _spec(
        TypeAdapter(PluginInvokeResponse), None, _STRING, _STRING, _JSON_OBJECT
    ),
    "plugin_task_start": _spec(
        TypeAdapter(PluginTaskResponse), None, _STRING, _STRING, _JSON_OBJECT
    ),
    "plugin_task_get": _spec(TypeAdapter(PluginTaskResponse), None, _STRING),
    "plugin_task_cancel": _spec(TypeAdapter(PluginTaskResponse), None, _STRING),
    "plugin_config_get": _spec(TypeAdapter(PluginConfigGetResponse), None, _STRING),
    "plugin_config_patch": _spec(
        TypeAdapter(PluginConfigPatchResponse), None, _STRING, _JSON_OBJECT
    ),
}


MAIN_BRIDGE_CONTRACT = BridgeContract(_build_specs())
SETTINGS_BRIDGE_CONTRACT = BridgeContract(_build_specs(True))
BRIDGE_CONTRACT = MAIN_BRIDGE_CONTRACT
BRIDGE_SCHEMA_MODELS = (
    PluginListResponse,
    PluginInvokeResponse,
    PluginTaskResponse,
    PluginConfigGetResponse,
    PluginConfigPatchResponse,
    BridgeError,
    BridgeInvocation,
    BridgeEnvelope,
    JsonValueModel,
    JsonObjectModel,
    JsonListModel,
    JsonBoolModel,
    JsonStringModel,
    Meme,
    MemeInfo,
    Collection,
    Tag,
    Page,
    CopyResult,
    CollectionDeletePreviewResult,
    CollectionDeleteResult,
    ImportResult,
    SettingsData,
    SettingsPatch,
    ChildCollection,
    SearchCollection,
    BridgeInitData,
    MemeList,
    StringList,
    CollectionList,
    ChildCollectionList,
    SearchCollectionList,
    MemePaths,
    CollectionMember,
    CollectionMemberList,
)
