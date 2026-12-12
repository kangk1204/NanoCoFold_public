"""Regression coverage for accepted and rejected native RF2, BoltzGen and ColabFold inputs."""
import json
from pathlib import Path

import pandas as pd
import pytest

from nanocofold import colabfold_msa, design_boltzgen, design_rfantibody, mock
from nanocofold.utils import shell


def test_rf2_percent_is_independent_of_other_rows(tmp_path):
    score = tmp_path / "native.sc"
    for other in ("", "second\t83.0\n"):
        score.write_text("tag\trf2_plddt\nfirst\t0.83\n" + other)
        row = design_rfantibody._parse_rf2_scorefile(score).iloc[0]
        assert row.rf2_plddt == pytest.approx(0.83)
        assert row.rf2_plddt_source_scale == "0-100"


def test_rf2_declared_units_survive_normalization(tmp_path):
    score = tmp_path / "units.sc"
    score.write_text("tag\trf2_plddt\trf2_plddt_scale\trf2_plddt_source_scale\n"
                     "fractional\t0.83\t0-1\t0-1\n"
                     "already_converted\t83.0\t0-100\t0-1\n")
    frame = design_rfantibody._parse_rf2_scorefile(score)
    assert list(frame.rf2_plddt) == pytest.approx([83.0, 83.0])
    assert list(frame.rf2_plddt_source_scale) == ["0-1", "0-100"]


def test_rf2_unknown_units_preserve_only_the_native_value(tmp_path):
    score = tmp_path / "legacy.sc"
    score.write_text("tag\tlegacy_lddt\nfirst\t0.83\n")
    row = design_rfantibody._parse_rf2_scorefile(score).iloc[0]
    assert pd.isna(row.rf2_plddt)
    assert json.loads(row.rf2_native_metrics)["legacy_lddt"] == 0.83


def test_rf2_rejects_invalid_declared_fraction(tmp_path):
    score = tmp_path / "invalid.sc"
    score.write_text("tag\tpred_lddt\nfirst\t1.5\n")
    with pytest.raises(ValueError, match="0-1"):
        design_rfantibody._parse_rf2_scorefile(score)


def test_mock_rf2_reports_percent_units(tmp_path):
    frame, _ = design_rfantibody._mock_design(
        {"design": {"num_designs": 1}}, tmp_path, {"sequence": "ACDE", "hotspot_labels": []}, None)
    assert frame.iloc[0].rf2_plddt == 55.0
    assert frame.iloc[0].rf2_plddt_scale == "0-100"


@pytest.mark.parametrize("mocked,dry_run", [(True, False), (True, True), (False, True)])
def test_rf2_seed_receipt_matches_the_planned_command(tmp_path, monkeypatch, mocked, dry_run):
    target = mock.make_mock_target_only("ACDE", tmp_path / "target.pdb")
    cfg = {"run": {"seed": 97}, "design": {"num_designs": 1, "deterministic": True}}
    commands = {}

    def capture_command(env, argv, **options):
        assert options["dry_run"]
        commands[Path(argv[0]).name] = argv
        return shell.RunResult(argv, 0, options.get("log_path"), 0.0)

    monkeypatch.setattr(shell, "run_in_env", capture_command)
    target_info = {"structure": target, "sequence": "ACDE", "hotspot_labels": []}
    info = design_rfantibody.run_design(cfg, tmp_path / "run", target_info, mock=mocked, dry_run=dry_run)["info"]
    record = info["stage_randomness_control"]
    assert info["requested_run_seed"] == 97
    if mocked:
        assert commands == {}
        assert info["seed_control"] == "not_executed_mock"
        assert all(stage["explicit_seed_argument"] is False for stage in record.values())
        assert all(not stage.get("deterministic_toggle") for stage in record.values())
        assert "seed" not in record["rf2"]
    else:
        assert commands["rf2"][commands["rf2"].index("-s") + 1] == "97"
        assert record["rf2"] == {"explicit_seed_argument": True, "seed": 97}


