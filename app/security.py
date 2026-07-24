import logging
import time

import redis
from fastapi import HTTPException, Request, Security
from fastapi.security import APIKeyHeader

from app.config import settings

logger = logging.getLogger(__name__)

_api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)

_redis_client: redis.Redis | None = None


def _get_redis() -> redis.Redis:
    global _redis_client
    if _redis_client is None:
        _redis_client = redis.Redis.from_url(
            settings.celery_broker_url, socket_connect_timeout=0.5, socket_timeout=0.5
        )
    return _redis_client


def require_api_key(key: str | None = Security(_api_key_header)) -> None:
    """
    Auth is OFF (every request allowed) when API_KEYS is unset -- this is
    the default so local dev and the bundled frontend work with zero setup.
    Set API_KEYS (comma-separated) to turn it on; once set, every request
    to a protected router needs a matching X-API-Key header.
    """
    if not settings.api_keys:
        return
    if key is None or key not in settings.api_keys:
        raise HTTPException(status_code=401, detail="missing or invalid X-API-Key header")


def enforce_rate_limit(request: Request, key: str | None = Security(_api_key_header)) -> None:
    """
    Fixed-window rate limit (requests per calling identity per rolling
    minute), backed by the same Redis instance already running for Celery
    -- no new infra. Identity is the API key if auth is enabled, otherwise
    the client IP, so this still does something useful even with auth off.

    Deliberately fails OPEN if Redis is unreachable: rate limiting is a
    protective nice-to-have here, not the actual security boundary (that's
    require_api_key, which fails closed). A Redis hiccup should degrade
    gracefully, not take the whole API down.
    """
    identity = key or (request.client.host if request.client else "unknown")
    window = int(time.time() // 60)
    redis_key = f"ratelimit:{identity}:{window}"

    try:
        client = _get_redis()
        count = client.incr(redis_key)
        if count == 1:
            client.expire(redis_key, 60)
    except redis.RedisError as exc:
        logger.warning("rate limiter unavailable (%s), allowing request through", exc)
        return

    if count > settings.rate_limit_per_minute:
        raise HTTPException(
            status_code=429,
            detail=f"rate limit exceeded ({settings.rate_limit_per_minute} requests/minute)",
        )