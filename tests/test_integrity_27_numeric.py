"""Independent population moments, position identity, and unavailable metrics."""
from decimal import Decimal, localcontext
from datetime import date

import numpy as np
import pandas as pd
import pytest

from nanocofold import cli, rank_select


def _measured_only_oracle(xs):
    with localcontext() as ctx:
        ctx.prec = 110
        a = [Decimal.from_float(float(x)) for x in xs]
        mean = sum(a) / len(a)
        std = (sum((x - mean) ** 2 for x in a) / len(a)).sqrt()
        return [float((x - mean) / std) if std else 0. for x in a]


@pytest.mark.parametrize("x", [-1., -0.5, -3.0])
def test_adjacent_esm_is_centered(x):
    # Two distinct numbers have population z-scores -1 and +1.
    s = pd.Series([x, np.nextafter(x, 0.), np.nan])
    np.testing.assert_array_equal(cli._esm_zscores(s), [-1., 1., np.nan])


def test_esm_missing_row_does_not_inherit_duplicate_label():
    s = pd.Series([-4., np.nan, -2.], index=[3, 3, 2])
    actual = cli._esm_zscores(s)
    assert list(actual.index) == [3, 3, 2]
    np.testing.assert_array_equal(actual, [-1., np.nan, 1.])


@pytest.mark.parametrize("xs", [[-1e308, 0., 1e308], [-5.e-324, -1.e-323, -1.5e-323],
                                [1., 1., 1.], [-1., -1., -1.0000000000000002]])
def test_esm_numeric_control(xs):
    s = pd.Series(xs + [np.inf, None, -np.inf])
    expected = _measured_only_oracle(xs) + [np.nan]*3
    np.testing.assert_allclose(cli._esm_zscores(s), expected, rtol=1e-13, atol=1e-14, equal_nan=True)


@pytest.mark.parametrize("values", [
    pd.to_datetime(["2023-01-01","2024-01-01"]),
    pd.to_timedelta([4, 7], unit="h"),
    np.array([1+9j, 1.7-5j]),
    [True, False],
])
def test_nonreal_cohort_never_counts_as_measured(values):
    cfg = {"rank": {"weights": {"x": 1.}}}
    frame = pd.DataFrame({"x": values})
    assert rank_select._available_weights(frame, cfg) == ({}, {"x": 1.})
    assert rank_select._weighted_unavailable_rows(frame, cfg).all()


@pytest.mark.parametrize("bad", [True, np.bool_(True), 1+2j, np.complex64(3+4j), date(2024, 1, 1)])
def test_mixed_bad_value_cannot_poison_neighbors(bad):
    frame = pd.DataFrame({"x": pd.Series([0., bad, "2.5", None], dtype=object)})
    np.testing.assert_array_equal(rank_select._numeric_metric(frame.x), [0., np.nan, 2.5, np.nan])
    np.testing.assert_array_equal(cli._esm_zscores(frame.x), [-1., np.nan, 1., np.nan])
    cfg = {"rank": {"weights": {"x": 1.}}}
    assert list(rank_select._weighted_unavailable_rows(frame, cfg)) == [False, True, False, True]


def test_adjacent_integer_centering_and_sign():
    values = pd.Series([2**62, 2**62 + 1, 2**62 + 2], dtype="int64")
    reference = _measured_only_oracle([-1., 0., 1.])
    np.testing.assert_allclose(rank_select._zscore(values, False), -np.array(reference), atol=1e-14)
    np.testing.assert_allclose(cli._esm_zscores(values), reference, atol=1e-14)


@pytest.mark.parametrize("reverse", [False, True])
def test_two_opposite_metrics_cancel_before_id_tiebreak(reverse):
    # Two different observations have population z-scores -1 and +1.
    # Equal positive weights and opposite ordering imply two exact zeros.
    f = pd.DataFrame({"design_id": ["Z", "A"], "cluster_id": [1, 2],
                      "m1": [-4., 12.], "m2": [1., 0.]})
    if reverse:
        f = f.iloc[::-1]
    cfg = {"rank": {"weights": {"m1": 1., "m2": 1.}}}
    ranked = rank_select.rank_candidates(f, cfg)
    assert ranked.design_id.tolist() == ["A", "Z"]
    assert ranked.composite_score.tolist() == [0., 0.]


def test_center_correction_keeps_measured_positions_and_exact_zero():
    s = pd.Series([-4., np.nan, 12.], index=[3, 3, 3])
    np.testing.assert_array_equal(cli._esm_zscores(s), [-1., np.nan, 1.])


def test_adjacent_weight_is_a_real_advantage_not_a_tie():
    f = pd.DataFrame({"design_id": ["Z", "A"], "cluster_id": [1, 2],
                      "m1": [-4., 12.], "m2": [1., 0.]})
    cfg = {"rank": {"weights": {"m1": 1., "m2": np.nextafter(1., 2.)}}}
    ranked = rank_select.rank_candidates(f, cfg)
    assert ranked.design_id.tolist() == ["Z", "A"]
    assert ranked.composite_score.iloc[0] > 0 > ranked.composite_score.iloc[1]


@pytest.mark.parametrize("dtype", ["float16", "float32", "Float32", "float64"])
def test_identical_observations_cancel_across_storage_types(dtype):
    # Every number below is exactly representable in all four input formats.
    # Opposite equal weights on identical data must cancel, independent of std.
    values = [-1.0, 0.0, 1.0]
    frame = pd.DataFrame({"design_id": ["Z", "A", "B"], "cluster_id": [1, 2, 3],
                          "x": pd.Series(values, dtype=dtype), "y": values})
    cfg = {"rank": {"weights": {"x": 1.0, "y": -1.0}}}
    before = frame.copy(deep=True)
    actual = rank_select.composite_score(frame, cfg)
    assert actual.tolist() == [0.0, 0.0, 0.0]
    assert rank_select.rank_candidates(frame, cfg).design_id.tolist() == ["A", "B", "Z"]
    pd.testing.assert_frame_equal(frame, before)


@pytest.mark.parametrize("dtype", ["float16", "float32", "Float32", "float64"])
def test_storage_width_does_not_reverse_a_genuine_weight_difference(dtype):
    x = pd.Series([-1, 0, 1], dtype=dtype)
    frame = pd.DataFrame({"design_id": ["Z", "A", "B"], "cluster_id": [1, 2, 3],
                          "x": x, "y": [-1.0, 0.0, 1.0]})
    cfg = {"rank": {"weights": {"x": 1.0, "y": -(1.0 - 2 ** -30)}}}
    # Both standard deviations are sqrt(2/3). Positive net weight leaves x
    # strictly increasing. Rounding everything near zero would put A first.
    assert rank_select.rank_candidates(frame, cfg).design_id.tolist() == ["B", "A", "Z"]
