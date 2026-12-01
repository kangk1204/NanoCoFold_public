"""Existing substitution workflow must preserve every fixed residue."""
import pandas as pd
import pytest

from nanocofold import mature


WT = "ACDEFGHIKLMNPQRSTVWY" * 2
CDRS = {"CDR1": (3, 6), "CDR2": (10, 13), "CDR3": (20, 23)}
CFG = {"mature": {"library": {"strategy": "dms", "max_variants": 12}}}


def test_valid_existing_library_records_framework_sequence_check():
    result = mature.generate_library(WT, CDRS, CFG)
    assert result.attrs["framework_sequence_check"] == {
        "checked": 13, "fixed_positions": 29,
    }


@pytest.mark.parametrize("sequence", ["V" + WT[1:], WT[1:]])
def test_invalid_generated_candidate_is_stopped_before_screening(monkeypatch, sequence):
    mutant = pd.DataFrame([
        {"variant_id": "WT", "sequence": WT},
        {"variant_id": "broken", "sequence": sequence},
    ])
    monkeypatch.setattr(mature, "generate_dms_library", lambda *args, **kwargs: mutant)
    with pytest.raises(ValueError, match=r"framework sequence.*broken"):
        mature.generate_library(WT, CDRS, CFG)


def test_cdr3_only_locks_other_loops_and_reaches_screening_receipt(tmp_path):
    config = {"mature": {"library": {
        "strategy": "random", "size": 11, "min_mutations": 1, "max_mutations": 1,
        "mutation_region": "cdr3",
    }, "prefilter": {"mode": "none"}}}
    frame = mature.generate_library(WT, CDRS, config)
    assert frame.sequence.str[:19].eq(WT[:19]).all()
    assert frame.sequence.str[23:].eq(WT[23:]).all()
    _, receipt = mature.run_prefilter(frame, WT, config, tmp_path)
    assert receipt["framework_sequence_check"] == {"checked": 11, "fixed_positions": 37}
