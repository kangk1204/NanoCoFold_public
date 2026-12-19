"""Offline input and batch integrity. Workers and model execution stay disabled."""
import hashlib
import json
from pathlib import Path

import pytest

from nanocofold.platform.batches import BatchManager
from nanocofold.platform.inputs import InputManager
from nanocofold.platform.jobs import JobManager
from nanocofold.platform.paths import sha256


@pytest.fixture
def managers(tmp_path):
    inputs, jobs = InputManager(tmp_path), JobManager(tmp_path)
    try:
        yield inputs, BatchManager(inputs, jobs)
    finally:
        jobs.close()
        inputs.close()


def test_fasta_source_and_new_numbering_have_separate_receipts(managers):
    inputs, _ = managers
    raw = ">record description\r\nacdefghikl\r\n"
    review = inputs.fasta({"mode": "design", "content": raw, "target_region": {"start": 2, "end": 7},
                           "config": {"target": {"hotspots": ["A:seq3"]},
                                      "input_review": {"reference_path": "obsolete.fasta"}}})
    folder = Path(review["config_path"]).parent
    source = review["review"]["source"]
    assert source["submitted_text_sha256"] == hashlib.sha256(raw.encode()).hexdigest()
    assert sha256(folder / source["file"]) == source["sha256"]
    assert (folder / source["file"]).read_text() == ">record\nACDEFGHIKL\n"
    assert (folder / "target.fasta").read_text() == ">A\nCDEFGH\n"
    assert review["config"]["target"]["hotspots"] == ["A:seq2"]
    assert Path(review["config"]["input_review"]["reference_path"]).parent == folder
    inputs.reviewed(review["id"])
    (folder / source["file"]).write_text("changed")
    with pytest.raises(ValueError, match="다시 검토"):
        inputs.reviewed(review["id"])


def manifest(mode):
    if mode == "complex":
        return {"version": 1, "mode": mode, "entries": [{
            "id": "pair", "proteins": [{"sequence": "ACDEFG"}, {"sequence": "KLMNPQ"}],
            "settings": {"comparison_engines": ["boltz2"], "msa_source": "public_api",
                         "allow_public_msa_server": True, "seeds": [71]}}]}
    return {"version": 1, "mode": mode, "targets_fasta": ">item\nACDEFG",
            "config": {"structure": {"allow_public_msa_server": True}}}


@pytest.mark.parametrize("mode", ["design", "complex"])
def test_consent_checked_before_writes_and_on_old_batch_submit(managers, mode):
    inputs, batches = managers
    payload = manifest(mode)
    with pytest.raises(ValueError, match="api_consent"):
        batches.review({**payload, "api_consent": False})
    assert not inputs.list()
    batch = batches.review({**payload, "api_consent": True})
    row = batch["rows"][0]
    assert "error" not in row
    if mode == "complex":
        assert inputs.reviewed(row["input_id"])["config"]["run"]["seed"] == 71
    # Model an earlier review written without a top-level grant.
    from nanocofold.platform.batches import digest
    path = Path(batch["manifest_path"])
    path.write_text(json.dumps(payload))
    batch["manifest_file_sha256"] = sha256(path)
    batch["manifest_sha256"] = digest(payload)
    batches._save(batch)
    with pytest.raises(ValueError, match="api_consent"):
        batches.submit(batch["id"], {"review_sha256": batch["review_sha256"]})
    assert batches.jobs.store.count() == 0


def test_batch_revalidates_all_receipt_files(managers):
    inputs, batches = managers
    batch = batches.review({"version":1, "mode":"design", "targets_fasta":">item\nACDEFG"})
    item = inputs.get(batch["rows"][0]["input_id"])
    (Path(item["config_path"]).parent / "source.fasta").write_text("changed")
    with pytest.raises(ValueError, match="다시 검토"):
        batches.submit(batch["id"], {"review_sha256": batch["review_sha256"]})
    assert batches.jobs.store.count() == 0


def test_complex_explicit_settings_replace_stale_engine_and_keep_mapping(managers):
    inputs, _ = managers
    payload = manifest("complex")["entries"][0]
    payload["settings"].update(msa_source="cache", allow_public_msa_server=False)
    payload["config"] = {"complex": {"engine": "chai1", "anchor_chain": "B", "interest_positions": [2]}}
    result = inputs.complex(payload)
    effective = result["config"]["complex"]
    assert "engine" not in effective and effective["comparison_engines"] == ["boltz2"]
    assert effective["anchor_chain"] == "B" and effective["interest_positions"] == [2]
