from dataclasses import dataclass

from .errors import InvalidDomainValue


@dataclass(frozen=True, slots=True)
class TaskId:
    value: str

    def __post_init__(self) -> None:
        if not isinstance(self.value, str):
            raise InvalidDomainValue("task_id", "must be a string")
        normalized = self.value.strip()
        if not normalized:
            raise InvalidDomainValue("task_id", "must not be empty")
        object.__setattr__(self, "value", normalized)
