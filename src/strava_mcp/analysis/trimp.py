from __future__ import annotations

import math
from datetime import date, datetime, timedelta, timezone
from typing import Any


def trimp_banister(
    duration_minutes: float,
    avg_hr: float,
    hr_rest: float,
    hr_max: float,
    sex: str | None = "M",
) -> float:
    """Banister TRIMP. Uses sex-specific weighting factor (0.64 men / 0.86 women).

    HRr is the fraction of heart rate reserve used during the session.
    """
    if duration_minutes <= 0 or avg_hr <= 0 or hr_max <= hr_rest:
        return 0.0
    hrr = max(0.0, min(1.0, (avg_hr - hr_rest) / (hr_max - hr_rest)))
    k = 1.92 if (sex or "M").upper() == "M" else 1.67
    weight = 0.64 if (sex or "M").upper() == "M" else 0.86
    return duration_minutes * hrr * weight * math.exp(k * hrr)


def _parse_date(start_date: str) -> date:
    return datetime.fromisoformat(start_date.replace("Z", "+00:00")).astimezone(timezone.utc).date()


def daily_trimp_series(
    activities: list[dict[str, Any]],
    *,
    hr_rest: float,
    hr_max: float,
    sex: str | None,
    start_day: date,
    end_day: date,
) -> dict[date, float]:
    daily: dict[date, float] = {}
    d = start_day
    while d <= end_day:
        daily[d] = 0.0
        d += timedelta(days=1)
    for act in activities:
        if not act.get("start_date") or not act.get("moving_time"):
            continue
        try:
            day = _parse_date(act["start_date"])
        except ValueError:
            continue
        if day < start_day or day > end_day:
            continue
        avg_hr = act.get("average_heartrate") or 0
        if not avg_hr:
            continue
        duration_min = act["moving_time"] / 60.0
        daily[day] += trimp_banister(duration_min, avg_hr, hr_rest, hr_max, sex)
    return daily


def ctl_atl_tsb(
    daily_trimp: dict[date, float],
    *,
    ctl_tau: int = 42,
    atl_tau: int = 7,
) -> dict[date, dict[str, float]]:
    """Compute CTL (fitness), ATL (fatigue), and TSB (form) per day.

    Uses an exponentially weighted moving average:
        CTL_t = CTL_{t-1} + (TRIMP_t - CTL_{t-1}) / tau
    """
    sorted_days = sorted(daily_trimp.keys())
    out: dict[date, dict[str, float]] = {}
    ctl = atl = 0.0
    for d in sorted_days:
        trimp_today = daily_trimp[d]
        ctl = ctl + (trimp_today - ctl) / ctl_tau
        atl = atl + (trimp_today - atl) / atl_tau
        out[d] = {"trimp": round(trimp_today, 2), "ctl": round(ctl, 2), "atl": round(atl, 2), "tsb": round(ctl - atl, 2)}
    return out
