import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    database_url: str = os.getenv(
        "DATABASE_URL", "postgresql+psycopg://postgres:postgres@localhost:5432/git_analytics"
    )
    # Where repos get cloned to on disk before parsing.
    clone_root: str = os.getenv("CLONE_ROOT", "/tmp/git_analytics_repos")

    # A commit touching more files than this is treated as a "mega-commit"
    # (formatter runs, vendored dependency bumps, generated-code regens).
    # We still record it for churn/ownership, but we EXCLUDE it from
    # co-change pair generation: an N-file commit contributes N*(N-1)/2
    # pairs, so a single 2000-file commit would generate ~2M noise pairs
    # and dominate every file's co-change neighborhood.
    mega_commit_file_threshold: int = int(os.getenv("MEGA_COMMIT_FILE_THRESHOLD", "50"))

    celery_broker_url: str = os.getenv("CELERY_BROKER_URL", "redis://localhost:6379/0")
    celery_result_backend: str = os.getenv("CELERY_RESULT_BACKEND", "redis://localhost:6379/0")


settings = Settings()