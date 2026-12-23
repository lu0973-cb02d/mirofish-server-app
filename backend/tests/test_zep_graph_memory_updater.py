"""Writing a run's actions into its graph: nothing lost silently, nothing stored twice."""

import json
import threading
import time
from types import SimpleNamespace

import httpx
import pytest
from zep_cloud.core.api_error import ApiError

from app.services import zep_graph_memory_updater as module
from app.services.zep_graph_memory_updater import (
    AgentActivity,
    GraphWrites,
    ZepGraphMemoryManager,
    ZepGraphMemoryUpdater,
    count_missing,
)

TIMEOUT = httpx.ReadTimeout("no answer")
FULL = ApiError(status_code=429, headers={"Retry-After": "0"}, body="rate limited")


class Graph:
    """The few calls the updater makes. ``answers`` scripts graph.add: None stores the
    batch, an exception is raised, and ``("stored", error)`` stores it and raises anyway."""

    def __init__(self):
        self.episodes, self.answers, self.deleted, self.sent = [], [], [], []
        self.digested = True
        self.lookup_fails = None
        self.delete_fails = {}
        self.episode = SimpleNamespace(get=self._get, get_by_graph_id=self._latest, delete=self._delete)

    def add(self, *, data, metadata, **details):
        self.sent.append({"data": data, "metadata": metadata, **details})
        answer = self.answers.pop(0) if self.answers else None
        stored, error = answer if isinstance(answer, tuple) else (None if answer else "stored", answer)
        if stored:
            self.episodes.append(SimpleNamespace(uuid_=f"e{len(self.sent)}", content=data, metadata=metadata))
        if error:
            raise error
        return self.episodes[-1]

    def _get(self, uuid_):
        return SimpleNamespace(processed=self.digested)

    def _latest(self, graph_id, lastn=None):
        if self.lookup_fails:
            raise self.lookup_fails
        return SimpleNamespace(episodes=self.episodes[-lastn:])

    def _delete(self, uuid_):
        if uuid_ in self.delete_fails:
            raise self.delete_fails[uuid_]
        self.deleted.append(uuid_)
        self.episodes = [episode for episode in self.episodes if episode.uuid_ != uuid_]

    @property
    def texts(self):
        return [episode.content for episode in self.episodes]


@pytest.fixture
def run(monkeypatch, tmp_path):
    """A run whose actions go into the log and to the updater, the way the runner does it."""
    graph = Graph()
    monkeypatch.setattr(module, "get_zep_client", lambda: SimpleNamespace(graph=graph))
    for name, value in (("SEND_INTERVAL", 0), ("LOOKUP_DELAY", 0), ("REFUSED_WAITS", (0.01,))):
        monkeypatch.setattr(ZepGraphMemoryUpdater, name, value)
    updaters = []

    def updater(**options):
        updaters.append(ZepGraphMemoryUpdater("sim-1", "graph-1", str(tmp_path), **options))
        return updaters[-1]

    def act(target, *numbers, platform="twitter", **fields):
        (tmp_path / platform).mkdir(exist_ok=True)
        for number in numbers:
            record = {"round": number, "agent_id": number, "agent_name": f"角色{number}", "success": True,
                      "action_type": "CREATE_POST", "action_args": {"content": f"第{number}条"},
                      "timestamp": "2026-07-22T12:00:00+08:00", **fields}
            with open(tmp_path / platform / "actions.jsonl", "a", encoding="utf-8") as log:
                log.write(json.dumps(record, ensure_ascii=False) + "\n")
            if target is not None:
                target.add(record, platform)

    yield SimpleNamespace(graph=graph, updater=updater, act=act, directory=str(tmp_path),
                          writes=lambda: GraphWrites.load(str(tmp_path)))
    for item in updaters:
        item.hurry()


def _finish(updater):
    started = time.monotonic()
    result = updater.stop()
    assert time.monotonic() - started < 10
    return result


