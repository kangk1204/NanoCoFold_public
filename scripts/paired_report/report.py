"""Compare completed Boltz-2 runs and export interactive HTML, XLSX and coordinates.

Run from the source checkout with the core Python environment. See --help.
Sequences must share residue numbering (substitutions and C-terminal additions).
"""

import argparse
import csv
import hashlib
import io
import json
import tempfile
import zipfile
from pathlib import Path

import numpy as np
from Bio.SeqUtils import seq3

if __package__:
    from .analyze import calculate, validate
    from .sensitivity import minimum, recheck_contacts
    from .workbook import export
else:
    from analyze import calculate, validate
    from sensitivity import minimum, recheck_contacts
    from workbook import export

HERE = Path(__file__).resolve().parent
assets = HERE.parents[1] / "assets"


def ca(item, i):
    return np.array([t[3] for t in item["atoms"][i] if t[1] == "CA"], dtype=float)


def fit(source, target):
    u = source.mean(axis=0)
    v = target.mean(axis=0)
    l, _e, r = np.linalg.svd((source - u).T @ (target - v))
    l[:, -1] *= np.linalg.det(l @ r)
    R = l @ r
    assert np.isclose(np.linalg.det(R), 1)
    return R, v - u @ R


def rms(x, y):
    return np.sqrt(np.mean(((x - y) ** 2).sum(-1)))


def jacc(a, b):
    return 100 * len(a & b) / len(a | b) if a | b else None


def comp(orig, alt, meta):
    cdr = (
        np.array([pos for loop in meta[orig["k"]]["cdr"].values() for pos in loop]) - 1
    )
    n = len(meta[orig["k"]]["v"]["WT"])
    frame = np.setdiff1d(np.arange(n), cdr)
    a, b = ca(orig, 0), ca(orig, 1)[:n]
    m, h = ca(alt, 0), ca(alt, 1)[:n]
    R, t = fit(h[frame], b[frame])
    M = m @ R + t
    x, y = fit(m, a)
    px = {(i, j) for i, j, _ in orig["pairs"]}
    py = {(i, j) for i, j, _ in alt["pairs"]}
    return {
        "vhh": rms(h @ R + t, b),
        "cdrRms": rms(h[cdr] @ R + t, b[cdr]),
        "pose": rms(M, a),
        "bPose": rms(h @ x + y, b),
        "agRms": rms(m @ x + y, a),
        "epi": jacc({i for i, j in px}, {i for i, j in py}),
        "overlap": jacc(px, py),
        "ret": 100 * len(px & py) / len(px) if px else None,
        "shared": len(px & py),
        "lost": len(px - py),
        "gain": len(py - px),
        "tf": [np.vstack([r, z]).round(7).tolist() for r, z in [(R, t), (x, y)]],
    }


def med(arr):
    if not arr:
        return {}
    result = {}
    for key in arr[0]:
        if key == "tf":
            continue
        values = [row[key] for row in arr if row[key] is not None]
        result[key] = float(np.median(values)) if values else None
    return result


def asPdb(v, meta):
    k = v["k"]
    seq = meta[k]["v"][v["v"]]
    lines = []
    num = 0
    for atoms, seqs, chain in zip(v["atoms"], [meta[k]["target"], seq], "AB"):
        for resi, name, elem, (u, w, z) in atoms:
            num += 1
            nm = (" " + name)[:4] if len(name) < 4 else name
            lines.append(
                f"ATOM  {num:5d} {nm:4s} {seq3(seqs[resi - 1]).upper()} {chain}{resi:4d}    {u:8.3f}{w:8.3f}{z:8.3f}  1.00  0.00          {elem:>2}"
            )
        lines.append("TER")
    return "\n".join(lines) + "\nEND\n"


def asmodel(v, meta):
    return {
        "id": v["id"],
        "k": v["k"],
        "v": v["v"],
        "seed": v["seed"],
        "i": v["idx"],
        "mt": v["metrics"],
        "p": v["pairs"],
        "pdb": asPdb(v, meta),
        "sha": next(val for key, val in v["hashes"].items() if key.endswith(".cif")),
    }


