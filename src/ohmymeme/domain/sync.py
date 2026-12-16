from enum import StrEnum


class TaskKind(StrEnum):
    SYNC_PUSH = "sync.push"
    SYNC_PULL = "sync.pull"
    SYNC_CLEANUP = "sync.cleanup"
    SYNC_DELETE_ALL = "sync.delete_all"
    SYNC_UPLOAD_INDEX = "sync.upload_index"
    UPDATE_CHECK = "update.check"
    UPDATE_DOWNLOAD = "update.download"
    CACHE_RESCAN = "cache.rescan"
    BACKUP_CREATE = "backup.create"
    BACKUP_RESTORE = "backup.restore"
    ANIMATION_INDEX = "library.animation_index"


class TaskState(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
