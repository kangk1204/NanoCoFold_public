"""Oracles use literal records, standard CSV and independent file digests."""
import csv
import hashlib
import io
import json

import pytest

from nanocofold.platform.results import ResultReader
from nanocofold.report import _selection_display_records

SCORES = "03_score/scored_candidates.csv"
PICKS = "05_final/selected_candidates.csv"
HEADER = "design_id,sequence,engine,composite_score,final_evaluated,final_eligible\n"
DATA = HEADER + "001,AAA,p,0,True,True\n1,BBB,p,0.875,True,True\n"


def save(root, picks="design_id,selection_rank\n001,1\n", scores=DATA, *, sealed=False):
    for name, value in [(SCORES, scores), (PICKS, picks), ("run_config.yaml", "run: {mode: screen}"),
                        ("02_screen/candidates.csv", "design_id,sequence\n1,BBB\n001,AAA\n")]:
        p = root / name
        p.parent.mkdir(exist_ok=True, parents=True)
        p.write_text(value, encoding="utf-8")
    final = {}
    if sealed:
        final = {"tables_committed": True, "table_sha256": {
            name: hashlib.sha256((root / name).read_bytes()).hexdigest() for name in (PICKS, SCORES)}}
    (root / "run_state.json").write_text(json.dumps({"phases": {"final": final},
                                                    "execution": {"state": "complete"}}))
    return ResultReader(root)


def test_prepared_candidate_without_score_cannot_win(tmp_path):
    reader = save(tmp_path, scores=HEADER + "1,BBB,p,0.875,True,True\n")
    assert reader.summary()["selected_total"] == 0
    assert not reader.summary()["complete"]


def test_final_evaluated_false_cannot_win(tmp_path):
    reader = save(tmp_path, scores=DATA.replace("0,True", "0,False"))
    assert reader.summary()["selected_total"] == 0


def test_mismatched_score_cannot_win(tmp_path):
    reader = save(tmp_path, "design_id,selection_rank,composite_score\n001,1,0.875\n")
    assert reader.summary()["selected_total"] == 0


def test_mismatched_score_no_static_rank():
    rows = [{"design_id": "001", "composite_score": 0.0}]
    picks = [{"design_id": "001", "selection_rank": 1, "composite_score": 0.875}]
    assert _selection_display_records(rows, picks)[0]["selection_rank"] != 1


def test_duplicate_rank_within_engine(tmp_path):
    reader = save(tmp_path, "design_id,selection_rank\n001,1\n1,1\n")
    assert reader.summary()["selected_total"] == 0
    assert not reader.summary()["complete"]


def test_rank_reuse_between_engines(tmp_path):
    reader = save(tmp_path, "design_id,selection_rank\n001,1\n1,1\n",
                  DATA.replace("BBB,p", "BBB,q"))
    assert reader.summary()["selected_total"] == 2
    assert reader.summary()["complete"]


def test_truncated_scores_do_not_export_source_as_result(tmp_path):
    reader = save(tmp_path, picks="design_id\n", scores=DATA.rstrip()[:-8] + "\n")
    with pytest.raises(ValueError):
        reader.export("csv")


def test_sealed_export_after_same_id_file_replacement(tmp_path):
    reader = save(tmp_path, sealed=True)
    assert reader.summary()["complete"]
    assert reader.export("csv")[0]
    (tmp_path / SCORES).write_text(DATA.replace("0.875", "0.25"))
    with pytest.raises(ValueError):
        reader.export("csv")


def test_replacement_during_two_export_reads(tmp_path, monkeypatch):
    reader = save(tmp_path, sealed=True)
    original = reader.candidates
    def replace(**kwargs):
        table = original(**kwargs)
        (tmp_path / SCORES).write_text(DATA.replace("0.875", "0.125"))
        return table
    monkeypatch.setattr(reader, "candidates", replace)
    with pytest.raises(ValueError):
        reader.export("csv")


