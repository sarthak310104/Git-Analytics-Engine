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

    # Comma-separated API keys. Empty (the default) means auth is OFF --
    # every request is allowed, no header required. This keeps local dev
    # and the demo frontend frictionless. Set API_KEYS to turn it on.
    api_keys: frozenset[str] = frozenset(
        k.strip() for k in os.getenv("API_KEYS", "").split(",") if k.strip()
    )

    # Requests per key (or per client IP, if auth is off) per rolling minute.
    # Only enforced when redis is reachable; see app/security.py.
    rate_limit_per_minute: int = int(os.getenv("RATE_LIMIT_PER_MINUTE", "60"))

    # Git's own rename-detection similarity threshold (the -M flag). Empty
    # (default) uses git's own default (~50%). A rename bundled with a
    # heavy content rewrite in the same commit can fall below this and
    # become undetectable as a rename to git itself -- no code fix can
    # recover that, since the linkage information simply doesn't exist in
    # the diff. Lowering this (e.g. "20" for -M20%) is a real lever to try,
    # but not a guaranteed fix: below some point of actual dissimilarity,
    # no threshold helps. See README "Rename lineage" for a worked example.
    rename_similarity_threshold: str = os.getenv("RENAME_SIMILARITY_THRESHOLD", "").strip()


settings = Settings()