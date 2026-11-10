import pytest

from ohmymeme.core.domain import TaskId
from ohmymeme.core.domain.errors import InvalidDomainValue


def test_task_id_rejects_empty_value():
    with pytest.raises(InvalidDomainValue) as captured:
        TaskId("")

    assert captured.value.code == "invalid_domain_value"


def test_task_id_rejects_non_string_value():
    with pytest.raises(InvalidDomainValue) as captured:
        TaskId(1)

    assert captured.value.field == "task_id"
    assert captured.value.reason == "must be a string"
    assert str(captured.value) == "invalid_domain_value:task_id:must be a string"


def test_task_id_trims_whitespace():
    assert TaskId("  task-1  ").value == "task-1"
