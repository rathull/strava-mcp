from datetime import date, timedelta

from strava_mcp.analysis.trimp import ctl_atl_tsb, daily_trimp_series, trimp_banister


def test_trimp_banister_monotonic_in_hr():
    a = trimp_banister(60, 130, 50, 190, "M")
    b = trimp_banister(60, 160, 50, 190, "M")
    c = trimp_banister(60, 180, 50, 190, "M")
    assert a < b < c


def test_trimp_banister_zero_when_zero_duration():
    assert trimp_banister(0, 150, 50, 190, "M") == 0.0


def test_daily_series_fills_gaps_and_assigns_correctly():
    start = date(2026, 1, 1)
    end = date(2026, 1, 7)
    activities = [
        {"start_date": "2026-01-03T12:00:00Z", "moving_time": 3600, "average_heartrate": 150},
        {"start_date": "2026-01-03T18:00:00Z", "moving_time": 1800, "average_heartrate": 140},
        {"start_date": "2025-12-30T12:00:00Z", "moving_time": 3600, "average_heartrate": 150},  # out of window
    ]
    series = daily_trimp_series(activities, hr_rest=50, hr_max=190, sex="M", start_day=start, end_day=end)
    assert len(series) == 7
    assert series[date(2026, 1, 3)] > 0
    # Other days should be exactly 0.
    for d, v in series.items():
        if d != date(2026, 1, 3):
            assert v == 0


def test_ctl_atl_tsb_progression():
    days = {date(2026, 1, 1) + timedelta(days=i): 100.0 for i in range(60)}
    metrics = ctl_atl_tsb(days)
    last = metrics[date(2026, 1, 1) + timedelta(days=59)]
    # ATL settles faster than CTL; with constant load CTL → TRIMP daily, but at t=60d
    # both should approach 100. ATL is faster so atl > ctl initially → tsb negative.
    assert last["ctl"] > 70
    assert last["atl"] > last["ctl"] - 5  # roughly converging
