from __future__ import annotations

from typing import Any


def best_effort_from_streams(streams: dict[str, Any], distance_m: float) -> dict[str, Any] | None:
    """Sliding-window best effort over `distance` stream.

    Returns the fastest contiguous segment covering exactly `distance_m` meters,
    or None if the activity didn't cover the distance. Uses a two-pointer walk.
    """
    distance = (streams.get("distance") or {}).get("data") or []
    times = (streams.get("time") or {}).get("data") or []
    if not distance or not times:
        return None
    n = min(len(distance), len(times))
    if n < 2 or distance[n - 1] - distance[0] < distance_m:
        return None
    best_time: float | None = None
    best_pair: tuple[int, int] | None = None
    j = 0
    for i in range(n):
        while j < n and (distance[j] - distance[i]) < distance_m:
            j += 1
        if j >= n:
            break
        seg_time = times[j] - times[i]
        if best_time is None or seg_time < best_time:
            best_time = seg_time
            best_pair = (i, j)
    if best_pair is None or best_time is None:
        return None
    return {
        "distance": distance_m,
        "moving_time": int(best_time),
        "start_index": best_pair[0],
        "end_index": best_pair[1],
        "pace_s_per_km": round(best_time / (distance_m / 1000.0), 2),
    }
