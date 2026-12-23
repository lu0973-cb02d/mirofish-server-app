"""Who acts in which round, and the call estimate the user is shown before a run."""

import random
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from activity_schedule import clock, estimate_calls, pick_active_agents, total_rounds  # noqa: E402


def config(agents=40, *, level=0.6, hours=range(24), **time_config):
    return {"time_config": time_config,
            "agent_configs": [{"agent_id": i, "activity_level": level, "active_hours": list(hours)}
                              for i in range(agents)]}


@pytest.mark.parametrize("settings, index, expected", [
    ({}, 0, (1, 8)),
    ({"minutes_per_round": 30}, 3, (1, 9)),
    ({"minutes_per_round": 60}, 16, (2, 0)),
    ({"minutes_per_round": 120}, 20, (3, 0)),
    ({"start_hour": 0}, 0, (1, 0)),
    ({"start_hour": 23, "minutes_per_round": 30}, 2, (2, 0)),
    ({"start_hour": 99}, 0, (1, 8)),
    ({"start_hour": "20"}, 0, (1, 8)),
])
def test_clock(settings, index, expected):
    assert clock({"time_config": settings}, index) == expected


@pytest.mark.parametrize("settings, max_rounds, expected", [
    ({}, None, 144),
    ({"total_simulation_hours": 72, "minutes_per_round": 60}, None, 72),
    ({"total_simulation_hours": 72, "minutes_per_round": 120}, None, 36),
    ({"total_simulation_hours": 1, "minutes_per_round": 120}, None, 1),
    ({"total_simulation_hours": 72}, 10, 10),
    ({"total_simulation_hours": 2}, 100, 4),
    ({"total_simulation_hours": 2}, 0, 4),
])
def test_total_rounds(settings, max_rounds, expected):
    assert total_rounds({"time_config": settings}, max_rounds) == expected


@pytest.mark.parametrize("hour, expected", [(12, 10), (9, 20), (3, 3)])
def test_peak_and_off_peak_scale_the_number_of_agents(hour, expected):
    settings = config(level=1.0, agents_per_hour_min=10, agents_per_hour_max=10, peak_hours=[9],
                      off_peak_hours=[3], peak_activity_multiplier=2.0, off_peak_activity_multiplier=0.3)
    assert len(pick_active_agents(settings, hour, random.Random(1))) == expected


def test_only_awake_agents_and_never_more_than_there_are():
    settings = config(3, level=1.0, hours=[12], agents_per_hour_min=50, agents_per_hour_max=60)
    assert sorted(pick_active_agents(settings, 12, random.Random(1))) == [0, 1, 2]
    assert pick_active_agents(settings, 13, random.Random(1)) == []


def test_missing_fields_fall_back_to_defaults():
    assert pick_active_agents({}, 12) == []
    assert estimate_calls({})["high"] == 0
    bare = {"agent_configs": [{"agent_id": i} for i in range(30)]}
    assert pick_active_agents(bare, 12, random.Random(1))
    assert pick_active_agents(bare, 3, random.Random(1)) == []  # default hours are 8 to 22


@pytest.mark.parametrize("field", ["activity_level", "active_hours"])
def test_null_fields_are_treated_as_missing(field):
    pick_active_agents({"agent_configs": [{"agent_id": 1, field: None}]}, 12)


@pytest.mark.parametrize("minutes", [30, 60, 120])
def test_estimate_matches_what_the_run_really_draws(minutes):
    settings = config(60, level=0.4, hours=range(6, 23), minutes_per_round=minutes, total_simulation_hours=48,
                      agents_per_hour_min=5, agents_per_hour_max=25)
    estimate = estimate_calls(settings, platforms=2)
    rng = random.Random(7)
    runs = [sum(len(pick_active_agents(settings, clock(settings, i)[1], rng))
                for i in range(estimate["rounds"]) for _ in range(2)) for _ in range(300)]
    assert sum(runs) / len(runs) == pytest.approx((estimate["low"] + estimate["high"]) / 2, rel=0.03)
    assert sum(estimate["low"] <= run <= estimate["high"] for run in runs) >= 0.9 * len(runs)


def test_one_platform_costs_about_half():
    settings = config(total_simulation_hours=72)
    one, two = estimate_calls(settings, 1), estimate_calls(settings, 2)
    assert (two["low"] + two["high"]) == pytest.approx(2 * (one["low"] + one["high"]), rel=0.02)
    assert estimate_calls(settings, 2, max_rounds=10)["high"] < two["high"] / 5


def test_estimate_is_fast_for_a_large_run():
    settings = config(200, minutes_per_round=60, total_simulation_hours=72)
    took = []
    for _ in range(3):  # the best of three, so a busy machine does not fail it
        started = time.perf_counter()
        assert estimate_calls(settings, 2)["rounds"] == 72
        took.append(time.perf_counter() - started)
    assert min(took) < 0.1
