from strava_mcp.analysis.hr import (
    aerobic_decoupling,
    default_zones_from_max_hr,
    hr_drift,
    time_in_hr_zones,
)


def test_time_in_hr_zones_counts_correctly():
    # 100s in z1, 100s in z2.
    hr = [110] * 100 + [150] * 100
    t = list(range(200))
    zones = [
        {"name": "Z1", "min": 0, "max": 120},
        {"name": "Z2", "min": 121, "max": 160},
        {"name": "Z3", "min": 161, "max": None},
    ]
    out = time_in_hr_zones(hr, t, zones)
    assert round(out["Z1"]) == 99  # one less than 100 because we step from index 1
    assert round(out["Z2"]) == 100
    assert out["Z3"] == 0


def test_hr_drift_positive_when_hr_rises():
    hr = [140] * 50 + [160] * 50
    t = list(range(100))
    out = hr_drift(hr, t)
    assert out["delta_bpm"] > 0


def test_aerobic_decoupling_returns_none_when_too_short():
    hr = [140] * 30
    v = [3.0] * 30
    t = list(range(30))
    assert aerobic_decoupling(hr, v, t) is None


def test_aerobic_decoupling_positive_with_cardiac_drift():
    n = 600
    t = list(range(n))
    v = [3.0] * n
    # HR rises in second half despite constant pace → positive decoupling.
    hr = [140] * (n // 2) + [160] * (n - n // 2)
    decoupling = aerobic_decoupling(hr, v, t)
    assert decoupling is not None and decoupling > 0


def test_default_zones_from_max_hr_partitions_range():
    zones = default_zones_from_max_hr(200)
    assert zones[0]["max"] == 120
    assert zones[-1]["max"] is None
    # min/max boundaries do not overlap.
    for prev, cur in zip(zones, zones[1:]):
        if prev["max"] is not None:
            assert cur["min"] == prev["max"] + 1
