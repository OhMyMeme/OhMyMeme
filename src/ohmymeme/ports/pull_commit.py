from typing import Protocol


class PullCommitError(RuntimeError):
    pass


class PullCommitPort(Protocol):
    def commit(self, projection, download, cancelled=None): ...

    def remove_local(self, database, filename): ...

    def recover(self): ...


def metadata_matches(database, record):
    # 删除按原记录 ID 判断，普通提交按完整元数据判断。
    if record.get("operation") == "remove":
        row = database.get_by_filename(record["filename"])
        if row is None:
            return True
        if row["id"] != record["id"]:
            raise PullCommitError("remove_identity_conflict")
        return False
    if record.get("version") != 2 or not isinstance(record.get("metadata"), dict):
        return False
    matcher = getattr(database, "pull_metadata_matches", None)
    return matcher is not None and matcher(record["metadata"])
