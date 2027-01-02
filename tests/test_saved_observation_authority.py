"""Read-only report and status tests. All records and structures are artificial."""
import csv
import io
import json
import re

import pandas as pd
import pytest

from nanocofold import mock, rank_select
from nanocofold.platform import candidate_catalog
from nanocofold.platform.results import ResultReader
from nanocofold.platform.structure_review import cdr_annotations
from nanocofold.utils import pdb_io


def _csv(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(dict.fromkeys(k for row in rows for k in row)))
        writer.writeheader()
        writer.writerows(rows)


def _run(root, status="complete", *, manifest=None):
    (root / "run_config.yaml").write_text("run: {mode: screen}\n")
    (root / "run_state.json").write_text('{"phases":{"final":{}},"execution":{"state":"complete"}}')
    folder = root / "02_screen/run"
    folder.mkdir(parents=True)
    item = {"design_id": "001", "sequence": "ACDEFGHI", "engine": "boltz2",
            "pred_dir": "02_screen/run", "cif_path": "02_screen/run/s_model_3.pdb",
            "prediction_status": status}
    mock.write_pdb(mock.build_complex_structure("GHLK", item["sequence"], [1], seed=9), root / item["cif_path"])
    _csv(root / "03_score/scored_candidates.csv",
         [{**item, "iptm": 0.88, "final_eligible": True, "composite_score": 1.0, "rank": 1}])
    _csv(root / "02_screen/predictions.csv", [{**item, **(manifest or {})}])
    return ResultReader(root)


@pytest.mark.parametrize("literal", ["NULL", "nan", "None", "000", "false"])
def test_saved_status_remains_literal(tmp_path, literal):
    reader = _run(tmp_path, literal)
    assert reader.all_rows()[0]["prediction_status"] == literal
    data = reader.export("csv")[0].decode("utf-8-sig")
    assert list(csv.DictReader(io.StringIO(data)))[0]["prediction_status"] == literal


@pytest.mark.parametrize("status", ["running", "NA", "NULL", "interrupted", " cancelled ", "partial_failure"])
def test_incomplete_records_cannot_contribute_completed_models(tmp_path, status):
    reader = _run(tmp_path, status)
    summary = reader.summary()
    assert (summary["total"], summary["scored_total"], summary["eligible_total"]) == (1, 0, 0)
    assert not summary["complete"]
    row, = reader.all_rows()
    assert row["final_eligible"] is None and not row["structure_available"]
    assert row["iptm"] is None and row.get("rank") is None
    with pytest.raises(FileNotFoundError):
        reader.structure("001")


@pytest.mark.parametrize("status", ["", "completed", "OK", "success", "complete"])
def test_previous_valid_and_empty_legacy_statuses_are_readable(tmp_path, status):
    reader = _run(tmp_path, status)
    assert reader.summary()["eligible_total"] == 1
    row, = reader.observations()["rows"]
    assert row["model_index"] == 3 and row["scored"] and row["iptm"] == 0.88
    assert reader.structure("001", row["observation_id"])["content"].startswith("ATOM")


@pytest.mark.parametrize("bad", [
    {"prediction_status":"failed"}, {"prediction_error":"timeout"},
    {"error":"interrupted"}, {"prediction_status":"running"},
    {"prediction_status":"failed", "structure_pruned":True},
])
def test_unsuccessful_manifest_does_not_inherit_independent_representative(tmp_path, bad):
    reader = _run(tmp_path, manifest=bad)
    row, = reader.observations()["rows"]
    assert not row.get("scored") and row.get("iptm") is None
    assert not row.get("cif_path") and row.get("structure_available") is False
    with pytest.raises(FileNotFoundError):
        reader.structure("001", row["observation_id"])
    assert reader.structure("001")["content"].startswith("ATOM")


def test_blocked_observation_cannot_reopen_its_directory(tmp_path):
    reader = _run(tmp_path, manifest={"prediction_status":"interrupted", "cif_path":""})
    with pytest.raises(FileNotFoundError):
        reader.structure("001", "02_screen/predictions.csv:0")