@pytest.mark.parametrize("output_target,accepted", [("DEFG", True), ("HIKL", False)])
def test_single_rf2_compares_output_to_the_actual_cropped_input(tmp_path, monkeypatch, output_target, accepted):
    target = mock.make_mock_target_only("DEFG", tmp_path / "cropped.pdb")
    framework = mock.make_mock_target_only("RSTV", tmp_path / "framework.pdb")
    cfg = {"run": {"seed": 42}, "design": {"num_designs": 1, "framework": str(framework)}}
    monkeypatch.setattr(shell, "env_executable", lambda env, name, **opts: Path(name))

    def fake_external_tool(env, argv, **opts):
        name = Path(argv[0]).name
        if name == "rf2":
            assert argv[argv.index("-s") + 1] == "42"
        if name == "qvscorefile":
            Path(argv[1]).with_suffix(".sc").write_text("tag\tpred_lddt\nfirst\t0.8\n")
        elif name == "qvextractspecific":
            model = mock.build_complex_structure(output_target, "RSTV", [])
            model[0]["A"].id = "T"
            model[0]["B"].id = "H"
            mock.write_pdb(model, Path(argv[argv.index("-o") + 1]) / "first.pdb")
        else:
            flag = "--output-quiver" if "--output-quiver" in argv else "-q"
            Path(argv[argv.index(flag) + 1]).write_text("test quiver\n")
        return shell.RunResult(argv, 0, opts.get("log_path"), 0.0)

    monkeypatch.setattr(shell, "run_in_env", fake_external_tool)
    info = {"structure": target, "sequence": "ACDEFGHIK", "chain_id": "A", "hotspot_labels": []}
    if accepted:
        result = design_rfantibody.run_design(cfg, tmp_path / "run", info)
        assert result["info"]["stage_randomness_control"]["rf2"] == {"explicit_seed_argument": True, "seed": 42}
        row = result["candidates"].iloc[0]
        assert row.sequence == "RSTV"
    else:
        with pytest.raises(shell.ToolError, match="target"):
            design_rfantibody.run_design(cfg, tmp_path / "run", info)
        saved = pd.read_csv(tmp_path / "run/02_design/all_generated_candidates.csv").iloc[0]
        assert pd.isna(saved.cif_path) and pd.isna(saved.pred_dir)


@pytest.mark.parametrize("explicit_ids", [False, True])
def test_boltzgen_uses_full_partner_even_when_primary_is_intact(tmp_path, explicit_ids):
    primary, partner = "ADEFGHIKL", "MNPQRSTVWYAGST"
    model = mock.build_complex_structure(primary, partner, [])
    raw = mock.write_pdb(model, tmp_path / "full.pdb")
    for residue in list(model[0]["B"])[9:]:
        model[0]["B"].detach_child(residue.id)
    cropped = mock.write_pdb(model, tmp_path / "crop.pdb")
    scaffold = mock.make_mock_target_only("AGSTNQ", tmp_path / "scaffold.pdb")
    cfg = {"design": {"framework": str(scaffold), "boltzgen": {
        "cdr_regions": {"CDR1": [1, 1], "CDR2": [3, 3], "CDR3": [5, 5]}}}}
    target = {"structure": cropped, "raw_structure": raw, "chain_id": "A", "sequence": primary,
              "aux_chains": [{"name": "partner", "sequence": partner}]}
    if explicit_ids:
        target["aux_chain_ids"] = ["B"]
    contract = design_boltzgen.prepare_specification(cfg, tmp_path / "valid", target)
    assert contract["target_sequences"] == {"T": primary, "A": partner}
    target["aux_chains"][0]["sequence"] = partner[::-1]
    with pytest.raises(ValueError, match="partner"):
        design_boltzgen.prepare_specification(cfg, tmp_path / "invalid", target)


@pytest.mark.parametrize("repeat_query", [False, True])
def test_colabfold_homodimer_preserves_the_first_query_and_homolog(tmp_path, repeat_query):
    path = tmp_path / "homodimer.a3m"
    content = "#4\t2\n>101\nACDE\n" + (">query_1\nACDE\n" if repeat_query else "")
    path.write_text(content + ">first_homolog\nACDF\n")
    descriptor = colabfold_msa.read_multimer(path, {"A": "ACDE", "B": "ACDE"})
    assert descriptor.cardinality == (2,)
    assert descriptor.alignments[0].rows[-1][1] == "ACDF"
    assert descriptor.alignments[0].homolog_count == 1


def test_colabfold_homodimer_still_rejects_a_stale_query(tmp_path):
    path = tmp_path / "stale.a3m"
    path.write_text("#4\t2\n>101\nPCDE\n>first_homolog\nACDF\n")
    with pytest.raises(ValueError, match="stale/nonquery"):
        colabfold_msa.read_multimer(path, {"A": "ACDE", "B": "ACDE"})


def test_colabfold_reports_a_stale_full_query_before_the_unpaired_blocks(tmp_path):
    path = tmp_path / "stale-full.a3m"
    path.write_text("#3,3\t1,1\n>query\nACDYKK\n>A\nACD---\n>a1\nACE---\n>B\n---YAK\n>b1\n---YIK\n")
    with pytest.raises(ValueError, match="first query"):
        colabfold_msa.read_multimer(path, {"A": "ACD", "B": "YAK"})
