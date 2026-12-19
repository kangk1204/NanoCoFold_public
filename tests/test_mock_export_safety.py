"""Synthetic export and static report tests. No prediction or input files required."""
import csv
import hashlib
import io
import json
import zipfile

import pandas as pd
import pytest
import yaml
from openpyxl import load_workbook

from nanocofold import cli, handoff, report
from nanocofold.platform.results import ResultReader
from nanocofold.state import RunState
from nanocofold.utils.mock_exports import MOCK_MARKER
from test_bilingual_report import ReportText


def records(count=2):
    return pd.DataFrame([{
        "design_id": f"dummy-{i:03}", "sequence": "AAAA", "predictor_engine": "boltz2",
        "final_eligible": False, "final_evaluated": True,
        "exclusion_reason": "developability_unassessed" if i != 1 else "ipsae;developability_unassessed",
        "ranking_status": "held", "ranking_unavailable_reason": "weighted_cdr_assessment_unavailable",
    } for i in range(1, count + 1)])


def test_mock_downloads_survive_detachment_and_preserve_originals(tmp_path):
    cfg = {"run": {"mock": True, "mode": "screen"}}
    (tmp_path / "run_config.yaml").write_text(yaml.safe_dump(cfg))
    (tmp_path / "03_score").mkdir()
    records().to_csv(tmp_path / "03_score/scored_candidates.csv", index=False)
    original = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    reader = ResultReader(tmp_path)

    def download(fmt):
        data, _, name = reader.export(fmt)
        assert name.startswith("MOCK_")
        return data

    fasta = download("fasta")
    assert fasta.decode().splitlines() == [f">dummy-001 {MOCK_MARKER}", "AAAA",
                                           f">dummy-002 {MOCK_MARKER}", "AAAA"]
    table = download("csv")
    rows = list(csv.reader(io.StringIO(table.decode("utf-8-sig"))))
    assert [row[0] for row in rows] == [MOCK_MARKER, "True", "True"]
    sheet = load_workbook(io.BytesIO(download("xlsx")))["All candidates"]
    assert [cell.value for cell in sheet["A"]] == [MOCK_MARKER, True, True]
    assert MOCK_MARKER.encode() in download("html")
    with zipfile.ZipFile(io.BytesIO(download("report_zip"))) as archive:
        assert archive.read("README.txt").startswith(b"MOCK")
        assert archive.read("candidates.csv") == table
        assert archive.read("sequences.fasta") == fasta
        assert json.loads(archive.read("handoff_diagnostics.json"))["mock"] is True
        manifest = json.loads(archive.read("delivery_manifest.json"))
        assert manifest["receipt"]["mock_notice"].startswith("MOCK")
        for member in manifest["files"]:
            assert hashlib.sha256(archive.read(member["path"])).hexdigest() == member["sha256"]
    with zipfile.ZipFile(io.BytesIO(download("zip"))) as archive:
        assert archive.read("MOCK_README.txt").startswith(b"MOCK")
        assert archive.read("candidates.csv") == table
        assert archive.read("candidates.fasta") == fasta
    assert original == {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}


@pytest.mark.parametrize("row_only", [False, True])
def test_mock_order_block_precedes_construct_writing(tmp_path, monkeypatch, row_only):
    cfg = {"run": {"mock": not row_only, "mode": "screen"}}
    selected = records(1).assign(mock=row_only, final_eligible=True, exclusion_reason="", selection_rank=1)
    monkeypatch.setattr(handoff.seq_utils, "suggest_construct", lambda *a: pytest.fail("mock construct requested"))
    location = tmp_path / "05_final"
    receipt = handoff.write_synthesis_sheet(selected, cfg, location)
    assert receipt["status"] == "mock_order_blocked" and not location.exists()
    (tmp_path / "run_config.yaml").write_text(yaml.safe_dump(cfg))
    location.mkdir()
    exported = cli._final_exports(cfg, tmp_path, RunState(tmp_path), selected, selected)
    assert exported["handoff_gate"]["ok"] is False
    assert not list(location.rglob("synthesis_plate_list.*"))
    gate = json.loads((location / "handoff_gate.json").read_text())
    assert "mock_order_blocked" in {error["code"] for error in gate["errors"]}
    if not row_only:
        # Historical sheets must remain intact, but cannot be approved.
        stale = location / "synthesis_plate_list.csv"
        stale.write_text("historical,receipt\n")
        assert handoff.validate_handoff(tmp_path)["errors"][0]["code"] == "mock_order_blocked"
        assert stale.read_text() == "historical,receipt\n"


def test_static_held_table_and_unassessed_decision(tmp_path):
    cfg = {"run": {"mock": True, "mode": "screen"}, "report": {"viewer": "none", "top_n_table": 50}}
    frame = records(70)
    before = frame.copy()
    document = report.generate_report(tmp_path, cfg, {}, scored=frame, selected=frame.iloc[:0]).read_text()
    assert 'id="held-table-order"' in document and 'id="mock-practice-warning"' in document
    tables = [table for table in ReportText(document).tables if table["caption"] == "후보·모델의 기록 점수"]
    compact, expanded = tables
    assert len(compact["rows"]) == len(expanded["rows"]) == 70
    assert "dummy-070" in expanded["rows"][-1]
    assert "기준 미충족" in compact["rows"][0]
    assert "기준 미충족" not in compact["rows"][-1] and "미평가" in compact["rows"][-1]
    pd.testing.assert_frame_equal(before, frame)