def test_the_last_few_actions_are_sent_when_the_run_ends(run):
    updater = run.updater()
    updater.start()
    run.act(updater, 1, 2, 3, 4, 5, 6)
    run.act(updater, 7, platform="reddit")

    result = _finish(updater)

    assert result == module.GraphResult() and result.notice() == ""
    assert "\n".join(run.graph.texts).count("第") == 7
    assert {item["metadata"]["platform"] for item in run.graph.sent} == {"twitter", "reddit"}
    assert run.writes().handled == {"twitter": 6, "reddit": 1} and run.writes().missing == []
    assert run.writes().episodes == [episode.uuid_ for episode in run.graph.episodes]


def test_a_slow_write_does_not_hold_up_the_run(run):
    release = threading.Event()
    add = run.graph.add
    run.graph.add = lambda **kwargs: release.wait(5) and add(**kwargs)
    updater = run.updater()
    updater.start()
    run.act(updater, *range(5))
    started = time.monotonic()
    run.act(updater, *range(5, 60))
    assert time.monotonic() - started < 1
    release.set()
    assert _finish(updater).missing == 0
    # What piled up in the meantime went out in larger batches.
    assert max(item["metadata"]["activity_count"] for item in run.graph.sent) == updater.CATCH_UP_SIZE


def test_an_episode_says_where_it_comes_from_and_stays_below_the_size_limit(run):
    updater = run.updater()
    updater.start()
    run.act(updater, 1, action_args={"content": "长" * 20_000})
    run.act(updater, 2, action_args={"content": "短"})
    _finish(updater)

    assert [len(item["data"]) <= updater.MAX_EPISODE_CHARS for item in run.graph.sent] == [True, True]
    assert run.graph.sent[0]["data"].endswith("[truncated by MiroFish]")
    first = run.graph.sent[0]
    assert first["created_at"] == "2026-07-22T12:00:00+08:00"
    assert first["source_description"] == "MiroFish simulation activity batch"
    assert first["metadata"] == {"source": "mirofish_simulation", "simulation_id": "sim-1", "platform": "twitter",
                                 "activity_count": 1, "first_round": 1, "last_round": 1, "agent_ids": "1",
                                 "action_types": "CREATE_POST"}


def test_what_did_not_happen_is_not_written(run):
    updater = run.updater()
    updater.start()
    run.act(updater, 1, success=False)
    run.act(updater, 2, action_type="DO_NOTHING")
    run.act(updater, 3, event_type="round_end")
    assert _finish(updater).missing == 0
    assert run.graph.sent == []


@pytest.mark.parametrize("refusal", [FULL, httpx.ConnectError("refused")])
def test_a_refused_batch_waits_and_goes_out_again(run, refusal):
    run.graph.answers = [refusal, refusal]
    updater = run.updater()
    updater.start()
    run.act(updater, *range(5))
    assert _finish(updater).missing == 0
    assert len(run.graph.sent) == 3 and len(run.graph.episodes) == 1


def test_a_batch_zep_turns_down_is_counted_and_the_rest_goes_on(run):
    run.graph.answers = [ApiError(status_code=403, body="no access")]
    updater = run.updater()
    updater.start()
    run.act(updater, *range(10))
    result = _finish(updater)
    assert (result.missing, len(run.graph.episodes)) == (5, 1)
    assert "有 5 条动作没写进图谱（Zep 密钥失效或没有权限）" in result.notice()
    assert count_missing(run.directory) == 5


def test_no_answer_but_stored_is_found_and_not_sent_twice(run):
    run.graph.answers = [("stored", TIMEOUT)]
    updater = run.updater()
    updater.start()
    run.act(updater, *range(5))
    assert _finish(updater).missing == 0
    assert len(run.graph.sent) == 1 and run.writes().episodes == ["e1"]


@pytest.mark.parametrize("error", [TIMEOUT, ApiError(status_code=503, body="oops")])
def test_no_answer_and_not_found_is_left_to_the_user(run, error):
    run.graph.answers = [error]
    updater = run.updater()
    updater.start()
    run.act(updater, *range(5))
    assert _finish(updater).missing == 5
    assert len(run.graph.sent) == 1  # sending it again on our own might store it twice
    assert run.writes().missing[0]["unsure"] is True


