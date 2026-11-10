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
    assert len(point_specs()) == 7