def build(source, work, out, script, phases, offset, candidates=None):
    pd = {}
    summary = {}
    byseed = []
    matched = []
    metadata = json.loads(
        (source / "meta.json").read_text(encoding="utf-8"),
        object_pairs_hook=unique_keys,
    )
    validate(metadata)
    selected = list(metadata) if not candidates else list(dict.fromkeys(candidates))
    if not set(selected) <= metadata.keys():
        raise ValueError("Unknown candidate")
    rows = calculate(source, script, phases, metadata, selected)
    samples = sum(
        r["k"] == selected[0] and r["v"] == "WT" and r["seed"] == phases["all"][0]
        for r in rows
    )
    rows.sort(key=lambda x: (x["k"], x["v"], str(x["seed"]), x["idx"]))
    # Include only structural fields, never paths or ancillary user metadata.
    meta = {
        k: {x: y[x] for x in ("target", "v", "cdr")}
        for k, y in metadata.items()
        if k in selected
    }
    groups = {p: samples * len(seeds) for p, seeds in phases.items()}
    notes = (
        "Paired structure comparison\n"
        f"Seeds: {phases}. Samples per seed: {samples}. Target offset: {offset}. "
        "Contacts within 5 Å. Thresholds use ceil(7 × n / 9). "
        "RMSD is measured after framework alignment. Missing values are excluded from medians."
    )
    for key in meta:
        R = [v for v in rows if v["k"] == key]
        summary[key] = {}
        controls = [p for p in R if p["v"] == "WT"]
        for w in controls:
            for a in R:
                pd[w["id"] + "|" + a["id"]] = comp(w, a, meta)
        for group in dict.fromkeys(["WT", "F2", "S", "F1", *meta[key]["v"]]):
            A = [v for v in R if v["v"] == group]
            if not A:
                continue
            c = []
            for seed in sorted({v["seed"] for v in A}):
                sub = [r for r in A if r["seed"] == seed]
                ref = [w for w in controls if w["seed"] == seed]
                assert len(ref) == len(sub) == samples
                cross = [
                    (w, a)
                    for w in ref
                    for a in sub
                    if a != w and (group != "WT" or w["idx"] < a["idx"])
                ]
                stats = []
                for w, a in cross:
                    q = pd[w["id"] + "|" + a["id"]]
                    stats.append(q)
                    matched.append(
                        dict(
                            candidate=key,
                            variant=group,
                            seed=seed,
                            reference=w["idx"],
                            other=a["idx"],
                            **{k: v for k, v in q.items() if k != "tf"},
                        )
                    )
                c += stats
                byseed.append(
                    dict(
                        candidate=key,
                        variant=group,
                        seed=seed,
                        **med([a["metrics"] for a in sub]),
                        **med(stats),
                    )
                )

            m = med([v["metrics"] for v in A])
            m.update(med(c))
            summary[key][group] = m

    def table(data, columns=()):
        z = io.StringIO()
        writer = csv.DictWriter(
            z,
            fieldnames=list(dict.fromkeys(k for row in data for k in row))
            if data
            else columns,
        )
        writer.writeheader()
        for row in data:
            writer.writerow(
                {
                    key: round(val, 6) if isinstance(val, float) else val
                    for key, val in row.items()
                }
            )
        return z.getvalue()

    entry = [asmodel(r, meta) for r in rows]
    flat = [
        dict(
            candidate=r["k"],
            variant=r["v"],
            seed=r["seed"],
            model=r["i"],
            **r["mt"],
            sha256=r["sha"],
        )
        for r in entry
    ]

    period = {}
    for when, seeds in phases.items():
        period[when] = {}
        for k in meta:
            period[when][k] = {}
            for v in meta[k]["v"]:
                A = [
                    x
                    for x in rows
                    if x["k"] == k and x["v"] == v and x["seed"] in seeds
                ]
                cmp = [
                    {
                        a: b
                        for a, b in x.items()
                        if a
                        not in ("candidate", "variant", "seed", "reference", "other")
                    }
                    for x in matched
                    if x["candidate"] == k and x["variant"] == v and x["seed"] in seeds
                ]
                period[when][k][v] = {**med([x["metrics"] for x in A]), **med(cmp)}
    assert period["all"] == summary
    doc = {
        "offset": offset,
        "samples": samples,
        "thresholds": {p: minimum(n) for p, n in groups.items()},
        "phases": phases,
        "period": period,
        "notes": notes,
        "meta": meta,
        "models": entry,
        "comparison": pd,
        "summary": summary,
        "seeds": byseed,
        "csv": table(flat),
        "csv2": table(matched),
    }
    recheck_contacts(doc, source, work, {row["id"]: row["path"] for row in rows})
    with zipfile.ZipFile(out / "coordinates.zip", "w", zipfile.ZIP_DEFLATED) as z:
        for name, body in [
            ("models", doc["csv"]),
            ("comparisons", doc["csv2"]),
            ("by_seed", table(byseed)),
        ]:
            z.writestr(name + ".csv", "\ufeff" + body)
        for r in rows:
            p = source / r["path"]
            for name, digest in r["hashes"].items():
                data = p.with_name(name).read_bytes()
                if hashlib.sha256(data).hexdigest() != digest:
                    raise ValueError("Model file changed during export")
                z.writestr("models/" + r["id"] + "/" + name, data)
        z.writestr(
            "contacts.csv",
            table(
                [
                    {"model": x["id"], "antigen": i, "vhh": j, "minimum_distance_A": z}
                    for x in entry
                    for i, j, z in x["p"]
                ],
                ["model", "antigen", "vhh", "minimum_distance_A"],
            ),
        )
        z.write(work / "counts.csv", "pair_counts.csv")
        z.write(work / "sensitivity.csv", "sensitivity.csv")
        z.writestr("README.txt", notes)

    export(doc, out / "comparison.xlsx")
    text = json.dumps(doc, separators=(",", ":"), allow_nan=False)
    (out / "data.json").write_text(text)
    page = (
        (HERE / "view.html.in")
        .read_text()
        .replace(
            "LIB_INJECT",
            (assets / "3dmol-min.js").read_text().replace("</script>", r"<\/script>"),
        )
        .replace("LICENSE_INJECT", (assets / "3DMOL_LICENSE.txt").read_text())
        .replace("DATA_INJECT", text.replace("<", r"\u003c"))
    )
    (out / "comparison.html").write_text(page)


