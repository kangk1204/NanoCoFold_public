"""Check materialization, sample selection and reload without running an engine."""
import json

import numpy as np
import pytest
from Bio.PDB import MMCIFIO, PDBParser

from nanocofold import cli, opendde, score_complex as sc
from nanocofold.platform.results import ResultReader
from nanocofold.scripts.chai_fold import save_extra_scores
from nanocofold.utils.candidate_tables import read_candidates


def sample(folder, name="run_model_0.pdb"):
    path = folder / name
    path.write_text(
        "ATOM      1  CA  ALA A   1       0.000   0.000   0.000  1.00 80.00           C  \n"
        "ATOM      2  CA  GLY B   1       3.000   0.000   0.000  1.00 80.00           C  \nEND\n")
    return path


def test_boltz_pdb_reload(tmp_path):
    path = sample(tmp_path)
    np.savez(tmp_path / "pae_run_model_0.npz", pae=np.array([[0., 3.], [7., 0.]]))
    (tmp_path / "confidence_run_model_0.json").write_text('{"iptm": 0.625}')
    p = ResultReader(tmp_path)._prediction_for_path(path)
    assert sc.load_confidence(p).get("iptm") == .625
    np.testing.assert_array_equal(sc.load_pae(p), [[0., 3.], [7., 0.]])


def test_mixed_coordinate_files_same_sample(tmp_path):
    sample(tmp_path)
    (tmp_path / "run_model_0.cif").write_text("data_second\n")
    with pytest.raises(ValueError):
        sc.find_prediction_files(tmp_path)


def test_model_id_is_not_arbitrary_filename_suffix(tmp_path):
    sample(tmp_path, "specimen_42.pdb")
    assert sc.find_prediction_files(tmp_path).sample_index is None


@pytest.mark.parametrize("field", ["", "0", "0.0", "NA", "NULL", "1e-400"])
def test_table_to_scoring_model_index(tmp_path, field):
    sample(tmp_path)
    table = tmp_path / "jobs.csv"
    table.write_text(f"design_id,sequence,pred_dir,model_index\n001,G,{tmp_path},{field}\n")
    scored = cli._score_candidates({}, read_candidates(table), {"sequence": "A"})
    assert scored["design_id"].tolist() == ["001"]
    if field in ("", "0", "0.0"):
        assert "error" not in scored
        assert scored["prediction_sample_index"].tolist() == [0]
    else:
        assert "error" in scored and "모델" in scored["error"].iloc[0]


@pytest.mark.parametrize("fault", ["none", "pae", "pair", "indices", "asym"])
def test_opendde_preserves_numeric_types(tmp_path, fault):
    writer = MMCIFIO()
    writer.set_structure(PDBParser(QUIET=True).get_structure("x", sample(tmp_path)))
    writer.save(str(tmp_path / "nanocofold_sample_0.cif"))
    data = dict(atom_to_token_idx=[0, 1], token_asym_id=[0, 1], token_pair_pae=[[0, 1], [4, 0]],
                atom_plddt=[.8, .8])
    confidence = dict(iptm=.7, ptm=.8, chain_pair_iptm=[[0, 1], [.25, .5]])
    if fault == "pae":
        data["token_pair_pae"][0][1] = True
    if fault == "pair":
        confidence["chain_pair_iptm"][0][1] = True
    if fault == "indices":
        data["atom_to_token_idx"][0] = False
    if fault == "asym":
        data["token_asym_id"][1] = True
    (tmp_path / "nanocofold_full_data_sample_0.json").write_text(json.dumps(data))
    (tmp_path / "nanocofold_summary_confidence_sample_0.json").write_text(json.dumps(confidence))
    args = (tmp_path, tmp_path / "out", {"A": "A", "B": "G"}, 1)
    if fault == "none":
        opendde.normalize_outputs(*args)
        pred = sc.find_prediction_files(tmp_path / "out")
        np.testing.assert_array_equal(sc.load_pae(pred), [[0, 1], [4, 0]])
    else:
        with pytest.raises(ValueError):
            opendde.normalize_outputs(*args)


def test_chai_saving_rejects_invalid_array(tmp_path):
    with pytest.raises(ValueError):
        save_extra_scores(tmp_path, np.eye(2, dtype=bool), np.array([85, 79]))
    assert not list(tmp_path.glob("*.npz"))


def test_invalid_pair_is_not_perfect_iptm():
    conf = {"engine": "opendde", "chain_axis": ["B", "A", "C"],
            "chain_pair_iptm": [[1., True, .05], [.95, 1., .35], [.1, .2, 1.]]}
    value, _, _ = sc.target_binder_iptm(conf, "A", "B", ["A", "B", "C"], source="opendde")
    assert np.isnan(value)
