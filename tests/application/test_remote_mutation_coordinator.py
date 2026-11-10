import io
import threading

import pytest
from PIL import Image

from ohmymeme.application.library.service import LibraryService
from ohmymeme.application.library.transactions import (
    RemoteMutationBusyError,
    LibraryWriteGate,
    RemoteMutationReentrantError,
)
from ohmymeme.application.sync import service as sync_service
from ohmymeme.application.sync import transfer
from ohmymeme.application.sync.cancellation import CancellationToken
from ohmymeme.domain.imports import ImportBytes


def test_remote_mutation_when_committed_then_generation_and_barrier_are_recorded(
    tmp_path,
):
    # Given: one coordinator owning one data root
    coordinator = LibraryWriteGate(tmp_path / "data")
    try:
        # When: a mutation reaches its worker barrier and commits
        with coordinator.mutation("library.reorder") as lease:
            assert lease.generation == 0
            lease.start_workers(2)
            lease.worker_done()
            lease.worker_done()
            lease.wait_for_workers(timeout=1)
            lease.commit()

        # Then: one generation advances and the complete lease transcript is ordered
        assert coordinator.generation == 1
        events = coordinator.get_transcript()
        assert [event["event"] for event in events] == [
            "acquire",
            "barrier_start",
            "barrier_worker_done",
            "barrier_worker_done",
            "barrier_complete",
            "commit",
            "release",
        ]
        assert events[-2]["generation"] == 1
        assert events[-1]["committed"] is True
    finally:
        coordinator.close()


def test_remote_mutation_when_same_thread_reenters_then_fails_closed(tmp_path):
    # Given: an active non-reentrant library-state lease
    coordinator = LibraryWriteGate(tmp_path / "data")
    try:
        with coordinator.mutation("library.import"):
            # When/Then: the owner cannot acquire a nested lease
            with pytest.raises(RemoteMutationReentrantError):
                coordinator.acquire("library.rename")
    finally:
        coordinator.close()


def test_release_waits_for_workers_after_exception(tmp_path):
    coordinator = LibraryWriteGate(tmp_path / "data")
    registered = threading.Event()
    finish_worker = threading.Event()
    owner_exited = threading.Event()
    workers = []

    def owner():
        try:
            with coordinator.mutation("cancelled") as lease:
                lease.start_workers(1)

                def worker():
                    finish_worker.wait(timeout=5)
                    lease.worker_done()

                thread = threading.Thread(target=worker)
                workers.append(thread)
                thread.start()
                registered.set()
                raise ValueError("cancelled")
        except ValueError:
            owner_exited.set()

    thread = threading.Thread(target=owner)
    thread.start()
    try:
        assert registered.wait(timeout=2)
        assert not owner_exited.wait(timeout=0.1)
        with pytest.raises(RemoteMutationBusyError):
            coordinator.acquire("other")
    finally:
        finish_worker.set()
        thread.join(timeout=5)
        for worker in workers:
            worker.join(timeout=5)
    assert owner_exited.is_set()
    with coordinator.mutation("other"):
        pass
    coordinator.close()


def test_remote_mutation_when_another_thread_acquires_then_busy_is_observable(tmp_path):
    # Given: one thread holds the only library-state lease
    coordinator = LibraryWriteGate(tmp_path / "data")
    entered = threading.Event()
    release = threading.Event()
    observed = []

    def owner():
        with coordinator.mutation("sync.push"):
            entered.set()
            release.wait(timeout=1)

    worker = threading.Thread(target=owner)
    worker.start()
    assert entered.wait(timeout=1)

    # When: another thread requests a conflicting mutation
    try:
        with pytest.raises(RemoteMutationBusyError):
            coordinator.acquire("remote.push_file")
        observed.append(True)
    finally:
        release.set()
        worker.join(timeout=1)
        coordinator.close()

    # Then: the conflict was returned, not silently accepted
    assert observed == [True]


def test_remote_mutation_when_data_root_is_claimed_then_second_owner_is_rejected(
    tmp_path,
):
    # Given: one process-local owner for a data root
    first = LibraryWriteGate(tmp_path / "data")
    try:
        # When/Then: a second coordinator cannot share the root
        with pytest.raises(RemoteMutationBusyError):
            LibraryWriteGate(tmp_path / "data")
    finally:
        first.close()


def test_library_rejects_foreign_lease_before_delete_all(tmp_path):
    # Given: a LibraryService bound to coordinator A and a lease from coordinator B
    first = LibraryWriteGate(tmp_path / "first")
    second = LibraryWriteGate(tmp_path / "second")
    deleted = []

    class Persistence:
        def delete_all(self):
            deleted.append(True)

    try:
        service = LibraryService(
            None, Persistence(), lambda: None, mutation_coordinator=first
        )
        with second.mutation("foreign") as lease:
            with pytest.raises(RemoteMutationReentrantError):
                service.delete_all_metadata(lease)
        assert deleted == []
    finally:
        first.close()
        second.close()


def test_push_worker_arrives_at_barrier_when_backend_factory_fails(tmp_path):
    coordinator = LibraryWriteGate(tmp_path)
    try:
        with coordinator.mutation("push") as lease:
            instance = sync_service.SyncService(None, None, None, None, coordinator, object(), lambda *_: None)

            def fail():
                raise RuntimeError("backend failure")

            with instance._bind(lease, fail):
                lease.start_workers(1)
                with pytest.raises(RuntimeError, match="backend failure"):
                    transfer.push_worker(
                        instance._context(),
                        CancellationToken(),
                        [],
                        "",
                        {},
                        {},
                    )
                lease.wait_for_workers(timeout=1)
    finally:
        coordinator.close()


