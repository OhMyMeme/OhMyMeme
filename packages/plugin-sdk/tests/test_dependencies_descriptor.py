import pytest

from ohmymeme_plugin_sdk import ValidationError, normalize_descriptor


# 构造仅声明依赖物化输入的最小 SDK2 描述符。
def document():
    return {
        "schema_version": 2,
        "id": "example.unknown",
        "version": "1.0.0",
        "display_name": "未知本地来源",
        "engines": {"host_api": {"min": 2, "max_exclusive": 3}},
        "runtime": {
            "entry_point": {
                "group": "ohmymeme.plugins.v2",
                "name": "example.unknown",
                "value": "example_unknown:create_plugin",
            },
            "payloads": [{"tag": "py3-none-any", "root": "payload/python"}],
        },
        "actions": [],
    }


def test_minimal_dependencies_kept_verbatim():
    value = document()
    value["runtime"]["dependencies"] = {"lock": "dependencies.lock"}
    assert normalize_descriptor(value)["runtime"]["dependencies"] == {
        "lock": "dependencies.lock"
    }


def test_dependencies_with_wheels_and_build():
    value = document()
    value["runtime"]["dependencies"] = {
        "lock": "locks/dependencies.json",
        "wheels": "wheels",
        "build": [{
            "tag": "py3-none-any",
            "script": "tools/build_wheel.py",
            "output": "example_pkg-1.0.0-py3-none-any.whl",
            "output_sha256": "a" * 64,
            "timeout_seconds": 600,
            "requires_toolchain": True,
        }],
    }
    result = normalize_descriptor(value)["runtime"]["dependencies"]
    assert result == value["runtime"]["dependencies"]


@pytest.mark.parametrize(
    "path", ["../deps.json", "/deps.json", "C:/deps.json", "a\\deps.json"]
)
def test_dependency_lock_path_escape_rejected(path, tmp_path):
    value = document()
    value["runtime"]["dependencies"] = {"lock": path}
    with pytest.raises(ValidationError, match="path"):
        normalize_descriptor(value, tmp_path)


def test_dependency_build_tag_must_match_payload_tag():
    value = document()
    value["runtime"]["dependencies"] = {
        "lock": "dependencies.lock",
        "build": [{
            "tag": "cp312-cp312-win_amd64",
            "script": "tools/build_wheel.py",
            "output": "example_pkg-1.0.0-cp312-cp312-win_amd64.whl",
            "timeout_seconds": 60,
        }],
    }
    with pytest.raises(ValidationError, match="descriptor:"):
        normalize_descriptor(value)


def test_dependency_build_tag_duplicate_rejected():
    value = document()
    build = {
        "tag": "py3-none-any",
        "script": "tools/build_wheel.py",
        "output": "example_pkg-1.0.0-py3-none-any.whl",
        "timeout_seconds": 60,
    }
    value["runtime"]["dependencies"] = {
        "lock": "dependencies.lock",
        "build": [build, dict(build)],
    }
    with pytest.raises(ValidationError, match="duplicate"):
        normalize_descriptor(value)


def test_dependency_lock_required():
    value = document()
    value["runtime"]["dependencies"] = {"wheels": "wheels"}
    with pytest.raises(ValidationError):
        normalize_descriptor(value)


@pytest.mark.parametrize("timeout", [0, 3601, 1.5, True])
def test_dependency_build_timeout_bounds(timeout):
    value = document()
    value["runtime"]["dependencies"] = {
        "lock": "dependencies.lock",
        "build": [{
            "tag": "py3-none-any",
            "script": "tools/build_wheel.py",
            "output": "example_pkg-1.0.0-py3-none-any.whl",
            "timeout_seconds": timeout,
        }],
    }
    with pytest.raises(ValidationError):
        normalize_descriptor(value)


def test_descriptor_without_dependencies_still_accepted():
    result = normalize_descriptor(document())
    assert "dependencies" not in result["runtime"]
