"""Check every result consumer against a ledger, not against its neighbor."""
import csv
import hashlib
import io
import json
import re
import zipfile

import pytest

from nanocofold import cli, report
from nanocofold.platform.results import ResultReader
from nanocofold.utils.candidate_tables import read_candidates


def put(root, rel, body):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return path


def test_candidate_metadata_matches_saved_text(tmp_path):
    table = put(tmp_path, "t.csv", "design_id,label,mutation,cdr3,mutation_positions\n001,0012,NA,NA,01\n")
    assert read_candidates(table).iloc[0].tolist() == ["001", "0012", "NA", "NA", "01"]


@pytest.mark.parametrize("kind", ["csv", "xlsx", "html", "report_zip"])
def test_export_reloads_metadata_without_inference(tmp_path, kind):
    put(tmp_path, "run_config.yaml", "run:\n  mode: screen\n  mock: true\n")
    put(tmp_path, "03_score/scored_candidates.csv",
        "design_id,sequence,source,library_strategy,parent_engine,mutation,iptm,engine\n"
        "009,AA,001,004,NA,NA,0,mock\nNA,GG,false,05,08,01,0.25,mock\n")
    put(tmp_path, "05_final/selected_candidates.csv", "design_id\n009\n")
    content = ResultReader(tmp_path).export(kind)[0]
    if kind == "csv":
        rows = list(csv.DictReader(io.StringIO(content.decode("utf-8-sig"))))
    elif kind == "xlsx":
        import openpyxl
        book = openpyxl.load_workbook(io.BytesIO(content), read_only=True)
        values = iter(book["All candidates"].values)
        keys = next(values)
        rows = [dict(zip(keys, row)) for row in values]
        book.close()
    else:
        if kind == "report_zip":
            with zipfile.ZipFile(io.BytesIO(content)) as zf:
                assert zf.testzip() is None
                content = zf.read("report.html")
        payload = re.search(r'<script id="result-data" type="application/json">(.*?)</script>',
                            content.decode(), re.S)[1]
        rows = json.loads(payload)["candidates"]["rows"]
    assert [(r["design_id"], r["source"], r["library_strategy"], r["parent_engine"], r["mutation"],
             float(r["iptm"])) for r in rows] == [
        ("009", "001", "004", "NA", "NA", 0), ("NA", "false", "05", "08", "01", 0.25)]


def test_no_label_fallback_with_damaged_key_header(tmp_path):
    put(tmp_path, "03_score/scored_candidates.csv", " design_id,label,iptm\n001,other,0.5\n")
    reader = ResultReader(tmp_path)
    assert reader.all_rows() == []
    assert reader.identity_issues


def test_display_table_retains_set_id(tmp_path):
    table = put(tmp_path, "hotspot_sets.csv", "set_id,residue,seq_position,score\n001,01,1,0\nNA,NA,2,0.5\n")
    assert report._safe_read_csv(table).values.tolist() == [["001", "01", 1, 0], ["NA", "NA", 2, .5]]


@pytest.mark.parametrize("text", ["set_id ,residue\n001,one\n", "set_id,residue\n00\x001,x\n"])
def test_display_table_never_invents_identity(tmp_path, text):
    issues = []
    table = put(tmp_path, "hotspot_sets.csv", text)
    assert report._safe_read_csv(table, issues).empty
    assert issues


def receipt(root, *, qc_changes=None, csv_position="1", other=False):
    qc = {"sequence_length": 2, "chain_id": "A", "hotspot_seq_positions": [1],
          "hotspot_set_id": "001", "hotspots": ["A:1"], **(qc_changes or {})}
    files = {"target_sequence.fasta": ">test\nAA\n", "target_qc.json": json.dumps(qc),
             "hotspot_sets.csv": "set_id,residue,seq_position,score\n001,A:1," + csv_position + ",0\n"
             + ("01,A:2,2,0.5\n" if other else "")}
    digests = {}
    for key, text in files.items():
        p = put(root, "01_target/" + key, text)
        # The on-disk target receipt uses a 16-hex prefix, not a full digest.
        digests[key] = hashlib.sha256(p.read_bytes()).hexdigest()[:16]
    return dict(sequence="AA", chain_id="A", hotspot_seq_positions=[1], hotspot_labels=["A:1"],
                hotspot_seq_labels=["A:1"], artifact_hashes=digests)


