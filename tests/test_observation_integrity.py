"""Independent small non-symmetric fixtures for structure and score identity."""
import json
import math

import numpy as np
import pandas as pd
import pytest
from Bio.PDB import MMCIFIO, PDBParser

from nanocofold import colabfold, complex as assembly, rank_select, score_complex as sc, screen

CHAINS = {"A": "GG", "B": "G"}
PAE = np.array([[0, 9, 1], [9, 0, 12], [4, 15, 0]], dtype=float)


def coords(path, order="AB", copies=1, collision=False):
    rows = {"A": [(1, "2" if collision else " ", 0), (12 if collision else 2, " ", 15)],
            "B": [(1, " ", 3)]}
    lines = []
    for sample in range(copies):
        if copies > 1:
            lines.append(f"MODEL     {sample+1:4d}\n")
        serial = 1
        for chain in order:
            for n, ins, x in rows[chain]:
                lines.append(f"ATOM  {serial:5d}  CA  GLY {chain}{n:4d}{ins}   {x:8.3f}{0.:8.3f}{0.:8.3f}{1.:6.2f}{80.:6.2f}           C  \n")
                serial += 1
        if copies > 1:
            lines.append("ENDMDL\n")
    path.write_text("".join(lines) + "END\n")
    return path


def archive(path, **fields):
    np.savez(path, **fields)
    return path


def cache_test(folder, engine, order="AB", copies=1, pae=PAE, index=0, iptm=0.75):
    if engine == "chai1":
        io = MMCIFIO()
        io.set_structure(PDBParser(QUIET=True).get_structure("x", coords(folder / "raw.pdb", order, copies)))
        io.save(str(folder / f"pred.model_idx_{index}.cif"))
        archive(folder / f"scores.model_idx_{index}.npz", iptm=iptm)
        archive(folder / f"scores_extra_idx_{index}.npz", pae=pae)
        return screen._valid_chai_artifacts(folder, 3, CHAINS)
    stem = f"{engine}_model_{index}"
    coords(folder / (stem + ".pdb"), order, copies)
    (folder / f"confidence_{stem}.json").write_text(json.dumps({"ptm": 0.8, "iptm": iptm}))
    archive(folder / f"pae_{stem}.npz", pae=pae)
    if engine == "boltz2":
        return screen._valid_boltz_artifacts(folder, CHAINS)
    return colabfold._valid_outputs(folder, CHAINS, 1)


@pytest.mark.parametrize("engine", ["chai1", "boltz2", "colabfold"])
def test_valid_cache(tmp_path, engine):
    assert cache_test(tmp_path, engine)


@pytest.mark.parametrize("engine", ["chai1", "boltz2", "colabfold"])
def test_reject_permuted_cache_axes(tmp_path, engine):
    assert not cache_test(tmp_path, engine, order="BA")


@pytest.mark.parametrize("engine", ["chai1", "boltz2", "colabfold"])
def test_reject_invalid_pae_in_cache(tmp_path, engine):
    assert not cache_test(tmp_path, engine, pae=PAE.astype(bool))


@pytest.mark.parametrize("engine", ["chai1", "boltz2", "colabfold"])
def test_reject_multiple_coordinate_models(tmp_path, engine):
    assert not cache_test(tmp_path, engine, copies=2)


@pytest.mark.parametrize("value", [True, -0.02, 1.02])
def test_colab_cache_confidence(tmp_path, value):
    assert not cache_test(tmp_path, "colabfold", iptm=value)


def test_colab_cache_sample_gap(tmp_path):
    assert not cache_test(tmp_path, "colabfold", index=1)


@pytest.mark.parametrize("fault", ["order", "models", "negative", "mixed", "plddt"])
def test_colab_ingress(tmp_path, fault):
    coords(tmp_path / "job_unrelaxed_rank_001_test.pdb", "BA" if fault == "order" else "AB",
           2 if fault == "models" else 1)
    payload = dict(pae=PAE.tolist(), plddt=[0, 55, 100], iptm=0, ptm=1)
    if fault in ("negative", "mixed"):
        payload["pae"][1][2] = -1e-50 if fault == "negative" else False
    if fault == "plddt":
        payload["plddt"][1] = 100.000001
    (tmp_path / "job_scores_rank_001_test.json").write_text(json.dumps(payload))
    with pytest.raises(ValueError):
        colabfold._normalize(tmp_path, "job", tmp_path / "dst", CHAINS)
    assert not list((tmp_path / "dst").glob("*.pdb"))


@pytest.mark.parametrize("bad", [PAE.astype(bool), PAE + 1j, PAE.astype(str)])
def test_reject_lossy_pae(tmp_path, bad):
    pred = sc.PredictionFiles(coords(tmp_path / "x.pdb"), pae_npz=archive(tmp_path / "x.npz", pae=bad))
    with pytest.raises(ValueError):
        sc.load_pae(pred)


@pytest.mark.parametrize("bad", [True, [0.05, 0.95], 0.2+0.1j])
def test_invalid_native_confidence(tmp_path, bad):
    pred = sc.PredictionFiles(coords(tmp_path / "x.pdb"), scores_npz=archive(tmp_path / "s.npz", iptm=bad))
    with pytest.raises(ValueError):
        sc.load_confidence(pred)


def test_singleton_and_per_residue_confidence(tmp_path):
    pred = sc.PredictionFiles(coords(tmp_path / "x.pdb"), scores_npz=archive(
        tmp_path / "s.npz", iptm=np.array([0.]), plddt=[60, 80, 100]))
    assert sc.load_confidence(pred) == {"iptm": 0., "plddt": 80.}


def evaluate(pred, **kwargs):
    path = kwargs.pop("path", pred.cif)
    return sc.score_complex(path, "A", kwargs.pop("binder", "B"), [], {}, pred=pred, **kwargs)


