"""What a character knows of the discussion it joins: its topics, the character's own side and its mood.

OASIS writes a character's instructions from its profile file, which has no field for any of these.
"""

from __future__ import annotations

from typing import Any, Dict, Sequence

MAX_TOPICS = 10

_STANCES = {
    "supportive": "In this matter you are in favour, and you argue for it.",
    "opposing": "In this matter you are against it, and you argue against it.",
    "neutral": "In this matter you have not taken a side. You say what you think of both.",
    "observer": "You mostly watch, and you rarely take a side.",
}


def brief(instructions: str, agent: Dict[str, Any], topics: Sequence[Any]) -> str:
    """The instructions with what the configuration adds, before the part about how to answer."""
    lines = []
    names = [str(topic).strip()[:60] for topic in topics if str(topic).strip()][:MAX_TOPICS]
    if names:
        lines.append(f"People are talking about: {', '.join(names)}.")
    if agent.get("stance") in _STANCES:
        lines.append(_STANCES[agent["stance"]])
    mood = agent.get("sentiment_bias")
    if isinstance(mood, (int, float)) and abs(mood) >= 0.2:
        lines.append(f"Your feelings about it are {'strongly' if abs(mood) >= 0.6 else 'somewhat'} "
                     f"{'positive' if mood > 0 else 'negative'}.")
    if not lines:
        return instructions
    before, marker, after = instructions.partition("# RESPONSE METHOD")
    return f"{before.rstrip()}\n\n# THE DISCUSSION\n" + "\n".join(lines) + f"\n\n{marker}{after}"
