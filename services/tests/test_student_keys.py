"""Whose Groq key pays for Group Discussion's model and speech calls.

With `STUDENT_KEYS=required` the platform's key is never used: a call goes out on
the paying student's own key, or not at all. Only the network is faked here.
"""

import uuid

import httpx
import pytest
from ai_core import student_keys as keys
from openai import AsyncOpenAI

from services.ai_platform.bridge import platform_email
from services.common.config import settings
from services.llm import LLMError, set_llm_provider, student
from services.llm.openai_provider import OpenAIProvider
from services.llm.stub_provider import StubLLM
from services.speech.stt import OpenAICompatibleSTT

GROQ = "https://api.groq.com/openai/v1"
SCHEMA = {
    "type": "object",
    "properties": {"ok": {"type": "boolean"}},
    "required": ["ok"],
    "additionalProperties": False,
}
PRACTICE = {
    "topic": "Should attendance be optional?",
    "personas": [{"preset": "arjun"}, {"preset": "bhavana"}],
}


@pytest.fixture
def saved(monkeypatch) -> dict[str, str]:
    """The keys students have saved, as M04 would answer."""
    keys_by_student: dict[str, str] = {"asha": "gsk-asha", "ravi": "gsk-ravi"}
    monkeypatch.setattr(
        keys, "lookup", lambda who: keys.Lookup(key=keys_by_student.get(str(who)))
    )
    return keys_by_student


@pytest.fixture
def required(monkeypatch, saved):
    monkeypatch.setenv("STUDENT_KEYS", "required")


def _provider(sent: list[str], *, base_url: str = GROQ, refuse: str = "") -> OpenAIProvider:
    """A real provider whose requests stop at a fake vendor that notes the key used."""

    def vendor(request: httpx.Request) -> httpx.Response:
        key = request.headers["authorization"].removeprefix("Bearer ")
        sent.append(key)
        if key == refuse:
            return httpx.Response(429, headers={"retry-after": "3600"}, json={"error": {}})
        return httpx.Response(
            200,
            json={
                "id": "c1",
                "object": "chat.completion",
                "created": 0,
                "model": "m",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": '{"ok": true}'},
                    }
                ],
            },
        )

    provider = OpenAIProvider(model="m", api_key="gsk-platform", base_url=base_url, max_retries=1)
    provider._client = AsyncOpenAI(
        api_key="gsk-platform",
        base_url=base_url,
        max_retries=0,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(vendor)),
    )
    return provider


async def _ask(provider: OpenAIProvider):
    return await provider.complete_json(system="s", prompt="p", schema=SCHEMA)


async def test_a_students_call_goes_out_on_their_own_key(required):
    sent: list[str] = []
    with student.paying("asha"):
        await _ask(_provider(sent))
    assert sent == ["gsk-asha"]


@pytest.mark.parametrize("who", ["no-key-saved", None])
async def test_required_sends_nothing_without_a_students_key(required, who):
    sent: list[str] = []
    with student.paying(who), pytest.raises(LLMError, match="Settings"):
        await _ask(_provider(sent))
    assert sent == []


async def test_required_never_uses_another_vendors_platform_key(required):
    sent: list[str] = []
    with student.paying("asha"), pytest.raises(LLMError):
        await _ask(_provider(sent, base_url="https://other.example/v1"))
    assert sent == []


@pytest.mark.parametrize("who", ["no-key-saved", None])
async def test_prefer_falls_back_to_the_platforms_key(monkeypatch, saved, who):
    monkeypatch.setenv("STUDENT_KEYS", "prefer")
    sent: list[str] = []
    with student.paying(who):
        await _ask(_provider(sent))
    assert sent == ["gsk-platform"]


async def test_one_students_used_up_allowance_does_not_stop_another(required):
    sent: list[str] = []
    provider = _provider(sent, refuse="gsk-asha")
    with student.paying("asha"), pytest.raises(LLMError):
        await _ask(provider)
    with student.paying("ravi"):
        await _ask(provider)
    assert sent[-1] == "gsk-ravi"


@pytest.fixture
def speech(monkeypatch) -> list[str]:
    """Speech-to-text requests stop at a fake vendor; returns the keys it saw."""
    sent: list[str] = []

    def vendor(request: httpx.Request) -> httpx.Response:
        sent.append(request.headers["authorization"].removeprefix("Bearer "))
        return httpx.Response(200, json={"text": "hello there everyone"})

    real = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kw: real(transport=httpx.MockTransport(vendor), **kw),
    )
    return sent


async def test_speech_to_text_uses_the_students_key(required, speech):
    with student.paying("asha"):
        await OpenAICompatibleSTT("gsk-platform", "whisper", GROQ).transcribe(b"x")
    assert speech == ["gsk-asha"]


async def test_speech_to_text_sends_nothing_without_a_key(required, speech):
    with student.paying("no-key-saved"), pytest.raises(RuntimeError):
        await OpenAICompatibleSTT("gsk-platform", "whisper", GROQ).transcribe(b"x")
    assert speech == []


