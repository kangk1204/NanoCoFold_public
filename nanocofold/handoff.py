from __future__ import annotations

import re
from pathlib import Path

import pandas as pd
import numpy as np

from .config import cfg_get
from .handoff_validation import validate_handoff as validate_handoff
from .utils import seq as seq_utils
from .utils.atomic import atomic_writer, write_csv, write_bytes
from .utils.mock_exports import mock_frame
from .utils.spreadsheet import csv_cell, force_text

__all__ = ["SYNTHESIS_COLUMNS", "validate_handoff", "write_pymol_session_script", "write_synthesis_sheet"]

SYNTHESIS_COLUMNS = [
    "selection_rank", "plate_id", "plate_position", "design_id", "variant_id", "cluster_id", "region",
    "final_eligible", "exclusion_reason",
    "mutation", "composite_score", "ipsae", "iptm", "interface_pae", "n_hbonds",
    "n_clashes", "hotspot_contact_frac", "esm_score", "esm_llr", "esm_mean_logprob", "esm_source", "antifold",
    "pI", "net_charge", "mw_kda", "dev_severe", "dev_flags", "dev_warnings", "sequence", "sequence_sha256",
    "dev_cdr_evaluated",
    "dev_assessment_policy", "dev_assessment_status", "dev_evidence_level", "dev_screen_limit",
    "comparison_status", "specificity_complete", "evidence_type",
    "terminal_modeling_status", "review_status",
    "construct_aa", "construct_dna", "dna_status", "notes",
]


def write_synthesis_sheet(selected: pd.DataFrame, cfg: dict, out_dir: Path, sequence_column: str = "sequence",
                          metadata_columns: tuple[str, ...] = ()) -> dict:
    from .developability import selection_held
    if any(selection_held(row) for _, row in selected.iterrows()):
        raise ValueError("개발가능성 검토·미평가 보류 후보는 합성 목록에 넣을 수 없습니다. / Candidates awaiting developability review or assessment cannot enter the synthesis list.")
    if mock_frame(cfg, selected):
        # An absent sheet cannot be detached from its practice warning.
        return {"csv": None, "xlsx": None, "n_candidates": 0,
                "mock": True, "status": "mock_order_blocked"}
    out_dir.mkdir(parents=True, exist_ok=True)
    expression = cfg_get(cfg, "expression", {}) or {}
    signal = str(expression.get("signal_peptide", "") or "")
    tag = str(expression.get("tag", "") or "")
    host = str(expression.get("host", "ecoli_periplasmic"))
    optimize = bool(expression.get("codon_optimize", True))
    organism = str(expression.get("organism_codons", "ecoli"))
    dna_status = "preferred_codon_draft" if optimize else "not_requested"

    rows: list[dict] = []
    for _, row in selected.iterrows():
        sequence = str(row.get(sequence_column, ""))
        construct = seq_utils.suggest_construct(sequence, signal, tag, host, optimize, organism)
        notes = []
        severe = pd.to_numeric(row.get("dev_severe"), errors="coerce")
        if pd.isna(severe) or not np.isfinite(severe):
            notes.append("개발가능성 심한 위험 수 미평가")
        elif severe > 0:
            text = row.get("dev_warnings")
            notes.append("개발가능성 경고" + (f" {text}" if isinstance(text, str) and text else " · 상세 사유 미기록"))
        if pd.notna(row.get("n_clashes", float("nan"))) and float(row.get("n_clashes", 0)) > 0:
            notes.append("계면 clash 존재")
        rows.append({
            "selection_rank": row.get("selection_rank"),
            "plate_id": row.get("plate_id", "plate_01"),
            "plate_position": row.get("plate_position"),
            "design_id": row.get("design_id", row.get("variant_id")),
            "final_eligible": bool(row.get("final_eligible")) if isinstance(row.get("final_eligible"), (bool, np.bool_)) else None,
            "exclusion_reason": row.get("exclusion_reason", ""),
            "variant_id": row.get("variant_id"),
            "cluster_id": row.get("cluster_id"),
            "region": row.get("region"),
            "mutation": row.get("mutation"),
            "composite_score": row.get("composite_score"),
            "ipsae": row.get("ipsae"),
            "iptm": row.get("iptm"),
            "interface_pae": row.get("interface_pae"),
            "n_hbonds": row.get("n_hbonds"),
            "n_clashes": row.get("n_clashes"),
            "hotspot_contact_frac": row.get("hotspot_contact_frac"),
            "esm_score": row.get("esm_score"),
            "esm_llr": row.get("esm_llr"),
            "esm_mean_logprob": row.get("esm_mean_logprob"),
            "esm_source": row.get("esm_source"),
            "antifold": row.get("antifold"),
            "pI": row.get("pI"),
            "net_charge": row.get("net_charge"),
            "mw_kda": row.get("mw_kda"),
            "dev_severe": row.get("dev_severe"),
            "dev_flags": row.get("dev_flags"),
            "dev_warnings": row.get("dev_warnings"),
            "sequence": sequence,
            "sequence_sha256": row.get("sequence_sha256"),
            "dev_cdr_evaluated": row.get("dev_cdr_evaluated"),
            **{key: row.get(key) for key in ("dev_assessment_policy", "dev_assessment_status", "dev_evidence_level", "dev_screen_limit")},
            "comparison_status": row.get("comparison_status"),
            "specificity_complete": row.get("specificity_complete"),
            "evidence_type": row.get("evidence_type"),
            "terminal_modeling_status": row.get("terminal_modeling_status"),
            "review_status": row.get("review_status"),
            "construct_aa": construct if not optimize else seq_utils.suggest_construct(sequence, signal, tag, host, False),
            "construct_dna": construct if optimize else "",
            "dna_status": row.get("dna_status", dna_status),
            "notes": "; ".join(notes),
            **{column: row.get(column) for column in metadata_columns if column not in SYNTHESIS_COLUMNS},
        })

    sheet = pd.DataFrame(rows)
    if sheet.empty:
        sheet = pd.DataFrame(columns=list(dict.fromkeys(SYNTHESIS_COLUMNS + list(metadata_columns))))
    else:
        sheet = sheet[[column for column in dict.fromkeys(SYNTHESIS_COLUMNS + list(metadata_columns)) if column in sheet.columns]]
    csv_path = out_dir / "synthesis_plate_list.csv"
    write_csv(csv_path, sheet.map(csv_cell), root=out_dir, encoding="utf-8-sig")

    xlsx_path = out_dir / "synthesis_plate_list.xlsx"
    try:
        with atomic_writer(xlsx_path, root=out_dir) as stream, pd.ExcelWriter(stream, engine="openpyxl") as writer:
            sheet.to_excel(writer, sheet_name="order", index=False)
            pd.DataFrame({
                "항목": ["표적", "발현 방식", "신호펩티드", "태그", "코돈 최적화", "주의"],
                "값": [
                    cfg_get(cfg, "target.name", ""),
                    host,
                    signal or "없음",
                    tag or "없음",
                    "예" if optimize else "아니오",
                    "construct_dna는 preferred-codon draft입니다. 합성 발주 전 벡터 호환 오버행/프라이머와 최종 코돈 최적화 확인 필요",
                ],
            }).to_excel(writer, sheet_name="notes", index=False)
            force_text(writer.book)
    except ImportError:
        xlsx_path = None

    return {"csv": str(csv_path), "xlsx": str(xlsx_path) if xlsx_path else None, "n_candidates": len(sheet)}


