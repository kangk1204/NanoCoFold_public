"""Shared, lossless metadata contract for saved model rows and structures.

Builders do not score, infer native provenance, or turn missing fields into
successful evaluations. Mode-specific producers provide their recorded facts.
Coordinate text, PAE arrays, extension fields and scientific values are kept.
"""
from collections.abc import Mapping
from typing import Any, TypedDict


class ModelObservationRecord(TypedDict, total=False):
    observation_schema_version: int
    mode: str
    candidate_id: str
    engine: str | None
    evaluated: bool | None
    error: str | None
    iptm_scope: str | None
    ipsae_scope: str | None
    coordinate_source: dict | None


class StructurePayload(TypedDict, total=False):
    structure_schema_version: int
    mode: str
    candidate_id: str
    content: str
    format: str
    raw_content: str | None
    raw_format: str | None
    coordinate_source: dict
    iptm_scope: str | None
    ipsae_scope: str | None
    evaluated: bool | None
    error: str | None


_OBSERVATION_FIELDS = ("engine", "evaluated", "error", "iptm_scope", "ipsae_scope")


def model_observation_record(record: Mapping[str, Any], *, mode: str) -> dict:
    """Add common declarations without changing a producer's recorded values."""
    if not isinstance(record, Mapping):
        raise TypeError("Model observation record must be a mapping")
    result = dict(record)
    result.setdefault("observation_schema_version", 1)
    result.setdefault("mode", mode)
    for name in _OBSERVATION_FIELDS:
        result.setdefault(name, None)
    result.setdefault("coordinate_source", None)
    return result


def structure_payload(payload: Mapping[str, Any], *, observation=None, mode: str) -> dict:
    """Share row scope/status while preserving coordinates and native receipts.

    Large immutable coordinate/PAE values are not copied or recomputed. Only
    the returned top-level mapping is extended; input mappings are untouched.
    A structure file on its own is not proof of successful prediction/scoring.
    """
    if not isinstance(payload, Mapping):
        raise TypeError("Structure payload must be a mapping")
    result = dict(payload)
    observation = model_observation_record(observation or {}, mode=mode)
    result.setdefault("structure_schema_version", 1)
    result.setdefault("mode", mode)
    for name in _OBSERVATION_FIELDS:
        if result.get(name) is None and observation[name] is not None:
            result[name] = observation[name]
        else:
            result.setdefault(name, None)
    result.setdefault("raw_content", None)
    result.setdefault("raw_format", None)
    result.setdefault("coordinate_source", {
        "schema_version": 2, "raw_preserved": False, "raw_path": None,
        "raw_sha256": None, "display_relation": "unverified_legacy",
        "verification": {"status": "unavailable", "reason": "native_origin_not_recorded"},
    })
    return result


def selection_matches(record, selection):
    """Compare saved identities without requiring metadata absent in old selections."""
    if not selection or recorded_failure(record) or recorded_failure(selection):
        return False
    for row in (record, selection):
        if row.get("model_record") is False:
            return False
        if "final_evaluated" in row and row["final_evaluated"] is not True:
            return False
    for field in ("sequence", "ranking_scope", "source_sequence_id"):
        left, right = record.get(field), selection.get(field)
        if left and right and left != right:
            return False
    if "composite_score" in record and "composite_score" in selection:
        import math
        left, right = record["composite_score"], selection["composite_score"]
        if left is not None or right is not None:
            if any(type(v) not in (int, float) or not math.isfinite(v) for v in (left, right)):
                return False
            if left != right:
                return False
    left = record.get("predictor_engine") or record.get("engine")
    right = selection.get("predictor_engine") or selection.get("engine")
    return not left or not right or left == right


def saved_rank(selection):
    """No rank is allowed in older ID-only files. Never round a fractional rank."""
    value = selection.get("selection_rank")
    if type(value) is int:
        return value if value > 0 else None
    if type(value) is float and value.is_integer() and 0 < value < 2**53:
        return int(value)
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 18:
        return int(value) or None
    return None


def rank_scope(record, selection):
    for row in (record, selection):
        engine = row.get("predictor_engine") or row.get("engine") or row.get("ranking_scope")
        if isinstance(engine, str) and engine:
            return engine
    return ""


# A genuinely blank legacy field carries no explicit failure. Text such as
# "NA" is an actual status token, never an instruction to select the model.
PREDICTION_SUCCESS = frozenset({"", "complete", "completed", "success", "ok"})
FAILED_STATES = frozenset({"failed", "error", "interrupted", "canceled", "cancelled"})


def prediction_incomplete(row):
    """Distinguish a failed prediction from a downstream scoring error."""
    status = row.get("prediction_status")
    return bool(row.get("prediction_error") or
                str(row.get("status", "")).strip().lower() in FAILED_STATES or
                (status is not None and str(status).strip().lower() not in PREDICTION_SUCCESS))


def recorded_failure(row):
    return bool(row.get("error") or prediction_incomplete(row))


def check_model_ledger(data, *, allow_anonymous=False):
    """Validate raw model receipts before deriving any display fields."""
    import json
    # Hash the saved record before public error redaction and derived fields.
    from .provenance import fingerprint
    ids = set()
    rows = data.get("rows")
    if not isinstance(rows, list):
        raise ValueError("복합체 모델 목록이 없습니다.")
    anonymous = (allow_anonymous and data.get("schema_version") != 3
                 and all(isinstance(r, dict) and "candidate_id" not in r and
                         "observation_sha256" not in r for r in rows))
    for index, row in enumerate(rows):
        key = row.get("candidate_id") if isinstance(row, dict) else None
        if anonymous:
            key = str(index)
        if (not isinstance(key, str) or not key or key.strip() != key or key in ids
                or "\x00" in key):
            raise ValueError("복합체 모델 ID가 중복되거나 잘못되었습니다.")
        ids.add(key)
        if ("observation_sha256" in row or
                (data.get("schema_version") == 3 and row.get("evaluated") is True)):
            record = {k: v for k, v in row.items() if k != "observation_sha256"}
            if fingerprint(record) != row.get("observation_sha256"):
                raise ValueError("복합체 모델 기록의 해시가 일치하지 않습니다.")
        if (data.get("identity_fingerprint") is not None
                and data["identity_fingerprint"] != row.get("identity_fingerprint")):
            raise ValueError("복합체 모델의 실행 정보가 일치하지 않습니다.")
    # JSON loads accepts Infinity and overflowing exponents by default.
    json.dumps(rows, allow_nan=False)
