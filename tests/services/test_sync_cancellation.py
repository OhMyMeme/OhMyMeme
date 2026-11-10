import threading
import time
from types import SimpleNamespace

import pytest

from ohmymeme.application.sync.backends import SyncError
from ohmymeme.application.sync.cancellation import CancellationToken


def test_cancellation_is_shared_across_threads():
    token = CancellationToken()
    worker = threading.Thread(target=token.cancel)
    worker.start()
    worker.join()
    assert token.cancelled
    assert not token.expired
    with pytest.raises(SyncError, match="取消"):
        token.check()


def test_operation_cancellation_and_deadline_are_distinct():
    operation = SimpleNamespace(cancel_requested=False)
    token = CancellationToken(operation, deadline=time.monotonic() - 1)
    assert token.expired
    assert not token.cancelled
    with pytest.raises(SyncError, match="超时"):
        token.check()
    operation.cancel_requested = True
    assert token.cancelled
    with pytest.raises(SyncError, match="取消"):
        token.check()


def test_phase_deadline_cannot_extend_parent_budget(monkeypatch):
    monkeypatch.setattr(time, "monotonic", lambda: 10)
    parent = CancellationToken(deadline=15)
    child = parent.phase(100)
    monkeypatch.setattr(time, "monotonic", lambda: 15)
    assert child.expired
    assert parent.expired


def test_phase_timeout_does_not_expire_parent_and_shares_cancellation(monkeypatch):
    monkeypatch.setattr(time, "monotonic", lambda: 10)
    parent = CancellationToken(deadline=100)
    child = parent.phase(2)
    monkeypatch.setattr(time, "monotonic", lambda: 12)
    assert child.expired
    assert not parent.expired
    child.cancel()
    assert parent.cancelled


@pytest.mark.parametrize("timeout", [0, -1])
def test_phase_rejects_nonpositive_timeout(timeout):
    with pytest.raises(ValueError, match="positive"):
        CancellationToken().phase(timeout)