def test_archived_html_keeps_failure_but_does_not_publish_residual_structure(tmp_path):
    reader = _run(tmp_path, "failed")
    before = {p:p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    html = reader.export("html")[0]
    payload = json.loads(re.search(rb'<script id="result-data" type="application/json">(.*?)</script>', html, re.S)[1])
    assert payload["observations"]["rows"][0]["prediction_status"] == "failed"
    assert payload["structures"] == []
    assert all(p.read_bytes() == data for p, data in before.items())


@pytest.mark.parametrize("status", ["running", "partial_failure", "NA", "NULL", "None", "cancelled"])
def test_non_successful_saved_score_cannot_displace_zero_in_existing_table(status):
    records = [dict(design_id=k, prediction_status=s, final_eligible=True, composite_score=v,
                    rank=i, cluster_id=i, metric=v)
               for i, (k,s,v) in enumerate([("older",status,0.98), ("current","ok",0.)],1)]
    cfg = {"rank":{"weights":{"metric":1.0}, "final_n":1}}
    assert rank_select.select_final(pd.DataFrame(records), cfg, pre_ranked=True)["design_id"].tolist() == ["current"]


@pytest.mark.parametrize("status", ["interrupted", "running", "NULL", "error", "timeout"])
def test_catalog_cannot_label_failed_prediction_eligible(status):
    row = {"candidate_id":"001", "prediction_status":status, "selection_rank":1, "selected":True,
           "final_eligible":True, "evaluated":True, "iptm":.8}
    _, decision, rank, _, iptm, _ = candidate_catalog.metrics(row)
    assert decision in {"failed", "unassessed"} and rank is None and iptm is None


def _receipt(root, *, source="config", ranges=None, old_log=False):
    sequence = "ACDEFGHI"
    original = {"CDR1":[1,1],"CDR2":[4,4],"CDR3":[7,8]}
    bounds = original if ranges is None else ranges
    _run(root)
    (root / "run_config.yaml").write_text(json.dumps({"run":{"mode":"mature"},
        "mature":{"cdr":{"source":source,"regions":bounds}}}))
    (root / "run_state.json").write_text(json.dumps({"phases":{"mature":{
        "wt_sequence":sequence,"cdr_ranges":bounds}}}))
    if old_log:
        (root / "02_mature").mkdir()
        (root / "02_mature/anarci.log").write_text(json.dumps({
            "imgt_positions":[{"index":i, "aa":aa} for i,aa in enumerate(sequence,1)],
            "cdr_ranges":{"CDR1":[2,2],"CDR2":[5,5],"CDR3":[6,6]}}))
    return ResultReader(root)


def test_saved_manual_intervals_take_precedence_over_unrelated_log(tmp_path):
    reader = _receipt(tmp_path, old_log=True)
    data = reader.structure("001")
    assert data["cdr"]["source"] == "saved_user_defined_ranges"
    assert data["cdr"]["source_path"] is None
    assert data["cdr"]["ranges"]["CDR1"]["labels"] == ["B:1"]
    assert data["cdr"]["ranges"]["CDR3"]["labels"] == ["B:7","B:8"]


@pytest.mark.parametrize("bad", [
    {"CDR1":[1,3], "CDR2":[3,4]}, {"CDR1":[2,3],"CDR2":[4,9]},
    {"CDR1":[1,1],"CDR3":[False,6]}, {"CDR3":[1,1],"CDR1":[2,3]},
    {"CDR1":[1,1],"unexpected":[2,2]}, "corrupt"
])
def test_invalid_saved_set_must_not_be_displayed_as_partially_verified(tmp_path,bad):
    reader = _receipt(tmp_path,ranges=bad)
    receipt = reader.structure("001")["cdr"]
    assert receipt["ranges"] == {} and receipt["source"] == "unavailable"


def test_manual_subset_does_not_require_unrecorded_loops(tmp_path):
    reader = _receipt(tmp_path,ranges={"CDR3":[8,8]})
    assert reader.structure("001")["cdr"]["ranges"] == {"CDR3":{"start":8,"end":8,"labels":["B:8"]}}


def test_automatic_receipt_of_failed_process_is_not_authoritative(tmp_path):
    reader = _receipt(tmp_path,source="auto",old_log=True)
    with (tmp_path / "02_mature/anarci.log").open("a") as f:
        f.write("\n# exit=1 elapsed=2.1s\n")
    assert reader.structure("001")["cdr"]["source"] == "unavailable"


def test_changed_framework_must_not_inherit_configured_parent_annotation(tmp_path):
    reader = _receipt(tmp_path)
    row, = reader.all_rows()
    row["sequence"] = "AVDEFGHI"
    binder = pdb_io.get_chain(mock.build_complex_structure("GHLK",row["sequence"],[1],seed=7),"B")
    _csv(tmp_path / "02_mature/prefiltered_candidates.csv", [dict(variant_id="001",sequence=row["sequence"])])
    assert cdr_annotations(reader,row,binder)["source"] == "unavailable"


def test_automatic_failed_trailer_whitespace_is_not_a_success(tmp_path):
    reader = _receipt(tmp_path,source="auto",old_log=True)
    with (tmp_path / "02_mature/anarci.log").open("a") as f:
        f.write("\n  # exit=2 elapsed=2.1s\n")
    assert reader.structure("001")["cdr"]["source"] == "unavailable"


def test_same_wt_with_conflicting_recorded_and_automatic_coordinates(tmp_path):
    reader = _receipt(tmp_path,source="auto",old_log=True)
    # Both are plausible labels for the same text, but disagree on what was used.
    assert reader.structure("001")["cdr"]["source"] == "unavailable"


def test_manual_verified_child_and_duplicate_conflict(tmp_path):
    reader = _receipt(tmp_path)
    row, = reader.all_rows()
    row["sequence"] = "ACDVFGHI"
    binder = pdb_io.get_chain(mock.build_complex_structure("GHLK",row["sequence"],[1],seed=7),"B")
    path = tmp_path / "02_mature/prefiltered_candidates.csv"
    child = dict(variant_id="001",sequence=row["sequence"])
    _csv(path,[dict(variant_id="1",sequence="ACDEFGHI"),child])
    assert cdr_annotations(reader,row,binder)["ranges"]["CDR2"]["labels"] == ["B:4"]
    _csv(path,[child,dict(variant_id="001",sequence="ACDEFGHI")])
    assert not cdr_annotations(reader,row,binder)["ranges"]


def test_previously_matching_batch_entry_cannot_mask_a_new_error(tmp_path):
    reader = _run(tmp_path)
    receipt = tmp_path / "04_developability/anarci_batch.log"
    receipt.parent.mkdir()
    entry = {"imgt_positions": [{"index":i,"aa":c} for i,c in enumerate("ACDEFGHI",1)],
             "cdr_ranges":{"CDR1":[2,2],"CDR2":[4,4],"CDR3":[6,7]}}
    receipt.write_text(json.dumps({"results":{"001":entry}})+"\n"+
                       json.dumps({"results":{"001":{"error":"not available"}}})+"\n# exit=0\n")
    assert not reader.structure("001")["cdr"]["ranges"]


def test_unknown_file_name_is_not_sample_zero(tmp_path):
    reader = _run(tmp_path)
    p = tmp_path / "02_screen/run"
    (p / "s_model_3.pdb").rename(p / "sample_45.pdb")
    row, = reader.observations()["rows"]
    assert row["cif_path"].endswith("sample_45.pdb")
    assert row["model_index"] is None and row.get("prediction_sample_index") is None


def test_duplicate_native_samples_block_manifest_residual_path(tmp_path):
    reader = _run(tmp_path)
    p = tmp_path / "02_screen/run"
    (p / "other_model_3.pdb").write_bytes((p / "s_model_3.pdb").read_bytes())
    row, = reader.observations()["rows"]
    assert not row.get("cif_path") and row["structure_available"] is False
    with pytest.raises(FileNotFoundError):
        reader.structure("001", row["observation_id"])


def test_missing_observed_file_is_not_a_new_sample_zero(tmp_path):
    reader = _run(tmp_path)
    (tmp_path / "02_screen/run/s_model_3.pdb").unlink()
    row, = reader.observations()["rows"]
    assert not row.get("cif_path") and row["model_index"] is None


def test_legacy_status_consistency_across_summary_and_structure(tmp_path):
    reader = _run(tmp_path)
    _csv(tmp_path/"03_score/scored_candidates.csv",
         [dict(design_id="001",sequence="ACDEFGHI",cif_path="02_screen/run/s_model_3.pdb",
               status="cancelled",final_eligible=True,iptm=.91)])
    assert reader.summary()["scored_total"] == 0
    assert not reader.all_rows()[0]["structure_available"]


def test_scoring_failure_alone_does_not_discard_independent_coordinates(tmp_path):
    reader = _run(tmp_path)
    _csv(tmp_path/"03_score/scored_candidates.csv",[
        dict(design_id="001",sequence="ACDEFGHI",cif_path="02_screen/run/s_model_3.pdb",
             prediction_status="complete",error="scoring failed",final_eligible=True)])
    assert reader.summary()["scored_total"] == 0
    assert reader.structure("001")["content"].startswith("ATOM")
    assert not reader.observations()["rows"][0].get("scored")


def test_failed_cloud_bundle_does_not_claim_available_structure(tmp_path):
    from nanocofold.platform.cloud_results import build_bundle
    run=tmp_path/"run"
    run.mkdir()
    _run(run,"cancelled")
    before={p:p.read_bytes() for p in run.rglob("*") if p.is_file()}
    build_bundle(run,tmp_path/"bundle")
    index=json.loads((tmp_path/"bundle/index.json").read_text())
    assert index["structures"] == [] and not index["summary"]["complete"]
    assert not index["rows"][0]["structure_available"]
    assert index["observations"][0]["prediction_status"] == "cancelled"
    assert all(p.read_bytes()==data for p,data in before.items())

@pytest.mark.parametrize("reason,first_error,first_value,good", [
    ("failed_first_stage", "", 0.33, False),
    ("outside_current_top_budget", "incomplete", 0.33, False),
    ("outside_current_top_budget", "", None, False),
    ("outside_current_top_budget", "", 0.0, True),
])
def test_compact_observation_needs_its_own_first_stage_score(tmp_path, reason, first_error, first_value, good):
    _run(tmp_path, manifest={"engine":"colabfold", "structure_pruned":True,
        "pred_dir":"", "cif_path":"", "prune_reason":reason})
    (tmp_path / "run_config.yaml").write_text("run: {mode: screen}\nscreen: {cascade: {enabled: true}}\n")
    _csv(tmp_path / "03_score/scored_candidates.csv", [dict(
        design_id="001", sequence="ACDEFGHI", engine="boltz2", final_evaluated=True,
        iptm=.88, colabfold_iptm=first_value, colabfold_error=first_error, final_eligible=True,
        cif_path="02_screen/run/s_model_3.pdb", structure_stage="boltz2")])
    reader = ResultReader(tmp_path)
    row, = reader.observations()["rows"]
    assert row["stage"] == "first" and row["structure_available"] is False
    assert bool(row.get("scored")) is good
    assert row.get("iptm") == (first_value if good else None)
    if first_error:
        assert row.get("error") == first_error
    assert reader.all_rows()[0]["iptm"] == .88


def test_missing_coordinates_do_not_restore_confidence_from_manifest_columns(tmp_path):
    reader = _run(tmp_path, manifest={"pred_dir":"02_screen/missing", "scored":True, "selected":True,
        "rank":1, "selection_rank":1, "prediction_sample_index":9, "composite_score":.97,
        "complex_iptm":.99, "native_confidence":"old", "final_eligible":True, "evaluated":True})
    row, = reader.observations()["rows"]
    assert row["structure_available"] is False
    assert not row.get("scored") and not row.get("selected") and not row.get("evaluated")
    for key in ("rank","selection_rank","composite_score","complex_iptm","native_confidence",
                "final_eligible","prediction_sample_index"):
        assert row.get(key) is None, key
    assert reader.all_rows()[0]["iptm"] == .88


def test_unsuccessful_attempt_does_not_retain_stale_rank_or_selection(tmp_path):
    reader = _run(tmp_path, manifest={"prediction_status":"failed", "selected":True,
        "selection_rank":2, "score_stage":"final", "prediction_sample_index":12})
    row, = reader.observations()["rows"]
    assert not row.get("selected") and row.get("selection_rank") is None
    assert row.get("score_stage") is None and row.get("prediction_sample_index") is None
    assert row["prediction_status"] == "failed"


@pytest.mark.parametrize("has_manifest", [True, False])
def test_first_stage_error_blocks_residual_values_with_or_without_manifest(tmp_path, has_manifest):
    _run(tmp_path, manifest={"engine":"colabfold"})
    if not has_manifest:
        (tmp_path / "02_screen/predictions.csv").unlink()
    (tmp_path / "run_config.yaml").write_text("run: {mode: screen}\nscreen: {cascade: {enabled: true}}\n")
    path = "02_screen/run/s_model_3.pdb"
    _csv(tmp_path / "03_score/scored_candidates.csv", [dict(
        design_id="001", sequence="ACDEFGHI", engine="colabfold", final_evaluated=False,
        colabfold_iptm=.76, colabfold_error="invalid score", cif_path=path, colabfold_cif_path=path)])
    row, = ResultReader(tmp_path).observations()["rows"]
    assert row["stage"] == "first" and row.get("error") == "invalid score"
    assert row.get("iptm") is None and not row.get("scored")
    assert row["structure_available"] is True


@pytest.mark.parametrize("source,raw", [
    ("02_screen/candidates.csv", .84),
    ("03_score/scored_candidates.csv", 10**503),
    ("03_score/scored_candidates.csv", False),
    ("03_score/scored_candidates.csv", "nan"),
], ids=["source-only", "huge-int", "false", "missing"])
def test_compact_scores_require_a_scored_row_and_a_representable_measurement(tmp_path, source, raw):
    _run(tmp_path, manifest={"engine":"colabfold", "structure_pruned":True, "pred_dir":"", "cif_path":""})
    (tmp_path / "run_config.yaml").write_text("run: {mode: screen}\nscreen: {cascade: {enabled: true}}\n")
    (tmp_path / "03_score/scored_candidates.csv").unlink()
    _csv(tmp_path / source, [dict(design_id="001", sequence="ACDEFGHI", engine="colabfold",
                                  final_evaluated=False, colabfold_iptm=raw)])
    row, = ResultReader(tmp_path).observations()["rows"]
    assert not row.get("scored") and row.get("iptm") is None


@pytest.mark.parametrize("manifest,incomplete", [
    ({"prediction_status":"failed"}, True),
    ({"prediction_status":"running"}, True),
    ({"prediction_status":"complete","prune_reason":"failed_first_stage","structure_pruned":True}, True),
    ({"prediction_status":"ok"}, False),
])
def test_opening_observations_cannot_change_run_completion(tmp_path, manifest, incomplete, monkeypatch):
    reader = _run(tmp_path, manifest=manifest)
    from nanocofold import score_complex
    def unexpected(*args, **kwargs):
        pytest.fail("a summary may read receipts, not load individual structures")
    with monkeypatch.context() as guard:
        guard.setattr(score_complex, "prediction_structures", unexpected)
        first = reader.summary()
    reader.observations()
    after = reader.summary()
    for summary in (first, after):
        assert summary["complete"] is (not incomplete)
        assert summary["status"] == ("partial_failure" if incomplete else "complete")
        assert summary["eligible_total"] == 1
    assert first["issues"] == after["issues"]


def test_run_summary_ignores_failed_history_and_non_current_predictions(tmp_path):
    import hashlib
    _run(tmp_path)
    current = tmp_path / "02_screen/predictions.csv"
    for name in ("02_screen/.history/previous/predictions.csv","old/predictions.csv"):
        _csv(tmp_path / name, [{"design_id":"001", "prediction_status":"failed"}])
    state = json.loads((tmp_path / "run_state.json").read_text())
    state["prediction_stages"] = {"manifests":[{
        "path":"02_screen/predictions.csv", "sha256":hashlib.sha256(current.read_bytes()).hexdigest()}]}
    (tmp_path / "run_state.json").write_text(json.dumps(state))
    reader = ResultReader(tmp_path)
    assert reader.summary()["complete"]
    reader.observations()
    assert reader.summary()["complete"]



def _legacy_index(root):
    from nanocofold.platform.result_catalog import ResultCatalog
    run = root / "runs" / "prior"
    run.mkdir(parents=True)
    (run / "run_config.yaml").write_text("run: {mode: screen}\n")
    (run / "run_state.json").write_text('{"execution":{"state":"complete"},"phases":{"final":{}}}')
    _csv(run / "03_score/scored_candidates.csv", [
        dict(candidate_id="007", sequence="ACD", prediction_status="running", iptm=.97, final_eligible=True),
        dict(candidate_id="7", sequence="EFG", prediction_status="ok", iptm=0., final_eligible=True)])
    _csv(run / "05_final/selected_candidates.csv", [{"candidate_id":"007","selection_rank":1}])
    cat = ResultCatalog(root)
    entry = cat.register("old", run)
    with cat.connect() as db:
        # Exact pre-upgrade cache contents. The current source files stay unchanged.
        db.execute("DROP TABLE IF EXISTS catalog_migrations")
        db.execute("UPDATE vhh_entries SET decision='eligible',selection_rank=1,iptm=.97 WHERE candidate_id='007'")
        entry.update(status="complete", complete=True, can_reuse=True, evaluated_model_count=2,
                     eligible_model_count=2, failed_model_count=0, issues=[])
        db.execute("UPDATE results SET status='complete',can_reuse=1,evaluated_model_count=2,"
                   "eligible_model_count=2,payload=?", (json.dumps(entry),))
    return run, entry


def test_legacy_candidate_index_hides_stale_ranks_until_checked(tmp_path):
    from nanocofold.platform.result_catalog import ResultCatalog
    run, old = _legacy_index(tmp_path)
    original = {p:p.read_bytes() for p in run.rglob("*") if p.is_file()}
    cat = ResultCatalog(tmp_path)
    assert candidate_catalog.page(cat)["total"] == 0
    assert cat.list()["sequence_index_pending"] == 1
    assert cat.backfill_vhh() == 1
    grid = {r["candidate_id"]:r for r in candidate_catalog.page(cat)["items"]}
    assert grid["007"]["decision"] == "failed"
    assert grid["007"]["selection_rank"] is None and grid["007"]["iptm"] is None
    assert grid["7"]["decision"] == "eligible" and grid["7"]["iptm"] == 0
    assert all(p.read_bytes()==b for p,b in original.items())
    again = ResultCatalog(tmp_path)
    assert again.backfill_vhh() == 0
    assert again.get("old")["updated"] == old["updated"]


def test_legacy_index_correction_keeps_provenance_and_records_old_totals(tmp_path):
    from nanocofold.platform.result_catalog import ResultCatalog
    run, old = _legacy_index(tmp_path)
    cat = ResultCatalog(tmp_path)
    with cat.connect() as db:
        hashes = list(map(tuple,db.execute("SELECT * FROM artifacts ORDER BY path")))
    cat.backfill_vhh()
    stored = cat.get("old")
    assert stored["status"] == "partial_failure" and not stored["complete"] and not stored["can_reuse"]
    assert [stored[k] for k in ("evaluated_model_count","eligible_model_count","failed_model_count")] == [1,1,1]
    assert all(stored[k]==old[k] for k in ("created","updated","identity_digest","run_root","retention"))
    assert stored["previous_candidate_counts"]["eligible_model_count"] == 2
    with cat.connect() as db:
        assert tuple(db.execute("SELECT status,can_reuse,evaluated_model_count,eligible_model_count FROM results").fetchone()) == ("partial_failure",0,1,1)
        assert hashes == list(map(tuple,db.execute("SELECT * FROM artifacts ORDER BY path")))


def test_reindex_cannot_bless_modified_input_or_resurrect_unavailable_index(tmp_path):
    from nanocofold.platform.result_catalog import ResultCatalog
    run, old = _legacy_index(tmp_path)
    with (run / "03_score/scored_candidates.csv").open("a") as f:
        f.write("extra,GHK,ok,0.53,true\n")
    cat = ResultCatalog(tmp_path)
    cat.backfill_vhh()
    assert cat.list().get("sequence_index_unavailable") == 1
    assert candidate_catalog.page(cat)["total"] == 0
    assert ResultCatalog(tmp_path).backfill_vhh() == 0
    assert cat.get("old")["updated"] == old["updated"]


def test_reindex_rolls_back_both_counts_and_candidates_after_interruption(tmp_path, monkeypatch):
    from nanocofold.platform.result_catalog import ResultCatalog
    import sqlite3
    _legacy_index(tmp_path)
    cat = ResultCatalog(tmp_path)
    original = cat._index_vhh
    def fault(*args):
        original(*args)
        raise sqlite3.OperationalError("injected")
    with monkeypatch.context() as patch:
        patch.setattr(cat, "_index_vhh", fault)
        with pytest.raises(sqlite3.OperationalError, match="injected"):
            cat.backfill_vhh()
    assert cat.get("old")["eligible_model_count"] == 2
    assert candidate_catalog.page(cat)["total"] == 0
    assert cat.backfill_vhh() == 1
    assert cat.get("old")["eligible_model_count"] == 1


def _old_attempt_catalog(tmp_path, manifest, *, second=False, table_failure=False):
    from nanocofold.platform.result_catalog import ResultCatalog

    run = tmp_path / "runs" / "with-attempt"
    run.mkdir(parents=True)
    _run(run, "running" if table_failure else "complete", manifest=manifest)
    path = run / "02_screen/predictions.csv"
    if table_failure:
        path.unlink()
    elif second:
        with path.open() as stream:
            record, = csv.DictReader(stream)
        _csv(path, [record, {**record, "prediction_status": "completed"}])
    cat = ResultCatalog(tmp_path)
    cat.register("saved", run)
    # A previous reader counted every file left on disk, even if its attempt failed.
    with cat.connect() as db:
        data = json.loads(db.execute("SELECT payload FROM results").fetchone()[0])
        count = 1 + int(second)
        data.update(complete=True, status="complete", can_reuse=True, issues=[],
                    model_count=count, observation_count=count, evaluated_model_count=1,
                    failed_model_count=0, eligible_model_count=1)
        db.execute("UPDATE results SET vhh_index=0,model_count=?,evaluated_model_count=1,"
                   "eligible_model_count=1,can_reuse=1,status='complete',payload=?",
                   (count, json.dumps(data)))
    return cat, run


@pytest.mark.parametrize("status", ["failed", "running", "NULL"])
def test_index_counts_failed_attempt_separately_from_completed_score(tmp_path, status):
    cat, run = _old_attempt_catalog(tmp_path, {"prediction_status": status})
    before = {p: p.read_bytes() for p in run.rglob("*") if p.is_file()}
    assert cat.backfill_vhh() == 1
    data = cat.get("saved")
    assert data["status"] == "partial_failure" and not data["complete"] and not data["can_reuse"]
    assert data["observation_count"] == 1 and data["model_count"] == 0
    assert data["failed_model_count"] == 0 and data["eligible_model_count"] == 1
    assert data["previous_candidate_counts"]["model_count"] == 1
    assert data["issues"] and data["issues"] == ResultReader(run).summary()["issues"]
    assert candidate_catalog.page(cat)["items"][0]["decision"] == "eligible"
    with cat.connect() as db:
        assert tuple(db.execute("SELECT model_count,status,can_reuse FROM results").fetchone()) == (0, "partial_failure", 0)
    assert all(p.read_bytes() == content for p, content in before.items())


def test_reindex_counts_only_the_successful_attempt(tmp_path):
    cat, _ = _old_attempt_catalog(tmp_path, {"prediction_status": "failed"}, second=True)
    assert cat.backfill_vhh() == 1
    data = cat.get("saved")
    assert data["model_count"] == 1 and data["observation_count"] == 2
    assert data["eligible_model_count"] == 1 and data["status"] == "partial_failure"


def test_reindex_preserves_consistent_completed_attempt(tmp_path):
    cat, _ = _old_attempt_catalog(tmp_path, {"prediction_status": "ok"})
    before = cat.get("saved")
    assert cat.backfill_vhh() == 1
    assert cat.get("saved") == before


def test_reindex_refuses_to_recount_from_an_edited_attempt_manifest(tmp_path):
    cat, run = _old_attempt_catalog(tmp_path, {"prediction_status": "failed"})
    before = cat.get("saved")
    path = run / "02_screen/predictions.csv"
    path.write_text(path.read_text().replace("failed", "complete"))
    assert cat.backfill_vhh() == 1
    assert cat.list().get("sequence_index_unavailable") == 1
    assert cat.get("saved") == before and candidate_catalog.page(cat)["total"] == 0


def test_failed_score_without_observation_file_cannot_leave_cached_model(tmp_path):
    cat, _ = _old_attempt_catalog(tmp_path, {}, table_failure=True)
    assert cat.backfill_vhh() == 1
    data = cat.get("saved")
    assert data["status"] == "partial_failure"
    assert data["model_count"] == 0 and data["observation_count"] == 0
    assert data["eligible_model_count"] == 0 and data["failed_model_count"] == 1
