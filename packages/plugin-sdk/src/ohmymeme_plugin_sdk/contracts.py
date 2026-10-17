from dataclasses import dataclass


class TaskCancelled(RuntimeError):
    pass


@dataclass(frozen=True)
class ImportResult:
    imported_ids: tuple = ()
    rejected: int = 0

    # 固化导入结果，拒绝错误类型和负计数。
    def __post_init__(self):
        ids = tuple(self.imported_ids)
        if any(type(item) is not int or item <= 0 for item in ids):
            raise ValueError("imported_ids: expected positive integers")
        if type(self.rejected) is not int or self.rejected < 0:
            raise ValueError("rejected: expected non-negative integer")
        object.__setattr__(self, "imported_ids", ids)

    # 投影为独立于宿主实现的 JSON DTO。
    def as_dict(self):
        return {"imported_ids": list(self.imported_ids), "rejected": self.rejected}
