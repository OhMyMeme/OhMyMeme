from threading import Event
from uuid import uuid4

import pytest

from ohmymeme.application.operations.contracts import (
    OperationBusyError,
    OperationClosedError,
    OperationContextPort,
    OperationNotFoundError,
    ResourceKind,
    UnsupportedTaskKindError,
    parse_task_kind,
)
from ohmymeme.application.operations.coordinator import OperationCoordinator
from ohmymeme.domain import TaskId, TaskKind, TaskState


def _key() -> str:
    # 使用非官方插件身份生成彼此独立的任务 key。
    return f"plugin:thirdparty.example:media.import:{uuid4()}"


def _wait_cancelled(context: OperationContextPort) -> None:
    # 仅等待协调器的协作取消信号。
    context.wait_cancelled()


def test_namespace_preserves_unknown_identity_and_core_enum() -> None:
    # 命名空间不依赖固定插件清单，内建字符串仍转为枚举。
    key = _key()
    assert parse_task_kind(key) == key
    assert type(parse_task_kind(key)) is str
    assert parse_task_kind("cache.rescan") is TaskKind.CACHE_RESCAN


@pytest.mark.parametrize(
    "key",
    [
        "unsupported",
        "plugin:example:run:not-a-uuid",
        "plugin::run:00000000-0000-0000-0000-000000000000",
        "plugin:../example:run:00000000-0000-0000-0000-000000000000",
        "plugin:example::00000000-0000-0000-0000-000000000000",
        "plugin:example:run:00000000-0000-0000-0000-000000000000:extra",
        "plugin:example:run:00000000-0000-0000-0000-000000000000\n",
    ],
)
def test_invalid_namespace_is_rejected(key: str) -> None:
    # 不允许任意未知字符串或残缺命名空间进入协调器。
    with pytest.raises(UnsupportedTaskKindError):
        parse_task_kind(key)


def test_extension_query_cancel_wait_use_complete_key() -> None:
    # 完整 key 支持幂等启动、查询、取消及等待，不丢失动作身份。
    coordinator = OperationCoordinator()
    key = _key()
    try:
        first = coordinator.start(key, _wait_cancelled, group="library")
        assert isinstance(first.task_id, TaskId)
        assert first.kind == key
        duplicate = coordinator.start(key, _wait_cancelled, group="library")
        assert duplicate.task_id == first.task_id
        queried = coordinator.query(key)
        assert queried is not None
        assert queried.task_id == first.task_id
        assert coordinator.query(_key()) is None
        assert coordinator.cancel(_key()) is None
        cancelled = coordinator.cancel(key)
        assert cancelled is not None
        assert cancelled.cancel_requested
        assert coordinator.wait(key, timeout=1).state is TaskState.CANCELLED
        missing = _key()
        with pytest.raises(OperationNotFoundError) as error:
            coordinator.wait(missing, timeout=0)
        assert str(error.value) == f"operation_not_found:{missing}"
    finally:
        coordinator.shutdown(timeout=1)


def test_declared_groups_share_core_mutex_and_isolate_connections() -> None:
    # library 与内建导入互斥，不同远端连接允许同插件并发。
    coordinator = OperationCoordinator()
    try:
        coordinator.start(_key(), _wait_cancelled, group="library")
        with pytest.raises(OperationBusyError, match="operation_busy:library"):
            coordinator.start(_key(), _wait_cancelled, group="library")
        with pytest.raises(OperationBusyError, match="operation_busy:library"):
            coordinator.start(TaskKind.CACHE_RESCAN, _wait_cancelled)
        first = coordinator.start(_key(), _wait_cancelled, group="remote:connection-a")
        second = coordinator.start(_key(), _wait_cancelled, group="remote:connection-b")
        assert first.task_id != second.task_id
        with pytest.raises(
            OperationBusyError, match="operation_busy:remote:connection-a"
        ):
            coordinator.start(_key(), _wait_cancelled, group="remote:connection-a")
    finally:
        report = coordinator.shutdown(timeout=1)
    assert not report.timed_out
    assert len(report.cancelled) == 3


