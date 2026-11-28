"""Input-bound preflight must check the monomers a comparison will actually use."""
import json

import pytest

from nanocofold import diagnostics, report
from nanocofold.colabfold_msa import promote_monomer


@pytest.mark.parametrize("predictors", [["colabfold", "boltz2"], ["boltz2", "chai1"]])
def test_reviewed_screen_requires_its_own_target_partner_and_vhhs(tmp_path, monkeypatch, predictors):
    # Isolate installation checks from input checks on a CPU test machine.
    monkeypatch.setattr(diagnostics, "_probe_gpu", lambda: {"available": True})

    def installed(cfg, engine, gpu, *, environment_only=False):
        probe = {"ok": True, "checks": []}
        if engine == "colabfold" and not environment_only:
            msa = diagnostics._colabfold_msa_check(cfg)
            probe["msa"] = msa
            probe["checks"].append(diagnostics._check("colabfold.msa", msa["ok"], True, msa["stage"], msa))
        return probe

    monkeypatch.setattr(diagnostics, "_probe_engine", installed)
    monkeypatch.setattr(report, "viewer_asset_readiness", lambda cfg: {"ok": True, "stage": "ready"})
    monkeypatch.setattr(report, "delivery_asset_readiness", lambda cfg: {"ok": True, "stage": "ready"})
    cache = tmp_path / "cache"
    fasta = tmp_path / "candidates.fa"
    fasta.write_text(">first\nACDEFT\n>second\nACDEFT\n")
    cfg = {"run": {"mode": "screen"}, "target": {"sequence": "ACDEFG", "aux_chains": ["ACDEFP"]},
           "screen": {"vhh_fasta": str(fasta), "comparison": {"enabled": True, "engines": predictors},
                      "colabfold": {"msa_source": "cache", "msa_cache_dir": str(cache)}}}

    def add(sequence):
        path = tmp_path / (sequence + ".a3m")
        path.write_text(f">query\n{sequence}\n>homolog\nACDEFA\n")
        return promote_monomer(cache, sequence, path)

    unrelated = add("ACDEFW")
    assert diagnostics.doctor(cfg, environment_only=True)["ok"]
    assert not diagnostics.doctor(cfg)["ok"]
    add("ACDEFG")
    add("ACDEFP")
    partial = diagnostics.doctor(cfg)
    assert not partial["ok"]
    check = next(c["evidence"] for c in partial["checks"] if c["name"] == "comparison.input_msa")
    assert (check["verified_sequences"], check["required_sequences"]) == (2, 3)
    assert "first" in check["blocker"] and "ACDEFT" not in json.dumps(check)
    entry = add("ACDEFT")
    assert diagnostics.doctor(cfg)["ok"]
    with open(unrelated["a3m"], "a") as alignment:
        alignment.write(">changed\nACDEFF\n")
    # Only this submission's reviewed inputs govern its readiness.
    assert diagnostics.doctor(cfg)["ok"]
    with open(entry["a3m"], "a") as alignment:
        alignment.write(">changed\nACDEFF\n")
    assert not diagnostics.doctor(cfg)["ok"]
    cfg["run"]["mock"] = True
    assert diagnostics.doctor(cfg)["ok"]
