"""Quantisation arithmetic: exactness + property tests."""

from fractions import Fraction

import pytest
from hypothesis import given
from hypothesis import strategies as st

from engines.deterministic.quantise import seconds_to_ticks_exact, snap_tick

# --- fixed-value tests (each pins exact integers, no float slop) ---

def test_seconds_to_ticks_exact_quarter_at_90bpm():
    # 90 bpm -> a quarter lasts 60/90 = 2/3 s -> 2/3 s == 960 ticks exactly.
    # The rational 2/3 must be passed exactly; float(2/3) is a stringified
    # decimal and is NOT exact (that drift is what the module prevents).
    assert seconds_to_ticks_exact(Fraction(2, 3), 90) == 960


def test_seconds_to_ticks_float_perfect_tenth_still_exact_enough():  # sanity anchor
    assert seconds_to_ticks_exact(0.1, 90) == Fraction(144, 1)


def test_seconds_to_ticks_exact_uses_decimal_literals():
    # 0.1 s at 90 bpm: 0.1/(2/3)*960 = 144 exactly; float(0.1) would drift
    assert seconds_to_ticks_exact(0.1, 90) == Fraction(144, 1)


def test_snap_on_grid_is_error_free():
    assert snap_tick(Fraction(720), 240) == (720, Fraction(0))


def test_snap_below_half_rounds_down():
    # 100 < half step 120 -> snaps to 0 with signed error -100
    assert snap_tick(Fraction(100), 240) == (0, Fraction(-100))


def test_snap_more_than_half_rounds_up_with_positive_error():
    # 144 > half step 120 -> snaps forward to 240, error +96
    assert snap_tick(Fraction(144), 240) == (240, Fraction(96))


def test_snap_late_cell_rounds_to_its_own_cell():
    # 2472 is 72 into cell [2400, 4800) and half-step is 1200 -> stays 2400
    assert snap_tick(Fraction(2472), 2400) == (2400, Fraction(-72))


def test_snap_above_half_rounds_up():
    assert snap_tick(Fraction(360, 1), 480) == (480, Fraction(120))


def test_snap_tie_rounds_up():
    # exactly half a step attaches forward: 120 at step 240 -> 240, error +120
    assert snap_tick(Fraction(120), 240) == (240, Fraction(120))


def test_snap_rejects_nonpositive_grid():
    with pytest.raises(ValueError):
        snap_tick(Fraction(0), 0)


def test_seconds_to_ticks_rejects_negative():
    with pytest.raises(ValueError):
        seconds_to_ticks_exact(-0.1, 90)


# --- property tests: any non-negative input, same guarantees ---

positive_secs = st.floats(min_value=0.0, max_value=600.0, allow_nan=False, allow_infinity=False)
positive_bpm = st.floats(min_value=20.0, max_value=400.0, allow_nan=False, allow_infinity=False)
grid_steps = st.sampled_from([160, 192, 240, 320, 480])  # every exact particle of 960


@given(positive_secs, positive_bpm)
def test_seconds_to_ticks_is_non_negative(sec, bpm):
    assert seconds_to_ticks_exact(sec, bpm) >= 0


@given(positive_secs, positive_bpm)
def test_conversion_is_deterministic(sec, bpm):
    assert seconds_to_ticks_exact(sec, bpm) == seconds_to_ticks_exact(sec, bpm)


@given(positive_secs, positive_bpm, grid_steps)
def test_lossy_roundtrip_bounded_error(sec, bpm, step):
    ticks = seconds_to_ticks_exact(sec, bpm)
    snapped, error = snap_tick(ticks, step)
    half = Fraction(step, 2)
    assert -half <= error <= half
    assert snapped >= 0
    assert snapped - ticks == error


@given(st.integers(min_value=0, max_value=10**9), grid_steps)
def test_snap_against_raw_integers(tick, step):
    _snapped, error = snap_tick(Fraction(tick), step)
    half = Fraction(step, 2)
    assert -half <= error <= half
