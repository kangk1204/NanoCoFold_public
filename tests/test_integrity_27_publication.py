"""A failed publication cannot partially overwrite a prior receipt."""
import errno
import os
from pathlib import Path

import pandas as pd
import pytest

from nanocofold import cli
from nanocofold.state import RunState


def test_tier_receipt_keeps_previous_bytes_on_disk_failure(tmp_path, monkeypatch):
    policy = tmp_path/"03_score/tier2_selection_policy.json"
    policy.parent.mkdir()
    original = b'{"selected_ids":["previous"]}\n'
    policy.write_bytes(original)
    state = RunState(tmp_path)
    before = Path.write_text
    replace = os.replace

    def interrupted_write(path, text, *args, **kwargs):
        if path == policy:
            before(path, text[:5], *args, **kwargs)
            raise OSError(errno.ENOSPC, "short write")
        return before(path, text, *args, **kwargs)

    def interrupted_commit(src, dst, *args, **kwargs):
        if Path(dst) == policy:
            raise OSError(errno.ENOSPC, "failed commit")
        return replace(src, dst, *args, **kwargs)

    monkeypatch.setattr(Path,"write_text", interrupted_write)
    monkeypatch.setattr(os,"replace",interrupted_commit)
    monkeypatch.setattr(cli.screen,"predict_complexes",lambda *a, **k: pytest.fail("launched after failed write"))
    with pytest.raises(OSError) as failure:
        cli._tier2_and_finalize({}, tmp_path, state, pd.DataFrame({"design_id":["now"]}), {}, None,
                                "design_id", "sequence")
    assert failure.value.errno == errno.ENOSPC
    assert policy.read_bytes() == original
    assert list(policy.parent.iterdir()) == [policy]


@pytest.mark.parametrize("bad", [float("inf"), True, float("-inf")])
def test_non_finite_or_non_real_preliminary_values_never_outrank_observations(bad):
    ids = pd.DataFrame({"design_id": ["no-data", "zero", "measured"]})
    stage = ids.assign(pdockq=pd.Series([bad, 0., 0.2], dtype=object))
    order, _ = cli._tier2_selection({}, ids, stage, "design_id")
    assert order == ["measured", "zero", "no-data"]


def test_preliminary_numbers_are_numeric_not_lexical():
    ids = pd.DataFrame({"design_id": ["half", "quarter"]})
    stage = ids.assign(pdockq=["0.5", "2.5e-1"])
    order, _ = cli._tier2_selection({}, ids, stage, "design_id")
    assert order == ["half", "quarter"]


def test_preliminary_receipt_cannot_introduce_new_sample(tmp_path, monkeypatch):
    inputs = pd.DataFrame({"design_id": ["one", "two"]})
    monkeypatch.setattr(cli, "_score_candidates", lambda *a, **k: pd.DataFrame(
        {"design_id": ["one", "third"], "iptm": [0., 0.5]}))
    with pytest.raises(ValueError, match="ID"):
        cli._select_boltz_candidates({}, inputs, inputs, {}, "design_id", 1)
