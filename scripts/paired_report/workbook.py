"""Excel export for the offline comparison. Uses the standard core dependencies."""

from collections import Counter
from math import ceil

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.table import Table, TableStyleInfo


def _write(ws, values, *, header=False, band=False):
    ws.append(values)
    i = ws.max_row
    for j, value in enumerate(values, 1):
        c = ws.cell(i, j)
        if isinstance(value, str):
            c.data_type = "s"
        if isinstance(value, float):
            c.number_format = "0.000"
        if header or band:
            c.font = Font(bold=True, color="FFFFFF" if header else "075C56")
            c.fill = PatternFill("solid", fgColor="153747" if header else "DAF0EC")
            c.alignment = Alignment(vertical="center", wrap_text=True)
    if header or band:
        ws.row_dimensions[i].height = 30 if header else 22
    return i


def _columns(ws, widths):
    ws.sheet_view.showGridLines = False
    for j, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(j)].width = w


def _data(book, title, name, headers, rows, freeze="C2", percent=()):
    ws = book.create_sheet(title)
    widths = [max(14, len(x) * 1.8 + 5) for x in headers]
    _write(ws, headers, header=True)
    for row in rows:
        i = _write(ws, row)
        for j in percent:
            ws.cell(i, j).number_format = "0.0%"
        for j, x in enumerate(row):
            if isinstance(x, str):
                widths[j] = max(widths[j], min(74, len(x) + 4))
    _columns(ws, widths)
    ws.freeze_panes = freeze
    if ws.max_row > 1:
        t = Table(
            displayName=name, ref=f"A1:{get_column_letter(len(headers))}{ws.max_row}"
        )
        t.tableStyleInfo = TableStyleInfo(name="TableStyleLight9", showRowStripes=True)
        ws.add_table(t)
    return ws


def _pct(value):
    return value / 100 if value is not None else None


def _values(metrics, fields):
    return [
        _pct(metrics.get(k)) if k in ("cdr", "overlap") else metrics.get(k)
        for k in fields
    ]


