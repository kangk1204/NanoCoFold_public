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


def test_parent_sources_must_agree_after_normalization(tmp_path):
    fasta = tmp_path / "parent.fa"
    fasta.write_text(">parent\n" + WT + "\n")
    settings = {"wt_fasta": str(fasta)}
    cfg = {"mature": settings}
    for inline in ("", "   ", WT.lower(), WT[:10] + "\n" + WT[10:]):
        settings["wt_sequence"] = inline
        assert mature.resolve_wt_sequence(cfg) == WT
    settings["wt_sequence"] = "V" + WT[1:]
    with pytest.raises(ValueError, match="mature.wt_fasta"):
        mature.resolve_wt_sequence(cfg)


def test_conflicting_parent_is_rejected_before_cli_creates_a_run(tmp_path, capsys):
    import yaml
    from audit121_fixtures import small_config, VHH
    from nanocofold import cli

    cfg = small_config("mature")
    fasta = tmp_path / "parent.fa"
    fasta.write_text(">replacement\n" + "A" + VHH[1:] + "\n")
    cfg["mature"]["wt_fasta"] = str(fasta)
    config = tmp_path / "input.yaml"
    config.write_text(yaml.safe_dump(cfg))
    run = tmp_path / "conflicting-parent"
    assert cli.main(["run", "--config", str(config), "--run-dir", str(run)]) == 1
    assert "mature.wt_fasta" in capsys.readouterr().err
    assert not (run / "run_state.json").exists()


@pytest.mark.parametrize("ids", [[], ["variant"], ["WT", "WT"], ["WT", "same", "same"]])
def test_generated_library_requires_one_parent_and_unique_ids(monkeypatch, ids):
    frame = pd.DataFrame({"variant_id": ids, "sequence": [WT] * len(ids)})
    monkeypatch.setattr(mature, "generate_dms_library", lambda *args, **kwargs: frame)
    with pytest.raises(ValueError, match="WT"):
        mature.generate_library(WT, CDRS, {})


def test_invalid_residue_in_variable_position_is_rejected(monkeypatch):
    frame = pd.DataFrame({"variant_id": ["WT", "bad"], "sequence": [WT, WT[:3] + "X" + WT[4:]]})
    monkeypatch.setattr(mature, "generate_dms_library", lambda *args, **kwargs: frame)
    with pytest.raises(ValueError, match="bad"):
        mature.generate_library(WT, CDRS, {})


def test_library_check_uses_annotated_cdr_even_with_custom_ranges():
    frame = pd.DataFrame({"variant_id": ["WT", "variant"], "sequence": [WT, "V" + WT[1:]]})
    config = {"mature": {"library": {"strategy": "random", "mutation_region": "custom",
                                     "mutation_ranges": [[1, 3]]}}}
    with pytest.raises(ValueError, match="CDR 밖"):
        mature._check_framework_sequence(frame, WT, CDRS, config)


def test_explicit_wt_fasta_replaces_old_inline_parent(tmp_path):
    import yaml
    from audit121_fixtures import small_config, VHH
    from nanocofold import cli

    cfg = small_config("mature")
    cfg["mature"]["library"] = {"strategy": "dms", "max_variants": 1}
    config = tmp_path / "input.yaml"
    config.write_text(yaml.safe_dump(cfg))
    replacement = "A" + VHH[1:]
    fasta = tmp_path / "replacement.fa"
    fasta.write_text(">replacement\n" + replacement + "\n")
    run = tmp_path / "replacement-run"
    assert cli.main(["run", "--config", str(config), "--run-dir", str(run),
                     "--wt-fasta", str(fasta)]) == 0
    frame = pd.read_csv(run / "02_mature" / "prefiltered_candidates.csv")
    assert frame.loc[frame.variant_id == "WT", "sequence"].tolist() == [replacement]


def test_review_uses_uploaded_parent_and_rejects_ambiguous_config(tmp_path):
    from nanocofold.platform.inputs import InputManager

    fasta = tmp_path / "parent.fa"
    fasta.write_text(">file\n" + WT + "\n")
    replacement = "V" + WT[1:]
    manager = InputManager(tmp_path)
    payload = {"mode": "mature", "content": ">target\nACDEFGHIKLMNPQRSTVWY", "mock": True,
               "config": {"mature": {"wt_fasta": str(fasta), "wt_sequence": replacement}}}
    try:
        with pytest.raises(ValueError, match="mature.wt_fasta"):
            manager.fasta(payload)
        result = manager.fasta({**payload, "wt_fasta": ">uploaded\n" + WT})
        assert result["config"]["mature"]["wt_sequence"] == WT
        assert result["config"]["mature"]["wt_fasta"] is None
    finally:
        manager.close()