def unique_keys(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate key in meta.json")
    return result


def main():
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Input layout
  meta.json maps each candidate ID to target, v and cdr.
  target is the shared antigen sequence. v maps WT and comparison IDs to
  VHH sequences. cdr maps loop names to one-based WT positions.
  Use WT numbering throughout. Internal insertions/deletions are unsupported.
  S is reserved for WT plus serine. F1 and F2 denote conserved-loop variants.
  results/<seed>/<candidate>_<variant>/command.json stores the argument list.
  Keep the Boltz-2 predictions/<candidate>_<variant>/ files together
  (mmCIF, confidence JSON, PAE and pLDDT NPZ). Each condition must have
  the same sample count and seeds, with model numbers starting at zero.

Examples
  python scripts/paired_report/report.py INPUT OUTPUT
  python scripts/paired_report/report.py INPUT OUTPUT --candidate ID --old 1 2 --new 3 4

Open comparison.html or comparison.xlsx in OUTPUT. Outputs contain sequences.
""",
    )
    parser.add_argument(
        "source",
        type=Path,
        help="Directory with meta.json and results/<seed>/<candidate>_<variant> runs",
    )
    parser.add_argument(
        "output",
        type=Path,
        help="New directory outside the repository. Contains private data.",
    )
    parser.add_argument(
        "--candidate",
        action="append",
        help="Select a candidate ID. Repeat for multiple candidates.",
    )
    parser.add_argument(
        "--metrics-dir",
        type=Path,
        help="Optional legacy path to trusted Kang_Boltz2 scripts",
    )
    parser.add_argument(
        "--old",
        nargs="+",
        type=int,
        help="First set of seeds for a two-round comparison",
    )
    parser.add_argument("--new", nargs="+", type=int, help="Second set of seeds")
    parser.add_argument(
        "--first-position",
        type=int,
        default=1,
        help="Target position of the first residue",
    )
    args = parser.parse_args()
    if not __debug__:
        parser.error("Run with Python assertions enabled")
    if args.first_position < 1 or bool(args.old) != bool(args.new):
        parser.error("Use 1-based numbering and either both seed groups or neither")
    source = args.source.resolve()
    if not (source / "meta.json").is_file() or not (source / "results").is_dir():
        parser.error("Expected meta.json and results/ under the source directory")
    if args.old:
        seeds = args.old + args.new
        phases = {"all": seeds, "old": args.old, "new": args.new}
    else:
        seeds = sorted(
            int(p.name)
            for p in (source / "results").iterdir()
            if p.is_dir() and p.name.isdigit()
        )
        phases = {"all": seeds}
    if (
        not seeds
        or len(seeds) != len(set(seeds))
        or any(not 0 <= x <= 2**53 - 1 for x in seeds)
    ):
        parser.error(
            "Expected distinct, nonnegative seeds representable in the browser"
        )
    script = (
        args.metrics_dir / "vendor/ipsae_official.py"
        if args.metrics_dir
        else HERE.parents[1] / "third_party/ipsae/ipsae.py"
    ).resolve()
    if not script.is_file():
        parser.error("Missing official ipSAE script")
    out = args.output.resolve()
    if (
        out.exists()
        or out.is_relative_to(HERE.parents[1])
        or out.is_relative_to(source / "results")
    ):
        parser.error("Choose a new output directory outside the checkout")
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as temp:
        tmp = Path(temp)
        dest = tmp / "export"
        dest.mkdir(mode=0o700)
        build(
            source, tmp, dest, script, phases, args.first_position - 1, args.candidate
        )
        if out.exists():
            raise FileExistsError(out)
        dest.rename(out)


if __name__ == "__main__":
    main()