def test_core_library_group_blocks_extension_and_cannot_be_overridden() -> None:
    # 旧调用不变，插件不能通过覆盖内建分组绕开锁。
    coordinator = OperationCoordinator()
    try:
        first = coordinator.start(TaskKind.CACHE_RESCAN, _wait_cancelled)
        duplicate = coordinator.start("cache.rescan", _wait_cancelled)
        assert first.task_id == duplicate.task_id
        with pytest.raises(OperationBusyError, match="operation_busy:library"):
            coordinator.start(_key(), _wait_cancelled, group="library")
        with pytest.raises(ValueError, match="builtin_task_group_override"):
            coordinator.start(TaskKind.SYNC_PUSH, _wait_cancelled, group="other")
    finally:
        coordinator.shutdown(timeout=1)


def test_optional_group_allows_distinct_extension_tasks() -> None:
    # 无共享资源声明时，不同 UUID 的任务可独立运行。
    coordinator = OperationCoordinator()
    try:
        first = coordinator.start(_key(), _wait_cancelled)
        second = coordinator.start(_key(), _wait_cancelled)
        assert first.task_id != second.task_id
    finally:
        report = coordinator.shutdown(timeout=1)
    assert len(report.cancelled) == 2
    assert report.inventory.threads == ()


@pytest.mark.parametrize("group", ["", "remote:", " library", "remote:a/b", "x\n"])
def test_invalid_resource_group_is_rejected(group: str) -> None:
    # 拒绝空组和带路径或空白的非声明式资源名称。
    coordinator = OperationCoordinator()
    with pytest.raises(ValueError, match="invalid_operation_group"):
        coordinator.start(_key(), _wait_cancelled, group=group)


def test_group_remains_busy_until_temporary_cleanup_drains() -> None:
    # 终态不等于排空，临时资源清理完成前仍占据资源组。
    coordinator = OperationCoordinator()
    cleaning = Event()
    release = Event()

    def cleanup() -> None:
        # 用纯线程事件模拟尚未排空的临时资源。
        cleaning.set()
        release.wait()

    def worker(context: OperationContextPort) -> None:
        # 注册结束时必须真实完成的清理回调。
        context.register_temp(cleanup)

    key = _key()
    try:
        coordinator.start(key, worker, group="library")
        assert cleaning.wait(timeout=1)
        snapshot = coordinator.query(key)
        assert snapshot is not None
        assert snapshot.state is TaskState.COMPLETED
        with pytest.raises(OperationBusyError, match="operation_busy:library"):
            coordinator.start(_key(), _wait_cancelled, group="library")
        release.set()
        assert coordinator.wait(key, timeout=1).inventory.threads == ()
        next_key = _key()
        coordinator.start(next_key, _wait_cancelled, group="library")
    finally:
        release.set()
        coordinator.shutdown(timeout=1)


def test_prune_keeps_active_cleanup_and_builtin_records() -> None:
    # 即使状态已完成，清理线程退出前仍不能回收；内建记录不参与预算。
    coordinator = OperationCoordinator()
    cleaning = Event()
    release = Event()
    active = _key()
    finished = _key()

    def cleanup() -> None:
        cleaning.set()
        release.wait()

    def worker(context: OperationContextPort) -> None:
        context.register_temp(cleanup)

    try:
        coordinator.start(finished, lambda _context: None)
        coordinator.wait(finished, 1)
        coordinator.start(TaskKind.UPDATE_CHECK, lambda _context: None)
        coordinator.wait(TaskKind.UPDATE_CHECK, 1)
        coordinator.start(active, worker)
        assert cleaning.wait(1)
        assert coordinator.prune_plugin_records(0) == (finished,)
        assert coordinator.query(active) is not None
        assert coordinator.query(TaskKind.UPDATE_CHECK) is not None
        release.set()
        coordinator.wait(active, 1)
        assert coordinator.prune_plugin_records(0) == (active,)
    finally:
        release.set()
        coordinator.shutdown(timeout=1)


