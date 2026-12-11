"""LiveKit Agents worker: `python -m services.panel_worker start`.

Every new room gets a job. Rooms whose session does not ask for AI seats are
left at once. On shutdown the worker drains: it finishes its rooms first.
"""

import asyncio
import json
import logging
import uuid

from livekit import rtc
from livekit.agents import AutoSubscribe, JobContext, WorkerOptions, cli

from services.common.config import settings
from services.common.db import SessionFactory
from services.common.logging import configure_logging
from services.panel_worker.livekit_media import LiveKitMedia
from services.panel_worker.room import PanelRoom

logger = logging.getLogger(__name__)

DRAIN_SECONDS = 20 * 60


async def entrypoint(ctx: JobContext) -> None:
    configure_logging(settings.log_level)
    try:
        session_id = uuid.UUID(ctx.job.room.name.removeprefix("gd-"))
    except ValueError:
        return
    media = LiveKitMedia(ctx.room, ctx.api)
    panel = PanelRoom(session_id, SessionFactory, media)
    if not await panel.load():
        ctx.shutdown(reason="no AI seats in this room")
        return
    listening: dict[str, asyncio.Task] = {}
    events: set[asyncio.Task] = set()

    def later(coroutine) -> None:
        task = asyncio.create_task(coroutine)
        events.add(task)
        task.add_done_callback(events.discard)

    @ctx.room.on("track_subscribed")
    def on_track(track: rtc.Track, publication, participant: rtc.RemoteParticipant) -> None:
        if track.kind == rtc.TrackKind.KIND_AUDIO and participant.identity in panel.names:
            listening[participant.identity] = media.listen(
                track, participant.identity, panel.on_audio
            )

    @ctx.room.on("participant_connected")
    def on_join(participant: rtc.RemoteParticipant) -> None:
        later(panel.on_join(participant.identity, participant.name or participant.identity))

    @ctx.room.on("participant_disconnected")
    def on_leave(participant: rtc.RemoteParticipant) -> None:
        if task := listening.pop(participant.identity, None):
            task.cancel()
        later(panel.on_leave(participant.identity))

    @ctx.room.on("data_received")
    def on_data(packet: rtc.DataPacket) -> None:
        if packet.participant is None:
            return
        try:
            message = json.loads(packet.data)
        except ValueError:
            return
        if isinstance(message, dict):
            later(panel.on_data(packet.participant.identity, message))

    await ctx.connect(auto_subscribe=AutoSubscribe.AUDIO_ONLY)
    try:
        await panel.run()
    finally:
        for task in listening.values():
            task.cancel()
        ctx.shutdown(reason="discussion over")


if __name__ == "__main__":
    settings.require_real_secrets()
    cli.run_app(
        WorkerOptions(
            entrypoint_fnc=entrypoint,
            ws_url=settings.livekit_url,
            api_key=settings.livekit_api_key,
            api_secret=settings.livekit_api_secret,
            drain_timeout=DRAIN_SECONDS,
        )
    )