def test_stale_and_unassessed_have_distinct_ids(tmp_path):
    reader = save(tmp_path, "design_id,selection_rank,composite_score\n1,2,0.2\n001,1,0\n",
                  DATA.replace("0,True", "0,False"))
    assert {r["candidate_id"] for r in reader.all_rows() if r["selected"]} == set()


def test_zero_and_literal_ids_round_trip(tmp_path):
    reader = save(tmp_path, "design_id,selection_rank,composite_score\n001,1,0.0\n", sealed=True)
    rows = list(csv.DictReader(io.StringIO(reader.export("csv")[0].decode("utf-8-sig"))))
    assert {r["candidate_id"]: (r["sequence"], float(r["composite_score"]), r["selected"])
            for r in rows} == {"001": ("AAA", 0, "True"), "1": ("BBB", .875, "False")}


def test_duplicate_rank_static():
    rows = [{"design_id": k, "engine": "p"} for k in ["A", "B"]]
    selected = [dict(row, selection_rank=1) for row in rows]
    assert all(r["selection_rank"] != 1 for r in _selection_display_records(rows, selected))


def test_bad_rank_is_not_a_valid_selection(tmp_path):
    r = save(tmp_path, "design_id,selection_rank\n1,1.5\n")
    assert r.summary()["selected_total"] == 0


def test_half_written_selection_prevents_export(tmp_path):
    reader = save(tmp_path, "design_id,selection_rank\n001\n")
    with pytest.raises(ValueError):
        reader.export("csv")


def test_unsealed_export_cannot_mix_revisions(tmp_path, monkeypatch):
    reader = save(tmp_path)
    original = reader.candidates
    def replace(**kwargs):
        table = original(**kwargs)
        (tmp_path / SCORES).write_text(DATA.replace("0.875", "0.125"))
        return table
    monkeypatch.setattr(reader, "candidates", replace)
    with pytest.raises(ValueError):
        reader.export("csv")


def test_uncommitted_previous_tables_cannot_be_downloaded(tmp_path):
    save(tmp_path)
    (tmp_path/"run_state.json").write_text(json.dumps(
        {"phases": {"final": {"tables_committed": False}}}))
    with pytest.raises(ValueError):
        ResultReader(tmp_path).export("csv")


def test_explicit_unknown_rank_cannot_win(tmp_path):
    reader = save(tmp_path, "design_id,selection_rank\n001,NaN\n")
    assert reader.summary()["selected_total"] == 0


def test_nul_cannot_truncate_csv_data_in_downstream_tools(tmp_path):
    reader = save(tmp_path, scores=DATA.replace("0.875", "0.875\x00bad"))
    with pytest.raises(ValueError):
        reader.export("csv")


def test_writer_cleanup_cannot_mask_first_failure(tmp_path, monkeypatch):
    from nanocofold.utils.atomic import atomic_writer
    destination = tmp_path / "records"
    destination.write_bytes(b"saved")
    def deny(*args, **kwargs):
        raise PermissionError("secondary")
    with monkeypatch.context() as scoped:
        scoped.setattr(type(destination), "unlink", deny)
        with pytest.raises(RuntimeError, match="primary"):
            with atomic_writer(destination) as handle:
                handle.write(b"partial")
                raise RuntimeError("primary")
    assert destination.read_bytes() == b"saved"


def test_writer_does_not_report_failed_commit_after_rename(tmp_path, monkeypatch):
    from nanocofold.utils.atomic import atomic_writer
    destination = tmp_path / "records"
    def deny(*args, **kwargs):
        raise PermissionError("secondary")
    with monkeypatch.context() as scoped:
        scoped.setattr(type(destination), "unlink", deny)
        with atomic_writer(destination) as handle:
            handle.write(b"final")
    assert destination.read_bytes() == b"final"


def test_metadata_read_must_share_export_snapshot(tmp_path, monkeypatch):
    reader = save(tmp_path)
    original = reader.summary

    def changed(**options):
        (tmp_path / SCORES).write_text(DATA.replace("0.875", "0.25"))
        return original(**options)
    monkeypatch.setattr(reader, "summary", changed)
    with pytest.raises(ValueError):
        reader.export("csv")
