"""A second model vendor behind the first, so one outage does not silence a room.

Any `LLMError` from the primary (including an exhausted allowance) is retried
once on the secondary; if that fails too the secondary's error is raised.
"""

import logging
from typing import Any

from services.llm.base import LLMError

logger = logging.getLogger(__name__)


class FallbackProvider:
    def __init__(self, primary, secondary) -> None:
        self._primary = primary
        self._secondary = secondary
        self.name = primary.name
        self.model = primary.model

    async def _call(self, method: str, **kwargs: Any):
        try:
            return await getattr(self._primary, method)(**kwargs)
        except LLMError as exc:
            logger.warning(
                "primary model failed, using the second vendor",
                extra={"model": self._primary.model, "error": str(exc)},
            )
            fallback = getattr(self._secondary, method, None)
            if fallback is None:
                raise
            return await fallback(**kwargs)

    async def complete_json(self, **kwargs: Any):
        return await self._call("complete_json", **kwargs)

    async def complete_with_tools(self, **kwargs: Any):
        return await self._call("complete_with_tools", **kwargs)

    def __getattr__(self, item: str) -> Any:
        value = getattr(self._primary, item)
        if item == "complete_text":

            async def complete_text(**kwargs: Any):
                return await self._call("complete_text", **kwargs)

            return complete_text
        return value
