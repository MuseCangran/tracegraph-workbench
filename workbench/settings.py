"""Environment configuration for the enterprise service (no implicit SQLite)."""

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    database_url: str
    redis_url: str = "redis://127.0.0.1:26379/0"
    asset_root: Path = Path("workbench-data/enterprise/assets")
    session_hours: int = 12
    cookie_secure: bool = False
    max_upload_bytes: int = 0  # 0 means no application-level upload size cap.
    request_window_seconds: int = 60
    query_window_requests: int = 30
    user_active_slots: int = 2
    global_active_slots: int = 8
    login_window_requests: int = 10
    lease_seconds: int = 120
    max_attempts: int = 3
    allowed_origins: tuple[str, ...] = (
        "http://127.0.0.1:3010",
        "http://localhost:3010",
        "http://127.0.0.1:8020",
        "http://localhost:8020",
    )

    def __post_init__(self):
        if min(self.request_window_seconds,self.query_window_requests,self.user_active_slots,self.global_active_slots,self.login_window_requests)<1:
            raise ValueError('admission limits must be positive')
        if self.max_upload_bytes < 0:
            raise ValueError("WORKBENCH_MAX_UPLOAD_BYTES must be >= 0")

    @classmethod
    def from_env(cls):
        url = os.environ.get("WORKBENCH_DATABASE_URL", "")
        if not url.startswith("postgresql+psycopg://"):
            raise ValueError(
                "WORKBENCH_DATABASE_URL must use postgresql+psycopg://; run migrations first"
            )
        return cls(
            database_url=url,
            max_upload_bytes=int(os.environ.get("WORKBENCH_MAX_UPLOAD_BYTES", "0")),
            request_window_seconds=int(os.getenv('WORKBENCH_REQUEST_WINDOW_SECONDS','60')),
            query_window_requests=int(os.getenv('WORKBENCH_QUERY_WINDOW_REQUESTS','30')),
            user_active_slots=int(os.getenv('WORKBENCH_USER_ACTIVE_SLOTS','2')),
            global_active_slots=int(os.getenv('WORKBENCH_GLOBAL_ACTIVE_SLOTS','8')),
            login_window_requests=int(os.getenv('WORKBENCH_LOGIN_WINDOW_REQUESTS','10')),
            redis_url=os.environ.get("WORKBENCH_REDIS_URL", cls.redis_url),
            asset_root=Path(
                os.environ.get("WORKBENCH_ASSET_ROOT", str(cls.asset_root))
            ).resolve(),
            cookie_secure=os.environ.get("WORKBENCH_COOKIE_SECURE", "false").lower()
            == "true",
            allowed_origins=tuple(
                os.environ.get(
                    "WORKBENCH_ALLOWED_ORIGINS", ",".join(cls.allowed_origins)
                ).split(",")
            ),
        )
