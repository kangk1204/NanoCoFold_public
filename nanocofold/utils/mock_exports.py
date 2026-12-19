"""Visible practice-data labels for derived outputs. Never edit saved inputs."""
from __future__ import annotations

MOCK_MARKER = "MOCK_PRACTICE_ONLY_NO_PREDICTION_DO_NOT_ORDER"
MOCK_NOTICE = ("MOCK · Practice data only. No real prediction. Do not use for ordering.\n"
               "MOCK · 연습용 가상 데이터입니다. 실제 예측 및 발주에 사용할 수 없습니다.\n")


def mock_records(cfg, rows=()):
    """Keep an explicit mock record visible even if an old config was lost."""
    if cfg.get("run", {}).get("mock"):
        return True
    return any(any(str(row.get(key)).strip().lower() in {"true", "1", "1.0"}
                   for key in ("mock", MOCK_MARKER))
               or any(str(row.get(key)) == "mock" for key in ("engine", "predictor_engine", "evidence_type"))
               for row in rows)


def mock_frame(cfg, frame):
    if cfg.get("run", {}).get("mock"):
        return True
    fields = [key for key in ("mock", MOCK_MARKER, "engine", "predictor_engine", "evidence_type")
              if key in frame]
    return MOCK_MARKER in fields or bool(fields and mock_records(cfg, frame[fields].to_dict("records")))


def marked_frame(cfg, frame):
    """Add an unmistakable first column even to zero-row practice tables."""
    if not cfg.get("run", {}).get("mock"):
        return frame
    result = frame.drop(columns=MOCK_MARKER, errors="ignore")
    result.insert(0, MOCK_MARKER, True)
    return result
