"""One-at-a-time loops across several copies, through a Redis lease.

The session timer and the observer must run exactly once however many workers
are up. Whoever holds the lease runs the tick; if that copy dies the lease
expires and another takes over. With Redis switched off there is only one
process, so it is always the leader.
"""

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable

from services.common.config import settings
from services.common.redis_client import DISABLED, get_redis

logger = logging.getLogger(__name__)

PREFIX = "gd:leader:"
_RENEW = (
    "if redis.call('get', KEYS[1]) == ARGV[1] "
    "then return redis.call('pexpire', KEYS[1], ARGV[2]) else return 0 end"
)


class Lease:
    def __init__(self, name: str, ttl_seconds: float = 10.0, redis=None) -> None:
        self.key = PREFIX + name
        self.token = uuid.uuid4().hex
        self.ttl_ms = int(ttl_seconds * 1000)
        self._redis = redis

    async def hold(self) -> bool:
        """Take or renew the lease; False when another copy holds it."""
        if self._redis is None and settings.redis_url.strip().lower() == DISABLED:
            return True
        redis = self._redis or get_redis()
        try:
            if await redis.set(self.key, self.token, nx=True, px=self.ttl_ms):
                return True
            return bool(await redis.eval(_RENEW, 1, self.key, self.token, self.ttl_ms))
        except Exception as exc:
            # Without Redis nobody can be sure: skip the tick rather than double-run.
            logger.warning("leader lease unavailable", extra={"error": str(exc)})
            return False


async def run_as_leader(
    name: str, tick: Callable[[], Awaitable[object]], interval: float, *, lease: Lease | None = None
) -> None:
    lease = lease or Lease(name, ttl_seconds=max(10.0, interval * 3))
    while True:
        try:
            if await lease.hold():
                await tick()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("%s tick failed", name, extra={"error": str(exc)})
        await asyncio.sleep(interval)
