"""Duration representability model: shared by builder (warnings)
and exporter (types)."""

import pytest

from engines.duration import TICKS_PER_QUARTER, duration_shape


def test_exact_base_types():
    assert duration_shape(3840) == ("whole", 0)
    assert duration_shape(1920) == ("half", 0)
    assert duration_shape(960) == ("quarter", 0)
    assert duration_shape(480) == ("eighth", 0)
    assert duration_shape(240) == ("16th", 0)


def test_dotted_variants():
    assert duration_shape(720) == ("eighth", 1)   # 1.5 × eighth
    assert duration_shape(840) == ("eighth", 2)   # 1.75 × eighth
    assert duration_shape(1440) == ("quarter", 1)  # 1.5 × quarter
    assert duration_shape(1680) == ("quarter", 2)  # 1.75 × quarter
    assert duration_shape(2880) == ("half", 1)     # 1.5 × half


def test_triplet_is_not_representable():
    with pytest.raises(ValueError, match="not representable"):
        duration_shape(320)  # 960/3: tuplet territory


def test_septuplet_not_representable():
    with pytest.raises(ValueError, match="not representable"):
        duration_shape(137)  # 960 * 1/7


def test_tiny_residue_not_representable():
    with pytest.raises(ValueError, match="not representable"):
        duration_shape(50)


def test_ticks_per_quarter_constant_pinned():
    assert TICKS_PER_QUARTER == 960
