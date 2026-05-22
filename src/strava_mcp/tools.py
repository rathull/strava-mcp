from __future__ import annotations

import time
from datetime import date, datetime, timedelta, timezone
from typing import Any

from .analysis.best_efforts import best_effort_from_streams
from .analysis.hr import (
    aerobic_decoupling,
    default_zones_from_max_hr,
    hr_drift,
    time_in_hr_zones,
)
from .analysis.splits import (
    pace_per_km,
    pace_per_mile,
    splits_for_granularity,
)
from .analysis.trimp import ctl_atl_tsb, daily_trimp_series
from .analysis.workout import match_intervals_to_laps, parse_workout_structure
from .storage import Storage
from .strava import StravaClient
from .sync import (
    backfill_or_incremental,
    ensure_activity_detail,
    ensure_streams,
)

DEFAULT_DISTANCES_M = [1609, 5000, 10000, 21097, 42195]


def _now_epoch() -> int:
    return int(time.time())


def _epoch_iso(iso: str) -> int:
    return int(datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp())


def _epoch_days_ago(days: int) -> int:
    return int((datetime.now(timezone.utc) - timedelta(days=days)).timestamp())


def _strava_zones_to_simple(payload: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if "heart_rate" in payload and payload["heart_rate"].get("zones"):
        out["hr_zones"] = [
            {"name": f"Z{i + 1}", "min": z.get("min"), "max": z.get("max") if z.get("max", -1) != -1 else None}
            for i, z in enumerate(payload["heart_rate"]["zones"])
        ]
    if "pace" in payload and payload["pace"].get("zones"):
        out["pace_zones"] = [
            {"name": f"Z{i + 1}", "min": z.get("min"), "max": z.get("max") if z.get("max", -1) != -1 else None}
            for i, z in enumerate(payload["pace"]["zones"])
        ]
    return out


def _weekly_mileage(activities: list[dict[str, Any]], weeks: int) -> float:
    if not activities:
        return 0.0
    cutoff = _epoch_days_ago(weeks * 7)
    distances = [a.get("distance", 0) for a in activities if _epoch_iso(a["start_date"]) >= cutoff]
    return round(sum(distances) / 1000.0 / weeks, 2)


async def tool_get_athlete_profile(
    storage: Storage, strava: StravaClient, athlete_id: int
) -> dict[str, Any]:
    await backfill_or_incremental(storage, strava, athlete_id)

    athlete_summary = await strava.get_athlete()
    zones = await strava.get_athlete_zones()
    zones_norm = _strava_zones_to_simple(zones)
    athlete_summary["_hr_zones"] = zones_norm.get("hr_zones")
    athlete_summary["_pace_zones"] = zones_norm.get("pace_zones")
    storage.upsert_athlete(athlete_id, athlete_summary)

    since = _epoch_days_ago(90)
    best_efforts: list[dict[str, Any]] = []
    for d, label in [
        (1609, "Mile"),
        (5000, "5K"),
        (10000, "10K"),
        (21097, "Half Marathon"),
        (42195, "Marathon"),
    ]:
        rows = storage.best_efforts_in_window(athlete_id, d, since)
        if rows:
            best = rows[0]
            best_efforts.append(
                {
                    "distance_m": d,
                    "label": label,
                    "moving_time_s": best["moving_time"],
                    "pace_s_per_km": round(best["moving_time"] / (d / 1000.0), 2),
                    "activity_id": best["activity_id"],
                    "date": best["start_date"],
                }
            )

    activities = storage.list_activities(athlete_id, since_epoch=_epoch_days_ago(12 * 7), activity_type="Run")
    return {
        "athlete_id": athlete_id,
        "name": f"{athlete_summary.get('firstname','')} {athlete_summary.get('lastname','')}".strip(),
        "sex": athlete_summary.get("sex"),
        "weight_kg": athlete_summary.get("weight"),
        "ftp": athlete_summary.get("ftp"),
        "measurement": athlete_summary.get("measurement_preference"),
        "hr_zones": zones_norm.get("hr_zones"),
        "pace_zones": zones_norm.get("pace_zones"),
        "best_efforts_last_90d": best_efforts,
        "weekly_mileage_km_avg_4w": _weekly_mileage(activities, 4),
        "weekly_mileage_km_avg_12w": _weekly_mileage(activities, 12),
    }


def _intensity_bucket(avg_hr: float | None, hr_zones: list[dict[str, Any]] | None) -> str:
    if avg_hr is None or not hr_zones:
        return "unknown"
    for j, z in enumerate(hr_zones):
        zmax = z.get("max")
        if zmax is None or avg_hr <= zmax:
            if j <= 1:
                return "easy"
            if j == 2:
                return "moderate"
            return "hard"
    return "hard"


async def tool_get_training_block(
    storage: Storage,
    strava: StravaClient,
    athlete_id: int,
    weeks: int = 8,
    activity_type: str = "Run",
) -> dict[str, Any]:
    await backfill_or_incremental(storage, strava, athlete_id)

    athlete = storage.get_athlete(athlete_id) or {}
    hr_zones = athlete.get("hr_zones") or []
    raw = athlete.get("raw") or {}
    hr_rest = 50.0
    hr_max = 190.0
    if hr_zones:
        if hr_zones[-1].get("min"):
            hr_max = max(hr_max, float(hr_zones[-1]["min"]) + 20.0)
        if hr_zones[0].get("min"):
            hr_rest = float(hr_zones[0]["min"])
    sex = raw.get("sex")

    today = datetime.now(timezone.utc).date()
    start_day = today - timedelta(days=weeks * 7 - 1)
    since_epoch = int(datetime.combine(start_day, datetime.min.time(), tzinfo=timezone.utc).timestamp())
    activities = storage.list_activities(athlete_id, since_epoch=since_epoch, activity_type=activity_type)

    daily = daily_trimp_series(
        activities, hr_rest=hr_rest, hr_max=hr_max, sex=sex,
        start_day=start_day, end_day=today,
    )
    daily_metrics = ctl_atl_tsb(daily)

    weeks_out: list[dict[str, Any]] = []
    for w in range(weeks):
        week_start = start_day + timedelta(days=w * 7)
        week_end = week_start + timedelta(days=6)
        week_acts = [
            a for a in activities
            if week_start <= datetime.fromisoformat(a["start_date"].replace("Z", "+00:00")).date() <= week_end
        ]
        mileage = sum(a.get("distance", 0) for a in week_acts) / 1000.0
        time_s = sum(a.get("moving_time", 0) for a in week_acts)
        elev = sum(a.get("total_elevation_gain", 0) or 0 for a in week_acts)
        n_runs = len(week_acts)
        longest = max((a.get("distance", 0) for a in week_acts), default=0)
        avg_pace_s_per_km = (time_s / (mileage)) if mileage > 0 else None

        tiz_total: dict[str, float] = {}
        intensity_split = {"easy": 0, "moderate": 0, "hard": 0, "unknown": 0}
        for a in week_acts:
            intensity_split[_intensity_bucket(a.get("average_heartrate"), hr_zones)] += 1

        end_metrics = daily_metrics.get(week_end) or daily_metrics.get(min(week_end, today)) or {}
        weeks_out.append(
            {
                "week_start": week_start.isoformat(),
                "week_end": week_end.isoformat(),
                "mileage_km": round(mileage, 2),
                "time_s": time_s,
                "elevation_gain_m": round(elev, 1),
                "n_runs": n_runs,
                "longest_run_km": round(longest / 1000.0, 2),
                "avg_pace_s_per_km": round(avg_pace_s_per_km, 2) if avg_pace_s_per_km else None,
                "time_in_hr_zones_s": tiz_total,
                "intensity_split": intensity_split,
                "ctl_end": end_metrics.get("ctl"),
                "atl_end": end_metrics.get("atl"),
                "tsb_end": end_metrics.get("tsb"),
            }
        )
    return {
        "weeks": weeks_out,
        "hr_model": {"hr_rest": hr_rest, "hr_max": hr_max, "sex": sex},
        "current": daily_metrics.get(today) or {},
    }


async def _activity_to_row(
    storage: Storage,
    strava: StravaClient,
    summary: dict[str, Any],
    granularity: str,
) -> dict[str, Any]:
    activity_id = summary["id"]
    detail = None
    streams = None
    if granularity in ("mile", "km") or granularity.startswith("custom_"):
        detail = await ensure_activity_detail(storage, strava, activity_id)
        if granularity.startswith("custom_"):
            streams = await ensure_streams(storage, strava, activity_id)
    splits = splits_for_granularity(granularity, detail, streams)
    start_dt = datetime.fromisoformat(summary["start_date_local"].replace("Z", "+00:00"))
    moving = summary.get("moving_time") or 0
    distance = summary.get("distance") or 0
    avg_pace = pace_per_km(distance, moving) if granularity != "mile" else pace_per_mile(distance, moving)
    gap = None
    if detail:
        gap_speed = (detail.get("average_grade_adjusted_speed") or summary.get("average_grade_adjusted_speed"))
        if gap_speed and gap_speed > 0:
            gap = 1000.0 / gap_speed if granularity != "mile" else 1609.344 / gap_speed
    return {
        "id": activity_id,
        "date": start_dt.date().isoformat(),
        "day_of_week": start_dt.strftime("%A"),
        "title": summary.get("name"),
        "description": (detail or {}).get("description"),
        "type": summary.get("type"),
        "sport_type": summary.get("sport_type"),
        "workout_type": summary.get("workout_type"),
        "distance_m": distance,
        "moving_time_s": moving,
        "elapsed_time_s": summary.get("elapsed_time"),
        "avg_hr": summary.get("average_heartrate"),
        "max_hr": summary.get("max_heartrate"),
        "avg_pace_s": round(avg_pace, 2) if avg_pace else None,
        "gap_s": round(gap, 2) if gap else None,
        "elevation_gain_m": summary.get("total_elevation_gain"),
        "cadence": summary.get("average_cadence"),
        "rpe": summary.get("perceived_exertion"),
        "relative_effort": summary.get("suffer_score"),
        "splits": splits,
    }


async def tool_list_activities(
    storage: Storage,
    strava: StravaClient,
    athlete_id: int,
    weeks: int = 4,
    activity_type: str = "Run",
    granularity: str = "mile",
) -> dict[str, Any]:
    await backfill_or_incremental(storage, strava, athlete_id)
    since = _epoch_days_ago(weeks * 7)
    summaries = storage.list_activities(athlete_id, since_epoch=since, activity_type=activity_type)
    rows = [await _activity_to_row(storage, strava, s, granularity) for s in summaries]
    return {"count": len(rows), "weeks": weeks, "granularity": granularity, "activities": rows}


async def tool_get_activity(
    storage: Storage,
    strava: StravaClient,
    athlete_id: int,
    id: int,
    granularity: str = "mile",
) -> dict[str, Any]:
    summary = storage.get_activity_summary(id)
    if not summary:
        raise ValueError(f"Activity {id} not in store; sync first.")
    detail = await ensure_activity_detail(storage, strava, id)
    streams = None
    if granularity.startswith("custom_") or (summary.get("moving_time") or 0) > 0:
        streams = await ensure_streams(storage, strava, id)
    splits = splits_for_granularity(granularity, detail, streams)

    laps = detail.get("laps") or []
    user_laps = [l for l in laps if l.get("lap_index") and not l.get("split")]
    auto_splits = [l for l in laps if l.get("split")]

    athlete = storage.get_athlete(athlete_id) or {}
    hr_zones = athlete.get("hr_zones") or default_zones_from_max_hr(summary.get("max_heartrate") or 190)

    tiz = {}
    drift = {"first_half_avg_hr": None, "second_half_avg_hr": None, "delta_bpm": None}
    decoupling = None
    if streams:
        hr_data = (streams.get("heartrate") or {}).get("data") or []
        time_data = (streams.get("time") or {}).get("data") or []
        v_data = (streams.get("velocity_smooth") or {}).get("data") or []
        if hr_data and time_data:
            tiz = time_in_hr_zones(hr_data, time_data, hr_zones)
            drift = hr_drift(hr_data, time_data)
            if (summary.get("moving_time") or 0) > 3600:
                decoupling = aerobic_decoupling(hr_data, v_data, time_data)

    workout = parse_workout_structure(summary.get("name"), detail.get("description"))
    intervals = match_intervals_to_laps(workout, laps) if workout else []

    return {
        "id": id,
        "title": summary.get("name"),
        "description": detail.get("description"),
        "type": summary.get("type"),
        "workout_type": summary.get("workout_type"),
        "date": summary.get("start_date_local"),
        "distance_m": summary.get("distance"),
        "moving_time_s": summary.get("moving_time"),
        "elapsed_time_s": summary.get("elapsed_time"),
        "elevation_gain_m": summary.get("total_elevation_gain"),
        "avg_hr": summary.get("average_heartrate"),
        "max_hr": summary.get("max_heartrate"),
        "splits": splits,
        "user_laps": user_laps,
        "auto_splits": auto_splits,
        "time_in_hr_zones_s": tiz,
        "hr_drift": drift,
        "aerobic_decoupling_pct": decoupling,
        "parsed_workout": workout,
        "intervals": intervals,
    }


async def tool_get_best_efforts(
    storage: Storage,
    strava: StravaClient,
    athlete_id: int,
    window_days: int = 90,
    distances: list[int] | None = None,
) -> dict[str, Any]:
    distances = distances or DEFAULT_DISTANCES_M
    await backfill_or_incremental(storage, strava, athlete_id)
    since = _epoch_days_ago(window_days)
    results: dict[str, Any] = {}
    for d in distances:
        rows = storage.best_efforts_in_window(athlete_id, d, since)
        if rows:
            best = rows[0]
            results[str(d)] = {
                "distance_m": d,
                "source": "strava_best_efforts",
                "moving_time_s": best["moving_time"],
                "pace_s_per_km": round(best["moving_time"] / (d / 1000.0), 2),
                "activity_id": best["activity_id"],
                "date": best["start_date"],
            }
            continue
        best_overall: dict[str, Any] | None = None
        for activity_id in storage.activities_with_streams_in_window(athlete_id, since):
            streams = await ensure_streams(storage, strava, activity_id)
            be = best_effort_from_streams(streams, float(d))
            if be is None:
                continue
            if best_overall is None or be["moving_time"] < best_overall["moving_time_s"]:
                summary = storage.get_activity_summary(activity_id) or {}
                best_overall = {
                    "distance_m": d,
                    "source": "streams_sliding_window",
                    "moving_time_s": be["moving_time"],
                    "pace_s_per_km": be["pace_s_per_km"],
                    "activity_id": activity_id,
                    "date": summary.get("start_date"),
                }
        results[str(d)] = best_overall
    return {"window_days": window_days, "best_efforts": results}
