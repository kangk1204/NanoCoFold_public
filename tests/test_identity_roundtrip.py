"""Independent file/ID oracles. No model, network or production workspaces."""
import csv
import errno
import importlib.util
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import numpy as np
import pytest
import yaml

from nanocofold import cli, developability, state, score_complex
from nanocofold.utils import shell
from audit121_fixtures import small_config, VHH


def test_reversed_manifest_keeps_ids_indices_and_chains(tmp_path):
    d = tmp_path / "02_screen"
    d.mkdir()
    ids = ["NA", "NULL", "01", "001", "NAN"]
    (d / "candidates.csv").write_text("design_id,sequence\n" + "".join(f"{i},AA\n" for i in ids))
    (d / "predictions.csv").write_text(
        "design_id,engine,pred_dir,target_chain,binder_chain,model_index\n"
        + "".join(f"{i},chai1,02_screen/{i},A,B,{j}\n" for j, i in reversed(list(enumerate(ids)))))
    frame = cli._load_candidates(small_config("screen"), tmp_path, state.RunState(tmp_path))
    assert list(frame.design_id) == ids
    assert [Path(p).name for p in frame.pred_dir] == ids
    assert list(frame.model_index) == list(range(len(ids)))


@pytest.mark.parametrize("altered", ["B", "A", "", "NA,extra"])
def test_legacy_screen_invalid_manifest_rejected(tmp_path, altered):
    d = tmp_path / "02_screen"
    d.mkdir()
    (d / "candidates.csv").write_text("design_id,sequence\nA,AA\nC,CC\n")
    (d / "predictions.csv").write_text(
        "design_id,pred_dir,engine,target_chain,binder_chain\nA,a,chai1,A,B\n"
        f"{altered},b,chai1,A,B\n")
    with pytest.raises(ValueError):
        cli._load_candidates(small_config("screen"), tmp_path, state.RunState(tmp_path))


def test_real_cli_roundtrip_and_corrupted_candidate_input(tmp_path):
    plan = small_config("screen")
    ids = ["NULL", "001", "NA", "01"]
    original = {key: VHH[:i] + "A" + VHH[i + 1:] for i, key in enumerate(ids)}
    f = tmp_path / "library.fasta"
    f.write_text("".join(f">{key}\n{seq}\n" for key, seq in original.items()))
    plan["screen"]["vhh_fasta"] = str(f)
    plan_file = tmp_path / "config.yaml"
    plan_file.write_text(yaml.safe_dump(plan))
    run = tmp_path / "run"
    assert cli.main(["run", "--config", str(plan_file), "--run-dir", str(run)]) == 0
    scored = run / "03_score/scored_candidates.csv"
    selected = run / "05_final/selected_candidates.csv"

    def snapshot():
        with scored.open(newline="") as inp:
            rows = list(csv.DictReader(inp))
        assert len(rows) == len(ids)
        assert {r["design_id"]: r["sequence"] for r in rows} == original
        assert all(Path(r["pred_dir"]).name == r["design_id"] for r in rows)
        return [(r["design_id"], r["iptm"], r["rank"]) for r in rows], selected.read_bytes()

    first = snapshot()
    for cmd in ["report", "score", "score"]:
        assert cli.main([cmd, "--run-dir", str(run)]) == 0
        assert snapshot() == first
    stable = scored.read_bytes(), selected.read_bytes()
    candidates = run / "02_screen/candidates.csv"
    candidates.write_text(candidates.read_text().replace(original["NULL"], original["NA"], 1))
    assert cli.main(["score", "--run-dir", str(run)]) != 0
    assert (scored.read_bytes(), selected.read_bytes()) == stable


@pytest.mark.parametrize("fault", ["missing", "partial", "duplicate", "wrong_sequence", "wrong_id", "nonfinite", "reverse"])
def test_external_csv_validation_and_stale_output(tmp_path, monkeypatch, fault):
    output = tmp_path / "sequences_esm.csv"
    original = b"design_id,sequence,esm_mean_logprob,esm_delta\n001,AA,-10,0\n01,CC,-11,-1\n"
    output.write_bytes(original)
    monkeypatch.setattr(shell, "env_python", lambda *_: Path("python"))

    def external(env, argv, **kwargs):
        rows = ["01,CC,-2,-1", "001,AA,-1,0"]
        if fault == "missing":
            return
        if fault == "partial":
            rows.pop()
        if fault == "duplicate":
            rows[1] = rows[0]
        if fault == "wrong_sequence":
            rows[0] = "01,AA,-2,-1"
        if fault == "wrong_id":
            rows[0] = "1,CC,-2,-1"
        if fault == "nonfinite":
            rows[0] = "01,CC,inf,-1"
        Path(argv[argv.index("--output") + 1]).write_text(
            "design_id,sequence,esm_mean_logprob,esm_delta\n" + "\n".join(rows) + "\n")

    monkeypatch.setattr(shell, "run_in_env", external)
    def call():
        return developability.run_esm_sequence_scores({"001":"AA", "01":"CC"}, "AA", {}, tmp_path)
    if fault == "reverse":
        frame = call()
        assert dict(zip(frame.design_id, frame.esm_mean_logprob)) == {"001":-1, "01":-2}
    else:
        with pytest.raises((shell.ToolError, ValueError)):
            call()
        assert output.read_bytes() == original