def test_hurry_ends_the_wait_for_a_service_that_keeps_refusing(run, monkeypatch):
    monkeypatch.setattr(ZepGraphMemoryUpdater, "REFUSED_WAITS", (60,))
    run.graph.answers = [ApiError(status_code=429, headers={}, body="")] * 50
    updater = run.updater()
    updater.start()
    run.act(updater, *range(7))
    stopping = threading.Thread(target=updater.stop)
    stopping.start()
    stopping.join(0.5)
    assert stopping.is_alive()
    updater.hurry()
    stopping.join(5)
    assert not stopping.is_alive()
    assert count_missing(run.directory) == 7
    assert [item["unsure"] for item in run.writes().missing] == [False]


def test_actions_after_the_end_are_missing_not_lost(run):
    updater = run.updater()
    updater.start()
    _finish(updater)
    run.act(updater, 1, 2)
    assert run.graph.sent == [] and count_missing(run.directory) == 2


def test_a_retry_sends_only_what_is_not_there(run):
    refused, unsure = ApiError(status_code=403, body=""), TIMEOUT
    run.graph.answers = [None, refused, unsure]
    updater = run.updater()
    updater.start()
    run.act(updater, *range(15))
    assert _finish(updater).missing == 10
    # The third batch did arrive, later than we looked.
    late = run.graph.sent[2]
    run.graph.episodes.append(SimpleNamespace(uuid_="late", content=late["data"], metadata=late["metadata"]))
    run.act(None, 15, 16)  # logged after the engine had gone

    again = run.updater(resume=True)
    again.start()
    assert _finish(again).missing == 0

    text = "\n".join(run.graph.texts)
    assert [text.count(f"第{number}条") for number in range(17)] == [1] * 17
    assert set(run.writes().episodes) == {episode.uuid_ for episode in run.graph.episodes}


def test_a_retry_leaves_unclear_batches_alone_while_zep_cannot_be_asked(run):
    run.graph.answers = [TIMEOUT]
    updater = run.updater()
    updater.start()
    run.act(updater, *range(5))
    _finish(updater)
    run.graph.lookup_fails = ApiError(status_code=401, body="")
    again = run.updater(resume=True)
    again.start()
    assert _finish(again).missing == 5
    assert len(run.graph.sent) == 1


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_an_engine_that_died_while_sending_does_not_send_the_batch_twice(run):
    updater = run.updater()
    updater.start()
    seen = []
    add = run.graph.add

    def add_and_die(**kwargs):
        add(**kwargs)
        seen.append(run.writes())  # what is on disk at that moment
        raise SystemExit

    run.graph.add = add_and_die
    run.act(updater, *range(5))
    updater._thread.join(5)
    assert seen[0].missing[0]["unsure"] is True and seen[0].handled == {"twitter": 5}
    run.graph.add = add

    again = run.updater(resume=True)
    again.start()
    assert _finish(again).missing == 0
    assert len(run.graph.episodes) == 1


def test_a_new_run_takes_the_previous_one_out_of_the_graph_first(run):
    first = run.updater()
    first.start()
    run.act(first, *range(10))
    _finish(first)
    run.graph.episodes.append(SimpleNamespace(uuid_="document", content="原始资料", metadata={}))
    run.graph.delete_fails = {"e1": ApiError(status_code=404, body="")}  # someone removed it already

    second = run.updater(clean_up=True, replaces=run.writes())
    second.start()
    run.act(second, 100, 101)
    result = _finish(second)

    assert run.graph.deleted == ["e2"] and not result.stale
    assert "document" in {episode.uuid_ for episode in run.graph.episodes}


def test_leftovers_of_the_previous_run_are_reported_and_tried_again_next_time(run):
    old = GraphWrites(run.directory, "graph-1")
    old.episodes = ["a", "b"]
    run.graph.delete_fails = {"a": ApiError(status_code=403, body="")}
    second = run.updater(clean_up=True, replaces=old)
    second.start()
    result = _finish(second)
    assert "上一次推演写进图谱的动作没有清干净" in result.notice()
    assert run.graph.deleted == ["b"] and run.writes().stale == ["a"]

    run.graph.delete_fails = {}
    third = run.updater(clean_up=True, replaces=run.writes())
    third.start()
    assert not _finish(third).stale
    assert run.graph.deleted == ["b", "a"]


