"""Additional controls for score availability, contact semantics and publication."""
import json
from pathlib import Path

import numpy as np
import pytest

from nanocofold import complex as assembly, score_complex as sc
from nanocofold.scripts import chai_fold


def four_points(tmp_path, low=80., high=80.):
    lines = []
    for row, (ch, n, x, y, conf) in enumerate(
            [("A",1,0,0,low),("A",2,10,0,80.),("A",3,0,10,80.),("B",1,4,0,high)], 1):
        lines.append(f"ATOM  {row:5d}  CA  GLY {ch}{n:4d}    {x:8.3f}{y:8.3f}{0.:8.3f}{1.:6.2f}{conf:6.2f}           C  \n")
    path = tmp_path / "four.pdb"
    path.write_text("".join(lines)+"END\n")
    return path


def inputs():
    return [dict(name=c, id=c, original_positions=list(range(1,n+1)), sequence="G"*n)
            for c, n in [("A",3), ("B",1)]]


def test_optional_bad_confidence_never_revives_a_gate(tmp_path):
    path = four_points(tmp_path, low=115, high=35)
    result = sc.score_complex(path, "A", "B", [], {})
    assert result["n_contacts"] == 1 and result["n_clashes"] == 0
    assert np.isnan(result["interface_plddt"]) and not result["pass_plddt"]


def test_historical_numeric_axes_after_chain_verification(tmp_path):
    path = four_points(tmp_path)
    score = tmp_path / "scores.json"
    score.write_text(json.dumps({"pair_chains_iptm": {"1":{"0":.11},"0":{"1":.92}}}))
    data = assembly.structure_data(sc.PredictionFiles(path, confidence_json=score), inputs(), {})
    pair = data["pair_metrics"][0]
    assert (pair["iptm_a_to_b"], pair["iptm_b_to_a"]) == (.92,.11)


def test_configured_contacts_do_not_change_reference_definition(tmp_path):
    path = four_points(tmp_path)
    cfg = {"complex": {"reference_path": str(path)}, "score": {"contact_cutoff": 3.5}}
    data = assembly.structure_data(sc.PredictionFiles(path), inputs(), cfg)
    assert data["contacts"] == []
    assert data["reference"]["fnat_5A"] == 1.0
    assert data["reference"]["reference_contacts_5A"] == 1


def test_chai_publish_rollback_and_next_attempt(tmp_path, monkeypatch):
    def save(k):
        chai_fold.save_extra_scores(tmp_path, np.array([[[k]],[[k+1]]]),
                                    np.array([[70],[71]]), sample_count=2)
    save(1)
    before = {p.name:p.read_bytes() for p in tmp_path.iterdir()}
    real = Path.replace
    def interrupt(p, dest):
        if dest.name == "scores_extra_idx_1.npz" and p.name == dest.name:
            raise OSError(5, "rename interrupted")
        return real(p,dest)
    with monkeypatch.context() as ctx:
        ctx.setattr(Path, "replace", interrupt)
        with pytest.raises(OSError, match="rename interrupted"):
            save(6)
    assert {p.name:p.read_bytes() for p in tmp_path.iterdir()} == before
    save(11)
    for path, expected in [("scores_extra.npz",11),("scores_extra_idx_0.npz",11),("scores_extra_idx_1.npz",12)]:
        with np.load(tmp_path/path) as f:
            assert f["pae"].item() == expected


def test_zero_percent_is_measured_when_source_unit_is_known(tmp_path):
    p = sc.PredictionFiles(four_points(tmp_path, 0, 0), source="opendde")
    result = sc.score_complex(p.cif, "A", "B", [], {}, pred=p)
    assert result["interface_plddt"] == 0.0
    assert not result["pass_plddt"]
