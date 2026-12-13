from dataclasses import dataclass
from typing import ClassVar


class DomainError(Exception):
    pass


class EventQueueFull(RuntimeError):
    pass


class GitHubSourceError(ValueError):
    # 发行来源失败的稳定原因码。
    def __init__(self, reason, message="", *, retry_at=None):
        self.reason = reason
        self.retry_at = retry_at
        super().__init__(reason + (": " + message if message else ""))


@dataclass(frozen=True, slots=True)
class InvalidDomainValue(DomainError):
    field: str
    reason: str

    code: ClassVar[str] = "invalid_domain_value"

    def __str__(self) -> str:
        return f"{self.code}:{self.field}:{self.reason}"
