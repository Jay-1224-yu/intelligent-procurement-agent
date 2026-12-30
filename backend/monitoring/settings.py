from dataclasses import dataclass
import os
from pathlib import Path

from backend.settings import PROJECT_ROOT


def monitor_dir(data_path=None):
    # An explicit app/test data directory must never access production monitoring.
    if data_path is not None:
        return Path(data_path).resolve() / "monitor"
    path = Path(os.getenv("MONITOR_DIR", "runtime/monitor"))
    return path if path.is_absolute() else PROJECT_ROOT / path


def flag(name, default=False):
    return os.getenv(name, str(default)).lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class MonitorSettings:
    interval: float = 30
    failure_threshold: int = 3
    recovery_threshold: int = 2
    cooldown: int = 900
    stage_timeout: int = 600
    slow_ms: int = 10000
    disk_min_mb: int = 1024
    probe_timeout: float = 5
    ai_enabled: bool = True
    repair_enabled: bool = True
    code_repair_enabled: bool = True
    code_auto_publish: bool = True
    repair_cooldown: int = 1800
    ai_timeout: float = 25
    retention_days: int = 30

    @classmethod
    def from_env(cls):
        values = {}
        for name, field in cls.__dataclass_fields__.items():
            raw = os.getenv("MONITOR_" + name.upper())
            if raw is not None:
                values[name] = flag("MONITOR_" + name.upper()) if isinstance(field.default, bool) else type(field.default)(raw)
        result = cls(**values)
        for name in result.__dataclass_fields__:
            if not isinstance(getattr(result, name), bool) and getattr(result, name) <= 0:
                raise ValueError("MONITOR_" + name.upper() + " must be positive")
        return result
