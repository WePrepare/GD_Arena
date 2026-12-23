"""The LiveKit side: one audio track per AI seat, one stream per human track."""

import asyncio
import json
import logging
from collections.abc import AsyncIterator

from livekit import rtc
from livekit.agents.utils.codecs import AudioStreamDecoder

from services.panel_worker.hearing import SAMPLE_RATE

logger = logging.getLogger(__name__)

FRAME_SAMPLES = SAMPLE_RATE // 50  # 20 ms
FRAME_BYTES = FRAME_SAMPLES * 2


class LiveKitMedia:
    def __init__(self, room: rtc.Room, api=None) -> None:
        self.room = room
        self.api = api
        self._sources: dict[str, rtc.AudioSource] = {}

    async def _source(self, label: str) -> rtc.AudioSource:
        if label not in self._sources:
            source = rtc.AudioSource(SAMPLE_RATE, 1, queue_size_ms=200)
            track = rtc.LocalAudioTrack.create_audio_track(f"ai-{label}", source)
            await self.room.local_participant.publish_track(
                track, rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE)
            )
            self._sources[label] = source
        return self._sources[label]

    async def play(self, label: str, pcm: AsyncIterator[bytes]) -> None:
        source = await self._source(label)
        buffer = bytearray()
        async for chunk in pcm:
            buffer += chunk
            while len(buffer) >= FRAME_BYTES:
                frame = bytes(buffer[:FRAME_BYTES])
                del buffer[:FRAME_BYTES]
                await source.capture_frame(rtc.AudioFrame(frame, SAMPLE_RATE, 1, FRAME_SAMPLES))
        if buffer:
            padded = bytes(buffer).ljust(FRAME_BYTES, b"\0")
            await source.capture_frame(rtc.AudioFrame(padded, SAMPLE_RATE, 1, FRAME_SAMPLES))
        await source.wait_for_playout()

    async def decode(self, mp3: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
        decoder = AudioStreamDecoder(sample_rate=SAMPLE_RATE, num_channels=1, format="audio/mpeg")

        async def feed() -> None:
            try:
                async for chunk in mp3:
                    decoder.push(chunk)
            finally:
                decoder.end_input()

        feeding = asyncio.create_task(feed())
        try:
            async for frame in decoder:
                yield bytes(frame.data)
            await feeding
        finally:
            feeding.cancel()
            await decoder.aclose()

    async def stop(self) -> None:
        for source in self._sources.values():
            source.clear_queue()  # what is queued is never heard

    async def tell(self, message: dict) -> None:
        await self.room.local_participant.publish_data(json.dumps(message), reliable=True)

    async def remove(self, label: str) -> None:
        if self.api is None:
            return
        from livekit import api as lk

        await self.api.room.remove_participant(
            lk.RoomParticipantIdentity(room=self.room.name, identity=label)
        )

    def listen(self, track: rtc.Track, label: str, on_audio) -> asyncio.Task:
        async def pump() -> None:
            stream = rtc.AudioStream(track, sample_rate=SAMPLE_RATE, num_channels=1)
            try:
                async for event in stream:
                    await on_audio(label, bytes(event.frame.data))
            except Exception:
                logger.exception("listening failed", extra={"label": label})
            finally:
                await stream.aclose()

        return asyncio.create_task(pump(), name=f"listen-{label}")
