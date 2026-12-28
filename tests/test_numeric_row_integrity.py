"""Independently solvable ordering and index counterexamples."""
import numpy as np
import pandas as pd
import pytest

from nanocofold.rank_select import _zscore, composite_score


def test_failure_does_not_borrow_score_from_duplicate_index():
    frame = pd.DataFrame({"metric": [0., 1., 10.], "error": ["", "", "bad"]}, index=[5, 7, 5])
    got = composite_score(frame, {"rank": {"weights": {"metric": 1.}}})
    assert got.index.equals(frame.index)
    assert list(got.iloc[:2]) == [-1, 1]
    assert np.isnan(got.iloc[2])


@pytest.mark.parametrize("sample", [
    pd.Series([2**62, 2**62+1]), pd.Series([2**64-2, 2**64-1], dtype="uint64"),
    pd.Series([2**62, 2**62+1], dtype="Int64"),
    pd.Series([0., 1e-50], dtype="float64"), pd.Series([-1e308, 1e308])
])
def test_two_distinct_values_are_one_population_sigma_from_mean(sample):
    np.testing.assert_allclose(_zscore(sample), [-1., 1.], rtol=1e-14)


def test_common_shift_does_not_change_order():
    a = pd.Series([2**62 + i for i in (0, 1, 5)])
    np.testing.assert_allclose(_zscore(a), np.array([-2., -1., 3.]) / np.sqrt(14/3))