def test_failed_cleanup_remains_recoverable_and_cannot_be_pruned() -> None:
    # 清理失败必须保留同一回调，显式重试成功后才能淘汰记录。
    coordinator = OperationCoordinator()
    key = _key()
    attempts = []

    def cleanup() -> None:
        attempts.append(True)
        if len(attempts) == 1:
            raise OSError("temporary cleanup failed")

    try:
        coordinator.start(key, lambda context: context.register_temp(cleanup))
        result = coordinator.wait(key, 1)
        assert result.state is TaskState.FAILED
        assert result.inventory.temporary
        report = coordinator.shutdown(timeout=0)
        assert report.shutdown_blocked
        assert report.timed_out == ()
        assert report.inventory.temporary == (result.task_id,)
        assert coordinator.prune_plugin_records(0) == ()
        assert coordinator.retry_cleanup(key)
        assert len(attempts) == 2
        assert coordinator.prune_plugin_records(0) == (key,)
    finally:
        coordinator.shutdown(timeout=1)


def test_failed_process_drain_remains_recoverable() -> None:
    # 子进程终止异常不能把尚存活的资源从库存中移除。
    coordinator = OperationCoordinator()
    key = _key()

    class Process:
        def __init__(self):
            self.done = False
            self.attempts = 0

        def poll(self):
            return 0 if self.done else None

        def terminate(self):
            self.attempts += 1
            if self.attempts == 1:
                raise OSError("terminate failed")
            self.done = True

        def wait(self, timeout):
            return 0

        def kill(self):
            self.done = True

    process = Process()
    try:
        coordinator.start(key, lambda context: context.register_process(process))
        result = coordinator.wait(key, 1)
        assert result.state is TaskState.FAILED
        assert result.inventory.processes
        assert coordinator.prune_plugin_records(0) == ()
        assert coordinator.retry_cleanup(key)
        assert coordinator.prune_plugin_records(0) == (key,)
    finally:
        coordinator.shutdown(timeout=1)


def test_shutdown_cancels_extension_and_releases_leases_and_temporary() -> None:
    # 关闭沿用同一 lease 回调和资源清理路径，不创建第二套状态机。
    released = Event()
    started = Event()
    cleaned = Event()
    coordinator = OperationCoordinator(on_leases_released=released.set)

    def worker(context: OperationContextPort) -> None:
        # 在关闭信号后退出数据库和配置 lease。
        context.register_temp(cleaned.set)
        with context.lease(ResourceKind.DATABASE), context.lease(ResourceKind.CONFIG):
            context.update_progress(0.75)
            context.update_progress(0.25)
            started.set()
            context.wait_cancelled()

    key = _key()
    task = coordinator.start(key, worker, group="library")
    try:
        assert started.wait(timeout=1)
        report = coordinator.shutdown(timeout=1)
        assert released.is_set()
        assert cleaned.is_set()
        assert report.cancelled == (task.task_id,)
        assert not report.shutdown_blocked
        assert not report.timed_out
        assert report.inventory.database_leases == 0
        assert report.inventory.config_leases == 0
        assert report.inventory.temporary == ()
        assert report.inventory.threads == ()
        assert coordinator.wait(key, timeout=1).progress == 0.75
        with pytest.raises(OperationClosedError):
            coordinator.start(_key(), _wait_cancelled, group="library")
    finally:
        coordinator.shutdown(timeout=1)


def test_shutdown_keeps_database_lease_until_noncooperative_task_exits() -> None:
    # 关闭超时不得提前释放仍在使用中的数据库 lease。
    started = Event()
    release = Event()
    leases_released = Event()
    coordinator = OperationCoordinator(on_leases_released=leases_released.set)

    def worker(context: OperationContextPort) -> None:
        # 模拟暂不响应取消但最终可排空的数据库消费者。
        with context.lease(ResourceKind.DATABASE):
            started.set()
            release.wait()

    key = _key()
    task = coordinator.start(key, worker, group="library")
    try:
        assert started.wait(timeout=1)
        report = coordinator.shutdown(timeout=0)
        assert report.shutdown_blocked
        assert report.timed_out == (task.task_id,)
        assert report.inventory.database_leases == 1
        assert not leases_released.is_set()
        release.set()
        assert coordinator.wait(key, timeout=1).state is TaskState.CANCELLED
        assert leases_released.is_set()
        drained = coordinator.shutdown(timeout=1)
        assert not drained.shutdown_blocked
        assert drained.inventory.database_leases == 0
        assert drained.inventory.threads == ()
    finally:
        release.set()
        coordinator.shutdown(timeout=1)
