"""Per-workspace aggregates. Never store prompts, completions or credentials."""

import json
import math
import os
import shutil
import sqlite3
from contextlib import closing

import psutil


def record(directory, model, usage):
    usage = usage if isinstance(usage, dict) else {}
    counts = [usage.get(key) for key in ("prompt_tokens", "completion_tokens")]
    known = all(type(n) is int and 0 <= n < 2**40 for n in counts) and any(counts)
    incoming, outgoing = counts if known else (0, 0)
    with closing(sqlite3.connect(directory / "usage.sqlite3", timeout=1)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS totals
            (model TEXT PRIMARY KEY, calls INTEGER, incoming INTEGER, outgoing INTEGER, unknown INTEGER)""")
        db.execute(
            """INSERT INTO totals VALUES (?,1,?,?,?) ON CONFLICT(model) DO UPDATE SET
            calls=calls+1, incoming=incoming+excluded.incoming, outgoing=outgoing+excluded.outgoing,
            unknown=unknown+excluded.unknown""",
            (model, incoming, outgoing, int(not known)),
        )


def snapshot(root):
    path = root / "studio_data/usage.sqlite3"
    result = {
        "cpu": psutil.cpu_percent(),
        "memory": psutil.virtual_memory().percent,
        "free_gib": round(shutil.disk_usage(root).free / 2**30, 2),
        "usage": [],
    }
    if not path.exists():
        return result
    try:
        rates = json.loads(os.getenv("MF_PRICES", "{}"))
    except ValueError:
        rates = {}
    try:
        with closing(sqlite3.connect(path)) as db:
            rows = db.execute("SELECT * FROM totals ORDER BY calls DESC").fetchall()
    except sqlite3.Error:
        result["error"] = True
        return result
    for model, calls, incoming, outgoing, unknown in rows:
        price = rates.get(model) if isinstance(rates, dict) else None
        usd = None
        if (
            isinstance(price, list)
            and len(price) == 2
            and all(
                type(x) in (float, int) and 0 <= x < 1e9 and math.isfinite(x)
                for x in price
            )
        ):
            usd = (incoming * price[0] + outgoing * price[1]) / 1e6
        result["usage"].append(
            {
                "model": model,
                "calls": calls,
                "input": incoming,
                "output": outgoing,
                "unknown": unknown,
                "usd": usd,
            }
        )
    return result
