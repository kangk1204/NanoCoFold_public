"""Regression tests for the 2026-12-12 scientific-integrity review."""
from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from nanocofold import mock, report
from nanocofold.design_rfantibody import _parse_rf2_scorefile, rf2_chain_roles
from nanocofold.handoff import write_pymol_session_script
from nanocofold.handoff_validation import validate_handoff
from nanocofold.utils import pdb_io, shell


def _target(tmp_path: Path, sequence: str = "ACDEFGHIK") -> Path:
    return mock.make_mock_target_only(sequence, tmp_path / "target.pdb")


def test_rf2_chain_roles_rejects_target_only_extraction(tmp_path):
    structure = mock.build_complex_structure("ACDE", "FGHI", [])
    target = structure[0]["A"].copy()
    target.id = "T"
    structure[0].detach_child("A")
    structure[0].detach_child("B")
    structure[0].add(target)
    with pytest.raises(ValueError, match="binder chain 'H'"):
        rf2_chain_roles(structure, "ACDE")


def test_rf2_chain_roles_accepts_distinct_h_and_t(tmp_path):
    structure = mock.build_complex_structure("ACDE", "FGHI", [])
    structure[0]["A"].id = "T"
    structure[0]["B"].id = "H"
    assert rf2_chain_roles(structure, "ACDE") == ("T", "H")


def test_mse_is_not_silently_mapped_to_met(tmp_path):
    path = _target(tmp_path)
    structure = pdb_io.load_structure(path)
    next(pdb_io.iter_residues(pdb_io.get_chain(structure, "A"))).resname = "MSE"
    pdb_io.save_structure(structure, path, drop_hetatm=False)
    with pytest.raises(ValueError, match="변형 단백질 잔기"):
        pdb_io.validate_polymer_residues(pdb_io.get_chain(pdb_io.load_structure(path), "A"))


def test_env_executable_does_not_escape_configured_env(tmp_path):
    with pytest.raises(shell.ToolError, match="지정된 환경"):
        shell.env_executable(tmp_path / "missing-env", "python3")


def test_rf2_pred_lddt_is_scaled_to_plddt_units(tmp_path):
    score = tmp_path / "pred.sc"
    score.write_text(
        "tag\tpred_lddt\tinteraction_pae\ttarget_aligned_antibody_rmsd\n"
        "design1\t0.83\t4.2\t1.1\n"
    )
    frame = _parse_rf2_scorefile(score)
    assert frame.iloc[0]["rf2_plddt"] == pytest.approx(83.0)
    assert frame.iloc[0]["rf2_plddt_scale"] == "0-100"
    assert frame.iloc[0]["rf2_plddt_source_scale"] == "0-1"


def test_report_viewer_rejects_path_outside_run(tmp_path):
    run = tmp_path / "run"
    run.mkdir()
    (run / "03_score").mkdir()
    secret = tmp_path / "secret.txt"
    secret.write_text("TOP_SECRET")
    frame = pd.DataFrame([{"design_id": "x", "cif_path": "../secret.txt"}])
    assert report._viewer_structures(frame, None, 5, run_dir=run) == []


def test_report_viewer_rejects_symlink_outside_run(tmp_path):
    run = tmp_path / "run"
    run.mkdir()
    outside = tmp_path / "outside.pdb"
    outside.write_text("ATOM\n")
    link = run / "model.pdb"
    link.symlink_to(outside)
    frame = pd.DataFrame([{"design_id": "x", "cif_path": "model.pdb"}])
    assert report._viewer_structures(frame, None, 5, run_dir=run) == []


def test_handoff_rejects_symlinked_run_config(tmp_path):
    run = tmp_path / "run"
    run.mkdir()
    outside = tmp_path / "outside.yaml"
    outside.write_text("run:\n  mode: design\n")
    (run / "run_config.yaml").symlink_to(outside)
    result = validate_handoff(run)
    assert any(error["code"] == "unsafe_artifact_path" for error in result["errors"])


def test_pymol_rejects_chain_identifier_injection(tmp_path):
    with pytest.raises(ValueError, match="single alphanumeric"):
        write_pymol_session_script(
            [("candidate", str(tmp_path / "model.pdb"), "B\npython\nprint('x')\npython end")],
            tmp_path / "session.pml",
        )


def test_wizard_export_seals_design_hotspot_mode(tmp_path):
    import yaml
    from nanocofold.wizard import WizardSession

    source = _target(tmp_path)
    session = WizardSession(tmp_path / "wizard")
    try:
        loaded = session.load({"filename": source.name, "content": source.read_text()})
        analyzed = session.analyze({"input_id": loaded["input_id"], "target": "A", "context": []})
        exported = session.export({
            "selection_id": analyzed["selection_id"], "acknowledge": True,
            "hotspot_mode": "specified", "hotspots": [1],
        })
        cfg = yaml.safe_load((Path(exported["export_dir"]) / "config.yaml").read_text())
        assert cfg["design"]["hotspot_mode"] == "specified"
    finally:
        session.close()


def test_colabfold_block_layout_multimer_is_accepted(tmp_path):
    from nanocofold import colabfold_msa as msa

    path = tmp_path / "cf_block.a3m"
    path.write_text(
        "#4,4\t1,1\n"
        ">101\nACDE----\n>h1\nACDF----\n"
        ">102\n----MNPQ\n>h2\n----MNPK\n"
    )
    descriptor = msa.read_multimer(path, {"A": "ACDE", "B": "MNPQ"})
    assert descriptor.sequences == ("ACDE", "MNPQ")
    assert [alignment.homolog_count for alignment in descriptor.alignments] == [1, 1]


def test_handoff_synthesis_preserves_valid_na_like_ids(tmp_path):
    from nanocofold.handoff_validation import _load_synthesis

    path = tmp_path / "synthesis_plate_list.csv"
    path.write_text("design_id,final_eligible\nNA,True\n", encoding="utf-8")
    frame = _load_synthesis(path, [])
    assert frame is not None
    assert str(frame.iloc[0]["design_id"]) == "NA"
