"""Waiting out short outages, and giving up when going on only costs money."""

import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from model_calls import (GIVE_UP_AFTER, GIVE_UP_AFTER_PER_REQUEST, SILENT_ANSWERS, CallBudget,  # noqa: E402
                         ModelCalls)


def error(status):
    return Exception(f"Error code: {status} - refused")


class Watch:
    def __init__(self, delays=(10, 40)):
        self.notices, self.waits, self.undone = [], [], 0
        self.calls = ModelCalls(self.notices.append, delays=delays, sleep=self._sleep)

    async def _sleep(self, seconds):
        self.waits.append(seconds)
        await asyncio.sleep(0)

    def perform(self, *results):
        """One agent's turn. Each attempt gets the next result; the last one repeats."""
        return asyncio.run(self.one(*results))

    async def one(self, *results):
        queue = list(results)

        async def call():
            await asyncio.sleep(0)
            return queue.pop(0) if len(queue) > 1 else queue[0]

        def undo():
            self.undone += 1

        return await self.calls.perform(call, undo)


def test_rate_limit_is_waited_out():
    watch = Watch()
    assert watch.perform(error(429), error(429), "ok") == "ok"
    assert [10 <= watch.waits[0] <= 20, 40 <= watch.waits[1] <= 80] == [True, True]
    assert watch.undone == 2
    assert (watch.calls.requests, watch.calls.failures, watch.calls.acted) == (1, 0, 1)
    assert [bool(text) for text in watch.notices] == [True, True, False]  # told, told longer, cleared
    assert watch.calls.verdict() is None


@pytest.mark.parametrize("failure", [error(401), error(402), error(400), Exception("Request timed out.")])
def test_errors_that_waiting_cannot_fix_return_at_once(failure):
    watch = Watch()
    assert watch.perform(failure) is failure
    assert (watch.waits, watch.notices, watch.undone, watch.calls.failures) == ([], [], 1, 1)


def test_after_one_call_waited_in_vain_later_calls_do_not_wait_again():
    watch = Watch()
    watch.perform(error(429))
    assert len(watch.waits) == 2 and watch.undone == 3
    watch.perform(error(429))
    assert len(watch.waits) == 2 and watch.undone == 4
    watch.perform("ok")
    watch.perform(error(429), "ok")
    assert len(watch.waits) == 3  # an answer restores the patience


def test_a_timeout_does_not_use_up_the_waiting():
    watch = Watch()
    watch.perform(Exception("Request timed out."))
    assert watch.perform(error(429), "ok") == "ok"


def test_calls_refused_together_share_one_notice_per_longer_wait():
    watch = Watch()

    async def round_of_five():
        await asyncio.gather(*(watch.one(error(429), error(429), "ok") for _ in range(5)))

    asyncio.run(round_of_five())
    assert [bool(text) for text in watch.notices] == [True, True, False]


def test_stops_after_enough_failures_in_a_row():
    watch = Watch()
    for _ in range(GIVE_UP_AFTER - 1):
        watch.perform(error(401))
        assert watch.calls.verdict() is None
    watch.perform(error(401))
    assert watch.calls.verdict().kind == "auth"
    assert watch.calls.verdict() is None  # a round without any call says nothing
    assert "401" in watch.calls.last_detail


def test_one_answer_resets_the_count():
    watch = Watch()
    for result in [error(401)] * (GIVE_UP_AFTER - 1) + ["ok"] + [error(401)] * (GIVE_UP_AFTER - 1):
        watch.perform(result)
        assert watch.calls.verdict() is None


@pytest.mark.parametrize("failure", [error(400), KeyError("a_tool_the_model_made_up")], ids=["refused", "unusable"])
def test_bad_requests_get_more_patience_once_the_model_has_answered(failure):
    watch = Watch()
    watch.perform("ok")
    watch.calls.verdict()
    for count in range(1, GIVE_UP_AFTER_PER_REQUEST + 1):
        watch.perform(failure)
        assert (watch.calls.verdict() is not None) == (count == GIVE_UP_AFTER_PER_REQUEST)


def test_a_model_that_never_uses_tools_stops_the_run():
    watch = Watch()
    for _ in range(SILENT_ANSWERS - 1):
        watch.perform(None)
    assert watch.calls.verdict() is None
    watch.perform(None)
    assert watch.calls.verdict().kind == "no_tools"


def test_budget_is_shared_and_never_exceeded():
    budget = CallBudget(10)
    assert [budget.take(n) for n in (4, 4, 4, 2, 1)] == [True, True, False, True, False]
    assert budget.used == 10
    for unlimited in (None, 0, -1):
        assert CallBudget(unlimited).take(10**9)


def test_an_answer_that_cannot_be_used_is_not_reported_as_a_crash():
    """What camel raises for a tool the model made up, broken arguments, or an HTML page as the answer."""
    calls = ModelCalls(lambda text: None, delays=())

    async def made_up_tool():
        return KeyError("like")

    async def one_round():
        await asyncio.gather(*(calls.perform(made_up_tool) for _ in range(3)))

    asyncio.run(one_round())
    failure = calls.verdict()
    assert "意外退出" not in failure.summary and "无法使用" in failure.summary
    assert calls.last_detail == "'like'"
