"""Tests of the inference schedule (no LiteRT needed). Run: python -m pytest experiments/workload"""

import fedsbc_inference as fi


def test_peaks_are_deterministic_and_per_device():
    a = fi.make_peaks("2026", "NODE001", 3600, 480, (900, 1200), (120, 300))
    b = fi.make_peaks("2026", "NODE001", 3600, 480, (900, 1200), (120, 300))
    c = fi.make_peaks("2026", "NODE003", 3600, 480, (900, 1200), (120, 300))
    assert a == b and a != c
    assert all(480 <= s < e <= 3600 and 120 <= e - s <= 300 for s, e in a)
    assert len(a) >= 2


def test_cycle_repeats_every_cycle_and_starts_in_base():
    s = fi.Schedule(profile="cycle", cycle_s=3600, base_pct=25, peak_pct=80, peaks=[(600, 780)])
    assert s.at(0) == ("base", 25) and s.at(3600 * 7 + 100) == ("base", 25)
    assert s.at(700) == ("peak", 80) and s.at(3600 * 3 + 700) == ("peak", 80)


def test_steps_fixed_and_off():
    s = fi.Schedule(profile="steps", cycle_s=3600, steps=[0, 40, 80, 100], step_s=480)
    assert [s.at(t)[1] for t in (10, 500, 1000, 1500, 2000)] == [0, 40, 80, 100, 0]
    assert fi.Schedule(profile="fixed", fixed_pct=33).at(5) == ("fixed", 33)
    assert fi.Schedule(profile="off").at(5) == ("off", 0)


def test_profile_json_of_the_repo_is_valid():
    import os

    cfg = fi.load_profile(os.path.join(os.path.dirname(fi.__file__), "profile.json"))
    s = fi.schedule_from_profile(cfg, "NODE001")
    assert s.profile == "cycle" and s.base_pct == 25 and s.peak_pct == 80 and s.peaks
