"""A measured constant and a missing measurement have different meanings."""
import warnings

import pandas as pd
import pytest

from nanocofold.config import load_config
from nanocofold.rank_select import rank_candidates, ranking_policy, ranking_warnings, select_final


@pytest.mark.parametrize("weights", [
    {"esm_score": 1.0}, {"esm_score": 1.0, "iptm": 0.0},
    {"quantity_absent": -2.0}, {"iptm": 0.0}, {},
])
def test_no_active_weight_cannot_create_id_based_selection(weights):
    cfg = load_config()
    cfg["rank"]["weights"] = weights
    rows = pd.DataFrame({
        "design_id": ["c", "b", "a", "failed"], "cluster_id": [1, 2, 3, 4],
        "n_contacts": [3]*4, "final_eligible": [True]*4, "iptm": [.2, .4, .5, .8],
        "esm_score": [None, float("nan"), float("inf"), .7],
        "error": [None, None, None, "failed"],
    })
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        ranked = rank_candidates(rows, cfg)
        selected = select_final(ranked, cfg, pre_ranked=True, allow_fallback=True)
    assert ranked["composite_score"].isna().all() and ranked["rank"].isna().all()
    assert ranked["ranking_status"].eq("held").all() and selected.empty
    reasons = ranked.set_index("design_id")["ranking_unavailable_reason"]
    assert reasons.loc["failed"] == "prediction_failed"
    assert reasons.drop("failed").eq("weighted_metrics_unavailable").all()
    assert ranking_policy(cfg, ranked)["cohort_counts"]["normalization_observations"] == 0
    assert any("가중치" in msg and "보류" in msg for msg in ranking_warnings(ranked, cfg))


@pytest.mark.parametrize("size", [1, 3])
def test_measured_constant_still_has_recorded_tie_order(size):
    cfg = load_config()
    cfg["rank"]["weights"] = {"iptm": 1.0}
    rows = pd.DataFrame({"design_id": list("cba")[:size], "cluster_id": range(size),
                         "n_contacts": [1]*size, "iptm": [.5]*size, "final_eligible": [True]*size})
    ranked = rank_candidates(rows, cfg)
    assert ranked["composite_score"].eq(0.).all()
    assert ranked["design_id"].tolist() == sorted(rows["design_id"])
    assert ranked["rank"].tolist() == list(range(1, size+1))
