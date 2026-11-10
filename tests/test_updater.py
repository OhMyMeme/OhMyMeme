import threading
import time

from ohmymeme.application.update.service import CHECK_TTL, UpdateService

RESULT = {
    "latest": "9.9.9",
    "download_url": "",
    "has_update": True,
    "notes": "",
    "error": "",
}


def service(check):
    return UpdateService(check, lambda *_: None, lambda *_: True, lambda: "update.exe")


def test_check_singleflight_force_pending_and_cache():
    started, release = threading.Event(), threading.Event()
    calls = []

    def check():
        calls.append(1)
        started.set()
        release.wait(3)
        return dict(RESULT), {}

    updater = service(check)
    assert updater.check_latest_cached()["pending"]
    assert started.wait(1)
    assert updater.check_latest_cached(force=True)["pending"]
    assert len(calls) == 1
    release.set()
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline and updater.check_latest_cached().get("pending"):
        time.sleep(0.01)
    assert updater.check_latest_cached()["latest"] == "9.9.9"
    assert updater.shutdown(1)


def test_reset_discards_old_generation_and_shutdown_waits():
    started, release = threading.Event(), threading.Event()

    def check():
        started.set()
        release.wait(3)
        return dict(RESULT), {}

    updater = service(check)
    updater.check_latest_cached()
    assert started.wait(1)
    updater.reset_check_cache()
    assert not updater.shutdown(0)
    release.set()
    assert updater.shutdown(2)
    assert updater._result is None


def test_expired_cache_triggers_background_refresh():
    called = threading.Event()

    def check():
        called.set()
        return dict(RESULT), {}

    updater = service(check)
    updater._result = dict(RESULT)
    updater._result_at = time.time() - CHECK_TTL - 1
    assert updater.check_latest_cached()["pending"]
    assert called.wait(1)
    assert updater.shutdown(1)


def test_force_refresh_hides_fresh_cache_until_completion():
    started, release = threading.Event(), threading.Event()

    def check():
        started.set()
        release.wait(3)
        return dict(RESULT), {}

    updater = service(check)
    updater._result = dict(RESULT)
    updater._result_at = time.time()
    assert updater.check_latest_cached()["latest"] == "9.9.9"
    assert updater.check_latest_cached(force=True)["pending"]
    assert started.wait(1)
    assert updater.check_latest_cached()["pending"]
    release.set()
    assert updater.shutdown(1)


def test_instances_do_not_share_cache():
    first = service(lambda: (dict(RESULT), {}))
    second = service(lambda: (dict(RESULT), {}))
    first._result = dict(RESULT)
    first._result_at = time.time()
    assert first.check_latest_cached()["latest"] == "9.9.9"
    assert second.check_latest_cached()["pending"]
    assert second.shutdown(1)


def test_container_owns_one_idle_update_service(tmp_path):
    from ohmymeme.composition.container import Container
    from ohmymeme.application.update.desktop import UpdateActions

    container = Container(tmp_path / "app")
    try:
        main = UpdateActions(container.updates, "1.0", lambda: False, lambda: None)
        settings = UpdateActions(container.updates, "1.0", lambda: False, lambda: None)
        assert main._updater is settings._updater is container.updates
        assert container.updates.get_download_progress()["status"] == "idle"
        assert not container.updates._threads
    finally:
        assert not container.close().shutdown_blocked


def test_container_close_preserves_resources_until_update_drains(tmp_path):
    from ohmymeme.composition.container import Container

    container = Container(tmp_path / "app")
    started, release = threading.Event(), threading.Event()

    def check():
        started.set()
        release.wait(10)
        return dict(RESULT), {}

    container.updates.check_latest = check
    assert container.updates.check_latest_cached()["pending"]
    assert started.wait(1)
    try:
        assert container.close().shutdown_blocked
        assert not container._closed
    finally:
        release.set()
    assert not container.close().shutdown_blocked
    assert container._closed
