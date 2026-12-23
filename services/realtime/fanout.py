"""Share room frames between copies of the API through Redis pub/sub.

Each copy delivers to its own sockets and publishes the frame; every other copy
delivers it to theirs. Presence is a per-room counter in Redis, so "is this
student still connected anywhere?" has one answer. A Redis failure degrades to
single-copy behaviour and never breaks a room.
"""

import asyncio
import json
import logging
import uuid
from typing import Any

from services.common.redis_client import get_redis
from services.realtime.hub import Hub

logger = logging.getLogger(__name__)

CHANNEL_PREFIX = "gd:room:"
PRESENCE_PREFIX = "gd:presence:"
PRESENCE_TTL_SECONDS = 6 * 3600
INSTANCE_ID = uuid.uuid4().hex


class RedisFanout:
    def __init__(self, redis=None, instance_id: str = INSTANCE_ID) -> None:
        self._redis = redis
        self.instance_id = instance_id

    @property
    def redis(self):
        return self._redis or get_redis()

    async def publish(
        self, session_id: str, message: dict[str, Any], exclude_user: str | None
    ) -> None:
        envelope = {"origin": self.instance_id, "exclude": exclude_user, "message": message}
        try:
            await self.redis.publish(
                CHANNEL_PREFIX + session_id, json.dumps(envelope, default=str)
            )
        except Exception as exc:
            logger.warning("room fan-out failed", extra={"error": str(exc)})

    async def deliver(self, hub: Hub, channel: str, raw: str) -> int:
        """Hand one published frame to this copy's sockets (skipping our own)."""
        envelope = json.loads(raw)
        if envelope.get("origin") == self.instance_id:
            return 0
        return await hub.deliver_local(
            channel.removeprefix(CHANNEL_PREFIX),
            envelope["message"],
            exclude_user=envelope.get("exclude"),
        )

    async def run(self, hub: Hub) -> None:
        """Subscribe until cancelled, reconnecting after any Redis failure."""
        while True:
            try:
                pubsub = self.redis.pubsub()
                await pubsub.psubscribe(CHANNEL_PREFIX + "*")
                async for item in pubsub.listen():
                    if item.get("type") == "pmessage":
                        await self.deliver(hub, item["channel"], item["data"])
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("room subscription lost", extra={"error": str(exc)})
                await asyncio.sleep(2.0)

    async def presence(self, session_id: str, user_id: str, delta: int) -> None:
        try:
            key = PRESENCE_PREFIX + session_id
            await self.redis.hincrby(key, user_id, delta)
            await self.redis.expire(key, PRESENCE_TTL_SECONDS)
        except Exception as exc:
            logger.warning("presence update failed", extra={"error": str(exc)})

    async def present(self, session_id: str, user_id: str) -> bool:
        try:
            return int(await self.redis.hget(PRESENCE_PREFIX + session_id, user_id) or 0) > 0
        except Exception:
            return False
