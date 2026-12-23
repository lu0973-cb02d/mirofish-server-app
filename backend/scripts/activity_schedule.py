"""Who acts in which round.

Standard library only: the simulation process picks its agents here, and the engine runs the
same code to tell the user how many model calls a run will make before it starts.
"""

from __future__ import annotations

import math
import random
from typing import Any, Dict, List, Optional, Tuple

# Starting at midnight puts the first six rounds into the quiet hours, where nobody acts,
# so a short trial run would show nothing but the opening posts.
DEFAULT_START_HOUR = 8


def _given(settings: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Without the fields a model has filled with null."""
    return {key: value for key, value in (settings or {}).items() if value is not None}


def _time_config(config: Dict[str, Any]) -> Dict[str, Any]:
    return _given(config.get("time_config"))


def minutes_per_round(config: Dict[str, Any]) -> int:
    return max(1, int(_time_config(config).get("minutes_per_round") or 30))


def total_rounds(config: Dict[str, Any], max_rounds: Optional[int] = None) -> int:
    hours = _time_config(config).get("total_simulation_hours") or 72
    rounds = max(1, int(hours * 60 // minutes_per_round(config)))
    return min(rounds, max_rounds) if max_rounds and max_rounds > 0 else rounds


def clock(config: Dict[str, Any], round_index: int) -> Tuple[int, int]:
    """Simulated (day, hour) at the start of a zero-based round."""
    start = _time_config(config).get("start_hour")
    start = start if isinstance(start, int) and 0 <= start <= 23 else DEFAULT_START_HOUR
    minutes = start * 60 + round_index * minutes_per_round(config)
    return minutes // 1440 + 1, minutes // 60 % 24


def _target_count(config: Dict[str, Any], hour: int, rng) -> int:
    settings = _time_config(config)
    multiplier = 1.0
    if hour in settings.get("peak_hours", [9, 10, 11, 14, 15, 20, 21, 22]):
        multiplier = settings.get("peak_activity_multiplier", 1.5)
    elif hour in settings.get("off_peak_hours", [0, 1, 2, 3, 4, 5]):
        multiplier = settings.get("off_peak_activity_multiplier", 0.3)
    low, high = settings.get("agents_per_hour_min", 5), settings.get("agents_per_hour_max", 20)
    return int(rng.uniform(low, high) * multiplier)


def _awake_agents(config: Dict[str, Any], hour: int) -> List[Tuple[int, float]]:
    """(agent id, activity level) of everyone whose schedule covers this hour."""
    default_hours = range(8, 23)
    return [(agent.get("agent_id", 0), agent.get("activity_level", 0.5))
            for agent in map(_given, config.get("agent_configs") or [])
            if hour in agent.get("active_hours", default_hours)]


def pick_active_agents(config: Dict[str, Any], hour: int, rng=random) -> List[int]:
    target = _target_count(config, hour, rng)
    candidates = [agent for agent, level in _awake_agents(config, hour) if rng.random() < level]
    return rng.sample(candidates, min(target, len(candidates)))


def estimate_calls(config: Dict[str, Any], platforms: int = 1, max_rounds: Optional[int] = None,
                   samples: int = 120) -> Dict[str, int]:
    """Expected range of model calls: one per active agent, per round, per platform.

    Rounds that fall on the same hour are drawn from the same distribution, so sampling each
    hour once is enough and the cost does not grow with the number of rounds.
    """
    rounds = total_rounds(config, max_rounds)
    per_hour: Dict[int, int] = {}
    for index in range(rounds):
        hour = clock(config, index)[1]
        per_hour[hour] = per_hour.get(hour, 0) + platforms

    rng = random.Random(0)  # same configuration, same answer
    mean = variance = 0.0
    for hour, count in per_hour.items():
        levels = [level for _, level in _awake_agents(config, hour)]
        draws = [min(_target_count(config, hour, rng), sum(rng.random() < level for level in levels))
                 for _ in range(samples)]
        average = sum(draws) / samples
        mean += count * average
        variance += count * sum((draw - average) ** 2 for draw in draws) / samples
    spread = 2 * math.sqrt(variance)
    return {"rounds": rounds, "low": max(0, math.floor(mean - spread)), "high": math.ceil(mean + spread)}
