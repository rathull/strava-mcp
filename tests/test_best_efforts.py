from strava_mcp.analysis.best_efforts import best_effort_from_streams


def _stream(distance, time):
    return {"distance": {"data": distance}, "time": {"data": time}}


def test_returns_none_for_too_short_activity():
    streams = _stream([0, 100, 200], [0, 50, 100])
    assert best_effort_from_streams(streams, 1000) is None


def test_finds_fastest_window():
    # 5km at constant 4:00/km (240s/km) is 1200s.
    distance = list(range(0, 6001, 5))
    # Pace 240s/km = 0.24s per meter; 5m → 1.2s.
    time = [round(i * 1.2, 3) for i in range(len(distance))]
    streams = _stream(distance, time)
    out = best_effort_from_streams(streams, 5000)
    assert out is not None
    # Should be ~1200s (give or take sampling granularity).
    assert 1195 <= out["moving_time"] <= 1205


def test_picks_fastest_segment_when_pace_varies():
    # First half slow, second half fast.
    distance = list(range(0, 6001, 5))
    time: list[float] = []
    t = 0.0
    for d in distance:
        if d < 3000:
            t += 1.5  # slower
        else:
            t += 0.9  # faster
        time.append(t)
    streams = _stream(distance, time)
    out = best_effort_from_streams(streams, 1000)
    # 1000m at 0.9s/5m = 0.18s/m → 180s; verify we pulled the fast section.
    assert out["moving_time"] < 200
