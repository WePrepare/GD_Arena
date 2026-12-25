"""Whose Groq key pays for a model or speech call (Platform_Core `ai_core.student_keys`).

`STUDENT_KEYS=prefer` (default) uses the student's saved key and else the
platform's. `required` uses the student's key or nothing: a call nobody is paying
for is not made, so a path that forgets to say who is paying degrades to the
offline fallbacks and never spends the platform's key. `off` is the platform's key.

Who is paying is the student signed in to the request, or, for the live room and
the background loops, the host of the session.
"""

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from ai_core import student_keys

from services.common.errors import PermissionDeniedError
from services.llm.base import LLMError

#: The platform's subject for the student paying, or None.
_payer: ContextVar[str | None] = ContextVar("gd_payer", default=None)

HOW_TO_ADD = "Add your free Groq key in Settings, then try again."


class NoStudentKey(LLMError):
    """There is no key this call may use."""

    def __init__(self) -> None:
        super().__init__(f"No Groq key to use for this student. {HOW_TO_ADD}")


class StudentKeyNeeded(PermissionDeniedError):
    """The student has to add a key before this will work (HTTP 403)."""

    code = "student_key_needed"


def payer() -> str | None:
    return _payer.get()


def set_payer(subject: str | None) -> None:
    """For the rest of this request or connection, and the tasks it starts."""
    _payer.set(subject)


@contextmanager
def paying(subject: str | None) -> Iterator[None]:
    token = _payer.set(subject)
    try:
        yield
    finally:
        _payer.reset(token)


async def host_of(db, gd) -> str | None:
    """The platform student who opened this session, if the platform made the account."""
    # Imported here: both import packages that import this one.
    from services.ai_platform.bridge import platform_subject
    from services.auth import repository as auth_repo

    user = await auth_repo.get_user_by_id(db, gd.host_id)
    return platform_subject(user.email) if user else None


async def key_for(platform_key: str | None, base_url: str | None) -> str | None:
    """The key this call may use. Raises `NoStudentKey` rather than spend the
    platform's when `STUDENT_KEYS=required`."""
    if student_keys.mode() == "off":
        return platform_key
    # Students save Groq keys only, so no other vendor can be paid for by one.
    if (who := payer()) and "api.groq.com" in (base_url or ""):
        found = await asyncio.to_thread(student_keys.lookup, who)
        if found.key:
            return found.key
    if student_keys.required():
        raise NoStudentKey()
    return platform_key


async def require_key(base_url: str | None) -> None:
    """Tell the student before they start, not by a silent panel afterwards."""
    try:
        await key_for(None, base_url)
    except NoStudentKey:
        raise StudentKeyNeeded(
            f"Group discussion runs on your own Groq key. {HOW_TO_ADD}"
        ) from None
