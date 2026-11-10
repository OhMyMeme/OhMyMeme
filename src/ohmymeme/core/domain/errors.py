from dataclasses import dataclass
from typing import ClassVar


class DomainError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class InvalidDomainValue(DomainError):
    field: str
    reason: str

    code: ClassVar[str] = "invalid_domain_value"

    def __str__(self) -> str:
        return f"{self.code}:{self.field}:{self.reason}"
