from __future__ import annotations

import math
from typing import Any


def time_in_hr_zones(
    hr_series: list[float], time_series: list[float], zones: list[dict[str, Any]]
) -> dict[str, float]:
    """Return seconds spent in each HR zone.

    `zones` items shaped like {"min": int, "max": int, "name": str|None}.
    A heart rate equal to a zone's max is counted in that zone (Strava's behavior).
    """
    out: dict[str, float] = {}
    if not hr_series or not time_series or not zones:
        return out
    n = min(len(hr_series), len(time_series))
    for j, z in enumerate(zones):
        label = z.get("name") or f"z{j + 1}"
        out[label] = 0.0
    for i in range(1, n):
        dt = max(0.0, time_series[i] - time_series[i - 1])
        hr = hr_series[i]
        for j, z in enumerate(zones):
            zmin = z.get("min") or 0
            zmax = z.get("max")
            if zmin <= hr and (zmax is None or hr <= zmax):
                label = z.get("name") or f"z{j + 1}"
                out[label] += dt
                break
    return out


def hr_drift(hr_series: list[float], time_series: list[float]) -> dict[str, Any]:
    """First-half avg HR vs second-half avg HR."""
    if not hr_series or not time_series or len(hr_series) < 4:
        return {"first_half_avg_hr": None, "second_half_avg_hr": None, "delta_bpm": None}
    n = min(len(hr_series), len(time_series))
    midpoint_time = time_series[0] + (time_series[n - 1] - time_series[0]) / 2.0
    first, second = [], []
    for i in range(n):
        (first if time_series[i] <= midpoint_time else second).append(hr_series[i])
    first_avg = sum(first) / len(first) if first else None
    second_avg = sum(second) / len(second) if second else None
    delta = second_avg - first_avg if (first_avg is not None and second_avg is not None) else None
    return {
        "first_half_avg_hr": round(first_avg, 1) if first_avg is not None else None,
        "second_half_avg_hr": round(second_avg, 1) if second_avg is not None else None,
        "delta_bpm": round(delta, 1) if delta is not None else None,
    }


def aerobic_decoupling(
    hr_series: list[float],
    velocity_series: list[float],
    time_series: list[float],
) -> float | None:
    """Pa:HR decoupling: change in pace-per-HR between first and second half.

    Positive % = HR drifted up relative to pace (cardiac drift).
    Returns None if any series is missing or activity is shorter than ~10 minutes
    (too noisy below that). The caller is expected to gate by duration > 60min.
    """
    n = min(len(hr_series or []), len(velocity_series or []), len(time_series or []))
    if n < 60:
        return None
    midpoint_time = time_series[0] + (time_series[n - 1] - time_series[0]) / 2.0
    first_hr: list[float] = []
    first_v: list[float] = []
    second_hr: list[float] = []
    second_v: list[float] = []
    for i in range(n):
        if hr_series[i] is None or velocity_series[i] is None:
            continue
        if hr_series[i] <= 0 or velocity_series[i] <= 0:
            continue
        bucket = (first_hr, first_v) if time_series[i] <= midpoint_time else (second_hr, second_v)
        bucket[0].append(hr_series[i])
        bucket[1].append(velocity_series[i])
    if not first_hr or not second_hr:
        return None
    first_ratio = (sum(first_v) / len(first_v)) / (sum(first_hr) / len(first_hr))
    second_ratio = (sum(second_v) / len(second_v)) / (sum(second_hr) / len(second_hr))
    if first_ratio == 0:
        return None
    decoupling = (first_ratio - second_ratio) / first_ratio * 100.0
    return round(decoupling, 2)


def default_zones_from_max_hr(max_hr: float) -> list[dict[str, Any]]:
    """Coggan-style zones derived from a max HR if user hasn't set them."""
    return [
        {"name": "Z1", "min": 0, "max": math.floor(0.60 * max_hr)},
        {"name": "Z2", "min": math.floor(0.60 * max_hr) + 1, "max": math.floor(0.70 * max_hr)},
        {"name": "Z3", "min": math.floor(0.70 * max_hr) + 1, "max": math.floor(0.80 * max_hr)},
        {"name": "Z4", "min": math.floor(0.80 * max_hr) + 1, "max": math.floor(0.90 * max_hr)},
        {"name": "Z5", "min": math.floor(0.90 * max_hr) + 1, "max": None},
    ]
