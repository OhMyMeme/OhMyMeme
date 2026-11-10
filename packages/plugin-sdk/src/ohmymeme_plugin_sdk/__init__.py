from .context import PluginContext
from .contracts import ImportResult, TaskCancelled
from .descriptor import (
    ENTRY_POINT_GROUP,
    SDK_API_VERSION,
    descriptor_schema,
    host_api_matches,
    load_descriptor,
    localize_descriptor,
    normalize_descriptor,
    permission_for_call,
)
from .registry import Registrar
from .validation import (
    ValidationError,
    apply_defaults,
    validate_schema,
    validate_value,
)

__version__ = "3.0.0"

__all__ = [
    "ENTRY_POINT_GROUP",
    "SDK_API_VERSION",
    "ImportResult",
    "PluginContext",
    "Registrar",
    "TaskCancelled",
    "ValidationError",
    "apply_defaults",
    "descriptor_schema",
    "host_api_matches",
    "load_descriptor",
    "localize_descriptor",
    "normalize_descriptor",
    "permission_for_call",
    "validate_schema",
    "validate_value",
]