def test_directional_control(tmp_path):
    p = sc.PredictionFiles(coords(tmp_path / "x.pdb"), pae_npz=archive(tmp_path / "x.npz", pae=PAE))
    data = evaluate(p, context=sc.prepare_scoring_context(p))
    assert data["n_contacts"] == 1
    assert data["interface_pae_ab"] == 1
    assert data["interface_pae_ba"] == 4
    assert data["interface_pae"] == 2.5


def test_reject_residue_label_collision(tmp_path):
    with pytest.raises(ValueError):
        sc.prepare_scoring_context(sc.PredictionFiles(coords(tmp_path / "x.pdb", collision=True)))


def test_reject_self_interface(tmp_path):
    with pytest.raises(ValueError):
        evaluate(sc.PredictionFiles(coords(tmp_path / "x.pdb")), binder="A")


def test_reject_different_pred_file(tmp_path):
    with pytest.raises(ValueError):
        evaluate(sc.PredictionFiles(coords(tmp_path / "x.pdb")), path=coords(tmp_path / "y.pdb"))


def test_reject_different_score_archive(tmp_path):
    path = coords(tmp_path / "x.pdb")
    a = sc.PredictionFiles(path, pae_npz=archive(tmp_path / "a.npz", pae=PAE))
    b = sc.PredictionFiles(path, pae_npz=archive(tmp_path / "b.npz", pae=PAE.T))
    with pytest.raises(ValueError):
        evaluate(b, context=sc.prepare_scoring_context(a))


def test_reject_replaced_sidecar(tmp_path):
    p = sc.PredictionFiles(coords(tmp_path / "x.pdb"), pae_npz=archive(tmp_path / "a.npz", pae=PAE))
    ctx = sc.prepare_scoring_context(p)
    archive(tmp_path / "a.npz", pae=PAE.T)
    with pytest.raises(ValueError):
        evaluate(p, context=ctx)


def entries():
    return [dict(id=c, name=c, sequence=s, original_positions=list(range(1, len(s)+1))) for c, s in CHAINS.items()]


def test_directional_chain_matrix(tmp_path):
    sidecar = tmp_path / "confidence.json"
    sidecar.write_text(json.dumps(dict(engine="opendde", chain_axis=["B", "A"], chain_pair_iptm=[[1., .17], [.86, 1.]])))
    p = sc.PredictionFiles(coords(tmp_path / "x.pdb"), confidence_json=sidecar, source="opendde")
    pair = assembly.structure_data(p, entries(), {})["pair_metrics"][0]
    assert (pair["iptm_a_to_b"], pair["iptm_b_to_a"]) == (.86, .17)


@pytest.mark.parametrize("cutoff, count", [(2.5, 0), (3.0, 1), (13.0, 2)])
def test_contact_export_respects_cutoff(tmp_path, cutoff, count):
    p = sc.PredictionFiles(coords(tmp_path / "x.pdb"))
    data = assembly.structure_data(p, entries(), {"score": {"contact_cutoff": cutoff}})
    assert data["pair_metrics"][0]["n_contacts"] == count
    assert len(data["contacts"]) == count


def test_composite_cancellation_independent_of_config_order():
    frame = pd.DataFrame(dict(iptm=[.25, .75], ipsae=[.125, .375], interface_plddt=[90, 10]))
    tiny = 2.**-58
    for weights in (dict(iptm=1, ipsae=tiny, interface_plddt=1), dict(iptm=1, interface_plddt=1, ipsae=tiny)):
        scores = rank_select.composite_score(frame, {"rank": {"weights": weights}})
        # Each two-point population z-score is exactly +1 or -1.
        expected = math.fsum([1., tiny, -1.]) / math.fsum(weights.values())
        assert scores.tolist() == [-expected, expected]


def test_raw_distance_before_display_rounding(tmp_path):
    # mmCIF can store more than three decimals. PDB export rounds to 3.000.
    writer = MMCIFIO()
    writer.set_structure(PDBParser(QUIET=True).get_structure("x", coords(tmp_path / "x.pdb")))
    path = tmp_path / "x.cif"
    writer.save(str(path))
    text = path.read_text()
    assert text.count("3.000 ") == 1
    path.write_text(text.replace("3.000 ", "3.0004 "))
    data = assembly.structure_data(sc.PredictionFiles(path), entries(), {"score": {"contact_cutoff": 3.0}})
    assert data["pair_metrics"][0]["n_contacts"] == 0
    assert not data["contacts"]


def test_labelled_boltz_pairs(tmp_path):
    sidecar = tmp_path / "confidence.json"
    sidecar.write_text(json.dumps(dict(pair_chains_iptm={"A": {"B": .23}, "B": {"A": .71}})))
    p = sc.PredictionFiles(coords(tmp_path / "x.pdb"), confidence_json=sidecar, source="boltz2")
    pair = assembly.structure_data(p, entries(), {})["pair_metrics"][0]
    assert (pair["iptm_a_to_b"], pair["iptm_b_to_a"]) == (.23, .71)


def test_invalid_opendde_axes(tmp_path):
    sidecar = tmp_path / "confidence.json"
    sidecar.write_text(json.dumps(dict(engine="opendde", chain_axis=["B", "B"], chain_pair_iptm=[[1., .17], [.86, 1.]])))
    p = sc.PredictionFiles(coords(tmp_path / "x.pdb"), confidence_json=sidecar, source="opendde")
    pair = assembly.structure_data(p, entries(), {})["pair_metrics"][0]
    assert pair["iptm_a_to_b"] is None and pair["iptm_b_to_a"] is None
    assert pair["native_pair_iptm_unavailable_reason"]
