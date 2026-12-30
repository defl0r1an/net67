"""Точки входа автоподбора. Запуск и остановка движка остаются у обычного раннера пресетов."""

from ._config import MARKER, build_config, is_native_config, prepare_data
from .native_events import NativeMonitor
from .native_pool import NativeConfig
from .native_store import NativeStatus, SiteChoice, clear_learned, read_status, set_pinned, undo_reset

__all__ = [
    "MARKER", "NativeConfig", "NativeMonitor", "NativeStatus", "SiteChoice",
    "build_config", "clear_learned", "is_native_config", "prepare_data", "read_status", "set_pinned", "undo_reset",
]
