"""One observation per requested ID, including negative adapter receipts."""
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from nanocofold import cascade, cli
from nanocofold.config import load_config
from nanocofold.state import RunState


def config():
    cfg = load_config()
    cfg["run"].update(mode="screen", mock=True)
    cfg["screen"].update(engine="chai1", boltz2_rescore_top=0, tier2_n=2)
    cfg["screen"]["comparison"]["enabled"] = False
    return cfg


def source():
    return pd.DataFrame({"design_id": ["01", "001", "NA"], "sequence": ["AA", "CC", "GG"]})


def receipts(ids, root, **fields):
    return pd.DataFrame({"design_id": list(ids), "pred_dir": [str(root / i) for i in ids],
                         "engine": "chai1", "target_chain": "A", "binder_chain": "B", **fields})


def dispatch(root, monkeypatch, route, ids, capture, fields=None):
    def predict(*a, **k):
        return receipts(ids, root, **(fields or {}))
    monkeypatch.setattr(cli.screen, "predict_complexes", predict)
    monkeypatch.setattr(cli, "_finalize", lambda cfg, run, state, rows, *a: capture.append(rows.copy()))
    cfg = config()
    if route == "screen":
        return cli._screen_flow(cfg, root, RunState(root), {}, source())
    return cli._tier2_and_finalize(cfg, root, RunState(root), source(), {}, None, "design_id", "sequence")


@pytest.mark.parametrize("route,ids", [
    ("screen", ["01", "001"]), ("screen", ["01", "01", "NA"]), ("screen", ["01", "001", "X"]),
    ("tier", ["01"]), ("tier", ["01", "NA"]), ("tier", ["01", "01"]),
])
def test_only_requested_ids_reach_finalization(tmp_path, monkeypatch, route, ids):
    capture = []
    with pytest.raises(ValueError, match="ID"):
        dispatch(tmp_path, monkeypatch, route, ids, capture)
    assert not capture


def test_prediction_reorder_positive_control(tmp_path, monkeypatch):
    capture = []
    dispatch(tmp_path, monkeypatch, "screen", ["NA", "001", "01"], capture)
    assert [(k, s, Path(p).name) for k, s, p in capture[0][["design_id", "sequence", "pred_dir"]].values] == [
        ("01", "AA", "01"), ("001", "CC", "001"), ("NA", "GG", "NA")]


@pytest.mark.parametrize("ids", [["01", "001"], ["01", "01", "NA"], ["01", "001", "X"]])
def test_tier_receipt_is_not_a_silent_filter(tmp_path, monkeypatch, ids):
    called = []
    monkeypatch.setattr(cli.screen, "predict_complexes", lambda *a, **k: called.append(1) or receipts([], tmp_path))
    monkeypatch.setattr(cli, "_finalize", lambda *a: None)
    metrics = pd.DataFrame({"design_id": ids, "pdockq": [0.2]*len(ids)})
    with pytest.raises(ValueError, match="ID"):
        cli._tier2_and_finalize(config(), tmp_path, RunState(tmp_path), source(), {}, None, "design_id", "sequence", metrics)
    assert not called
    assert not (tmp_path / "03_score/tier2_selection_policy.json").exists()


@pytest.mark.parametrize("case", ["valid", "missing", "unknown"])
def test_rescoring_replaces_a_complete_record_only(tmp_path, monkeypatch, case):
    cfg = config()
    cfg["screen"]["boltz2_rescore_top"] = 1
    capture = []
    def predict(*args, engine, **kw):
        if engine == "chai1":
            return receipts(["NA", "001", "01"], tmp_path, model_index=[7, 8, 9])
        ids = {"valid": ["001"], "missing": [], "unknown": ["NA"]}[case]
        return receipts(ids, tmp_path/"new", engine="boltz2", target_chain="Q", binder_chain="R", model_index=0)
    monkeypatch.setattr(cli.screen, "predict_complexes", predict)
    monkeypatch.setattr(cli, "_score_candidates", lambda *a, **kw: pd.DataFrame(
        {"design_id": ["01", "001", "NA"], "iptm": [0.2, 0.8, 0.1]}))
    monkeypatch.setattr(cli, "_finalize", lambda cfg, run, state, rows, *a: capture.append(rows.copy()))
    if case != "valid":
        with pytest.raises(ValueError, match="ID"):
            cli._screen_flow(cfg, tmp_path, RunState(tmp_path), {}, source())
        assert not capture
        return
    cli._screen_flow(cfg, tmp_path, RunState(tmp_path), {}, source())
    rows = capture[0].set_index("design_id")
    assert list(rows.loc["001", ["engine","target_chain","binder_chain","model_index"]]) == ["boltz2","Q","R",0]
    assert list(rows.loc["01", ["engine","target_chain","binder_chain","model_index"]]) == ["chai1","A","B",9]


