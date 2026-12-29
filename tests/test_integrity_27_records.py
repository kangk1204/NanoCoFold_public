"""CSV fidelity and failure behavior for offline reporting. No engines."""
from pathlib import Path
import math

import pandas as pd
import pytest
import yaml

from nanocofold import campaign, handoff_validation as hv


@pytest.mark.parametrize("candidate,position,ok", [
    ("001", "A01", True), ("NA", "A01", True), ("", "A01", False), ("  ", "A01", False),
    ("01 ", "A01", False), ("001", "", False), ("001", "  ", False),
])
def test_handoff_does_not_fabricate_row_identity(tmp_path, candidate, position, ok):
    (tmp_path/"05_final").mkdir()
    cfg = {"expression": {"host":"local", "vector":"example", "vendor_constraints_reviewed":True,
                          "construct_reviewed":True, "order_format":"aa"},
           "experiment":{"assay":"test", "antigen_qc_confirmed":True, "controls_confirmed":True}}
    (tmp_path/"run_config.yaml").write_text(yaml.safe_dump(cfg))
    rows = pd.DataFrame([{"design_id":candidate, "plate_position":position, "sequence":"AA", "construct_aa":"AA",
                          "final_eligible":True, "dev_cdr_evaluated":True}])
    rows.to_csv(tmp_path/"05_final/synthesis_plate_list.csv", index=False)
    result = hv.validate_handoff(tmp_path)
    assert result["ok"] is ok, result["errors"]


@pytest.mark.parametrize("text", [
    "design_id,final_eligible\nforeign,001,True\n",
    "design_id,final_eligible,final_eligible\n001,True,False\n",
    "design_id,final_eligible\n001\x00other,True\n",
    "design_id,final_eligible,comment\n001,True\n",
])
def test_handoff_csv_has_no_implicit_index_or_header_repair(tmp_path, text):
    p = tmp_path/"table.csv"
    p.write_text(text)
    errors = []
    assert hv._load_synthesis(p,errors) is None
    assert errors[0]["code"] == "invalid_synthesis_csv"


def test_review_duplicate_status_does_not_accept_first_column(tmp_path):
    (tmp_path/"05_final").mkdir()
    p = tmp_path/"05_final/candidate_review.csv"
    p.write_text("design_id,sequence_sha256,review_status,review_status,reviewer,reviewed_at\n"
                 "01,h,approved,pending,R,T\n")
    errors = []
    reviews = hv._load_candidate_reviews(tmp_path,True,{("01","h")},errors)
    assert errors and not reviews


def test_review_text_fields_are_opaque(tmp_path):
    (tmp_path/"05_final").mkdir()
    p = tmp_path/"05_final/candidate_review.csv"
    p.write_text("design_id,sequence_sha256,review_status,reviewer,reviewed_at,notes\n"
                 '01,h,approved,0017,0042,"첫 줄,\n다음 줄"\n', encoding="utf-8-sig")
    errors = []
    reviews = hv._load_candidate_reviews(tmp_path,True,{("01","h")},errors)
    assert not errors
    assert reviews[("01","h")]["reviewer"] == "0017"
    assert reviews[("01","h")]["reviewed_at"] == "0042"


def test_unexpected_trailing_review_field_blocks_handoff(tmp_path):
    (tmp_path/"05_final").mkdir()
    p = tmp_path/"05_final/candidate_review.csv"
    p.write_text("design_id,sequence_sha256,review_status,reviewer,reviewed_at\n"
                 "01,h,approved,R,T,overrun\n")
    before = p.read_bytes()
    errors = []
    hv._load_candidate_reviews(tmp_path,True,{("01","h")},errors)
    assert p.read_bytes() == before
    assert errors and errors[0]["code"] == "invalid_candidate_review"


def test_disallowed_file_checked_before_open(tmp_path, monkeypatch):
    root = tmp_path/"run"
    root.mkdir()
    original = tmp_path/"separate-data.yaml"
    original.write_text("{}")
    (root/"run_config.yaml").symlink_to(original)
    reader = Path.read_text
    used = []
    def observe(path,*a,**kw):
        if path.resolve() == original:
            used.append(path)
        return reader(path,*a,**kw)
    monkeypatch.setattr(Path,"read_text",observe)
    result = hv.validate_handoff(root)
    assert not result["ok"] and not used


def test_cache_preserves_adjacent_numbers_and_tied_ids(tmp_path):
    file = tmp_path/"library.csv"
    candidate = pd.DataFrame({"design_id":["01","02","NA"],"sequence":["AC","AE","AG"],
        "dev_severe":[0,0,0], "cdr3":["AAA","CCC","GGG"],
        "esm_llr":[0.3, math.nextafter(0.3,1.), None]})
    candidate.to_csv(file,index=False)
    recovered = campaign._read_library(file)
    assert recovered.esm_llr.iloc[:2].tolist() == [0.3, math.nextafter(0.3,1.)]
    assert list(campaign._initial_pool(recovered, 2).design_id) == ["02","01"]


@pytest.mark.parametrize("bad", ["x","inf","-inf","True","NaN"])
def test_cache_invalid_number_is_not_a_blank(tmp_path,bad):
    file = tmp_path/"library.csv"
    file.write_text("design_id,esm_llr,sequence\n01,"+bad+",AA\n02,0,AC\n")
    with pytest.raises(ValueError,match="esm_llr"):
        campaign._read_library(file)


def test_cache_preserves_numeric_strings_in_metadata(tmp_path):
    file = tmp_path/"library.csv"
    file.write_text("design_id,initial_design_id,sequence,cdr3,esm_llr,dev_severe\nNA,007,AA,NA,,0\n")
    row = campaign._read_library(file).iloc[0]
    assert (row.design_id,row.initial_design_id,row.cdr3) == ("NA","007","NA")
    assert pd.isna(row.esm_llr) and row.dev_severe == 0
