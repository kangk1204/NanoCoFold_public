"""Fresh second-pass checks. Synthetic data only. No engine, network or installation."""
import csv
import json
import math
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd
import pytest

from nanocofold import cli, engine_comparison, score_complex as sc, rank_select
from nanocofold.config import load_config
from nanocofold.utils import atomic, candidate_tables, pdb_io
from nanocofold.scripts import chai_fold


def tiny(path, values=(40, 70), x=4, reverse=False):
    lines = [f"ATOM  {j:5d}  CA  {name} {chain}{1:4d}    {xx:8.3f}{0.:8.3f}{0.:8.3f}{1.:6.2f}{v:6.2f}           C  \n"
             for j, name, chain, xx, v in [(1, "GLY", "A", 0, values[0]), (2, "SER", "B", x, values[1])]]
    path.write_text("".join(lines[::-1] if reverse else lines) + "END\n")
    return path


def test_numeric_model_read_and_blank(tmp_path):
    table = tmp_path / "data.csv"
    table.write_text("design_id,model_index\nQ,1\nq,7\n002,0\n")
    data = candidate_tables.read_candidates(table)
    assert data.model_index.tolist() == [1, 7, 0]
    assert pd.api.types.is_integer_dtype(data.model_index)


def test_mixed_indices_do_not_coerce_neighbor(tmp_path):
    table = tmp_path / "m.csv"
    table.write_text("design_id,model_index\n001,9007199254740993\nNA,\nNULL,1.0\n")
    data = candidate_tables.read_candidates(table)
    assert int(data.model_index.iloc[0]) == 2**53 + 1
    assert pd.isna(data.model_index.iloc[1])
    assert data.model_index.iloc[2] == 1


@pytest.mark.parametrize("source", ["opendde", "colabfold"])
def test_known_percent_scale_is_not_reestimated(tmp_path, source):
    p = sc.PredictionFiles(tiny(tmp_path / "x.pdb", (.80, 1.)), source=source)
    data = sc.score_complex(p.cif, "A", "B", [], {}, pred=p)
    assert data["interface_plddt"] == pytest.approx(.90)
    assert not data["pass_plddt"]


def test_nonfinite_coordinate_cannot_mean_no_contact(tmp_path):
    p = sc.PredictionFiles(tiny(tmp_path / "x.pdb", x=math.nan))
    with pytest.raises(ValueError):
        sc.prepare_scoring_context(p)


def test_cancellation_of_invalid_residue_confidence(tmp_path):
    p = sc.PredictionFiles(tiny(tmp_path / "x.pdb", (105, 45)), source="colabfold")
    with pytest.raises(ValueError):
        sc.prepare_scoring_context(p)


def test_duplicate_atom_not_silently_ignored(tmp_path):
    path = tiny(tmp_path / "x.pdb")
    a, b, end = path.read_text().splitlines(keepends=True)
    path.write_text(a + a.replace("0.000", "9.000", 1) + b + end)
    with pytest.raises(ValueError):
        sc.prepare_scoring_context(sc.PredictionFiles(path))


@pytest.mark.parametrize("field", ["iptm", "ipsae", "interface_plddt", "n_clashes"])
def test_numpy_complex_is_not_a_valid_gate(field):
    value = {"iptm": .88, "ipsae": .91, "interface_plddt": 91., "n_clashes": 0}[field]
    assert math.isnan(sc.quality_metric_value(field, np.complex128(value + 2j)))


def test_invalid_confidence_cannot_become_perfect(tmp_path):
    p = sc.PredictionFiles(tiny(tmp_path / "x.pdb"), scores_npz=tmp_path / "s.npz")
    np.savez(p.scores_npz, iptm=.8, ptm=np.nan)
    with pytest.raises(ValueError):
        sc.load_confidence(p)


def test_failed_save_preserves_previous_model_and_alias(tmp_path, monkeypatch):
    chai_fold.save_extra_scores(tmp_path, np.eye(2), np.array([.88, .67]))
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    def broken(destination, **kwargs):
        if hasattr(destination, "write"):
            destination.write(b"truncated")
        else:
            Path(destination).write_bytes(b"truncated")
        raise OSError(28, "simulated no space")
    monkeypatch.setattr(chai_fold.np, "savez", broken)
    with pytest.raises(OSError, match="simulated no space"):
        chai_fold.save_extra_scores(tmp_path, 2*np.eye(2), np.array([.91, .21]))
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before


