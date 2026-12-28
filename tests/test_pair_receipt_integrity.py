"""Fault injection with nonphysical tables, no scoring subprocess."""
import json
from types import SimpleNamespace
import numpy as np
import pytest
from test_paired_report import _toy_runs
from scripts.paired_report import analyze


@pytest.fixture
def example(tmp_path, monkeypatch):
    src = tmp_path / "source"
    _toy_runs(src)
    metadata = json.loads((src/"meta.json").read_text())
    for key in ("d", "scorer", "meta", "names"):
        monkeypatch.setattr(analyze, key, None, raising=False)
    analyze.setup(src, None, metadata)
    monkeypatch.setattr(analyze, "score_pair", lambda *args: (.1, .7))
    root = src/"results"/"7"/"example_0_WT"
    return src, root, next(root.rglob("*.cif"))


@pytest.mark.parametrize("args", [
    ["--seed", "7", "--seed", "9"], ["--seed", "7", "--seed=9"], ["--seed", 7.9]
])
def test_ambiguous_seed_is_not_a_valid_receipt(example, args):
    source, root, _ = example
    (root/"command.json").write_text(json.dumps(args + ["--sampling_steps", "1"]))
    with pytest.raises(ValueError):
        analyze.model_paths(source, analyze.meta, [7])


def test_duplicate_confidence_field(example):
    _, _, file = example
    file.with_name("confidence_"+file.stem+".json").write_text(
        '{"pair_chains_iptm":{"0":{"1":0.2},"1":{"0":0.1,"0":0.8}}}')
    with pytest.raises(ValueError):
        analyze.analyze(file)


@pytest.mark.parametrize("field", ["pae", "plddt"])
def test_mask_is_not_a_numeric_observation(example, field):
    _, _, file = example
    path = file.with_name(field+"_"+file.stem+".npz")
    with np.load(path) as archive:
        mask = archive[field].astype(bool)
    np.savez(path, **{field: mask})
    with pytest.raises(ValueError):
        analyze.analyze(file)


def test_source_change_during_read(example, monkeypatch):
    _, _, file = example
    def replace(*args):
        file.write_bytes(file.read_bytes() + b"\n# updated\n")
        return .1, .7
    monkeypatch.setattr(analyze, "score_pair", replace)
    with pytest.raises(ValueError):
        analyze.analyze(file)


def test_numeric_zero_and_distinct_axes(example):
    _, _, file = example
    metrics = analyze.analyze(file)["metrics"]
    assert (metrics["iptm"], metrics["rev"], metrics["count"]) == (.3, .2, 0)


@pytest.mark.parametrize("token", ["nan", "inf", "-0.1", "1.2"])
def test_invalid_external_score(tmp_path, monkeypatch, token):
    f = tmp_path/"demo.cif"
    f.touch()
    def write(*args, cwd, **kwargs):
        (cwd/"m_10_15.txt").write_text(f"A B 10 15 max {token} 0 0 0 0 0 0.75\n")
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(analyze.subprocess, 'run', write)
    with pytest.raises(ValueError):
        analyze.score_pair(None, f, {})
