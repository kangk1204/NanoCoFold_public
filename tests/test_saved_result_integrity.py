"""Independent saved-file witnesses. No engines or network."""
import csv
import hashlib
import io
import json
import zipfile

import pytest

from nanocofold.platform.results import ResultReader
from nanocofold.report import _selection_display_records


def put(root, name, value):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value if isinstance(value, str) else json.dumps(value), encoding="utf-8")
    return path


SCORED = "03_score/scored_candidates.csv"
PICK = "05_final/selected_candidates.csv"
SOURCE = "02_screen/candidates.csv"
HEADER = "design_id,sequence,engine,iptm,final_eligible\n"


def saved(root, scored="x,AAA,p,0,True\n", selected="x\n"):
    put(root, "run_config.yaml", {"run": {"mode": "screen"}})
    put(root, "run_state.json", {"phases": {"final": {}}, "execution": {"state": "complete"}})
    put(root, SCORED, HEADER + scored)
    put(root, PICK, "design_id\n" + selected)
    return ResultReader(root)


@pytest.mark.parametrize("pick", ["x,BBB,p,1", "x,AAA,q,1", "x,AAA,p,1\nx,AAA,p,1",
                                  "z,AAA,p,1", ",AAA,p,1"])
def test_selection_requires_one_compatible_row(tmp_path, pick):
    r = saved(tmp_path)
    put(tmp_path, PICK, "design_id,sequence,engine,selection_rank\n" + pick + "\n")
    row, = r.all_rows()
    assert not row["selected"] and "selection_rank" not in row
    result = r.summary()
    assert result["selected_total"] == 0 and not result["complete"] and result["issues"]


def test_id_only_selection_and_reordered_numeric_tokens(tmp_path):
    r = saved(tmp_path, "NULL,BBB,p,0.125,True\n001,AAA,p,0,True\n", "001\n")
    put(tmp_path, SOURCE, "design_id,sequence\n001,AAA\nNULL,BBB\n")
    rows = list(csv.DictReader(io.StringIO(r.export("csv")[0].decode("utf-8-sig"))))
    assert {x["candidate_id"]: (x["sequence"], x["selected"], float(x["iptm"])) for x in rows} == {
        "001": ("AAA", "True", 0.0), "NULL": ("BBB", "False", 1/8)}
    assert r.summary()["complete"]


def test_no_placeholder_collision(tmp_path):
    r = saved(tmp_path, "row-1,AAA,p,0,True\n")
    put(tmp_path, PICK, "design_id,selection_rank\n,1\n")
    assert r.summary()["selected_total"] == 0


@pytest.mark.parametrize("case", ["duplicate", "missing", "source_conflict", "duplicate_source", "padded"])
def test_ambiguous_join_cannot_publish_a_winner(tmp_path, case):
    r = saved(tmp_path)
    if case == "duplicate":
        put(tmp_path, SCORED, HEADER + "x,AAA,p,0,True\nx,BBB,p,1,True\n")
    elif case in {"source_conflict", "duplicate_source"}:
        put(tmp_path, SOURCE, "design_id,sequence\nx,BBB\n" + ("x,AAA\n" if case == "duplicate_source" else ""))
    else:
        put(tmp_path, SCORED, HEADER + (" x " if case == "padded" else "") + ",AAA,p,1,True\n")
    assert not any(row.get("evaluated") for row in r.all_rows())
    assert r.summary()["issues"] and not r.summary()["complete"]


@pytest.mark.parametrize("key", ["sequence", "ranking_scope", "missing_id"])
def test_static_rank_consistency(key):
    row = {"design_id": "x", "engine": "p", "sequence": "AAA", "ranking_scope": "local"}
    if key == "missing_id":
        row.pop("design_id")
    pick = dict(row, selection_rank=1)
    if key != "missing_id":
        pick[key] = "other"
    displayed, = _selection_display_records([row], [pick])
    assert displayed["selection_rank"] != 1


def ledger(root, rows, total=1):
    put(root, "run_config.yaml", {"run": {"mode": "complex"}})
    put(root, "run_state.json", {"phases": {"final": {"total_models": total, "successful_models": total}},
                                 "execution": {"state": "complete"}})
    if rows is not None:
        put(root, "complex_results.json", {"rows": rows})
    return ResultReader(root)


@pytest.mark.parametrize("case", ["absent", "short", "double", "unassessed", "error_status", "object_id",
                                  "bad_number", "tampered", "missing_digest"])
