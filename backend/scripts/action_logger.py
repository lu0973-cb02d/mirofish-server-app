"""Writes ``<platform>/actions.jsonl``: what every agent did, plus the events the engine follows.

One JSON object per line. Lines with an ``event_type`` are events (``simulation_start``,
``round_start``, ``round_end``, ``notice``, ``simulation_end``); all others are actions.
"""

import json
import os
from datetime import datetime
from typing import Any, Dict, Optional

from activity_schedule import total_rounds as planned_rounds


class PlatformActionLogger:
    def __init__(self, platform: str, base_dir: str):
        self.platform = platform
        self.log_dir = os.path.join(base_dir, platform)
        self.log_path = os.path.join(self.log_dir, "actions.jsonl")
        os.makedirs(self.log_dir, exist_ok=True)

    def _write(self, entry: Dict[str, Any]) -> None:
        with open(self.log_path, "a", encoding="utf-8") as log:
            log.write(json.dumps({"timestamp": datetime.now().isoformat(), **entry}, ensure_ascii=False) + "\n")

    def log_action(self, round_num: int, agent_id: int, agent_name: str, action_type: str,
                   action_args: Optional[Dict[str, Any]] = None, result: Optional[str] = None,
                   success: bool = True) -> None:
        self._write({"round": round_num, "agent_id": agent_id, "agent_name": agent_name, "action_type": action_type,
                     "action_args": action_args or {}, "result": result, "success": success})

    def log_simulation_start(self, config: Dict[str, Any], total_rounds: Optional[int] = None) -> None:
        self._write({"event_type": "simulation_start", "platform": self.platform,
                     "total_rounds": total_rounds or planned_rounds(config),
                     "agents_count": len(config.get("agent_configs", []))})

    def log_round_start(self, round_num: int, simulated_hour: int) -> None:
        self._write({"event_type": "round_start", "round": round_num, "simulated_hour": simulated_hour})

    def log_round_end(self, round_num: int, actions_count: int, simulated_hours: int = 0,
                      llm_requests: int = 0, llm_failures: int = 0) -> None:
        """``simulated_hours`` and the request counts are totals since the start of the run."""
        self._write({"event_type": "round_end", "round": round_num, "actions_count": actions_count,
                     "simulated_hours": simulated_hours, "llm_requests": llm_requests, "llm_failures": llm_failures})

    def log_notice(self, key: str, message: str) -> None:
        """Something the user should know. A new message replaces the last one with the same key; "" clears it."""
        self._write({"event_type": "notice", "key": key, "message": message})

    def log_simulation_end(self, total_rounds: int, total_actions: int, outcome: str = "completed",
                           reason: Optional[str] = None, detail: str = "", llm_requests: int = 0,
                           llm_failures: int = 0) -> None:
        """``outcome``: completed, stopped (ended early, its record is usable) or failed (nothing to use)."""
        self._write({"event_type": "simulation_end", "platform": self.platform, "total_rounds": total_rounds,
                     "total_actions": total_actions, "outcome": outcome, "reason": reason, "detail": detail,
                     "llm_requests": llm_requests, "llm_failures": llm_failures})
