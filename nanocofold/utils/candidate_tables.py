"""Read machine tables without interpreting sample names as numbers or NA tokens."""
import csv

import pandas as pd


def _text(value):
    # Preserve genuine missing fields for the existing optional-column checks.
    return value if value else float("nan")


def read_candidates(path, *extra):
    names = ("design_id", "variant_id", "source_sequence_id", "case_id", "parent_id",
             "candidate_id", "sequence", "cdr3_sequence", "target_chain", "binder_chain", *extra)
    # dtype=str alone still merges "NA" and "NULL" into a single null join key.
    with open(path, encoding="utf-8-sig", newline="") as source:
        reader = csv.reader(source, strict=True)
        try:
            headers = next(reader, [])
            if len(set(headers)) != len(headers) or any(not h.strip() or "\x00" in h for h in headers):
                raise ValueError("후보 표의 열 이름이 비었거나 중복되었습니다.")
            # pandas can pad truncated records, drop trailing fields or
            # truncate an identifier at NUL, even with index_col=False.
            for row in reader:
                if len(row) != len(headers) or any("\x00" in field for field in row):
                    raise ValueError(f"후보 표 {reader.line_num}행의 열 수 또는 문자가 잘못되었습니다.")
        except csv.Error as exc:
            raise ValueError(f"후보 표 {reader.line_num}행을 읽지 못했습니다.") from exc
        source.seek(0)
        return pd.read_csv(source, converters=dict.fromkeys(names, _text), index_col=False, float_precision="round_trip")


def check_keys(frame, key):
    if (key not in frame or frame[key].isna().any() or frame[key].duplicated().any()
            or any(not isinstance(x, str) or not x.strip() or x != x.strip() for x in frame[key])):
        raise ValueError(f"후보 표에서 {key} 값이 누락되거나 중복되었거나 공백이 잘못되었습니다.")
