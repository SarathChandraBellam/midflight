"""Settings read from the environment."""

from __future__ import annotations

import os
from dataclasses import dataclass, field


def _int(name: str, default: int) -> int:
    return int(os.environ.get(name) or default)


def _float(name: str, default: float) -> float:
    return float(os.environ.get(name) or default)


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
    # Pictures are kept apart from the log, up to this many bytes per task.
    max_task_image_bytes: int = 20_000_000
    # How long a question waits for an answer. Stays under FastMCP's task limit (15 minutes).
    ask_timeout_seconds: float = 300.0
    # A task that hasn't written a heartbeat for this long has stopped.
    heartbeat_seconds: float = 5.0
    stale_after_seconds: float = 30.0
    # How many tasks one person can have running at once.
    max_running_per_owner: int = 3
    # Sign-in: "" (none), "github", "google" or "entra".
    auth: str = ""
    auth_client_id: str = ""
    auth_client_secret: str = ""
    auth_tenant_id: str = ""
    base_url: str = ""
    # Outside origins the view may load pictures from, besides data: URLs.
    image_domains: tuple[str, ...] = field(default_factory=tuple)
    # Where the document pipeline keeps its reports (SQLite).
    data_dir: str = ".midflight"

    @property
    def effective_log_url(self) -> str:
        """Where task logs live. Defaults to the task backend when that is Redis."""
        if self.log_url:
            return self.log_url
        return self.tasks_url if self.tasks_url.startswith(("redis://", "rediss://")) else ""

    @classmethod
    def from_env(cls) -> Settings:
        d = cls()
        domains = os.environ.get("MIDFLIGHT_IMAGE_DOMAINS", "")
        return cls(
            host=os.environ.get("MIDFLIGHT_HOST", d.host),
            # PORT is what many hosts set; MIDFLIGHT_PORT wins when both are set.
            port=int(os.environ.get("MIDFLIGHT_PORT") or os.environ.get("PORT") or d.port),
            tasks_url=os.environ.get("MIDFLIGHT_TASKS_URL", d.tasks_url),
            log_url=os.environ.get("MIDFLIGHT_LOG_URL", d.log_url),
            log_ttl_seconds=_int("MIDFLIGHT_LOG_TTL", d.log_ttl_seconds),
            max_records_per_task=_int("MIDFLIGHT_MAX_RECORDS", d.max_records_per_task),
            max_record_bytes=_int("MIDFLIGHT_MAX_RECORD_BYTES", d.max_record_bytes),
            max_task_image_bytes=_int("MIDFLIGHT_MAX_TASK_IMAGE_BYTES", d.max_task_image_bytes),
            ask_timeout_seconds=_float("MIDFLIGHT_ASK_TIMEOUT", d.ask_timeout_seconds),
            heartbeat_seconds=_float("MIDFLIGHT_HEARTBEAT", d.heartbeat_seconds),
            stale_after_seconds=_float("MIDFLIGHT_STALE_AFTER", d.stale_after_seconds),
            max_running_per_owner=_int("MIDFLIGHT_MAX_RUNNING", d.max_running_per_owner),
            auth=os.environ.get("MIDFLIGHT_AUTH", d.auth).strip().lower(),
            auth_client_id=os.environ.get("MIDFLIGHT_AUTH_CLIENT_ID", ""),
            auth_client_secret=os.environ.get("MIDFLIGHT_AUTH_CLIENT_SECRET", ""),
            auth_tenant_id=os.environ.get("MIDFLIGHT_AUTH_TENANT_ID", ""),
            base_url=os.environ.get("MIDFLIGHT_BASE_URL", ""),
            image_domains=tuple(x.strip() for x in domains.split(",") if x.strip()),
            data_dir=os.environ.get("MIDFLIGHT_DATA_DIR", d.data_dir),
        )
