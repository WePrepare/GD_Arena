"""Delete audio once it is past its retention period (NFR-17).

Daily: by `run_daily` inside a single-process copy, or by a scheduled
`python -m services.workers retention` where the loops run on their own.
"""

import asyncio
import logging
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from services.common.config import settings
from services.common.db import SessionFactory
from services.common.storage import get_object_store
from services.common.timeutil import utcnow
from services.session.models import GDSession
from services.speech.models import AudioChunk

logger = logging.getLogger(__name__)

DAY_SECONDS = 24 * 60 * 60.0


async def purge_expired_audio(session: AsyncSession) -> int:
    cutoff = utcnow() - timedelta(days=settings.audio_retention_days)
    result = await session.execute(
        select(AudioChunk)
        .join(GDSession, GDSession.id == AudioChunk.session_id)
        .where(GDSession.created_at < cutoff)
    )
    store = get_object_store()
    deleted = 0
    for chunk in list(result.scalars()):
        try:
            await store.delete(chunk.storage_key)
        except Exception as exc:
            logger.warning("audio delete failed", extra={"error": str(exc)})
            continue
        await session.delete(chunk)
        deleted += 1
    await session.flush()
    logger.info("retention run", extra={"audio_chunks_deleted": deleted})
    return deleted


async def run_daily(
    factory: async_sessionmaker[AsyncSession] | None = None, *, interval: float = DAY_SECONDS
) -> None:
    """At startup and then once a day; the privacy page promises students this date."""
    factory = factory or SessionFactory
    while True:
        try:
            async with factory() as db:
                await purge_expired_audio(db)
                await db.commit()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("retention run failed")
        await asyncio.sleep(interval)
