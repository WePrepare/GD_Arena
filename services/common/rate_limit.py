"""Requests per minute per signed-in token, or per client address without one."""

import hashlib
import time

from fastapi import Request
from fastapi.responses import JSONResponse

from services.common.config import settings
from services.common.redis_client import DISABLED, get_redis

_local: dict[str, tuple[int, int]] = {}


async def _hit(key: str, window: int) -> int:
    if settings.redis_url.strip().lower() != DISABLED:
        try:
            name = f"gd:rate:{key}:{window}"
            count = await get_redis().incr(name)
            if count == 1:
                await get_redis().expire(name, 120)
            return count
        except Exception:  # Redis away: count in this process instead
            pass
    if len(_local) > 10_000:
        _local.clear()
    previous, count = _local.get(key, (window, 0))
    count = count + 1 if previous == window else 1
    _local[key] = (window, count)
    return count


def client_key(request: Request) -> str:
    token = request.headers.get("authorization")
    if token:
        return hashlib.sha256(token.encode()).hexdigest()[:24]
    # The load balancer appends the real address last.
    forwarded = request.headers.get("x-forwarded-for", "").split(",")[-1].strip()
    return forwarded or (request.client.host if request.client else "unknown")


async def rate_limit(request: Request, call_next):
    limit = settings.rate_limit_per_minute
    if limit and request.url.path.startswith("/api/"):
        if await _hit(client_key(request), int(time.time() // 60)) > limit:
            return JSONResponse(
                status_code=429,
                content={"error": {"code": "rate_limited", "message": "too many requests"}},
                headers={"Retry-After": "60"},
            )
    return await call_next(request)