def test_late_failed_save_does_not_mix_two_attempts(tmp_path, monkeypatch):
    first = np.arange(8).reshape(2, 2, 2)
    chai_fold.save_extra_scores(tmp_path, first, np.ones((2, 2)), sample_count=2)
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    fn = chai_fold.np.savez
    def fail_last(destination, **kwargs):
        if kwargs["pae"][0, 0] == 14:
            raise OSError(28, "late write failed")
        return fn(destination, **kwargs)
    monkeypatch.setattr(chai_fold.np, "savez", fail_last)
    with pytest.raises(OSError, match="late write failed"):
        chai_fold.save_extra_scores(tmp_path, first+10, np.ones((2, 2)), sample_count=2)
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before


def run_comparison(tmp_path, response, *, carry=None, proceed=True):
    cfg = load_config()
    cfg["run"].update(mock=True, mode="screen")
    cfg["screen"].update(comparison={"enabled": True, "engines": ["chai1"], "continue_on_error": proceed},
                         boltz2_rescore_top=0)
    query = {"design_id": "001", "sequence": "SS", **(carry or {})}
    def predict(applied, directory, target, frame, **kw):
        return pd.DataFrame([{"design_id": frame.iloc[0].design_id, "pred_dir": str(directory), "engine": "mock",
                              "target_chain": "A", "binder_chain": "B", **response}])
    return engine_comparison.run(cfg, tmp_path, None, {"sequence": "GG"}, pd.DataFrame([query]),
                                 predict=predict, finalize=lambda *args: args[3])


@pytest.mark.parametrize("response", [
    {"prediction_status": "failed"}, {"prediction_status": "cancelled"},
    {"prediction_error": "native crash"}, {"engine": "boltz2"},
    {"sequence": "NN"}, {"source_sequence_id": "002"},
])
def test_adapter_cannot_relabel_or_revive_prediction(tmp_path, response):
    result = run_comparison(tmp_path, response)
    assert result.prediction_status.tolist() == ["failed"]
    assert result.source_sequence_id.tolist() == ["001"]
    assert result.sequence.tolist() == ["SS"]
    assert not result.final_evaluated.any()
    status = json.loads((tmp_path / "02_comparison" / "comparison_status.json").read_text())
    assert status["status"] == "partial_failure"


def test_continue_false_honors_error_row(tmp_path):
    with pytest.raises(RuntimeError, match="native crash"):
        run_comparison(tmp_path, {"error": "native crash"}, proceed=False)


def test_new_attempt_does_not_inherit_previous_model(tmp_path):
    result = run_comparison(tmp_path, {}, carry={"model_index": 7, "prediction_error": "prior", "cif_path": "old"})
    assert result.final_evaluated.all()
    assert result.prediction_status.tolist() == ["complete"]
    for key in ("prediction_error", "model_index", "cif_path"):
        assert key not in result or result[key].isna().all()


def test_blank_error_is_success(tmp_path):
    result = run_comparison(tmp_path, {"error": ""})
    assert result.final_evaluated.all()


@pytest.mark.parametrize("status", ["interrupted", " Failed ", "cancelled"])
def test_interrupted_rows_with_leftover_files(tmp_path, status):
    tiny(tmp_path / "pose_model_0.pdb")
    row = dict(design_id="Q", sequence="S", pred_dir=str(tmp_path), prediction_status=status)
    result = cli._score_candidates({}, pd.DataFrame([row]), {"sequence": "G"})
    assert "error" in result and "n_contacts" not in result


def test_no_reuse_of_arbitrary_same_width_chain_order(tmp_path):
    tiny(tmp_path / "run_model_0.pdb", reverse=True)
    np.savez(tmp_path / "pae_run_model_0.npz", pae=[[0, 9], [2, 0]])
    row = dict(design_id="Q", sequence="S", pred_dir=str(tmp_path), engine="boltz2",
               target_chain="A", binder_chain="B")
    result = cli._score_candidates({}, pd.DataFrame([row]), {"sequence": "G"})
    assert "error" in result and "interface_pae" not in result


