from strava_mcp.analysis.splits import (
    derive_custom_splits,
    normalize_native_splits,
    pace_per_km,
    pace_per_mile,
    splits_for_granularity,
)


def test_pace_helpers():
    assert round(pace_per_km(1000, 240), 1) == 240.0
    assert round(pace_per_mile(1609.344, 360), 1) == 360.0
    assert pace_per_km(0, 0) is None


def test_normalize_native_splits_metric():
    splits = [
        {"distance": 1000, "moving_time": 240, "average_heartrate": 150, "elevation_difference": 5},
        {"distance": 1000, "moving_time": 250, "average_heartrate": 155, "elevation_difference": -2},
    ]
    rows = normalize_native_splits(splits, unit="km")
    assert rows[0]["split_number"] == 1
    assert rows[0]["pace"] == 240
    assert rows[0]["elevation_gain"] == 5 and rows[0]["elevation_loss"] == 0
    assert rows[1]["elevation_gain"] == 0 and rows[1]["elevation_loss"] == 2


def test_derive_custom_splits_400m():
    """Build a synthetic ~3.2km stream and ensure we get 8 splits of ~400m."""
    distance = [i for i in range(0, 3201)]      # 1m per sample
    time = [i for i in range(0, 3201)]          # 1s per sample (pace 1000s/km synthetic)
    hr = [150 + (i // 400) for i in range(3201)]
    altitude = [0.0] * 3201
    streams = {
        "distance": {"data": distance},
        "time": {"data": time},
        "heartrate": {"data": hr},
        "altitude": {"data": altitude},
    }
    out = derive_custom_splits(streams, 400.0)
    # First boundary at 400, ..., 3200 → 8 splits.
    assert len(out) == 8
    for i, row in enumerate(out, start=1):
        assert row["split_number"] == i
        # Roughly 400m per split (last one may be slightly smaller).
        assert 380 <= row["distance"] <= 420 or (i == 8 and row["distance"] > 0)


def test_splits_for_granularity_dispatch():
    detail = {
        "splits_metric": [{"distance": 1000, "moving_time": 240}],
        "splits_standard": [{"distance": 1609.344, "moving_time": 360}],
    }
    assert splits_for_granularity("km", detail, None)[0]["distance"] == 1000
    assert splits_for_granularity("mile", detail, None)[0]["distance"] == 1609.344
    # custom_ with no streams → empty
    assert splits_for_granularity("custom_400", detail, None) == []
    # unknown → empty
    assert splits_for_granularity("foo", detail, None) == []
