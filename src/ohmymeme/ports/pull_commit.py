from typing import Protocol


class PullCommitError(RuntimeError):
    def __init__(self, message, *, committed_files=None, skipped=()):
        # 索引发布失败时仍能报告已持久化的文件与元数据。
        super().__init__(message)
        self.committed_files = committed_files
        self.skipped = skipped


class PullRemovalChanged(PullCommitError):
    def __init__(self, reason="本地待删除文件已变化", *, cleanup_pending=False):
        # 同步范围变化需要用户重新确认。
        message = (
            "本地待删除文件已变化，已保留备份和恢复记录，请重启应用后重新预览"
            if cleanup_pending
            else reason + "，请重新预览"
        )
        super().__init__(message)
        self.cleanup_pending = cleanup_pending


class PullCommitPort(Protocol):
    def assert_ready(self): ...

    def replacement_plan(self, projection): ...

    def removal_plan(self, database, entries): ...

    def commit(
        self,
        projection,
        download,
        cancelled=None,
        *,
        replacements=None,
        staged=None,
        before_write=None,
    ): ...

    def remove_local(self, database, filename, *, expected): ...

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
    if matcher is None:
        return False
    if any("original_name" in entry for entry in record.get("entries", [])):
        return matcher(record["metadata"], require_spelling=True)
    return matcher(record["metadata"])
