def export_logs(picker, snapshot):
    """将当前日志快照导出到原生选择的位置。"""
    result = picker()
    if result is None:
        return {"ok": False, "error": "dialog failed"}
    if not result:
        return {"ok": False, "error": "cancelled"}
    destination = result[0] if isinstance(result, (tuple, list)) else result
    if not destination.lower().endswith(".txt"):
        destination += ".txt"
    lines = snapshot()
    if not lines:
        return {"ok": False, "error": "no logs"}
    try:
        with open(destination, "w", encoding="utf-8") as output:
            output.write("\n".join(lines) + "\n")
    except OSError as error:
        return {"ok": False, "error": str(error)}
    return {"ok": True, "path": destination, "count": len(lines)}