# ------------------------------------------------------------------ who is paying


async def _platform_auth(client, monkeypatch, subject: str) -> dict:
    monkeypatch.setattr(settings, "platform_bridge", True)
    response = await client.post(
        "/api/v1/auth/platform", headers={"X-Candidate-Id": subject, "X-Role": "student"}
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


@pytest.fixture
def groq_deployment(monkeypatch):
    monkeypatch.setattr(settings, "llm_provider", "openai")
    monkeypatch.setattr(settings, "openai_base_url", GROQ)


async def test_practice_is_refused_with_how_to_add_a_key(
    client, monkeypatch, required, groq_deployment
):
    auth = await _platform_auth(client, monkeypatch, "no-key-saved")
    response = await client.post("/api/v1/practice", json=PRACTICE, headers=auth)
    assert response.status_code == 403, response.text
    error = response.json()["error"]
    assert error["code"] == "student_key_needed"
    assert "Settings" in error["message"]


@pytest.mark.parametrize(("who", "mode"), [("asha", "required"), ("no-key-saved", "prefer")])
async def test_practice_opens_when_there_is_a_key_to_use(
    client, monkeypatch, saved, groq_deployment, who, mode
):
    monkeypatch.setenv("STUDENT_KEYS", mode)
    auth = await _platform_auth(client, monkeypatch, who)
    response = await client.post("/api/v1/practice", json=PRACTICE, headers=auth)
    assert response.status_code == 201, response.text


class Recorder(StubLLM):
    """The offline model, noting who was paying at each call."""

    def __init__(self) -> None:
        super().__init__()
        self.payers: list[str | None] = []

    async def complete_json(self, **kwargs):
        self.payers.append(student.payer())
        return await super().complete_json(**kwargs)


async def test_a_signed_in_request_is_paid_for_by_that_student(client, monkeypatch):
    auth = await _platform_auth(client, monkeypatch, "asha")
    seen: list[str | None] = []
    from services.practice import router as practice_router

    real = practice_router.get_tts_provider
    monkeypatch.setattr(
        practice_router, "get_tts_provider", lambda: (seen.append(student.payer()), real())[1]
    )
    await client.get("/api/v1/practice/personas", headers=auth)
    assert seen == ["asha"]
    assert platform_email("asha")  # the subject is read back from this address


async def test_background_work_is_paid_for_by_the_sessions_host(
    client, monkeypatch, session_factory
):
    auth = await _platform_auth(client, monkeypatch, "asha")
    created = await client.post("/api/v1/practice", json=PRACTICE, headers=auth)
    assert created.status_code == 201, created.text

    from services.session import repository as session_repo

    async with session_factory() as db:
        gd = await session_repo.get_session_by_id(db, uuid.UUID(created.json()["id"]))
        assert await student.host_of(db, gd) == "asha"


async def test_the_observer_and_the_evaluation_run_as_the_host(
    client, monkeypatch, session_factory
):
    from services.observer import service as observer
    from services.session import repository as session_repo
    from services.session.state import SessionState

    auth = await _platform_auth(client, monkeypatch, "asha")
    created = await client.post("/api/v1/practice", json=PRACTICE, headers=auth)
    assert created.status_code == 201, created.text
    seen: list[str | None] = []

    async def note_payer(db, gd, **_kwargs):
        seen.append(student.payer())
        return 0

    async with session_factory() as db:
        gd = await session_repo.get_session_by_id(db, uuid.UUID(created.json()["id"]))
        gd.state = SessionState.LIVE
        await db.commit()
    monkeypatch.setattr(observer, "process_pending_chunks", note_payer)
    set_llm_provider(StubLLM())
    await observer._tick(session_factory)
    assert seen == ["asha"]
    assert student.payer() is None


async def test_the_practice_room_is_paid_for_by_its_student(client, monkeypatch, session_factory):
    from services.practice.engine import PracticeRoom

    auth = await _platform_auth(client, monkeypatch, "asha")
    created = await client.post("/api/v1/practice", json=PRACTICE, headers=auth)
    assert created.status_code == 201, created.text

    async def ignore(_):
        pass

    room = PracticeRoom(
        session_factory, uuid.UUID(created.json()["id"]), "Asha", ignore, ignore
    )
    assert student.payer() is None
    await room.load()
    assert student.payer() == "asha"
    await room.close()


async def test_an_evaluation_job_is_paid_for_by_the_host(client, monkeypatch, session_factory):
    from services.evaluation import service as evaluation

    auth = await _platform_auth(client, monkeypatch, "asha")
    created = await client.post("/api/v1/practice", json=PRACTICE, headers=auth)
    assert created.status_code == 201, created.text
    seen: list[str | None] = []

    async def note_payer(db, job):
        seen.append(student.payer())
        return job

    monkeypatch.setattr(evaluation, "_run_job", note_payer)

    class Job:
        session_id = uuid.UUID(created.json()["id"])

    async with session_factory() as db:
        await evaluation.run_job(db, Job())
    assert seen == ["asha"]
    assert student.payer() is None