def test_state_and_directional_symmetry(tmp_path):
    pa = sc.PredictionFiles(tiny(tmp_path / "a.pdb"), pae_npz=tmp_path / "a.npz")
    pb = sc.PredictionFiles(tiny(tmp_path / "b.pdb", x=15), pae_npz=tmp_path / "b.npz")
    np.savez(pa.pae_npz, pae=[[0., 3.25], [7.5, 0.]])
    np.savez(pb.pae_npz, pae=[[0., 18.], [1., 0.]])
    def score(ctx, target, binder):
        return sc.score_complex(ctx.pred.cif, target, binder, [], {}, pred=ctx.pred, context=ctx)
    a = sc.prepare_scoring_context(pa)
    first = score(a, "A", "B")
    b = sc.prepare_scoring_context(pb)
    assert score(b, "A", "B")["n_contacts"] == 0
    assert score(a, "B", "A")["interface_pae_ab"] == 7.5
    again = score(a, "A", "B")
    assert [again[key] for key in ("interface_pae", "interface_pae_ab", "interface_pae_ba")] == [5.375, 3.25, 7.5]
    assert first["n_contacts"] == again["n_contacts"] == 1


def test_labels_reordered_and_checked_against_independent_key(tmp_path):
    expected = {"NA": ("A", "B", .987), "002": ("Z", "X", .311), "2": ("F", "B", 0.)}
    request = pd.DataFrame({"design_id": list(expected)})
    reply = pd.DataFrame([dict(design_id=k, engine="chai1", pred_dir="p"+k, target_chain=a, binder_chain=b)
                          for k, (a,b,_) in reversed(list(expected.items()))])
    scores = pd.DataFrame([dict(design_id=k, iptm=expected[k][2]) for k in ("2", "NA", "002")])
    linked = cli._link_predictions(request, reply, "design_id")
    combined = cli._attach_measurements(linked, scores, "design_id", structure=True)
    path = tmp_path / "table.csv"
    atomic.write_csv(path, combined)
    with path.open() as f:
        rows = list(csv.DictReader(f))
    assert [r["design_id"] for r in rows] == list(expected)
    assert {r["design_id"]: (r["target_chain"], r["binder_chain"], float(r["iptm"])) for r in rows} == expected
    for altered in (reply.iloc[:-1], pd.concat([reply, reply.iloc[:1]]), reply.assign(design_id=["NA","002","extra"])):
        with pytest.raises(ValueError):
            cli._link_predictions(request, altered, "design_id")


def test_rigid_fit_and_mirror():
    x = np.array([[1, 0, 0], [0, 2, 0], [0, 0, 3], [0, 0, 0]], dtype=float)
    y = x[:, [1, 2, 0]] + [4, 7, -2]
    assert pdb_io.kabsch_rmsd(x, y) < 1e-12
    assert pdb_io.kabsch_rmsd(x, y * [-1, 1, 1]) > .1


def test_atomic_concurrent_complete_values(tmp_path):
    dest = tmp_path / "state.json"
    values = [dict(index=i, data=str(i)*301) for i in range(17)]
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda record: atomic.write_json(dest, record), values))
    assert json.loads(dest.read_text()) in values
    assert list(tmp_path.iterdir()) == [dest]


@pytest.mark.parametrize("status", ["NA", "NULL", "N/A", "nan", "failed", "complete", ""])
def test_status_and_error_survive_manifest_roundtrip(tmp_path, status):
    # Nothing changed in the directory. An interrupted attempt left a valid file.
    path = tmp_path / "run_model_0.pdb"
    path.write_text(
        "ATOM      1  CA  ALA A   1       0.000   0.000   0.000  1.00 80.00           C  \n"
        "ATOM      2  CA  GLY B   1       3.000   0.000   0.000  1.00 80.00           C  \nEND\n")
    table = tmp_path / "manifest.csv"
    row = dict(design_id="0001", sequence="G", pred_dir=str(tmp_path), prediction_status=status)
    direct = pd.DataFrame([row])
    direct.to_csv(table, index=False)
    for frame in (direct, candidate_tables.read_candidates(table)):
        scored = cli._score_candidates({}, candidate_tables.prediction_outcomes(frame), {"sequence": "A"})
        assert scored["design_id"].tolist() == ["0001"]
        if status in {"complete", ""}:
            assert "error" not in scored
        else:
            assert "error" in scored, f"{status} passed as {frame['prediction_status'].iloc[0]!r}"
            assert "cif_path" not in scored
