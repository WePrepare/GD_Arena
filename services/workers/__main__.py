"""Run one background role outside the API.

    python -m services.workers ticker       # session clock (one active copy)
    python -m services.workers observer     # rolling discussion state (one active copy)
    python -m services.workers evaluation   # report writing (any number of copies)
    python -m services.workers retention    # delete audio past its retention period (once)

The panel worker that joins LiveKit rooms is its own entry point:
`python -m services.panel_worker`.
"""

import argparse
import asyncio
import signal

from services.common.config import settings
from services.common.db import SessionFactory, engine
from services.common.leader import run_as_leader
from services.common.logging import configure_logging
from services.common.redis_client import close_redis
from services.privacy import booking
from services.realtime.hub import hub

ROLES = ("ticker", "observer", "evaluation", "retention")


async def run_role(role: str) -> None:
    if role == "ticker":
        from services.realtime.timer import TICK_SECONDS, _tick_once

        async def tick() -> None:
            await _tick_once(SessionFactory)
            async with SessionFactory() as db:
                await booking.open_due(db)
                await db.commit()

        await run_as_leader("ticker", tick, TICK_SECONDS)
    elif role == "observer":
        from services.observer import service as observer

        await run_as_leader("observer", lambda: observer._tick(SessionFactory), 5.0)
    elif role == "evaluation":
        from services.evaluation.worker import run_worker

        await run_worker(SessionFactory)
    else:
        from services.privacy.retention import purge_expired_audio

        async with SessionFactory() as db:
            await purge_expired_audio(db)
            await db.commit()


async def main(role: str) -> None:
    configure_logging(settings.log_level)
    settings.require_real_secrets()
    if settings.hub_fanout:
        from services.realtime.fanout import RedisFanout

        hub.fanout = RedisFanout()  # publish only: workers hold no sockets
    task = asyncio.create_task(run_role(role), name=f"worker-{role}")
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(signum, task.cancel)
        except NotImplementedError:  # Windows
            pass
    try:
        await task
    except asyncio.CancelledError:
        pass
    finally:
        await close_redis()
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("role", choices=ROLES)
    asyncio.run(main(parser.parse_args().role))
