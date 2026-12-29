"""Independent checks of saved and failed observations."""
import hashlib
import json
import math

import pandas as pd
import pytest

from nanocofold import campaign, cli, rank_select
from nanocofold.platform.results import ResultReader
from nanocofold.utils.candidate_tables import check_keys, read_candidates
from nanocofold.state import RunState


@pytest.mark.parametrize("dtype", ["object","string"])
def test_empty_text_metric_remains_empty(dtype):
    blank = pd.Series([],dtype=dtype)
    assert rank_select._numeric_metric(blank).empty
    assert cli._esm_zscores(blank).empty


def test_decimal_text_keeps_last_binary_digit():
    x = pd.Series(["0.3", "0.30000000000000004"])
    assert rank_select._numeric_metric(x).tolist() == [0.3, math.nextafter(.3,1.)]


@pytest.mark.parametrize("status",["","complete"])
def test_failure_columns_with_null_destination(tmp_path, status):
    p = tmp_path/"p.csv"
    p.write_text("design_id,prediction_status,prediction_error,error\n01,"+status+",,boom\n02,,,\n")
    source = read_candidates(p)
    old = source.copy()
    result = cli._predictions_columns(source, "design_id")
    assert result.loc[0,"prediction_status"] == "failed"
    assert result.loc[0,"prediction_error"] == "boom"
    assert pd.isna(result.loc[1,"prediction_error"])
    pd.testing.assert_frame_equal(source,old)


@pytest.mark.parametrize("text",["design_id\n01\n   \n02\n", "design_id, error\n01,boom\n"])
def test_text_reader_never_skips_identity_or_hidden_column(tmp_path,text):
    p = tmp_path/"t.csv"
    p.write_text(text)
    with pytest.raises(ValueError):
        check_keys(read_candidates(p),"design_id")


def test_full_id_and_stage_metadata_are_text(tmp_path):
    p = tmp_path/"table.csv"
    p.write_text("design_id,initial_design_id,source,parent_engine,library_strategy,sequence\n01,0007,007,02,003,AA\n")
    for read in (read_candidates, campaign._read_library):
        row, = read(p).to_dict("records")
        assert [row[k] for k in ("design_id","initial_design_id","source","parent_engine","library_strategy")] == [
            "01","0007","007","02","003"]


def put(root, rel, txt):
    path = root/rel
    path.parent.mkdir(exist_ok=True,parents=True)
    path.write_text(txt)
    return path


def saved(root, engine="chai1"):
    put(root,"run_config.yaml","run:\n  mode: screen\nscreen:\n  engine: "+engine+"\n")
    put(root,"03_score/scored_candidates.csv",
        "design_id,sequence,engine,iptm,final_eligible,final_evaluated\n001,AA,"+engine+",0.625,True,True\n")
    put(root,"05_final/selected_candidates.csv","design_id\n001\n")


def declare(root, *paths):
    rec = [{"path":p.relative_to(root).as_posix(),"sha256":hashlib.sha256(p.read_bytes()).hexdigest()} for p in paths]
    put(root,"run_state.json",json.dumps({"phases":{"final":{}},"execution":{"state":"complete"},
                                         "prediction_stages":{"mode":"screen","manifests":rec}}))


def test_stale_manifest_never_mixed_into_observations(tmp_path):
    saved(tmp_path)
    path = put(tmp_path,"02_screen/predictions.csv","design_id,engine,pred_dir,seed\n001,chai1,current,7\n")
    put(tmp_path,"02c_boltz2/predictions.csv","design_id,engine,pred_dir,seed\n001,boltz2,other,88\n")
    declare(tmp_path,path)
    view = ResultReader(tmp_path).observations()
    assert [(r["candidate_id"],r["engine"],r["seed"]) for r in view["rows"]] == [("001","chai1",7)]


@pytest.mark.parametrize("case", ["deleted","tampered","empty","duplicate-receipt"])
def test_damaged_receipt_is_visible_without_relabeling_scores(tmp_path,case):
    saved(tmp_path)
    path = put(tmp_path,"02_screen/predictions.csv","design_id,engine,pred_dir,seed\n001,chai1,last,7\n")
    declare(tmp_path, *({"duplicate-receipt":[path,path],"empty":[]}.get(case,[path])))
    if case=="deleted":
        path.unlink()
    elif case=="tampered":
        path.write_text(path.read_text().replace(",7",",9"))
    view = ResultReader(tmp_path).observations()
    assert view["issues"]
    assert all(r.get("observation_source") == "scored_table_only" and r.get("seed") != 9 for r in view["rows"])


def _published_then_damaged(root, *, committed=True, change_table=False):
    saved(root)
    path = put(root, "02_screen/predictions.csv", "design_id,engine,pred_dir,seed\n001,chai1,last,7\n")
    declare(root, path)
    state = json.loads((root / "run_state.json").read_text())
    names = ("03_score/scored_candidates.csv", "05_final/selected_candidates.csv")
    if committed:
        state["phases"]["final"] = {
            "tables_committed": True,
            "table_sha256": {n: hashlib.sha256((root / n).read_bytes()).hexdigest() for n in names},
        }
    put(root, "run_state.json", json.dumps(state))
    if change_table:
        put(root, names[0], (root / names[0]).read_text().replace(".625", ".875"))
    path.write_text(path.read_text().replace(",7", ",9"))
    return ResultReader(root)


def test_verified_tables_survive_damaged_predictions_without_claiming_their_history(tmp_path):
    reader = _published_then_damaged(tmp_path)
    view = reader.observations()
    assert view["issues"] and not reader.identity_issues
    row, = view["rows"]
    assert (row["candidate_id"], row["observation_source"], row["iptm"]) == ("001", "scored_table_only", .625)
    assert row.get("seed") != 9
    assert row["prediction_manifest_status"] == "invalid"


def test_unverified_tables_cannot_republish_after_receipt_damage(tmp_path):
    reader = _published_then_damaged(tmp_path, committed=False)
    reader.observations()
    assert reader.identity_issues


def test_damaged_score_is_not_recovered_from_a_damaged_prediction(tmp_path):
    reader = _published_then_damaged(tmp_path, change_table=True)
    assert not reader.observations()["rows"]
    assert reader.identity_issues


def test_legacy_colabfold_direct_scores_are_not_cascade_scores(tmp_path):
    saved(tmp_path,"colabfold")
    result = ResultReader(tmp_path)
    row, = result.observations()["rows"]
    assert (row["stage"],row["iptm"]) == ("prediction",0.625)


def test_result_paths_are_text_even_if_they_look_numeric(tmp_path):
    saved(tmp_path)
    put(tmp_path,"02_screen/predictions.csv","design_id,engine,pred_dir\n001,chai1,0007\n")
    row, = ResultReader(tmp_path).observations()["rows"]
    assert row["pred_dir"] == "0007"


@pytest.mark.parametrize("body",["design_id,engine\n001,chai1\n","design_id,pred_dir,engine\n"])
def test_legacy_receipt_cannot_expose_older_files(tmp_path,body):
    put(tmp_path,"02_design/design_candidates.csv","design_id,sequence,pred_dir\n001,AA,old\n")
    put(tmp_path,"02b_tier2/predictions.csv",body)
    with pytest.raises(ValueError,match="예측|pred_dir"):
        cli._load_candidates({"run":{"mode":"design"}},tmp_path,RunState(tmp_path))
