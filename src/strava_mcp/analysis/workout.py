from __future__ import annotations

import re
from typing import Any

# Patterns we recognize in titles/descriptions:
#   "6x800 @ 5k pace"
#   "5x1000m at 3:45/km"
#   "8 x 400 @ mile"
#   "3x1mi @ 6:30"
# We extract: reps, distance (in meters), target pace text.

DISTANCE_UNIT_TO_M = {
    "m": 1.0,
    "km": 1000.0,
    "mi": 1609.344,
    "mile": 1609.344,
    "miles": 1609.344,
    "yd": 0.9144,
}

INTERVAL_RE = re.compile(
    r"(?P<reps>\d{1,2})\s*[x×]\s*(?P<dist>\d+(?:\.\d+)?)\s*(?P<unit>miles|mile|km|mi|yd|m)?\b"
    r"(?:\s*(?:@|at|/)\s*(?P<target>[^,;\n]+))?",
    re.IGNORECASE,
)


def parse_workout_structure(title: str | None, description: str | None) -> dict[str, Any] | None:
    """Look for an interval pattern in title or description. Returns None if none found."""
    text = " ".join(filter(None, [title or "", description or ""])).strip()
    if not text:
        return None
    m = INTERVAL_RE.search(text)
    if not m:
        return None
    reps = int(m.group("reps"))
    dist = float(m.group("dist"))
    unit = (m.group("unit") or "m").lower()
    distance_m = dist * DISTANCE_UNIT_TO_M.get(unit, 1.0)
    target = m.group("target")
    return {
        "reps": reps,
        "rep_distance_m": distance_m,
        "target": target.strip() if target else None,
        "raw_match": m.group(0),
    }


def match_intervals_to_laps(
    structure: dict[str, Any], laps: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Pair parsed reps with the most likely lap entries.

    Heuristic: take the `reps` laps that are closest in distance to the target rep distance.
    Returns each pair with target vs actual pace + HR.
    """
    if not structure or not laps:
        return []
    target_dist = structure["rep_distance_m"]
    scored = sorted(laps, key=lambda lap: abs((lap.get("distance") or 0) - target_dist))
    chosen = sorted(scored[: structure["reps"]], key=lambda lap: lap.get("start_index", 0))
    out: list[dict[str, Any]] = []
    for i, lap in enumerate(chosen, start=1):
        d = lap.get("distance") or 0
        t = lap.get("moving_time") or 0
        pace = (t / (d / 1000.0)) if d > 0 and t > 0 else None
        out.append(
            {
                "rep": i,
                "actual_distance_m": d,
                "actual_time_s": t,
                "actual_pace_s_per_km": round(pace, 2) if pace else None,
                "avg_hr": lap.get("average_heartrate"),
                "max_hr": lap.get("max_heartrate"),
                "target": structure.get("target"),
            }
        )
    return out
