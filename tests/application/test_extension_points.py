from ohmymeme.application.plugin.points import point_specs, project_points


# 合成声明验证稳定投影、排序与非稳定点诊断。
def test_project_points_filters_and_sorts():
    descriptor = {
        "actions": [{"id": "run", "execution": "request"}],
        "contributes": [
            {"id": "b", "point": "main.toolbar", "label": "B", "action": "run"},
            {"id": "a", "point": "main.toolbar", "label": "A", "action": "run"},
            {"id": "p", "point": "status.item", "label": "P", "action": "run"},
            {"id": "u", "point": "future.item", "label": "U", "action": "run"},
            {"id": "bad", "point": "main.toolbar", "label": "X", "action": "missing"},
        ],
    }
    result = project_points(descriptor, True)
    assert [row["id"] for row in result["points"]] == ["a", "b"]
    assert [row["reason"] for row in result["diagnostics"]] == [
        "proposed_point",
        "unknown_point",
        "invalid_contribution",
    ]
    assert project_points(descriptor, False)["points"] == []
    assert len(point_specs()) == 8


def test_search_provider_projection_uses_task_action_renderer():
    row = {
        "id": "search", "point": "main.search_provider", "label": "Search",
        "action": "retrieve",
    }
    descriptor = {
        "actions": [{"id": "retrieve", "execution": "task"}],
        "contributes": [row],
    }
    assert project_points(descriptor, True)["points"] == [
        {**row, "renderer": "search_provider", "execution": "task"}
    ]
    assert project_points(descriptor, False)["points"] == []
    assert next(spec for spec in point_specs() if spec["name"] == row["point"]) == {
        "name": "main.search_provider", "schema_version": 1, "host_handler": "action",
        "ui_renderer": "search_provider", "since": "3.2", "status": "stable",
        "deprecated": False,
    }
