"""Existing substitution workflow must preserve every fixed residue."""
from itertools import combinations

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


_ENGINES = ("chai1", "boltz2", "opendde", "colabfold")
_ROUTES = [(engine,) for engine in _ENGINES] + [
    subset for count in range(2, 5) for subset in combinations(_ENGINES, count)
]


@pytest.mark.parametrize("engines", _ROUTES, ids=lambda route: "+".join(route))
def test_mock_mature_dispatch_keeps_identical_fixed_framework_for_every_engine(tmp_path, monkeypatch, engines):
    import yaml
    from audit121_fixtures import small_config, VHH
    from nanocofold import cli, screen

    cfg = small_config("mature")
    cfg["run"]["outdir"] = str(tmp_path / "runs")
    cfg["target"]["hotspots"] = []
    cfg["mature"]["library"] = {
        "strategy": "random", "size": 3, "min_mutations": 1, "max_mutations": 1,
        "mutation_region": "cdr3",
    }
    cfg["mature"]["prefilter"] = {"mode": "none", "top_n": 3}
    cfg["rank"].update(include_wt_control=True, final_n=3)
    cfg["screen"].update(restraint={"enabled": False}, engine=engines[0],
        comparison={"enabled": len(engines) > 1, "engines": list(engines)})
    config_path = tmp_path / "input.yaml"
    config_path.write_text(yaml.safe_dump(cfg))
    dispatched = {}
    real_predict = screen.predict_complexes

    def observed(config, path, target, candidates, **kwargs):
        table = dispatched.setdefault(kwargs["engine"], {})
        for row in candidates.itertuples(index=False):
            source_id = row.design_id.removeprefix(kwargs["engine"] + "__")
            table[source_id] = row.sequence
            assert row.sequence[:104] == VHH[:104]
            assert row.sequence[105:] == VHH[105:]
        assert kwargs["mock"] is True
        result = real_predict(config, path, target, candidates, **kwargs)
        assert len(result) == len(candidates)
        return result

    monkeypatch.setattr(screen, "predict_complexes", observed)
    assert cli.main(["run", "--config", str(config_path)]) == 0
    assert set(dispatched) == set(engines)
    for table in dispatched.values():
        assert len(table) == len(set(table.values())) == 3
        assert table["WT"] == VHH
        assert table == dispatched[engines[0]]