def test_complete_receipt_cannot_mask_a_broken_model_ledger(tmp_path, case):
    a = dict(candidate_id="A", evaluated=True, iptm=0)
    b = dict(a, candidate_id="B")
    if case == "unassessed":
        b["evaluated"] = False
    if case == "error_status":
        b["prediction_status"] = "failed"
    if case == "object_id":
        b["candidate_id"] = ["B"]
    if case == "bad_number":
        b["iptm"] = float("inf")
    if case == "tampered":
        b["observation_sha256"] = hashlib.sha256(json.dumps(b, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        b["iptm"] = 1
    rows = {"absent": None, "short": [a], "double": [a, a]}.get(case, [a, b])
    r = ledger(tmp_path, rows, total=2)
    if case == "missing_digest":
        put(tmp_path, "complex_results.json", {"schema_version": 3, "rows": rows})
    summary = r.summary()
    assert not summary["complete"] and summary["status"] == "partial_failure"
    assert summary["issues"] or summary["failed_candidates"]
    if case == "double":
        assert not r.observations()["rows"]


@pytest.mark.parametrize("case", ["id", "hash", "observation"])
def test_foreign_structure_must_not_be_relabelled(tmp_path, case):
    path = put(tmp_path, "a.json", {"candidate_id": "B" if case == "id" else "A", "content": "END\n"})
    row = dict(candidate_id="A", evaluated=True, structure_file=path.name, structure_available=True)
    if case == "hash":
        row["artifacts"] = {path.name: hashlib.sha256(b"different").hexdigest()}
    r = ledger(tmp_path, [row])
    with pytest.raises((ValueError, FileNotFoundError)):
        r.structure("A", "complex:B" if case == "observation" else None)


def test_failed_zip_preserves_previous_file(tmp_path, monkeypatch):
    r = saved(tmp_path)
    target = put(tmp_path.parent, tmp_path.name + ".zip", "previous")
    monkeypatch.setattr(r, "_offline_payload", lambda *a, **k: (_ for _ in ()).throw(OSError("full")))
    with pytest.raises(OSError, match="full"):
        r.export("zip", destination=target)
    assert target.read_bytes() == b"previous"


def test_xlsx_long_value_is_recoverable(tmp_path):
    from openpyxl import load_workbook
    r = saved(tmp_path)
    long = "Q"*32767 + "끝"
    put(tmp_path, SCORED, HEADER.rstrip() + ",note\nx,AAA,p,0,True," + long + "\n")
    book = load_workbook(io.BytesIO(r.export("xlsx")[0]))
    sheet = book["All candidates"]
    note = list(sheet.values)[1][list(sheet.values)[0].index("note")]
    assert note != long[:32767]
    assert "Long values" in book.sheetnames
    parts = list(book["Long values"].values)[1:]
    assert "".join(line[-1] for line in parts) == long


@pytest.mark.parametrize("error", ["0", "False", "NaN", "null"])
def test_error_text_is_not_a_boolean_or_missing_number(tmp_path, error):
    r = saved(tmp_path)
    put(tmp_path, SCORED, HEADER.strip() + ",error\nx,AAA,p,0,True," + error + "\n")
    summary = r.summary()
    assert summary["failed_candidates"] == 1 and not summary["complete"]
    row, = r.all_rows()
    assert not row["selected"] and row["final_eligible"] is not True


@pytest.mark.parametrize("case", ["repeat", "error", "stale", "forged"])
def test_progress_is_not_success_after_invalid_receipt(tmp_path, case):
    from nanocofold.platform.eta import refresh_complex_job
    one = dict(candidate_id="A", evaluated=True)
    rows = [one, dict(one, candidate_id="B")]
    if case == "repeat":
        rows[1] = one
    elif case == "error":
        one["error"] = "failed"
    elif case == "forged":
        one["observation_sha256"] = "f"*64
    else:
        rows[1]["evaluated"] = "unknown"
    put(tmp_path, "complex_results.json", {"rows": rows})
    job = dict(kind="analysis", mode="complex", run_dir=str(tmp_path), state="running",
               eta={"succeeded": 2, "sample_count": 2, "median_seconds": 30})
    refresh_complex_job(job)
    assert job["progress"]["completed"] is None and job["eta"]["status"] == "unavailable"
    assert not job["eta"].get("succeeded") and not job["eta"].get("sample_count")
    assert job["eta"].get("median_seconds") is None


def test_elapsed_replaced_in_place(tmp_path):
    import os
    from nanocofold.platform.eta import RuntimeEstimator
    estimator = RuntimeEstimator()
    path = put(tmp_path, "timing.log", "# exit=0 elapsed=11s\n")
    stamp = path.stat().st_mtime_ns
    assert estimator._seconds(path) == 11
    path.write_text("# exit=0 elapsed=22s\n")
    os.utime(path, ns=(stamp, stamp))
    assert estimator._seconds(path) == 22


def test_failed_retry_invalidates_old_duration(tmp_path):
    from nanocofold.platform.eta import RuntimeEstimator
    path = put(tmp_path, "timing.log", "# exit=0 elapsed=11s\n# exit=1 elapsed=22s\n")
    assert RuntimeEstimator()._seconds(path) is None


@pytest.mark.parametrize("value", [float("inf"), float("-inf"), float("nan"), True, "bad"])
def test_invalid_saved_composite_does_not_displace_valid_zero(value):
    import pandas as pd
    from nanocofold.rank_select import select_final
    table = pd.DataFrame({"rank": [1, 2], "cluster_id": [1, 2], "design_id": ["invalid", "zero"],
                          "final_eligible": [True, True], "composite_score": [value, 0.]})
    result = select_final(table, {"rank": {"final_n": 1}}, pre_ranked=True)
    assert list(result["design_id"]) == ["zero"]


@pytest.mark.parametrize("pair", [(0.9999999999999999, 1.), (-1e308, 1e308), (0., 5e-324)])
def test_pair_zscores_by_symmetry(pair):
    import pandas as pd
    from nanocofold.rank_select import _zscore
    assert list(_zscore(pd.Series(pair))) == pytest.approx([-1., 1.])


def test_matrix_binary_orientation_and_repeated_pool():
    import base64
    import gzip
    import struct
    from nanocofold.platform.results import _pack_offline_pae
    pool = {}
    for coords in ([0, 8, 2, 0], [0, 2, 8, 0], [0, 8, 2, 0]):
        labels = ["B", "A"]
        out = _pack_offline_pae({"pae": {"labels": labels, "values": [coords[:2], coords[2:]]}}, pool)
        assert out["pae"]["labels"] == labels
        rec = pool[out["pae"]["values_ref"]]
        assert struct.unpack("<4d", gzip.decompress(base64.b64decode(rec["data"]))) == tuple(coords)
    assert len(pool) == 2


def test_concurrent_archive_retry_consistent(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    dest = tmp_path / "target.zip"

    def publish(key):
        root = tmp_path / key
        reader = saved(root, f"{key},AAA,p,0,True\n", f"{key}\n")
        monkeypatch.setattr(reader, "_offline_payload", lambda *a, **k: key)
        monkeypatch.setattr(reader, "_offline_document", lambda value: value)
        reader.export("zip", destination=dest)

    with ThreadPoolExecutor(2) as workers:
        list(workers.map(publish, ["x", "y"]))
    with zipfile.ZipFile(dest) as archive:
        assert archive.testzip() is None
        key = archive.read("report_offline.html").decode()
        assert key in ("x", "y")
        row, = csv.DictReader(io.StringIO(archive.read("candidates.csv").decode("utf-8-sig")))
        assert row["candidate_id"] == key


@pytest.mark.parametrize("field,value", [("metric", True), ("prediction_error", "timeout"),
                                        ("status", " failed "), ("final_evaluated", False)])
def test_failure_cannot_displace_valid_zero(field, value):
    import pandas as pd
    from nanocofold.rank_select import select_final
    rows = [dict(rank=i, cluster_id=i, design_id=key, final_eligible=True, composite_score=2-i,
                 final_evaluated=True, metric=0.) for i, key in enumerate(["bad", "ok"], 1)]
    rows[0][field] = value
    cfg = {"rank": {"weights": {"metric": 1.0}, "final_n": 1}}
    assert list(select_final(pd.DataFrame(rows), cfg, pre_ranked=True)["design_id"]) == ["ok"]


@pytest.mark.parametrize("key", ["", "row-1"])
def test_manifest_cannot_reuse_unrelated_scores(tmp_path, key):
    reader = saved(tmp_path, "row-1,AAA,p,0,True\n", "row-1\n")
    put(tmp_path, "02_screen/predictions.csv", "design_id,sequence,structure_pruned\n" + key + ",BBB,true\n")
    rows = reader.observations("row-1")["rows"]
    assert not any(row.get("sequence") == "BBB" for row in rows)
    assert reader.summary()["issues"]


@pytest.mark.parametrize("field,value", [("completed_models", 0), ("failed_models", 1)])
def test_inconsistent_finished_count(tmp_path, field, value):
    r = ledger(tmp_path, [dict(candidate_id="A", evaluated=True)])
    r.state["phases"]["prediction"] = {field: value, "total_models": 1}
    assert not r.summary()["complete"]


def test_static_failed_record_gets_no_rank():
    row = {"design_id": "x", "error": "failed"}
    result, = _selection_display_records([row], [{"design_id": "x", "selection_rank": 1}])
    assert result["selection_rank"] != 1
