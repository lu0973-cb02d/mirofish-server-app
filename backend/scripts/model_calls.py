"""Watches one platform's model calls.

OASIS swallows every model error: an agent whose call failed simply does nothing, and a run
with a dead key ends as "completed" with nothing in it. This keeps the outcome of each call,
waits out short outages, and says when going on is pointless. No OASIS import, so the rules
can be tested on their own.
"""

from __future__ import annotations

import asyncio
import random
from typing import Any, Awaitable, Callable, Optional

from failure_text import NO_TOOLS, Failure, classify_call

# A stopped run cannot be resumed, so it is worth sitting out a few minutes of rate limiting.
# Each delay is stretched by up to double, so that calls refused together do not return together.
# The OpenAI client has already retried within seconds by the time an error gets here.
RETRY_DELAYS = (10, 40, 120, 240)
# One agent failing alone is not an outage; a round without an answer and this many failures in a row are.
GIVE_UP_AFTER = 3
# These blame the request rather than the service, so it takes more of them once others were answered.
_PER_REQUEST = {"rejected", "context", "filtered", "unusable"}
GIVE_UP_AFTER_PER_REQUEST = 15
# Answers without a single tool call, after which the model evidently cannot call tools.
SILENT_ANSWERS = 10


class CallBudget:
    """Optional ceiling on model calls, shared by the platforms of one run."""

    def __init__(self, limit: Optional[int] = None):
        self.limit = limit if limit and limit > 0 else None
        self.used = 0

    def take(self, count: int) -> bool:
        """Reserve calls for a round. False when the round would go over the limit."""
        if self.limit is not None and self.used + count > self.limit:
            return False
        self.used += count
        return True


class ModelCalls:
    def __init__(self, notify: Callable[[str], None], delays=RETRY_DELAYS,
                 sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep):
        self._notify = notify
        self._delays = tuple(delays)
        self._sleep = sleep
        self.requests = 0
        self.failures = 0
        self.answered = 0
        self.acted = 0
        self.last_failure: Optional[Failure] = None
        self.last_detail = ""
        self._streak = 0  # failed calls since the last answer
        self._judged = (0, 0)  # requests and answers at the last verdict
        self._given_up = False  # a call waited through every delay and nothing was answered meanwhile
        self._announced = 0  # longest wait announced since the last answer

    async def perform(self, call: Callable[[], Awaitable[Any]], undo: Callable[[], None] = lambda: None) -> Any:
        """Run one agent's action. ``call`` returns an exception object when the model failed.

        ``undo`` takes the unanswered observation out of the agent's memory. It would otherwise
        be sent, and paid for, again with every later call.
        """
        self.requests += 1
        answered_before = self.answered
        for delay in (*(() if self._given_up else self._delays), None):
            result = await call()
            if not isinstance(result, Exception):
                self._succeeded(acted=result is not None)
                return result
            undo()
            failure = classify_call(result)
            # A timeout has already cost the client's own retries, up to twelve minutes.
            if delay is None or not failure.retryable or failure.kind == "timeout":
                break
            if delay > self._announced:
                self._announced = delay
                self._notify(f"{failure.summary.split('。')[0].split('，')[0]}，{_span(delay * 2)}内自动重试。")
            await self._sleep(delay * random.uniform(1, 2))
        self.failures += 1
        self._streak += 1
        if failure.retryable and failure.kind != "timeout" and self.answered == answered_before:
            self._given_up = True
        self.last_failure, self.last_detail = failure, str(result)[:2000]
        return result

    def _succeeded(self, acted: bool) -> None:
        self.answered += 1
        self.acted += acted
        self._streak, self._given_up = 0, False
        self.end_wait()

    def end_wait(self) -> None:
        """Take back the notice about retrying: the service answered, or the run is over."""
        if self._announced:
            self._announced = 0
            self._notify("")

    def verdict(self) -> Optional[Failure]:
        """Called after every round: why the run should stop, or None to go on."""
        before, self._judged = self._judged, (self.requests, self.answered)
        if self.answered >= SILENT_ANSWERS and not self.acted:
            return NO_TOOLS
        if self.requests == before[0] or self.answered > before[1]:
            return None
        one_off = self.last_failure.kind in _PER_REQUEST and self.answered
        return self.last_failure if self._streak >= (GIVE_UP_AFTER_PER_REQUEST if one_off else GIVE_UP_AFTER) else None


def _span(seconds: float) -> str:
    return f"{int(seconds)} 秒" if seconds < 60 else f"{round(seconds / 60)} 分钟"
