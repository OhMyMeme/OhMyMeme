from copy import deepcopy
from dataclasses import asdict

from ohmymeme.domain.extension_points import POINTS


# 公布宿主支持的点及其版本，不将内部类型集合泄露给协议。
def point_specs():
    return [
        {key: value for key, value in asdict(spec).items() if key != "kinds"}
        for spec in POINTS.values()
    ]


# 只将合格的稳定贡献交给渲染器；保留非稳定声明的诊断。
def project_points(descriptor, can_use):
    points, diagnostics = [], []
    actions = {action["id"]: action for action in descriptor.get("actions", [])}
    for contribution in descriptor.get("contributes", []):
        name = contribution.get("point")
        spec = POINTS.get(name)
        identifier = contribution.get("id")
        if spec is None:
            diagnostics.append(
                {"id": identifier, "point": name, "reason": "unknown_point"}
            )
            continue
        kind = "view" if "view" in contribution else "action"
        if kind not in spec.kinds or (
            kind == "action" and contribution.get("action") not in actions
        ):
            diagnostics.append(
                {"id": identifier, "point": name, "reason": "invalid_contribution"}
            )
            continue
        if spec.status != "stable":
            diagnostics.append(
                {"id": identifier, "point": name, "reason": "proposed_point"}
            )
            continue
        if can_use is not True:
            continue
        row = deepcopy(contribution)
        row.pop("commands", None)
        row["renderer"] = spec.ui_renderer
        if kind == "action":
            row["execution"] = actions[row["action"]]["execution"]
        points.append(row)
    points.sort(key=lambda row: (row.get("order", 0), row["id"]))
    return {"points": points, "diagnostics": diagnostics}