@pytest.mark.parametrize("pos,wt", [(-2, "A"), (0, "A"), (1.5, "A"), (3, "A"), (1, "C")])
def test_external_position_bounds(tmp_path, monkeypatch, pos, wt):
    for name in ("torch", "esm"):
        monkeypatch.setitem(sys.modules, name, SimpleNamespace())
    spec = importlib.util.spec_from_file_location("synthetic_engine", Path(cli.__file__).parent / "scripts/esm_llr.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module._log_probs = lambda *_: np.arange(8).reshape(4, 2)
    source = tmp_path / "input.csv"
    source.write_text(f"variant_id,position,wt_aa,mut_aa\n001,{pos},{wt},C\n")
    args = SimpleNamespace(variants=source, output=tmp_path/"out.csv", wt_sequence="AA", model="stub")
    with pytest.raises(ValueError):
        module.run_variants(args, None, SimpleNamespace(tok_to_idx={"A":0,"C":1}), "cpu")
    assert not args.output.exists()


def test_failed_phase_save_cannot_leak_into_error_receipt(tmp_path, monkeypatch):
    current = state.RunState(tmp_path)
    current.data["execution"] = {"state":"running", "completed_phases":[]}
    current.begin_phase("score")
    original = json.loads(current.path.read_bytes())
    with monkeypatch.context() as local:
        def no_space(*args, **kwargs):
            raise OSError(errno.ENOSPC, "injected")
        local.setattr(state, "write_json", no_space)
        with pytest.raises(OSError):
            current.set_phase("score", {"complete":True})
    current.save()
    assert json.loads(current.path.read_bytes()) == original


def test_two_writers_and_subsequent_reacquisition(tmp_path):
    with state.RunLock(tmp_path):
        with pytest.raises(state.RunLockedError):
            with state.RunLock(tmp_path):
                pytest.fail("second writer admitted")
    with state.RunLock(tmp_path):
        assert (tmp_path / ".run.lock").is_file()


def test_asymmetric_matrix_oracle():
    array = np.array([[0., 3., 10.], [0.5, 0., 20.], [2., 0., 0.]])
    # L=26 lower bound yields d0=1. At cutoff 10 the second value is excluded.
    assert score_complex.ipsae_from_pae(array, [0], [1,2]) == pytest.approx(0.1)
    assert score_complex.ipsae_from_pae(array, [1,2], [0]) == pytest.approx(0.8)


@pytest.mark.parametrize("other", ["other_model_0.cif", "pred.model_idx_0.cif", "sample_model_00.cif"])
@pytest.mark.parametrize("requested", [None, 0])
def test_ambiguous_model_zero_is_never_resolved_by_filename(tmp_path, other, requested):
    (tmp_path / "sample_model_0.cif").touch()
    (tmp_path / other).touch()
    with pytest.raises(ValueError):
        score_complex.find_prediction_files(tmp_path, model_index=requested)


def test_backup_cannot_displace_numbered_prediction(tmp_path):
    (tmp_path / "old_model_backup.cif").touch()
    expected = tmp_path / "sample_model_2.cif"
    expected.touch()
    pred = score_complex.find_prediction_files(tmp_path)
    assert pred.cif == expected
    assert pred.sample_index == 2 and pred.retained_sample_count == 1


@pytest.mark.parametrize("row", ["A,a,chai1,A", "A,a,chai1,A,B,", "A\x00other,a,chai1,A,B"])
def test_truncated_or_shifted_record_is_not_silently_completed(tmp_path, row):
    directory = tmp_path / "02_screen"
    directory.mkdir()
    (directory / "candidates.csv").write_text("design_id,sequence\nA,AA\n")
    (directory / "predictions.csv").write_text(
        "design_id,pred_dir,engine,target_chain,binder_chain\n" + row + "\n")
    with pytest.raises(ValueError):
        cli._load_candidates(small_config("screen"), tmp_path, state.RunState(tmp_path))


@pytest.mark.parametrize("rows", ["H,1,-2\nH,1,-7", "H,1,inf", "H,1,NaN", "K,1,-2"])
def test_external_location_table_cannot_overwrite_or_invent_values(tmp_path, rows):
    from nanocofold import mature
    (tmp_path / "values.csv").write_text("pdb_chain,pdb_posins,A\n" + rows + "\n")
    notices = []
    assert mature._parse_antifold_output(tmp_path, {("H", "1"): 1}, {}, notices) is None
    assert notices


def test_external_location_identifiers_are_text(tmp_path):
    from nanocofold import mature
    (tmp_path / "values.csv").write_text("pdb_chain,pdb_posins,A\n1,1,-2.5\n1,2,-7.5\n")
    assert mature._parse_antifold_output(tmp_path, {("1", "1"): 4, ("1", "2"): 5}, {}, []) == {
        (4, "A"): -2.5, (5, "A"): -7.5,
    }
