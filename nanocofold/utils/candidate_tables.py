"""Read machine tables without interpreting sample names as numbers or NA tokens."""
import csv
from decimal import Decimal, InvalidOperation
import re
import io
import os

import pandas as pd

from ..result_schema import PREDICTION_SUCCESS


def model_number(value):
    """Parse the literal token first. Do not round through a binary float."""
    text = str(value).strip()
    if re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", text):
        try:
            number = Decimal(text)
            if 0 <= number <= 2**63 - 1 and number == number.to_integral_value():
                return int(number)
        except InvalidOperation:
            pass
    raise ValueError("모델 번호는 0 이상의 정수여야 합니다.")


def read_candidates(path, *extra):
    names = ("design_id", "variant_id", "source_sequence_id", "case_id", "parent_id",
             "candidate_id", "sequence", "cdr3_sequence", "target_chain", "binder_chain",
             "pred_dir", "prediction_status", "prediction_error", "error", "initial_design_id", "source", "parent_engine",
             "library_strategy", "model_index", "label", "cdr3", "mutation", "mutation_positions", *extra)
    # dtype=str alone still merges "NA" and "NULL" into a single null join key.
    frame = read_checked_csv(path, literal_columns=names)
    if "model_index" in frame:
        indices = []
        for raw in frame["model_index"]:
            try:
                indices.append(model_number(raw))
            except ValueError:
                # Keep invalid tokens for per-candidate error reporting. Only an
                # actual blank field is eligible for the default sample.
                indices.append(raw)
        dtype = "int64" if all(isinstance(i, int) for i in indices) else object
        frame["model_index"] = pd.Series(indices, index=frame.index, dtype=dtype)
    return frame


def read_checked_csv(path, *, literal_columns=(), **options):
    """Validate the same stream before allowing pandas to infer any types."""
    # Never join text from one version of a CSV to numbers from another.
    with open(path, encoding="utf-8-sig", newline="") as handle:
        start = os.fstat(handle.fileno())
        snapshot = handle.read()
        end = os.fstat(handle.fileno())
        if (start.st_size, start.st_mtime_ns) != (end.st_size, end.st_mtime_ns):
            raise ValueError("후보 표를 읽는 동안 파일이 변경되었습니다.")
    with io.StringIO(snapshot, newline="") as source:
        del snapshot
        reader = csv.reader(source, strict=True)
        try:
            headers = next(reader, [])
            if len(set(headers)) != len(headers) or any(not h or h != h.strip() or "\x00" in h for h in headers):
                raise ValueError("후보 표의 열 이름이 비었거나 중복되었습니다.")
            # pandas can pad truncated records, drop trailing fields or
            # truncate an identifier at NUL, even with index_col=False.
            # Some pandas versions treat converted strings such as "NA" as
            # missing. Keep the original fields while validating each CSV row.
            literal = {i: [] for i, name in enumerate(headers) if name in literal_columns}
            count = 0
            for row in reader:
                if len(row) != len(headers) or any("\x00" in field for field in row):
                    raise ValueError(f"후보 표 {reader.line_num}행의 열 수 또는 문자가 잘못되었습니다.")
                for i, values in literal.items():
                    values.append(row[i] if row[i] else float("nan"))
                count += 1
        except csv.Error as exc:
            raise ValueError(f"후보 표 {reader.line_num}행을 읽지 못했습니다.") from exc
        source.seek(0)
        frame = pd.read_csv(source, index_col=False, skip_blank_lines=False,
                            float_precision="round_trip", **options)
        if len(frame) != count or list(frame.columns) != headers:
            raise ValueError("후보 표를 읽는 동안 열 이름 또는 행 수가 달라졌습니다.")
        for i, values in literal.items():
            if values:
                frame[headers[i]] = values
        return frame


