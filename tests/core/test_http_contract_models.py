import pytest
from pydantic import ValidationError

from ohmymeme.presentation.contracts.bridge import SettingsData, SettingsPatch
from ohmymeme.presentation.contracts.http import (
    HttpCatalog,
    HttpConnections,
    HttpSettings,
    HttpTask,
    InvokeBody,
)


def test_catalog_preserves_unknown_plugin_fields_but_checks_known_fields():
    data = {
        "api_version": 3,
        "plugins": [
            {"id": "arbitrary.thirdparty", "can_use": True, "future_field": {"v": 1}}
        ],
    }
    assert HttpCatalog.model_validate(data).model_dump(exclude_unset=True) == data
    with pytest.raises(ValidationError):
        HttpCatalog.model_validate(
            {"api_version": 3, "plugins": [{"id": "x", "can_use": "yes"}]}
        )


def test_extension_dependency_projection_validates_known_fields():
    dependency = {
        "id": "other.plugin",
        "version": ">=1",
        "actual_version": None,
        "reason": "plugin_missing",
    }
    data = {
        "api_version": 3,
        "plugins": [
            {
                "id": "arbitrary.plugin",
                "can_use": False,
                "extension_dependencies": [dependency],
            }
        ],
    }
    assert HttpCatalog.model_validate(data).model_dump(exclude_unset=True) == data
    with pytest.raises(ValidationError):
        HttpCatalog.model_validate(
            {
                "api_version": 3,
                "plugins": [
                    {
                        "id": "x",
                        "can_use": False,
                        "extension_dependencies": [
                            {**dependency, "actual_version": 17}
                        ],
                    }
                ],
            }
        )


def test_point_projection_is_typed_and_preserves_unknown_details():
    point = {
        "id": "x",
        "point": "import.dialog",
        "renderer": "imports",
        "label": "Import",
        "view": {"kind": "iframe", "entry": "ui/a.html", "assets_root": "ui"},
        "actions": ["go"],
        "custom": {"x": True},
    }
    data = {
        "api_version": 3,
        "plugins": [
            {
                "id": "unknown.plugin",
                "can_use": True,
                "point_projection": {"points": [point], "diagnostics": []},
            }
        ],
    }
    assert HttpCatalog.model_validate(data).model_dump(exclude_unset=True) == data
    with pytest.raises(ValidationError):
        HttpCatalog.model_validate(
            {
                "api_version": 3,
                "plugins": [
                    {
                        "id": "x",
                        "can_use": True,
                        "point_projection": {
                            "points": [{**point, "renderer": False}],
                            "diagnostics": [],
                        },
                    }
                ],
            }
        )


def test_connections_and_tasks_reject_malformed_known_values():
    with pytest.raises(ValidationError):
        HttpConnections.model_validate(
            {"ok": True, "connections": [], "selected": {"plugin_id": "x"}}
        )
    with pytest.raises(ValidationError):
        HttpTask.model_validate(
            {"ok": True, "task": {"task_id": 2, "state": "running"}}
        )
    with pytest.raises(ValidationError):
        InvokeBody.model_validate({"action": "run", "arguments": []})


def test_experimental_commands_is_a_strict_boolean_setting():
    assert SettingsData.model_fields["experimental_commands"].annotation is bool
    assert (
        SettingsPatch.model_validate(
            {"experimental_commands": False}
        ).experimental_commands
        is False
    )
    with pytest.raises(ValidationError):
        SettingsPatch.model_validate({"experimental_commands": "true"})


def test_path_migration_required_is_a_list_of_field_paths():
    result = {
        "ok": True,
        "schema": {},
        "values": {"path": ""},
        "migration_required": ["profile.path"],
    }
    assert (
        HttpSettings.model_validate(result).model_dump(
            by_alias=True, exclude_unset=True
        )
        == result
    )
    with pytest.raises(ValidationError):
        HttpSettings.model_validate({**result, "migration_required": [3]})