def test_runs_from_older_versions_are_recognised_by_their_label(run):
    label = {"source": "mirofish_simulation", "simulation_id": "sim-1"}
    run.graph.episodes = [
        SimpleNamespace(uuid_="old", content="旧动作", metadata=label),
        SimpleNamespace(uuid_="other", content="别的推演", metadata={**label, "simulation_id": "sim-2"}),
        SimpleNamespace(uuid_="document", content="资料", metadata=None)]
    updater = run.updater(clean_up=True)
    updater.start()
    _finish(updater)
    assert run.graph.deleted == ["old"]


def test_old_actions_that_could_not_be_looked_up_are_not_forgotten(run):
    label = {"source": "mirofish_simulation", "simulation_id": "sim-1"}
    run.graph.episodes = [SimpleNamespace(uuid_="old", content="旧动作", metadata=label)]
    run.graph.lookup_fails = ApiError(status_code=403, body="")
    second = run.updater(clean_up=True)
    second.start()
    run.act(second, *range(5))
    assert "没有清干净" in _finish(second).notice()

    run.graph.lookup_fails = None
    retry = run.updater(resume=True)
    retry.start()
    # Now that this run has written too, nobody can tell the two apart by their label.
    assert _finish(retry).stale and run.graph.deleted == []

    third = run.updater(clean_up=True, replaces=run.writes())
    third.start()
    assert not _finish(third).stale and sorted(run.graph.deleted) == ["e1", "old"]


def test_a_full_disk_is_not_blamed_on_zep(run, monkeypatch):
    updater = run.updater()
    updater.start()
    monkeypatch.setattr(GraphWrites, "save", lambda self: (_ for _ in ()).throw(OSError(28, "No space left on device")))
    run.act(updater, *range(5))
    result = _finish(updater)
    assert result.missing == 5 and "磁盘空间" in result.notice() and "Zep" not in result.notice()


def test_waiting_for_zep_to_digest_has_an_end_and_says_so(run, monkeypatch):
    monkeypatch.setattr(module, "ZEP_INGESTION_WAIT_TIMEOUT_SECONDS", 0)
    run.graph.digested = False
    updater = run.updater()
    updater.start()
    run.act(updater, *range(5))
    result = _finish(updater)
    assert result.missing == 0 and "Zep 还没处理完" in result.notice()


def test_the_graph_is_in_use_until_the_updater_is_done(run, monkeypatch):
    monkeypatch.setattr(ZepGraphMemoryManager, "_updaters", {})
    updater = ZepGraphMemoryManager.create_updater("sim-1", "graph-1", run.directory)
    assert ZepGraphMemoryManager.get_simulation_ids_for_graph("graph-1") == ["sim-1"]
    with pytest.raises(RuntimeError):
        ZepGraphMemoryManager.create_updater("sim-1", "graph-1", run.directory)
    run.act(updater, 1)
    assert ZepGraphMemoryManager.stop_updater("sim-1").missing == 0
    assert ZepGraphMemoryManager.get_simulation_ids() == []
    assert ZepGraphMemoryManager.stop_updater("sim-1") == module.GraphResult()


def test_a_run_that_never_wrote_to_a_graph_misses_nothing(run):
    run.act(None, 1, 2, 3)
    assert count_missing(run.directory) == 0


def test_agent_names_and_content_reach_the_episode_text():
    activity = AgentActivity.from_record({"round": 1, "agent_id": 3, "agent_name": "林岚", "action_type": "CREATE_POST",
                                          "action_args": {"content": "我不同意"}, "timestamp": "2026-01-01T00:00:00"}, "reddit")
    assert "林岚" in activity.to_episode_text() and "我不同意" in activity.to_episode_text()