def read_reviews(path, *, diagnostics=None):
    """Read human-entered fields as text. Never rewrite a malformed review.

    For a read-only audit, retain identifiable prefixes of surplus-field rows
    for diagnostics only. Each such row blocks the entire handoff.
    """
    with open(path, encoding="utf-8-sig", newline="") as source:
        reader = csv.reader(source, strict=True)
        try:
            names = next(reader, [])
            if not names or len(set(names)) != len(names) or any(
                    not k.strip() or k != k.strip() or "\x00" in k for k in names):
                raise ValueError("검토표 열 이름이 비었거나 중복 또는 손상되었습니다.")
            rows = []
            for row in reader:
                if any("\x00" in x for x in row) or len(row) < len(names):
                    raise ValueError(f"검토표 {reader.line_num}행이 손상되었습니다.")
                if len(row) > len(names):
                    reason = f"검토표 {reader.line_num}행에 헤더보다 많은 값이 있습니다."
                    if diagnostics is None:
                        raise ValueError(reason)
                    diagnostics.append(reason)
                rows.append(row[:len(names)])
        except csv.Error as exc:
            raise ValueError(f"검토표 {reader.line_num}행을 읽지 못했습니다.") from exc
    return pd.DataFrame(rows, columns=names, dtype=object)


def check_keys(frame, key):
    if (key not in frame or frame[key].isna().any() or frame[key].duplicated().any()
            or any(not isinstance(x, str) or not x.strip() or x != x.strip() for x in frame[key])):
        raise ValueError(f"후보 표에서 {key} 값이 누락되거나 중복되었거나 공백이 잘못되었습니다.")


def check_response_ids(request, response, key, *, allow_partial=False):
    """Check identity before any join, fallback, filtering or rescore replacement."""
    check_keys(request, key)
    try:
        check_keys(response, key)
    except ValueError as exc:
        raise ValueError(f"응답 ID 오류: {exc}") from exc
    wanted, seen = set(request[key]), set(response[key])
    if seen - wanted or (not allow_partial and wanted != seen):
        raise ValueError(f"요청·응답 ID 불일치 (누락 {len(wanted - seen)}건, 요청 외 {len(seen - wanted)}건)")


def prediction_failure(row):
    """Resolve both native error spellings and explicit non-success states."""
    for key in ("prediction_error", "error"):
        value = row.get(key)
        if pd.notna(value) and str(value).strip():
            return str(value)
    status = row.get("prediction_status")
    if pd.notna(status) and str(status).strip().lower() not in PREDICTION_SUCCESS:
        return f"예측이 완료되지 않았습니다 ({status})."
    return None


def prediction_outcomes(frame):
    """Retain the adapter's failure even if a partial output path exists."""
    result = frame.copy()
    if "prediction_status" in frame:
        status = frame["prediction_status"].fillna("").astype(str).str.strip().str.lower()
        bad = ~status.isin(PREDICTION_SUCCESS)
        if bad.any():
            result["prediction_status"] = result["prediction_status"].astype(object)
            result.loc[bad, "prediction_status"] = "failed"
            if "prediction_error" not in result:
                result["prediction_error"] = pd.Series(index=frame.index, dtype=object)
            result["prediction_error"] = result["prediction_error"].astype(object)
            result.loc[bad, "prediction_error"] = [prediction_failure(r) for r in frame.loc[bad].to_dict("records")]
    for key in ("prediction_error", "error"):
        if key not in frame:
            continue
        failed = frame[key].notna() & frame[key].astype(str).str.strip().ne("")
        if failed.any():
            for dest in ("prediction_status", "prediction_error"):
                if dest in result:
                    result[dest] = result[dest].astype(object)
            result.loc[failed, "prediction_status"] = "failed"
            if key == "error":
                if "prediction_error" in frame:
                    failed &= frame.prediction_error.isna() | frame.prediction_error.astype(str).str.strip().eq("")
                result.loc[failed, "prediction_error"] = frame.loc[failed, key].astype(str)
    return result
