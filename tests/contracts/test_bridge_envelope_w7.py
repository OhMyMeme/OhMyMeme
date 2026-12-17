import pytest
from pydantic import ValidationError

from ohmymeme.presentation.contracts.bridge import BridgeEnvelope
from ohmymeme.presentation.desktop.api.facade_base import FacadeBase


def test_envelope_success_and_failure_are_exclusive():
    success = FacadeBase._success(None)
    failure = FacadeBase._error("contract_violation")
    assert BridgeEnvelope.model_validate(success).root.status == "success"
    assert BridgeEnvelope.model_validate(failure).root.status == "error"
    with pytest.raises(ValidationError):
        BridgeEnvelope.model_validate({**success, "error": failure["error"]})


def test_bridge_error_does_not_expose_arguments():
    failure = FacadeBase._error("internal_error")
    assert failure["error"]["retryable"] is True
    assert failure["error"]["details"] == {}


def test_generated_types_rename_reserved_parameter():
    from pathlib import Path

    from tools.gen_bridge import _window_surface

    from ohmymeme.presentation.contracts.bridge import SETTINGS_BRIDGE_CONTRACT
    from ohmymeme.presentation.desktop.api.settings_facade import SettingsBridgeFacade

    surface = _window_surface(SettingsBridgeFacade, SETTINGS_BRIDGE_CONTRACT)
    assert surface["get_remote_orphans"]["arguments"][0]["name"] == "delete"
    generated = Path(
        "src/ohmymeme/presentation/frontend/main/shared/generated/bridge.ts"
    ).read_text(encoding="utf-8")
    assert (
        "get_remote_orphans(delete_?: boolean, approval?: string | null, "
        "target?: string | null)" in generated
    )
    assert "get_remote_orphans(delete?:" not in generated


def test_generated_window_contract_includes_real_arguments_and_results():
    import json
    from pathlib import Path

    schema = json.loads(
        Path("schemas/bridge/bridge.schema.json").read_text(encoding="utf-8")
    )
    main = schema["x-bridge-windows"]["main"]
    settings = schema["x-bridge-windows"]["settings"]
    assert [item["name"] for item in main["search_memes"]["arguments"]] == [
        "keyword",
        "tags",
        "collection_id",
        "offset",
        "limit",
        "options",
    ]
    assert main["search_memes"]["result"]["type"] == "array"
    batch_add = main["batch_add_to_collection"]
    assert [item["name"] for item in batch_add["arguments"]] == [
        "meme_ids",
        "collection_id",
    ]
    assert batch_add["result"]["type"] == "integer"
    assert "batch_add_to_collection" not in settings
    move = main["batch_move_to_collection"]
    assert [item["name"] for item in move["arguments"]] == [
        "meme_ids", "source_id", "collection_id"
    ]
    assert move["result"]["type"] == "integer"
    assert "batch_move_to_collection" not in settings
    assert settings["save_settings"]["result"]["type"] == "boolean"
    assert settings["get_remote_orphans"]["arguments"][0]["optional"] is True


def test_http_contract_tracks_routes_request_and_response():
    from tools.gen_bridge import _http_surface, _schema

    routes = _http_surface()
    invoke = routes["POST /api/extensions/<plugin_id>/invoke"]
    assert invoke["path_parameters"] == ["plugin_id"]
    assert invoke["request_body"] == "json"
    assert invoke["request"] == "InvokeBody"
    assert invoke["response"] == "HttpInvoke"
    assert routes["POST /api/extensions/install"]["request_body"] == "binary"
    assert (
        routes["GET /api/extensions/<plugin_id>/ui/<asset:path>"]["response"] == "asset"
    )
    definitions = _schema()["$defs"]
    assert {"api_version", "plugins"} <= set(definitions["HttpCatalog"]["required"])
    assert {"id", "can_use"} <= set(definitions["PluginProjection"]["required"])
    assert {"task_id", "state"} <= set(definitions["TaskProjection"]["required"])
    assert set(definitions["SyncPolicyBody"]["required"]) == {
        "plugin_id", "service_id", "expected_generation", "policy"
    }
    assert "policy" in definitions["ConnectionCandidate"]["required"]
