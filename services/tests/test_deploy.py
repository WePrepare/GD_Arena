"""Running as several services: AWS adapters, fan-out, leases, claims, sign-up roles."""

import io
import json

from httpx import AsyncClient

from services.common.config import settings
from services.common.contracts import EvaluationJob, EvaluationVersions
from services.common.leader import Lease
from services.common.s3 import S3Store
from services.evaluation import queue, sqs_queue
from services.evaluation import repository as eval_repo
from services.llm.base import LLMError, LLMResult
from services.llm.fallback import FallbackProvider
from services.realtime.fanout import CHANNEL_PREFIX, RedisFanout
from services.realtime.hub import Connection, Hub
from services.speech import tts


class FakeS3:
    def __init__(self):
        self.objects = {}

    def put_object(self, *, Bucket, Key, Body, **_):
        self.objects[Key] = Body

    def get_object(self, *, Bucket, Key):
        return {"Body": io.BytesIO(self.objects[Key])}

    def head_object(self, *, Bucket, Key):
        if Key not in self.objects:
            error = Exception("missing")
            error.response = {"Error": {"Code": "404"}}
            raise error

    def delete_object(self, *, Bucket, Key):
        self.objects.pop(Key, None)


async def test_s3_store_round_trip():
    store = S3Store("bucket", client=FakeS3())
    await store.put("a/b", b"data")
    assert await store.exists("a/b")
    assert await store.get("a/b") == b"data"
    await store.delete("a/b")
    assert not await store.exists("a/b")


class FakeSQS:
    def __init__(self):
        self.messages, self.deleted, self.released, self.dead = [], [], [], []

    def send_message(self, *, QueueUrl, MessageBody):
        (self.dead if QueueUrl == "dead" else self.messages).append(MessageBody)
        return {"MessageId": "1"}

    def receive_message(self, **_):
        return {
            "Messages": [
                {"ReceiptHandle": "r", "Body": body, "Attributes": {"ApproximateReceiveCount": "3"}}
                for body in self.messages
            ]
        }

    def delete_message(self, *, QueueUrl, ReceiptHandle):
        self.deleted.append(ReceiptHandle)

    def change_message_visibility(self, **kwargs):
        self.released.append(kwargs["ReceiptHandle"])


def _job():
    return EvaluationJob(
        session_id="s",
        evaluation_version=1,
        topic="t",
        gd_type="general",
        rubric={},
        versions=EvaluationVersions(rubric_version="1", prompt_version="1", agent_version="1"),
    )


async def test_sqs_queue_sends_reads_and_dead_letters_the_third_failure(monkeypatch):
    fake = FakeSQS()
    sqs_queue.set_client(fake)
    monkeypatch.setattr(settings, "queue_backend", "sqs")
    monkeypatch.setattr(settings, "sqs_queue_url", "main")
    monkeypatch.setattr(settings, "sqs_dead_letter_url", "dead")
    try:
        assert await queue.enqueue(_job()) == "1"
        [queued] = await queue.read("consumer")
        assert queued.job.session_id == "s" and queued.attempts == 2
        assert await queue.retry(queued, "boom") is False
        assert json.loads(fake.dead[0])["error"] == "boom"
        assert fake.deleted == ["r"]
    finally:
        sqs_queue.set_client(None)


async def test_polly_streams_audio_with_a_distinct_voice():
    seen = {}

    class FakePolly:
        def synthesize_speech(self, **kwargs):
            seen.update(kwargs)
            return {"AudioStream": io.BytesIO(b"x" * 5000)}

    provider = tts.PollyTTS(client=FakePolly(), engine="neural")
    chunks = [c async for c in provider.pcm("hello", "cjVigY5qzO86Huf0OWal")]
    assert b"".join(chunks) == b"x" * 5000
    assert seen["VoiceId"] == "Arthur" and seen["OutputFormat"] == "pcm"


def test_edge_voices_are_never_used_by_a_deployed_copy(monkeypatch):
    monkeypatch.setattr(settings, "tts_provider", "edge")
    monkeypatch.setattr(settings, "app_env", "prod")
    monkeypatch.setattr(tts, "PollyTTS", tts.StubTTS)
    tts.set_tts_provider(None)
    try:
        assert not isinstance(tts.get_tts_provider(), tts.EdgeTTS)
    finally:
        tts.set_tts_provider(None)


class FakeBus:
    """publish / presence, shared by two pretend copies."""

    def __init__(self):
        self.published, self.hashes = [], {}

    async def publish(self, channel, data):
        self.published.append((channel, data))

    async def hincrby(self, key, field, delta):
        room = self.hashes.setdefault(key, {})
        room[field] = room.get(field, 0) + delta

    async def hget(self, key, field):
        return self.hashes.get(key, {}).get(field)

    async def expire(self, key, seconds):
        pass


