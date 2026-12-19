"""Shared CLI guidance and exact reuse. Dummy records only, no engines."""
import hashlib
import json

import pytest

from nanocofold import cli, config
from test_review128_republication import run_config


def test_serve_help_only_recommends_supported_access(capsys):
    parser = cli.build_parser()
    with pytest.raises(SystemExit) as stop:
        parser.parse_args(["serve", "--help"])
    assert stop.value.code == 0
    help_text = " ".join(capsys.readouterr().out.split())
    assert "lab-serve" not in help_text
    assert "SSH" in help_text
    with pytest.raises(SystemExit) as refused:
        parser.parse_args(["serve", "--host", "0.0.0.0"])
    assert refused.value.code == 2


@pytest.mark.parametrize("field,maximum", [
    ("ipsae", 1), ("ipsae_gray", 1), ("iptm", 1),
    ("hotspot_contact_frac", 1), ("plddt_interface", 100),
])
def test_score_errors_show_actual_inclusive_range(field, maximum):
    key = "score.thresholds." + field
    for bad in (-1, maximum + 1):
        with pytest.raises(ValueError) as error:
            config.load_config(overrides=[f"{key}={bad}"])
        assert key in str(error.value) and f"0–{maximum}" in str(error.value)
    for valid in (0, maximum):
        cfg = config.load_config(overrides=["score.thresholds.ipsae=1", "score.thresholds.ipsae_gray=0",
                                            f"{key}={valid}"])
        assert cfg["score"]["thresholds"][field] == valid


def test_design_reuses_across_both_cli_entry_points_and_honors_force(tmp_path, capsys):
    _, source = run_config(tmp_path, "design")
    root = tmp_path / "workspace"
    args = ["--config", str(source), "--mock", "--reuse-workspace", str(root)]

    def invoke(name, command, *extra):
        out = root / "runs" / name
        assert cli.main([*command, *args, "--run-dir", str(out), *extra]) == 0
        return out, capsys.readouterr().out

    direct, standard = ["design"], ["run", "--mode", "design"]
    original, _ = invoke("first", direct)
    report = original / "report_delivery.zip"
    digest = hashlib.sha256(report.read_bytes()).digest()
    for name, command in (("second", standard), ("third", direct)):
        out, stdout = invoke(name, command)
        assert not out.exists()
        response = json.loads(stdout)
        assert response["reused"] is True and response["result_id"] == original.name
        assert response["new_compute_seconds"] == 0
    fresh, _ = invoke("fourth", direct, "--force-rerun")
    assert (fresh / "report_delivery.zip").is_file()
    assert hashlib.sha256(report.read_bytes()).digest() == digest
