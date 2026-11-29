"""Environment settings; defaults are for the local pilot only."""

import os
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Settings:
    pilot_db: str = field(default_factory=lambda: os.getenv("PILOT_DB", "pilot.db"))
    auth_dev_mode: bool = field(
        default_factory=lambda: os.getenv("AUTH_DEV_MODE", "true").lower() == "true"
    )
