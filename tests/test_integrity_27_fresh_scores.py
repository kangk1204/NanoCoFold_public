"""The final ledger must reflect the latest observation, not a source-stage column."""
import csv

import pandas as pd
import pytest

from nanocofold import cli, config
from nanocofold.state import RunState


def finish(root, monkeypatch, *, extra=None, metrics=None, prior=None):
    cfg = config.load_config()
    cfg["run"].update(mock=True, mode="screen")
    cfg["rank"]["weights"] = {"iptm": 1.0}
    cfg["report"].update(viewer="none", pymol_sessions=False)
    # Rows intentionally reverse in different producers; zero and False are measured.
    source = pd.DataFrame({"design_id": ["01", "1"], "sequence": ["AA", "GG"],
                           "engine": "mock", **(extra or {})})
    scores = pd.DataFrame({"design_id": ["1", "01"], "iptm": [0.875, 0.0],
                           "pass_iptm": [True, False], **(metrics or {})})
    esm = pd.DataFrame({"design_id": ["01", "1"], **(prior or {})})
    monkeypatch.setattr(cli, "_score_candidates", lambda *a, **k: scores.copy())
    monkeypatch.setattr(cli, "_run_sequence_scores", lambda *a, **k: esm.copy())
    monkeypatch.setattr(cli, "_final_exports", lambda *a, **k: {
        "synthesis": {}, "pymol_script": None, "handoff_gate": {}, "gate_blocks": False})
    result = cli._finalize(cfg, root, RunState(root), source, {}, publish_report=False)
    with (root / "03_score/scored_candidates.csv").open(encoding="utf-8-sig", newline="") as f:
        disk = {row["design_id"]: row for row in csv.DictReader(f)}
    return result["scored"].set_index("design_id"), disk


def test_new_values_are_the_values_used_for_ranking_and_export(tmp_path, monkeypatch):
    result, disk = finish(tmp_path, monkeypatch, extra={"iptm": [0.995, 0.1]})
    assert result.loc["01", "iptm"] == 0
    assert float(disk["01"]["iptm"]) == 0 and float(disk["1"]["iptm"]) == 0.875
    assert result.loc["1", "composite_score"] > result.loc["01", "composite_score"]
    assert float(disk["01"]["input_iptm"]) == 0.995


def test_new_false_gate_overrules_an_old_true_gate(tmp_path, monkeypatch):
    result, disk = finish(tmp_path, monkeypatch, extra={"pass_iptm": [True, False]})
    assert not bool(result.loc["01", "pass_iptm"])
    assert disk["01"]["pass_iptm"] == "False"


@pytest.mark.parametrize("column,original,observation", [
    ("source", ["random", "library"], ["engine-A", "engine-B"]),
    ("label", ["007", "NA"], ["1", "01"]),
])
def test_original_metadata_and_observation_provenance_are_distinct(
        tmp_path, monkeypatch, column, original, observation):
    result, disk = finish(tmp_path, monkeypatch, extra={column: original},
                          metrics={column: observation})
    for i, identifier in enumerate(["01", "1"]):
        assert result.loc[identifier, column] == disk[identifier][column] == original[i]
        assert disk[identifier][column + "_score"] == observation[1 - i]
    assert disk["01"]["iptm"] == "0.0"


def test_ambiguous_metadata_alias_stops_publication(tmp_path, monkeypatch):
    with pytest.raises(ValueError):
        finish(tmp_path, monkeypatch, extra={"source": "old", "source_score": "stale"},
               metrics={"source": "fresh"})


def test_new_missing_metric_must_not_be_filled_by_old_value(tmp_path, monkeypatch):
    result, disk = finish(tmp_path, monkeypatch, extra={"iptm": [0.995, 0.1]},
                          metrics={"iptm": [0.875, None]})
    assert pd.isna(result.loc["01", "iptm"])
    assert disk["01"]["iptm"] == ""


def test_existing_suffix_does_not_forge_a_failure(tmp_path, monkeypatch):
    result, disk = finish(tmp_path, monkeypatch, extra={"error_score": ["old", "old"]})
    assert result.final_evaluated.all()
    assert all(x["final_evaluated"] == "True" for x in disk.values())


def test_incoming_sequence_measurement_retains_canonical_column(tmp_path, monkeypatch):
    result, disk = finish(tmp_path, monkeypatch, extra={"esm_mean_logprob": [-14., -20.]},
                          prior={"esm_mean_logprob": [-3., -1.]})
    assert result.loc["01", "esm_score"] == -1.
    assert float(disk["1"]["esm_mean_logprob"]) == -1.


def test_input_provenance_cannot_be_overwritten(tmp_path, monkeypatch):
    with pytest.raises(ValueError):
        finish(tmp_path, monkeypatch, extra={"iptm": [0.8, 0.1], "input_iptm": [0.4, 0.5]})
    assert not (tmp_path / "03_score/scored_candidates.csv").exists()


def test_no_conflicting_columns_control(tmp_path, monkeypatch):
    result, disk = finish(tmp_path, monkeypatch)
    assert result.loc["01", "iptm"] == 0
    assert float(disk["1"]["iptm"]) == 0.875


def test_missing_gate_in_all_new_rows_does_not_reuse_old_pass(tmp_path, monkeypatch):
    result, disk = finish(tmp_path, monkeypatch, extra={"pass_clash": [True, True]})
    assert result.pass_clash.isna().all()
    assert disk["01"]["pass_clash"] == ""
    assert disk["01"]["input_pass_clash"] == "True"


def test_old_chain_alias_does_not_relabel_new_observation(tmp_path, monkeypatch):
    result, _ = finish(tmp_path, monkeypatch, extra={"binder_chain": ["B", "B"],
                                                "binder_chain_score": ["Z", "Z"]})
    assert result.loc["01", "binder_chain"] == "B"


@pytest.mark.parametrize("field", ["pass_hotspot", "n_clashes", "interface_pae", "hotspot_contact_frac"])
def test_absent_final_observations_cannot_inherit_input_scores(tmp_path, monkeypatch, field):
    result, disk = finish(tmp_path, monkeypatch, extra={field: [1, 0]})
    assert result[field].isna().all()
    assert disk["01"]["input_" + field] == "1"
