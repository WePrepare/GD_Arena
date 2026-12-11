"""Transcribe each speaker's audio again, accurately, before it is scored.

The live transcript feeds captions and the scheduler; only this second one is
used for evaluation when it exists. A failure leaves the live transcript in place.
"""

import logging
import uuid

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from services.common.config import settings
from services.common.storage import get_object_store
from services.speech import repository as repo
from services.speech.chunking import chunk_index_for
from services.speech.models import TranscriptSegmentRow
from services.speech.stt import STTProvider

logger = logging.getLogger(__name__)


def accurate_provider() -> STTProvider | None:
    if not settings.stt_accurate_model:
        return None
    from services.speech.stt import OpenAICompatibleSTT

    return OpenAICompatibleSTT(
        settings.openai_api_key or settings.llm_api_key,
        settings.stt_accurate_model,
        settings.openai_base_url,
    )


async def run(
    session: AsyncSession, session_id: uuid.UUID, hint: str, provider: STTProvider | None = None
) -> int:
    """Returns how many second-pass lines were written."""
    provider = provider or accurate_provider()
    if provider is None:
        return 0
    store = get_object_store()
    written: list[TranscriptSegmentRow] = []
    failed: set[str] = set()
    for chunk in await repo.list_audio_chunks(session, session_id):
        label = chunk.candidate_label
        try:
            audio = await store.get(chunk.storage_key)
            result = await provider.transcribe(audio, hint=hint)
        except Exception as exc:
            logger.warning("second pass failed", extra={"label": label, "error": str(exc)})
            failed.add(label)
            continue
        for u in result.utterances:
            if not u.text.strip():
                continue
            start = chunk.start + u.start
            written.append(
                TranscriptSegmentRow(
                    session_id=session_id,
                    candidate_label=label,
                    start=start,
                    end=max(start, chunk.start + u.end),
                    text=u.text.strip(),
                    confidence=u.confidence,
                    chunk_index=chunk_index_for(start),
                    pass_no=2,
                )
            )
    # A speaker is replaced only when every one of their chunks was heard again.
    written = [r for r in written if r.candidate_label not in failed]
    await session.execute(
        delete(TranscriptSegmentRow).where(
            TranscriptSegmentRow.session_id == session_id, TranscriptSegmentRow.pass_no == 2
        )
    )
    session.add_all(written)
    await session.flush()
    return len(written)