def test_sync_metadata_rejects_lease_from_foreign_coordinator(tmp_path):
    first = LibraryWriteGate(tmp_path / "first")
    second = LibraryWriteGate(tmp_path / "second")
    try:
        instance = sync_service.SyncService(None, None, None, None, first, object(), lambda *_: None)
        with second.mutation("foreign") as second_lease:
            with pytest.raises(Exception):
                instance.apply_remote_order({}, second_lease)
        assert not any(
            event["entrypoint"] == "foreign" and event["event"] == "commit"
            for event in second.get_transcript()
        )
    finally:
        first.close()
        second.close()

def test_container_when_library_imports_then_all_state_services_share_one_coordinator(
    tmp_path,
):
    # Given: one fully composed Container and a valid image payload
    from ohmymeme.composition.container import Container

    container = Container(tmp_path / "app")
    payload = io.BytesIO()
    Image.new("RGBA", (1, 1), (255, 0, 0, 255)).save(payload, "PNG")
    try:
        # When: the Container-owned import service commits library state
        service = container.create_import_service()
        result = service.import_bytes(ImportBytes(payload.getvalue(), "one.png"))

        # Then: composition uses one coordinator and records the import commit
        assert result.imported_ids
        assert container.catalog._mutation_coordinator is container.remote_mutations
        assert service._mutation_coordinator is container.remote_mutations
        assert container.sync._coordinator is container.remote_mutations
        assert container.extensions.coordinator is container.operations
        assert any(
            event["event"] == "commit" and event["entrypoint"] == "library.import"
            for event in container.remote_mutations.get_transcript()
        )
    finally:
        container.close()


def test_container_when_same_data_root_is_open_then_second_container_fails_closed(
    tmp_path,
):
    # Given: a live Container that owns its process-local data root
    from ohmymeme.composition.container import Container

    root = tmp_path / "app"
    first = Container(root)
    try:
        # When/Then: a second object graph cannot share library state
        with pytest.raises(RemoteMutationBusyError):
            Container(root)
    finally:
        first.close()


def test_common_import_during_sync_lease_returns_busy(
    tmp_path,
):
    # 公共导入消费同一图库 lease，不通过任何具体传输入口。
    from ohmymeme.composition.container import Container

    container = Container(tmp_path / "app")
    entered = threading.Event()
    release = threading.Event()
    payload = io.BytesIO()
    Image.new("RGBA", (1, 1), (255, 0, 0, 255)).save(payload, "PNG")
    try:

        def hold_lease():
            with container.remote_mutations.mutation("sync.push"):
                entered.set()
                release.wait(timeout=1)

        worker = threading.Thread(target=hold_lease)
        worker.start()
        assert entered.wait(timeout=1)
        with pytest.raises(RemoteMutationBusyError):
            container.create_import_service().import_bytes(
                ImportBytes(payload.getvalue(), "one.png")
            )
        assert container.db.count() == 0
        release.set()
        worker.join(timeout=1)
    finally:
        release.set()
        container.close()


def test_import_rejects_foreign_outer_lease(tmp_path):
    from ohmymeme.adapters.filesystem.assets import AssetPaths
    from ohmymeme.adapters.filesystem.import_files import ImportFiles
    from ohmymeme.adapters.media.import_decoder import ImportDecoder
    from ohmymeme.application.imports.service import ImageImportService
    from ohmymeme.adapters.sqlite.imports import ImportMetadata

    first = LibraryWriteGate(tmp_path / "first")
    second = LibraryWriteGate(tmp_path / "second")
    service = ImageImportService(
        ImportMetadata(None, None), ImportFiles(AssetPaths(tmp_path / "first", tmp_path / "cache")), lambda: None, ImportDecoder(),
        mutation_coordinator=first,
    )
    try:
        with second.mutation("foreign") as lease:
            with pytest.raises(RemoteMutationReentrantError):
                service.import_batch((), lease=lease)
    finally:
        first.close()
        second.close()


def test_container_sync_apply_remote_metadata_mutations_use_the_shared_lease(tmp_path):
    # Given: a Container with two memes that can receive a remote order/collection
    from ohmymeme.composition.container import Container

    container = Container(tmp_path / "app")
    first = container.db.add_meme("one.png", file_hash="1" * 64)
    second = container.db.add_meme("two.png", file_hash="2" * 64)
    try:
        # When: the public Container sync facade applies both remote projections
        container.sync.apply_remote_order(
            {"memes": [{"filename": "two.png"}, {"filename": "one.png"}]}
        )
        container.sync.apply_remote_collections(
            {"collections": [{"name": "remote", "filenames": ["one.png"]}]}
        )

        # Then: each public mutation has its own ordered coordinator transcript
        events = container.remote_mutations.get_transcript()
        commits = [
            event["entrypoint"] for event in events if event["event"] == "commit"
        ]
        assert commits == ["sync.apply_remote_order", "sync.apply_remote_collections"]
        assert first != second
        assert [row["filename"] for row in container.db.search()] == [
            "two.png",
            "one.png",
        ]
    finally:
        container.close()


def test_common_metadata_callback_reuses_one_outer_lease(tmp_path):
    # 公共图库 callback 只提交一次外层事务，不识别传输来源。
    from ohmymeme.composition.container import Container

    container = Container(tmp_path / "app")
    try:
        container._extension_apply_metadata(
            {"version": 5, "memes": [], "collections": []}
        )

        commits = [
            event["entrypoint"]
            for event in container.remote_mutations.get_transcript()
            if event["event"] == "commit"
        ]
        assert commits == ["extension.library.metadata"]
    finally:
        container.close()