class FakeSocket:
    def __init__(self):
        self.sent = []

    async def send_json(self, message):
        self.sent.append(message)


async def test_a_frame_reaches_sockets_on_the_other_copy_once():
    bus = FakeBus()
    here, there = Hub(), Hub()
    here.fanout, there.fanout = RedisFanout(bus, "one"), RedisFanout(bus, "two")
    mine, theirs = FakeSocket(), FakeSocket()
    await here.connect(Connection(mine, "room", "u1", "A"))
    other = Connection(theirs, "room", "u2", "B")
    await there.connect(other)

    await here.broadcast("room", {"type": "X"})
    [(channel, raw)] = bus.published
    assert channel == CHANNEL_PREFIX + "room"
    assert await here.fanout.deliver(here, channel, raw) == 0  # our own: not twice
    assert await there.fanout.deliver(there, channel, raw) == 1
    assert mine.sent == theirs.sent == [{"type": "X"}]

    assert await here.present_anywhere("room", "u2")
    await there.disconnect(other)
    assert not await here.present_anywhere("room", "u2")


async def test_only_one_copy_holds_a_lease():
    class FakeLock:
        value = None

        async def set(self, key, token, nx, px):
            if self.value is None:
                self.value = token
                return True
            return False

        async def eval(self, script, keys, key, token, ttl):
            return 1 if self.value == token else 0

    redis = FakeLock()
    first, second = Lease("t", redis=redis), Lease("t", redis=redis)
    assert await first.hold()
    assert not await second.hold()
    assert await first.hold()


async def test_the_second_vendor_answers_when_the_first_fails():
    class Broken:
        name, model = "openai", "a"

        async def complete_json(self, **_):
            raise LLMError("down")

    class Fine:
        name, model = "openai", "b"

        async def complete_json(self, **_):
            return LLMResult(data={"ok": True}, model="b")

    result = await FallbackProvider(Broken(), Fine()).complete_json(
        system="", prompt="", schema={}
    )
    assert result.model == "b"


async def test_a_job_is_claimed_by_one_worker(gd_session, session_factory):
    import uuid

    from services.evaluation.models import EvaluationJob as Row

    async with session_factory() as db:
        row = Row(
            session_id=uuid.UUID(gd_session["id"]),
            gd_type="general",
            rubric={},
            rubric_version="1",
            prompt_version="1",
            agent_version="1",
        )
        db.add(row)
        await db.commit()
        assert await eval_repo.claim_job(db, row.id, 600)
        await db.commit()
        assert not await eval_repo.claim_job(db, row.id, 600)


async def test_a_deployed_sign_up_cannot_pick_a_staff_role(client: AsyncClient, monkeypatch):
    monkeypatch.setattr(settings, "open_role_registration", False)
    body = {"email": "x@example.com", "full_name": "X", "password": "long-enough-1"}
    refused = await client.post("/api/v1/auth/register", json={**body, "role": "admin"})
    assert refused.status_code == 403
    assert (await client.post("/api/v1/auth/register", json=body)).status_code == 201


async def test_the_synthetic_room_runs_against_the_api(client, session_factory, monkeypatch):
    from services import synthetic
    from services.common.config import settings
    from services.evaluation import repository as evaluation_repo
    from services.evaluation.worker import sweep
    from services.session import repository as session_repo
    from services.session.state import SessionState

    account = {"email": "synthetic@example.com", "password": "Synthetic-pass-1", "full_name": "Bot"}
    assert (await client.post("/api/v1/auth/register", json=account)).status_code == 201
    monkeypatch.setattr(settings, "synthetic_email", account["email"])
    monkeypatch.setattr(settings, "daily_session_cap", 1)

    async def heard(url, token):
        return True

    monkeypatch.setattr(synthetic, "_heard_the_panel", heard)
    real = synthetic.httpx.AsyncClient
    transport = client._transport
    monkeypatch.setattr(
        synthetic.httpx, "AsyncClient", lambda **kw: real(transport=transport, **kw)
    )
    for _ in range(2):  # the daily cap does not apply to it
        result = await synthetic.check("http://test", account["email"], account["password"])
        assert result["heard_panel"], result

    async with session_factory() as db:
        assert await sweep(db) == 0
        ended = await session_repo.list_sessions_in_state(db, SessionState.ENDED)
        assert len(ended) == 2
        assert [await evaluation_repo.latest_job(db, gd.id) for gd in ended] == [None, None]