def _pymol_chain_id(value, label: str) -> str:
    text = str(value or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9]", text):
        raise ValueError(f"PyMOL chain {label} must be a single alphanumeric identifier: {value!r}")
    return text


def write_pymol_session_script(
    top_structures: list[tuple[str, str, str]],
    out_path: Path,
    target_chain: str = "A", *, mock: bool = False,
) -> str:
    """Write a script with coordinate paths relative to its own location.

    top_structures: [(name, structure_path, binder_chain), ...]. Moving the
    complete run folder preserves these relationships; binder chains retain
    their recorded values.
    """
    import os

    out_path = Path(out_path)
    lines = [
        *(["# MOCK · Practice data only. No real prediction. Do not order."] if mock else []),
        "# NanoCoFold PyMOL 시각화 스크립트 (오픈소스 PyMOL)",
        "# 좌표 파일은 이 스크립트 위치를 기준으로 불러옵니다. 폴더 구조를 함께 유지하세요.",
        "python",
        "from pathlib import Path as _NcfPath",
        "from pymol import cmd",
        # PyMOL's native PML parser sets __script__ while executing @/File Open.
        # Resolving it here preserves moved folders and arbitrary launch CWDs.
        "_ncf_script_root = _NcfPath(__script__).resolve().parent",
        "python end",
        "bg_color white",
        "hide everything",
    ]
    target_chain = _pymol_chain_id(target_chain, "target")
    used_names = set()
    for index, (candidate_id, path, binder_chain) in enumerate(top_structures):
        binder_chain = _pymol_chain_id(binder_chain, "binder")
        import hashlib
        # Keep the original scientific identifier in the mapping. PyMOL's
        # command namespace has a narrower grammar than accepted FASTA IDs.
        name = str(candidate_id)
        if not re.fullmatch(r"[A-Za-z0-9_]+", name) or name in used_names:
            digest = hashlib.sha256(str(candidate_id).encode("utf-8")).hexdigest()[:12]
            name = f"ncf_{index + 1}_{digest}"
            while name in used_names:
                name += "_x"
        used_names.add(name)
        if any(character in str(path) for character in "\n\r\x00"):
            raise ValueError("PyMOL 구조 경로에 줄바꿈·NUL 문자를 사용할 수 없습니다.")
        relative_path = Path(os.path.relpath(
            Path(path).expanduser().resolve(), out_path.resolve().parent,
        )).as_posix()
        import json
        lines.extend([
            "# candidate_id_map: " + json.dumps({"object": name, "candidate_id": str(candidate_id)}, ensure_ascii=False),
            "python",
            "from pymol import cmd",
            # A Python string literal reaches cmd.load intact. PyMOL's PML
            # argument parser neither unescapes JSON Unicode nor safely treats
            # semicolons in arbitrary filenames as part of a load argument.
            f"cmd.load(str(_ncf_script_root / {relative_path!r}), {name!r})",
            "python end",
            f"show cartoon, {name}",
            f"color grey80, {name} and chain {target_chain}",
            f"color skyblue, {name} and chain {binder_chain}",
            f"select interface_{name}, {name} within 5 of ({name} and chain {target_chain})",
            f"show sticks, interface_{name} and chain {binder_chain}",
        ])
    lines.append("zoom all")
    write_bytes(out_path, ("\n".join(lines) + "\n").encode("utf-8"))
    return str(out_path)