@pytest.mark.parametrize("route", ["screen", "tier", "reload", "cascade"])
def test_failed_prediction_with_residual_output_is_never_scored(tmp_path, monkeypatch, route):
    ids = ["01", "001", "NA"] if route != "tier" else ["01", "001"]
    # Simulate an available partial file and a downstream parser which would accept it.
    for k in ids:
        (tmp_path/k).mkdir()
    fields = {"error": ["truncated response"] + [np.nan]*(len(ids)-1)}
    batch = receipts(ids, tmp_path, **fields)
    if route == "cascade":
        linked = cascade._merge_predictions(source(), batch, "design_id")
    elif route == "reload":
        folder = tmp_path/"02_screen"
        folder.mkdir()
        source().to_csv(folder/"candidates.csv", index=False)
        batch.to_csv(folder/"predictions.csv", index=False)
        linked = cli._load_candidates(config(), tmp_path, RunState(tmp_path))
    else:
        capture = []
        dispatch(tmp_path, monkeypatch, route, ids, capture, fields)
        linked = capture[0]
    calls = []
    def read(path, **kw):
        calls.append(path.name)
        return SimpleNamespace(cif=path)
    monkeypatch.setattr(cli.scorer, "find_prediction_files", read)
    monkeypatch.setattr(cli, "_validate_candidate_prediction_sequences", lambda *a: None)
    monkeypatch.setattr(cli.scorer, "score_complex", lambda *a, **k: {"iptm": 0.32})
    rows = cli._score_candidates({}, linked, {}).set_index("design_id")
    assert calls == ids[1:]
    assert rows.loc["01","error"] == "truncated response"
    assert pd.isna(rows.loc["01","iptm"])
    assert rows.loc["001","iptm"] == 0.32


def test_null_id_does_not_bind_the_literal_nan_in_cascade(tmp_path):
    rows = receipts(["01"], tmp_path)
    rows.loc[0,"design_id"] = np.nan
    rows.to_csv(tmp_path/"predictions.csv", index=False)
    with pytest.raises(ValueError, match="ID|design_id"):
        cascade._read_manifest(tmp_path, tmp_path, "design_id")


def test_rescore_manifest_keeps_literal_numeric_and_na_paths(tmp_path):
    folder = tmp_path/"02_screen"
    folder.mkdir()
    source().to_csv(folder/"candidates.csv", index=False)
    (folder/"predictions.csv").write_text("design_id,pred_dir,engine\n01,001,chai1\n001,01,chai1\nNA,NA,chai1\n")
    result = cli._load_candidates(config(), tmp_path, RunState(tmp_path))
    assert list(result.pred_dir) == [str(tmp_path/k) for k in ("001","01","NA")]


def test_empty_design_manifest_field_cannot_revive_input_directory(tmp_path):
    # A run with valid source design files and damaged prediction metadata.
    for folder in ["02_design","02b_tier2"]:
        (tmp_path/folder).mkdir()
    source().assign(pred_dir="02_design/stale").to_csv(tmp_path/"02_design/design_candidates.csv", index=False)
    (tmp_path/"02b_tier2/predictions.csv").write_text("design_id,pred_dir,engine\n01,,chai1\n001,,chai1\n")
    cfg = config()
    cfg["run"]["mode"] = "design"
    with pytest.raises(ValueError, match="pred_dir|예측"):
        cli._load_candidates(cfg, tmp_path, RunState(tmp_path))
