"""Public extension HTTP request and response projections."""

from typing import Annotated, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field, RootModel

from .bridge import JsonValue


class HttpModel(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(strict=True, extra="allow")


class ExtensionDependency(HttpModel):
    id: str
    version: str
    actual_version: str | None
    reason: str


class PointView(HttpModel):
    kind: Literal["iframe"]
    entry: str
    assets_root: str


class ProjectedPoint(HttpModel):
    id: str
    point: str
    renderer: str
    label: str
    view: PointView | None = None
    actions: list[str] | None = None
    action: str | None = None
    execution: str | None = None


class PointDiagnostic(HttpModel):
    id: str | None
    point: str | None
    reason: str


class PointProjection(HttpModel):
    points: list[ProjectedPoint]
    diagnostics: list[PointDiagnostic]


class PluginProjection(HttpModel):
    id: str
    can_use: bool
    schema_version: int | None = None
    generation: int | str | None = None
    reason: str | None = None
    configured_enabled: bool | None = None
    effective_enabled: bool | None = None
    pending_restart: bool | None = None
    available: bool | None = None
    environment_compatible: bool | None = None
    runtime_health: str | None = None
    label: str | None = None
    version: str | None = None
    active: str | None = None
    extension_dependencies: list[ExtensionDependency] | None = None
    point_projection: PointProjection | None = None
    descriptor: dict[str, JsonValue] | None = None
    source: dict[str, JsonValue] | None = None


class SyncPolicy(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(strict=True, extra="forbid")
    sync_threads: int = Field(ge=1, le=8)
    sync_auto_fetch_index: bool
    sync_auto_sync: bool
    sync_auto_remove_local: bool
    sync_delete_remote: bool
    sync_remove_local: bool


class ConnectionCandidate(HttpModel):
    policy: SyncPolicy
    generation: int
    plugin_id: str
    service_id: str
    label: str
    can_use: bool
    reason: str


class TaskProjection(HttpModel):
    task_id: str
    state: str
    generation: int | str | None = None
    plugin_id: str | None = None
    action_id: str | None = None
    cancellable: bool | None = None
    cancel_requested: bool | None = None
    error: JsonValue = None


class HttpCatalog(HttpModel):
    api_version: Literal[3]
    plugins: list[PluginProjection]


class HttpSuccess(HttpModel):
    ok: Literal[True]


class HttpConnections(HttpSuccess):
    connections: list[ConnectionCandidate]


class HttpSyncPolicy(HttpSuccess):
    policy: SyncPolicy


class HttpInstall(HttpSuccess):
    plugin: str
    version: str


class HttpPlugin(HttpSuccess):
    plugin: PluginProjection


class InstalledPlugin(HttpModel):
    id: str
    active: str | None = None
    upgrade_required: bool | None = None


class HttpActivation(HttpSuccess):
    plugin: InstalledPlugin


class HttpTask(HttpSuccess):
    task: TaskProjection


class TaskLogEntry(HttpModel):
    task_id: str | None
    level: Literal["debug", "info", "warning", "error"]
    message: str


class TaskLogsProjection(HttpModel):
    entries: list[TaskLogEntry]
    bytes: int
    dropped: int


class HttpTaskLogs(HttpSuccess):
    logs: TaskLogsProjection


class HttpInvoke(HttpSuccess):
    result: JsonValue


class HttpSettings(HttpSuccess):
    settings_schema: dict[str, JsonValue] = Field(alias="schema")
    values: dict[str, JsonValue]
    migration_required: list[str]


class HttpSettingsSaved(HttpSuccess):
    values: dict[str, JsonValue]


class HttpGithubAsset(HttpModel):
    name: str
    size: int


class HttpGithubInspect(HttpSuccess):
    repo: str
    plugin_id: str
    assets: list[HttpGithubAsset]
    ref: str | None = None


class GithubCandidate(HttpGithubAsset):
    plugin_id: str
    label: str | None
    version: str
    target_tag: str
    preview: str


class HttpGithubDiscovery(HttpSuccess):
    ref: str
    candidates: list[GithubCandidate]


class RepositoryProjection(HttpModel):
    id: str
    url: str
    name: str
    builtin: bool


class RepositoryAsset(HttpModel):
    tag: str
    ref: str
    name: str


class RepositoryReleaseAsset(RepositoryAsset):
    size: int
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class RepositoryPlugin(HttpModel):
    id: str
    name: str
    description: str
    version: str
    engine: str
    compatible: bool
    reason: str
    asset: RepositoryAsset | None


class HttpRepositories(HttpModel):
    repositories: list[RepositoryProjection]


class HttpRepository(HttpModel):
    repository: RepositoryProjection


class RepositoryCache(BaseModel):
    state: Literal["fresh", "stale"]
    fetched_at: int
    reason: Literal["github_request_failed", "github_rate_limited"] | None = None
    retry_at: int | None = None


class HttpRepositoryDiscovery(HttpRepository):
    plugins: list[RepositoryPlugin]
    cache: RepositoryCache | None = None


class HttpRepositoryPreview(HttpRepositoryDiscovery):
    preview: str


class HttpRepositoryInspect(HttpRepository):
    plugin: RepositoryPlugin
    asset: RepositoryReleaseAsset
    preview: str
    requires_source_confirmation: bool


class JsonBody(RootModel[dict[str, JsonValue]]):
    pass


class BinaryBody:
    pass


class EmptyBody(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(strict=True, extra="forbid")


class RepositoryPreviewBody(EmptyBody):
    url: str = Field(min_length=1, max_length=240)


class RepositorySaveBody(RepositoryPreviewBody):
    preview: str = Field(pattern=r"^[a-f0-9]{64}$")
    repository_id: str | None = Field(
        default=None, pattern=r"^(official|[a-f0-9]{32})$"
    )


class RepositorySelectBody(EmptyBody):
    repository_id: str = Field(pattern=r"^(official|[a-f0-9]{32})$")


class RepositoryDiscoverBody(RepositorySelectBody):
    force: bool = False


class RepositoryInspectBody(RepositorySelectBody):
    plugin_id: str = Field(min_length=1, max_length=128)
    version: str = Field(min_length=1, max_length=64)


class RepositoryInstallBody(RepositoryInspectBody):
    preview: str = Field(pattern=r"^[a-f0-9]{64}$")
    confirm_source: bool = False


class SyncPolicyBody(EmptyBody):
    plugin_id: str = Field(min_length=1, max_length=128)
    service_id: str = Field(min_length=1, max_length=128)
    expected_generation: int = Field(ge=0)
    policy: SyncPolicy


class GithubTokenBody(EmptyBody):
    operation: Literal["set", "clear"]
    token: str | None = Field(default=None, min_length=1, max_length=512, repr=False)


class GithubTokenStatus(EmptyBody):
    ok: Literal[True]
    configured: bool


class GithubInspectBody(HttpModel):
    plugin_id: str
    repo: str | None = None
    ref: str | None = None


class GithubInstallBody(GithubInspectBody):
    asset_name: str
    preview: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


class ActivateBody(HttpModel):
    revision: str


class EnabledBody(HttpModel):
    enabled: bool


class SearchResultsBody(EmptyBody):
    ids: list[Annotated[int, Field(gt=0, le=2**53 - 1)]] = Field(max_length=100)


class SearchResultItem(EmptyBody):
    id: int = Field(gt=0, le=2**53 - 1)
    name: str
    filename: str


class HttpSearchResults(EmptyBody):
    ok: Literal[True]
    items: list[SearchResultItem] = Field(max_length=100)


class InvokeBody(HttpModel):
    action: str
    arguments: dict[str, JsonValue] = Field(default_factory=dict)
    expected_generation: int | None = Field(default=None, ge=0)


# 路由通过函数名绑定该表；路径仅存在于路由装饰器，不复制第二份。
HTTP_CONTRACTS: dict[
    str, tuple[type[BaseModel] | type[BinaryBody] | None, type[BaseModel] | None]
] = {
    "extensions": (None, HttpCatalog),
    "search_results": (SearchResultsBody, HttpSearchResults),
    "connections": (None, HttpConnections),
    "save_sync_policy": (SyncPolicyBody, HttpSyncPolicy),
    "migrate_connection": (EmptyBody, HttpSuccess),
    "install": (BinaryBody, HttpInstall),
    "github_token_status": (None, GithubTokenStatus),
    "update_github_token": (GithubTokenBody, GithubTokenStatus),
    "discover_github": (EmptyBody, HttpGithubDiscovery),
    "inspect_github": (GithubInspectBody, HttpGithubInspect),
    "install_github": (GithubInstallBody, HttpInstall),
    "repositories": (None, HttpRepositories),
    "preview_repository": (RepositoryPreviewBody, HttpRepositoryPreview),
    "save_repository": (RepositorySaveBody, HttpRepository),
    "remove_repository": (RepositorySelectBody, HttpSuccess),
    "discover_repository": (RepositoryDiscoverBody, HttpRepositoryDiscovery),
    "inspect_repository": (RepositoryInspectBody, HttpRepositoryInspect),
    "install_repository": (RepositoryInstallBody, HttpInstall),
    "uninstall": (EmptyBody, HttpSuccess),
    "activate": (ActivateBody, HttpActivation),
    "enabled": (EnabledBody, HttpPlugin),
    "invoke": (InvokeBody, HttpInvoke),
    "task": (None, HttpTask),
    "task_logs": (None, HttpTaskLogs),
    "cancel": (EmptyBody, HttpTask),
    "settings": (None, HttpSettings),
    "save_settings": (JsonBody, HttpSettingsSaved),
    "asset": (None, None),
}
