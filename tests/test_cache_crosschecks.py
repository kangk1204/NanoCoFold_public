"""Raw-to-cache transitions with adversarial ranks and partial score sidecars."""
import json
import numpy as np
import pytest
from Bio.PDB import MMCIFIO, PDBParser
from nanocofold import colabfold, screen, score_complex as sc

PAE = np.array([[0., 2.], [5., 0.]])
COORDS = ("ATOM      1  CA  GLY A   1       0.000   0.000   0.000  1.00 72.00           C  \n"
          "ATOM      2  CA  ALA B   1       4.000   0.000   0.000  1.00 81.00           C  \nEND\n")
CHAINS = {"A":"G","B":"A"}


def raw(folder, rank, i):
    stem = f"rank_{rank:03d}_test_{i}"
    (folder / f"a_unrelaxed_{stem}.pdb").write_text(COORDS)
    (folder / f"a_scores_{stem}.json").write_text(json.dumps(
        dict(iptm=.2*rank, ptm=.31, plddt=[72,81], pae=PAE.tolist())))


@pytest.mark.parametrize("ranks", [[2], [1, 1], [1, 3], [0]])
def test_rank_identity_before_copying(tmp_path, ranks):
    for i, rank in enumerate(ranks):
        raw(tmp_path, rank, i)
    out = tmp_path/"normalized"
    with pytest.raises(ValueError):
        colabfold._normalize(tmp_path, "a", out, CHAINS)
    assert not list(out.glob("*.pdb"))


def test_native_order_not_creation_order(tmp_path):
    for i, rank in enumerate([2,1]):
        raw(tmp_path, rank, i)
    out = tmp_path/"normalized"
    assert colabfold._normalize(tmp_path, "a", out, CHAINS) == 2
    assert colabfold._valid_outputs(out, CHAINS, 2)
    assert [sc.load_confidence(sc.find_prediction_files(out,model_index=i))["iptm"] for i in (0,1)] == [.2,.4]


def test_cache_checks_the_same_confidence_used_at_scoring(tmp_path):
    path = tmp_path / "input.pdb"
    path.write_text(COORDS)
    writer = MMCIFIO()
    writer.set_structure(PDBParser(QUIET=True).get_structure("x", path))
    writer.save(str(tmp_path/"pred.model_idx_0.cif"))
    np.savez(tmp_path/"scores_extra_idx_0.npz", pae=PAE)
    np.savez(tmp_path/"scores.model_idx_0.npz", iptm=[.3,.8])
    assert not screen._valid_chai_artifacts(tmp_path, 2, CHAINS)


def test_conflicting_native_pae_does_not_override_checked_axes(tmp_path):
    path=tmp_path/"x.pdb"
    path.write_text(COORDS)
    scores, extra = tmp_path/"score.npz", tmp_path/"extra.npz"
    np.savez(scores, iptm=.73, pae=PAE.T)
    np.savez(extra, pae=PAE)
    with pytest.raises(ValueError):
        sc.prepare_scoring_context(sc.PredictionFiles(path, scores_npz=scores, pae_npz=extra))


def test_identical_two_sources_are_safe(tmp_path):
    path=tmp_path/"x.pdb"
    path.write_text(COORDS)
    scores, extra = tmp_path/"score.npz", tmp_path/"extra.npz"
    np.savez(scores, iptm=.43, pae=PAE)
    np.savez(extra, PAE=PAE.copy())
    pred=sc.PredictionFiles(path, scores_npz=scores, pae_npz=extra)
    np.testing.assert_array_equal(sc.prepare_scoring_context(pred).pae, PAE)


def test_conflicting_keys_do_not_pass_cache(tmp_path):
    side = tmp_path / "extra.npz"
    np.savez(side, pae=PAE, PAE=PAE.T)
    with pytest.raises(ValueError):
        sc.load_pae(sc.PredictionFiles(tmp_path / "x.pdb", pae_npz=side))
    assert not screen._valid_pae_file(side, 2)
    np.savez(side, pae=PAE, PAE=PAE.copy())
    assert screen._valid_pae_file(side, 2)


@pytest.mark.parametrize("indexed", [True, False])
def test_separate_matrices_must_agree_at_cache_entry(tmp_path, indexed):
    coord = tmp_path / "paired.pdb"
    coord.write_text(COORDS)
    writer = MMCIFIO()
    writer.set_structure(PDBParser(QUIET=True).get_structure("pair", coord))
    writer.save(str(tmp_path / "pred.model_idx_0.cif"))
    side = tmp_path / ("scores_extra_idx_0.npz" if indexed else "scores_extra.npz")
    np.savez(tmp_path / "scores.model_idx_0.npz", iptm=.75, pae=PAE)
    np.savez(side, pae=PAE.T)
    assert not screen._valid_chai_artifacts(tmp_path, 2, {"A":"G", "B":"A"})
    np.savez(side, pae=PAE.copy())
    assert screen._valid_chai_artifacts(tmp_path, 2, {"A":"G", "B":"A"})