@pytest.mark.parametrize("field,wrong", [
    ("hotspot_seq_positions", [1.2]), ("hotspot_seq_positions", [True]),
    ("hotspot_seq_positions", [float("inf")]), ("hotspot_seq_positions", "1"),
    ("hotspot_seq_positions", [2]), ("hotspot_labels", ["A:2"]),
    ("hotspot_seq_labels", ["A:2"]), ("chain_id", "B"),
])
def test_cache_rejects_bad_metadata_even_when_files_are_authentic(tmp_path, field, wrong):
    state = receipt(tmp_path, other=True)
    assert cli._target_cache_valid(tmp_path, state)
    assert not cli._target_cache_valid(tmp_path, {**state, field: wrong})


@pytest.mark.parametrize("token", ["1.5", "1.00000000000000001", "true", "1,another"])
def test_cache_rejects_noninteger_or_shifted_csv(tmp_path, token):
    state = receipt(tmp_path, csv_position=token)
    assert not cli._target_cache_valid(tmp_path, state)


@pytest.mark.parametrize("change", [{"sequence_length": 2.3}, {"hotspot_seq_positions": [True]},
                                     {"hotspot_set_id": "01"}])
def test_cache_checks_ledger_instead_of_union_of_groups(tmp_path, change):
    state = receipt(tmp_path, qc_changes=change, other=True)
    assert not cli._target_cache_valid(tmp_path, state)


@pytest.mark.parametrize("token", ["1", "1.0"])
def test_cache_accepts_valid_legacy_position_and_other_groups(tmp_path, token):
    state = receipt(tmp_path, csv_position=token, other=True)
    assert cli._target_cache_valid(tmp_path, state)


@pytest.mark.parametrize("positions", [[True], [1.75], [float("inf")], "12", [None]])
def test_direct_index_never_silently_coerced(positions):
    with pytest.raises(ValueError):
        cli._target_hotspot_seq_positions({"hotspot_seq_positions": positions})


def test_cache_rejects_wrong_type_for_json_record(tmp_path):
    state = receipt(tmp_path)
    path = put(tmp_path, "01_target/target_qc.json", "[]")
    state["artifact_hashes"][path.name] = hashlib.sha256(path.read_bytes()).hexdigest()[:16]
    assert not cli._target_cache_valid(tmp_path, state)


def test_no_reassignment_to_a_different_set_when_state_is_modified(tmp_path):
    state = receipt(tmp_path, other=True)
    state["hotspot_sets"] = [{"set_id": "01", "residues": ["A:2"], "residues_seq": [2]}]
    assert not cli._target_cache_valid(tmp_path, state)


@pytest.mark.parametrize("literal", ["NA", "N/A", "NULL", "NaN", "None", "0007", "0", "False", "001e3"])
def test_literal_identity_and_numeric_nulls_are_distinct(tmp_path, literal):
    import math

    path = put(
        tmp_path, "mixed.csv",
        "design_id,tag,pred_dir,score,valid\n"
        f'"{literal}","{literal}","{literal}",0,False\n'
        "next,,0007,,True\n"
        'third,"multi,\nline",,0.12345678901234567,True\n'
        "fourth,zero,folder,NaN,False\n",
    )
    table = read_candidates(path, "tag")
    assert table.design_id.tolist() == [literal, "next", "third", "fourth"]
    assert table.tag.iloc[0] == table.pred_dir.iloc[0] == literal
    assert table.tag.isna().tolist() == [False, True, False, False]
    assert table.tag.iloc[2] == "multi,\nline"
    assert table.pred_dir.iloc[1] == "0007" and table.pred_dir.isna().iloc[2]
    assert table.score.iloc[0] == 0.0 and math.isnan(table.score.iloc[1])
    assert table.score.iloc[2] == float("0.12345678901234567")
    assert math.isnan(table.score.iloc[3])
    assert table.valid.tolist() == [False, True, True, False]


def test_same_length_rewrite_cannot_mix_labels_and_scores(tmp_path, monkeypatch):
    from nanocofold.utils import candidate_tables

    path = put(tmp_path, "paired.csv", "design_id,score\nold,0.125\n")
    original_read = candidate_tables.pd.read_csv

    def concurrently_rewrite(*args, **kwargs):
        path.write_text("design_id,score\nnew,0.875\n", encoding="utf-8")
        return original_read(*args, **kwargs)

    monkeypatch.setattr(candidate_tables.pd, "read_csv", concurrently_rewrite)
    assert read_candidates(path).values.tolist() == [["old", 0.125]]
    assert read_candidates(path).values.tolist() == [["new", 0.875]]
