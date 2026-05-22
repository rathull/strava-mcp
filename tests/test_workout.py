from strava_mcp.analysis.workout import match_intervals_to_laps, parse_workout_structure


def test_parse_basic_repeats():
    s = parse_workout_structure("6x800 @ 5k pace", None)
    assert s and s["reps"] == 6 and s["rep_distance_m"] == 800


def test_parse_with_unit_mi():
    s = parse_workout_structure("3x1mi @ 6:30", None)
    assert s and s["reps"] == 3 and abs(s["rep_distance_m"] - 1609.344) < 0.001


def test_parse_unicode_times_symbol():
    s = parse_workout_structure(None, "5×1000m at 3:45/km")
    assert s and s["reps"] == 5 and s["rep_distance_m"] == 1000


def test_parse_returns_none_when_no_pattern():
    assert parse_workout_structure("Easy recovery", None) is None
    assert parse_workout_structure(None, None) is None


def test_match_intervals_to_laps_picks_closest():
    structure = {"reps": 3, "rep_distance_m": 400.0, "target": "1:30", "raw_match": "3x400"}
    laps = [
        {"distance": 600, "moving_time": 240, "lap_index": 1, "start_index": 0},
        {"distance": 400, "moving_time": 90, "lap_index": 2, "average_heartrate": 170, "start_index": 100},
        {"distance": 200, "moving_time": 90, "lap_index": 3, "start_index": 200},
        {"distance": 400, "moving_time": 92, "lap_index": 4, "average_heartrate": 172, "start_index": 300},
        {"distance": 400, "moving_time": 91, "lap_index": 5, "average_heartrate": 174, "start_index": 400},
    ]
    out = match_intervals_to_laps(structure, laps)
    assert len(out) == 3
    # All picked laps should be 400m, ordered by start_index.
    assert [r["actual_distance_m"] for r in out] == [400, 400, 400]
    assert [r["rep"] for r in out] == [1, 2, 3]
