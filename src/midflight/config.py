"""Settings read from the environment."""

from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    """Runtime settings for the midflight server."""

    host: str = "127.0.0.1"
    port: int = 8000
    tasks_url: str = "memory://"
    max_records_per_task: int = 2000
    max_record_bytes: int = 64_000

    @classmethod
    def from_env(cls) -> Settings:
        return cls(
            host=os.environ.get("MIDFLIGHT_HOST", cls.host),
            port=int(os.environ.get("MIDFLIGHT_PORT", str(cls.port))),
            tasks_url=os.environ.get("MIDFLIGHT_TASKS_URL", cls.tasks_url),
            max_records_per_task=int(
                os.environ.get("MIDFLIGHT_MAX_RECORDS", str(cls.max_records_per_task))
            ),
            max_record_bytes=int(
                os.environ.get("MIDFLIGHT_MAX_RECORD_BYTES", str(cls.max_record_bytes))
            ),
        )
