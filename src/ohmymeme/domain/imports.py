from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ImportBytes:
    data: bytes
    original_name: str


@dataclass(frozen=True, slots=True)
class ImportResult:
    imported_ids: tuple[int, ...]
    rejected: int
    quarantined: str = ""


@dataclass(frozen=True, slots=True)
class ValidatedImage:
    data: bytes
    extension: str
    width: int
    height: int
    file_hash: str
    original_name: str
    from_stego: int
    is_animated: bool | None = None
