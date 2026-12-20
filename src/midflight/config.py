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
    log_url: str = ""
    max_records_per_task: int = 2000
    max_record_bytes: int = 256_000
    log_ttl_seconds: int = 86_400

    @property
    def effective_log_url(self) -> str:
        """Where task logs live. Defaults to the task backend when that is Redis."""
        if self.log_url:
            return self.log_url
        return self.tasks_url if self.tasks_url.startswith(("redis://", "rediss://")) else ""

    @classmethod
    def from_env(cls) -> Settings:
        return cls(
            host=os.environ.get("MIDFLIGHT_HOST", cls.host),
            # PORT is what many hosts set; MIDFLIGHT_PORT wins when both are set.
            port=int(os.environ.get("MIDFLIGHT_PORT") or os.environ.get("PORT") or cls.port),
            tasks_url=os.environ.get("MIDFLIGHT_TASKS_URL", cls.tasks_url),
            log_url=os.environ.get("MIDFLIGHT_LOG_URL", cls.log_url),
            log_ttl_seconds=int(os.environ.get("MIDFLIGHT_LOG_TTL", str(cls.log_ttl_seconds))),
            max_records_per_task=int(
                os.environ.get("MIDFLIGHT_MAX_RECORDS", str(cls.max_records_per_task))
            ),
            max_record_bytes=int(
                os.environ.get("MIDFLIGHT_MAX_RECORD_BYTES", str(cls.max_record_bytes))
            ),
        )
