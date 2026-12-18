from dataclasses import dataclass
from types import MappingProxyType


@dataclass(frozen=True)
class PointSpec:
    name: str
    schema_version: int
    host_handler: str
    ui_renderer: str
    since: str
    status: str
    deprecated: bool
    kinds: frozenset


# 单一宿主注册表；proposed 项不得作为已实现的渲染能力公布。
POINTS = MappingProxyType(
    {
        spec.name: spec
        for spec in (
            PointSpec(
                "import.dialog",
                1,
                "view",
                "imports",
                "3.0",
                "stable",
                False,
                frozenset({"view"}),
            ),
            PointSpec(
                "settings.section",
                1,
                "view",
                "settings",
                "3.0",
                "stable",
                False,
                frozenset({"view"}),
            ),
            PointSpec(
                "menu.item",
                1,
                "view_or_action",
                "menus",
                "3.0",
                "stable",
                False,
                frozenset({"view", "action"}),
            ),
            PointSpec(
                "main.toolbar",
                1,
                "action",
                "toolbar",
                "3.0",
                "stable",
                False,
                frozenset({"action"}),
            ),
            PointSpec(
                "main.panel",
                1,
                "view",
                "panel",
                "3.0",
                "proposed",
                False,
                frozenset({"view"}),
            ),
            PointSpec(
                "main.context_menu",
                1,
                "action",
                "context_menu",
                "3.1",
                "stable",
                False,
                frozenset({"action"}),
            ),
            PointSpec(
                "main.search_provider",
                1,
                "action",
                "search_provider",
                "3.2",
                "stable",
                False,
                frozenset({"action"}),
            ),
            PointSpec(
                "status.item",
                1,
                "action",
                "status",
                "3.0",
                "proposed",
                False,
                frozenset({"action"}),
            ),
        )
    }
)
