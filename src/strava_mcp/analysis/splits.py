from __future__ import annotations

from typing import Any


def pace_per_km(meters: float, seconds: float) -> float | None:
    if meters <= 0 or seconds <= 0:
        return None
    return seconds / (meters / 1000.0)


def pace_per_mile(meters: float, seconds: float) -> float | None:
    if meters <= 0 or seconds <= 0:
        return None
    return seconds / (meters / 1609.344)


def normalize_native_splits(splits: list[dict[str, Any]], *, unit: str) -> list[dict[str, Any]]:
    """Normalize Strava's `splits_metric` / `splits_standard` into our split row shape."""
    out: list[dict[str, Any]] = []
    for i, s in enumerate(splits, start=1):
        distance = s.get("distance") or 0.0
        moving_time = s.get("moving_time") or 0
        pace = (
            pace_per_km(distance, moving_time) if unit == "km" else pace_per_mile(distance, moving_time)
        )
        out.append(
            {
                "split_number": i,
                "distance": distance,
                "time": moving_time,
                "pace": pace,
                "avg_hr": s.get("average_heartrate"),
                "max_hr": None,
                "elevation_gain": s.get("elevation_difference") if (s.get("elevation_difference") or 0) > 0 else 0,
                "elevation_loss": -s.get("elevation_difference") if (s.get("elevation_difference") or 0) < 0 else 0,
                "avg_grade": None,
            }
        )
    return out


def derive_custom_splits(streams: dict[str, Any], step_meters: float) -> list[dict[str, Any]]:
    """Compute splits of size `step_meters` from stream data.

    Requires at minimum a `distance` stream and a `time` stream. HR, altitude and
    velocity_smooth are optional but used when present.
    """
    distance = (streams.get("distance") or {}).get("data") or []
    times = (streams.get("time") or {}).get("data") or []
    hr = (streams.get("heartrate") or {}).get("data") or []
    altitude = (streams.get("altitude") or {}).get("data") or []
    if not distance or not times:
        return []
    n = min(len(distance), len(times))
    if n < 2:
        return []

    splits: list[dict[str, Any]] = []
    split_idx = 1
    start_i = 0
    next_boundary = step_meters
    for i in range(1, n):
        d = distance[i]
        if d >= next_boundary or i == n - 1:
            seg_distance = distance[i] - distance[start_i]
            seg_time = times[i] - times[start_i]
            if seg_distance <= 0 or seg_time <= 0:
                start_i = i
                next_boundary += step_meters
                continue
            seg_hr = hr[start_i : i + 1] if hr else []
            avg_hr = sum(seg_hr) / len(seg_hr) if seg_hr else None
            max_hr = max(seg_hr) if seg_hr else None
            seg_alt = altitude[start_i : i + 1] if altitude else []
            gain = loss = 0.0
            if seg_alt:
                for a, b in zip(seg_alt, seg_alt[1:]):
                    diff = b - a
                    if diff > 0:
                        gain += diff
                    else:
                        loss += -diff
            grade = ((seg_alt[-1] - seg_alt[0]) / seg_distance * 100) if seg_alt else None
            pace = seg_time / (seg_distance / 1000.0)  # sec/km — normalized by caller if needed
            splits.append(
                {
                    "split_number": split_idx,
                    "distance": seg_distance,
                    "time": seg_time,
                    "pace": pace,
                    "avg_hr": avg_hr,
                    "max_hr": max_hr,
                    "elevation_gain": round(gain, 1),
                    "elevation_loss": round(loss, 1),
                    "avg_grade": round(grade, 2) if grade is not None else None,
                }
            )
            split_idx += 1
            start_i = i
            next_boundary += step_meters
    return splits


def splits_for_granularity(
    granularity: str,
    detail: dict[str, Any] | None,
    streams: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """Pick the right split source based on requested granularity.

    - "mile" → `splits_standard` from the activity detail
    - "km"   → `splits_metric`
    - "custom_<N>" → derive from streams with step N meters
    """
    g = (granularity or "mile").lower()
    if g == "mile" and detail:
        return normalize_native_splits(detail.get("splits_standard") or [], unit="mile")
    if g == "km" and detail:
        return normalize_native_splits(detail.get("splits_metric") or [], unit="km")
    if g.startswith("custom_"):
        try:
            step = float(g.split("_", 1)[1])
        except (ValueError, IndexError):
            return []
        return derive_custom_splits(streams or {}, step)
    return []