def export(data, path):
    book = Workbook()
    first = book.active
    first.title = "한눈에 보기"
    labels = {"all": "전체", "old": "1차", "new": "추가"}
    meta = data["meta"]
    variants = data.get(
        "variants", list(dict.fromkeys(v for k in meta.values() for v in k["v"]))
    )
    phase_order = [p for p in ("old", "new", "all") if p in data["phases"]]
    thresholds = data.get("thresholds", {"all": 1})
    indices = {
        (k, p, v): row
        for row in data["sensitivity"]
        for k, p, _, radius, t, base, v in [row[:7]]
        if base == "WT" and radius == 5 and t == thresholds[p]
    }
    target = next(iter(meta.values()))["target"]
    start = data["offset"] + 1
    n = len(data["models"])
    _columns(
        first, [19, 18, 12] + [17] * len(phase_order) + [14, 14, 15, 16, 16, 17, 17]
    )
    _write(first, ["나노바디 구조 비교"], band=True)
    _write(
        first,
        [
            f"후보 {len(meta)}종, 구조 {n}개. 유지율의 분모는 원본의 반복 접촉 쌍 수입니다."
        ],
    )
    _write(
        first,
        [
            "접촉이 없으면 쌍 수는 0입니다. 비율을 계산할 수 없는 경우에는 빈칸으로 표시합니다."
        ],
    )
    first.append([])
    _write(
        first,
        [
            "후보",
            "서열",
            "길이 (aa)",
            *[labels[p] + " 유지율" for p in phase_order],
            "ipTM",
            "ipSAE",
            "계면 PAE (Å)",
            "계면 pLDDT",
            "CDR 면적 비율",
            "CDR 차이 (Å)",
            "항원 차이 (Å)",
        ],
        header=True,
    )
    first.freeze_panes = "C6"
    fields = ["iptm", "ipsae", "pae", "plddt", "cdr", "cdrRms", "pose"]
    sequences = [["항원", f"{start}–{start + len(target) - 1}", len(target), target]]
    changes = []
    hits = Counter()
    for m in data["models"]:
        hits.update((m["k"], m["v"], b) for b in {pair[1] for pair in m["p"]})
    for k, spec in meta.items():
        wt = spec["v"]["WT"]
        for v in ["WT", *(x for x in spec["v"] if x != "WT")]:
            seq = spec["v"][v]
            rates = [_pct(indices[k, p, v][10]) for p in phase_order]
            i = _write(
                first,
                [k, v, len(seq), *rates, *_values(data["period"]["all"][k][v], fields)],
                band=v == "WT",
            )
            for j in [*range(4, 4 + len(rates)), 8 + len(rates)]:
                first.cell(i, j).number_format = "0.0%"
            sequences.append([k, v, len(seq), seq])
            for pos, aa in enumerate(seq, 1):
                orig = wt[pos - 1] if pos <= len(wt) else None
                if orig == aa:
                    continue
                old = hits[k, "WT", pos] if orig else None
                new = hits[k, v, pos]
                changes.append(
                    [
                        k,
                        v,
                        pos,
                        orig,
                        aa,
                        "교체" if orig else "추가",
                        old,
                        new,
                        new - old if orig else None,
                    ]
                )
    first.append([])
    _write(first, ["후보", "구분", "길이 (aa)", "아미노산 서열"], header=True)
    for row in sequences:
        i = _write(first, row)
        first.merge_cells(
            start_row=i, end_row=i, start_column=4, end_column=first.max_column
        )
        c = first.cell(i, 4)
        c.alignment = Alignment(wrap_text=True, vertical="center")
        c.font = Font(name="Consolas", size=10)
        first.row_dimensions[i].height = 18 * max(1, ceil(row[2] / 100))
    seqsheet = _data(
        book,
        "서열 대조",
        "SequenceChanges",
        [
            "후보",
            "변경안",
            "위치",
            "원본 잔기",
            "변경 잔기",
            "변경 종류",
            "원본 접촉 횟수",
            "변경 후 접촉 횟수",
            "횟수 차이",
        ],
        changes,
    )
    for i, row in enumerate(changes, 2):
        seqsheet.cell(i, 5).fill = PatternFill(
            "solid", fgColor="FCEADB" if row[3] else "DAF0EC"
        )
    metrics = [
        "iptm",
        "ipsae",
        "pae",
        "plddt",
        "pdockq2",
        "area",
        "cdrArea",
        "cdr",
        "count",
        "clash",
        "vhh",
        "cdrRms",
        "pose",
        "overlap",
        "last",
    ]
    summary = []
    for p, groups in data["period"].items():
        for k, variants_in_group in groups.items():
            for v, m in variants_in_group.items():
                x = indices[k, p, v]
                summary.append(
                    [
                        k,
                        v,
                        labels[p],
                        x[2],
                        x[4],
                        x[7],
                        x[9],
                        _pct(x[10]),
                        *_values(m, metrics),
                        x[11],
                        x[11] / x[7] if x[7] else None,
                    ]
                )
    _data(
        book,
        "회차별 결과",
        "Groups",
        [
            "후보",
            "변경안",
            "회차",
            "구조 수",
            "최소 횟수",
            "원본 반복 쌍",
            "유지한 쌍",
            "유지율",
            "ipTM",
            "ipSAE",
            "계면 PAE (Å)",
            "계면 pLDDT",
            "pDockQ2",
            "VHH 면적 (Å²)",
            "CDR 면적 (Å²)",
            "CDR 비율",
            "접촉 쌍",
            "2 Å 미만 쌍",
            "VHH 차이 (Å)",
            "CDR 차이 (Å)",
            "항원 차이 (Å)",
            "접촉 유사도",
            "말단 거리 (Å)",
            "잔기 일치 쌍",
            "잔기 일치 유지율",
        ],
        summary,
        freeze="D2",
        percent=(8, 16, 22, 25),
    )
    raw = [
        "iptm",
        "rev",
        "ipsae",
        "pdockq2",
        "pae",
        "plddt",
        "area",
        "cdrArea",
        "cdr",
        "count",
        "nCDR",
        "nA",
        "nB",
        "clash",
        "last",
    ]
    groups = {
        seed: labels[p]
        for p, seeds in data["phases"].items()
        if p != "all"
        for seed in seeds
    }
    _data(
        book,
        "구조별 지표",
        "Models",
        [
            "후보",
            "변경안",
            "회차",
            "Seed",
            "모델 번호",
            "ipTM",
            "역방향 ipTM",
            "ipSAE",
            "pDockQ2",
            "계면 PAE (Å)",
            "계면 pLDDT",
            "VHH 면적 (Å²)",
            "CDR 면적 (Å²)",
            "CDR 비율",
            "접촉 쌍",
            "CDR 쌍",
            "항원 잔기 수",
            "VHH 잔기 수",
            "2 Å 미만 쌍",
            "말단 거리 (Å)",
            "구조 ID",
            "좌표 SHA-256",
        ],
        (
            [
                m["k"],
                m["v"],
                groups.get(m["seed"], "전체"),
                m["seed"],
                m["i"],
                *_values(m["mt"], raw),
                m["id"],
                m["sha"],
            ]
            for m in data["models"]
        ),
        percent=(14,),
    )

    def contact_rows():
        for k, p, n, a, i, j, region, *hist in data["counts"]:
            if p == "all":
                yield [
                    k,
                    a,
                    i,
                    j,
                    region,
                    n,
                    *hist,
                    target[i - 1],
                    *[
                        seq[j - 1] if len(seq := meta[k]["v"].get(v, "")) >= j else None
                        for v in variants
                    ],
                ]

    _data(
        book,
        "접촉 위치",
        "Positions",
        [
            "후보",
            "전장 위치",
            "절편 위치",
            "VHH 위치",
            "VHH 부위",
            "구조 수",
            *[v + " 횟수" for v in variants],
            "항원 잔기 종류",
            *["VHH 잔기 " + v for v in variants],
        ],
        contact_rows(),
        freeze="E2",
    )
    _data(
        book,
        "기준별 비교",
        "Cutoffs",
        [
            "후보",
            "회차",
            "구조 수",
            "거리 (Å)",
            "최소 횟수",
            "기준 서열",
            "비교 서열",
            "기준 쌍",
            "비교 쌍",
            "공통 쌍",
            "유지율",
            "잔기 일치 쌍",
        ],
        (
            [k, labels[p], n, r, t, base, v, a, b, c, _pct(rate), same]
            for k, p, n, r, t, base, v, a, b, c, rate, same in data["sensitivity"]
            if base != v
        ),
        percent=(11,),
    )
    guide = book.create_sheet("지표 설명")
    _columns(guide, [25, 104])
    _write(guide, ["항목", "계산 기준"], header=True)
    for label, note in [
        (
            "기준 서열",
            "WT는 각 후보의 원본입니다. 변경안 이름은 입력 파일의 구분을 따릅니다.",
        ),
        (
            "Seed",
            "구조를 생성할 때 쓰인 난수 시작값입니다. 한 Seed의 여러 구조는 관련된 예측입니다.",
        ),
        *[
            (labels[p] + " Seed", ", ".join(map(str, seeds)))
            for p, seeds in data["phases"].items()
        ],
        (
            "접촉",
            "항원과 VHH의 비수소 원자가 5 Å 이내인 잔기쌍입니다. 한 구조에서 같은 쌍은 한 번만 셉니다.",
        ),
        (
            "반복 기준",
            "각 회차의 구조 수에 7/9를 곱해 올림합니다. 전체는 모든 구조를 합쳐 다시 계산합니다.",
        ),
        (
            "접촉 유지율",
            "원본과 변경본에서 모두 반복된 위치 쌍 수를 원본 반복 쌍 수로 나눕니다. 잔기 일치는 종류도 같은 쌍입니다.",
        ),
        (
            "접촉 유사도",
            "두 구조에서 공통인 접촉 쌍 수를 두 구조의 고유 접촉 쌍 수로 나눈 비율입니다.",
        ),
        (
            "구조 차이",
            "같은 Seed에서 원본 골격을 맞춘 뒤 Cα 위치 차이(RMSD)를 계산했습니다. 항원 자체가 휘어지는 영향도 포함합니다.",
        ),
        (
            "면적",
            "항원에 가려진 VHH 표면적입니다. CDR 비율은 그중 항원 인식 고리가 차지하는 비율입니다.",
        ),
        (
            "ipTM, ipSAE",
            "항원에 대한 VHH 배치와 결합면의 예측 신뢰도입니다. 실제 결합력은 실험으로 확인해야 합니다.",
        ),
        (
            "pDockQ2",
            "공식 ipSAE 스크립트에서 최대값 행을 사용합니다. 거리 경계는 PAE 10 Å, 원자 거리 15 Å입니다.",
        ),
        (
            "계면 PAE, pLDDT",
            "Cβ 간 8 Å 이내인 쌍의 양방향 상대 위치 오차와 해당 잔기의 평균 국소 신뢰도입니다. 글리신은 Cα를 사용합니다.",
        ),
        (
            "빈칸",
            "해당 값이 없거나 비율을 정의할 수 없는 경우입니다. 중앙값은 측정된 값으로 계산합니다.",
        ),
        (
            "구조 ID",
            "좌표 압축파일의 models 폴더에서 같은 ID의 폴더를 열면 해당 예측의 원자료를 볼 수 있습니다.",
        ),
    ]:
        i = _write(guide, [label, note])
        guide.cell(i, 2).alignment = Alignment(wrap_text=True, vertical="center")
        guide.row_dimensions[i].height = 20 * max(2, ceil(len(note) / 60))
    book.save(path)
