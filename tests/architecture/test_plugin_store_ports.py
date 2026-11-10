import ast
import inspect
from pathlib import Path

from ohmymeme.adapters.plugins.package_store import PackageStore
from ohmymeme.adapters.plugins.path_grants import PathGrantStore
from ohmymeme.adapters.plugins.permissions import PermissionStore
from ohmymeme.adapters.plugins.settings_store import PluginSettingsStore
from ohmymeme.adapters.plugins.storage import StorageService
from ohmymeme.ports.plugin_stores import (
    PluginPackagesPort,
    PluginPathGrantsPort,
    PluginPermissionsPort,
    PluginSettingsPort,
    PluginStorageFactory,
    PluginStoragePort,
)


def test_adapters_offer_the_declared_port_parameters():
    # 核对真实适配器的方法和参数，而不仅检查协议名称存在。
    pairs = (
        (PluginPackagesPort, PackageStore),
        (PluginSettingsPort, PluginSettingsStore),
        (PluginPermissionsPort, PermissionStore),
        (PluginPathGrantsPort, PathGrantStore),
        (PluginStoragePort, StorageService),
    )
    for port, implementation in pairs:
        for name, method in vars(port).items():
            if name.startswith("_") or not inspect.isfunction(method):
                continue
            expected = inspect.signature(method).parameters
            actual = inspect.signature(getattr(implementation, name)).parameters
            assert [(key, value.kind) for key, value in expected.items()] == [
                (key, value.kind) for key, value in actual.items()
            ]
    expected = inspect.signature(PluginStorageFactory.__call__).parameters
    actual = inspect.signature(StorageService.__init__).parameters
    assert list(expected) == list(actual)


def test_host_and_services_consume_named_ports():
    # 并行迁移可能增加其他参数，只检查本切片必需注入的注解。
    root = Path(__file__).resolve().parents[2] / "src/ohmymeme"
    cases = (
        (
            "application/plugin/host.py",
            "ExtensionHost",
            {
                "packages": "PluginPackagesPort",
                "settings": "PluginSettingsPort",
                "permissions": "PluginPermissionsPort",
                "storage_factory": "PluginStorageFactory",
            },
        ),
        (
            "application/plugin/services/host.py",
            "HostServices",
            {
                "settings_store": "PluginSettingsPort",
                "storage_factory": "PluginStorageFactory",
                "service_files": "PluginFilesPort",
            },
        ),
    )
    for filename, name, expected in cases:
        tree = ast.parse((root / filename).read_text(encoding="utf-8"))
        cls = next(
            node
            for node in tree.body
            if isinstance(node, ast.ClassDef) and node.name == name
        )
        init = next(
            node
            for node in cls.body
            if isinstance(node, ast.FunctionDef) and node.name == "__init__"
        )
        args = init.args.args + init.args.kwonlyargs
        annotations = {
            arg.arg: ast.unparse(arg.annotation) for arg in args if arg.annotation
        }
        assert all(annotations.get(key) == value for key, value in expected.items())
        bind = next(
            node
            for node in cls.body
            if isinstance(node, ast.FunctionDef) and node.name == "bind_path_grants"
        )
        store = next(arg for arg in bind.args.args if arg.arg == "store")
        assert store.annotation is not None
        assert ast.unparse(store.annotation) == "PluginPathGrantsPort"
