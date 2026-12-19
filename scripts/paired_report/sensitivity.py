import collections
import csv
import hashlib

import numpy as np
from Bio.PDB import MMCIFParser, NeighborSearch
from Bio.SeqUtils import seq1


def minimum(n, fraction=7):
    # Require at least the original fraction, even for small groups.
    return (n * fraction + 8) // 9


def recheck_contacts(q, source, work, paths):
    D = source

    results = []
    recheck = {}
    for r in q["models"]:
        p = D / paths[r["id"]]
        assert r["sha"] == hashlib.sha256(p.read_bytes()).hexdigest()
        co = MMCIFParser(QUIET=True).get_structure("ab", str(p))[0]
        for chain, seq in zip(
            co, [q["meta"][r["k"]]["target"], q["meta"][r["k"]]["v"][r["v"]]]
        ):
            assert seq1("".join(x.resname for x in chain)) == seq
        atoms = [a for a in co["B"].get_atoms() if a.element not in ("H", "D")]
        search = NeighborSearch(atoms)
        pairs = {}
        for atom in co["A"].get_atoms():
            if atom.element in ("H", "D"):
                continue
            for x in search.search(atom.coord, 5):
                pos = (atom.parent.id[1], x.parent.id[1])
                pairs[pos] = min(
                    pairs.get(pos, 6),
                    np.linalg.norm(atom.coord.astype(float) - x.coord),
                )
        assert set(pairs) == {(a, b) for a, b, v in r["p"]}, r["id"]
        recheck[r["id"]] = pairs
        r["p"] = [[a, b, float(pairs[(a, b)])] for a, b, _ in r["p"]]

    counts = []
    variants = list(
        dict.fromkeys(label for spec in q["meta"].values() for label in spec["v"])
    )
    q["variants"] = variants
    for k, spec in q["meta"].items():
        cdr = [pos for loop in spec["cdr"].values() for pos in loop]
        for phase, seeds in q["phases"].items():
            n = q["samples"] * len(seeds)
            for rad in (4, 4.5, 5):
                hist = {}
                for v in spec["v"]:
                    rows = [
                        r
                        for r in q["models"]
                        if r["k"] == k and r["v"] == v and r["seed"] in seeds
                    ]
                    assert len(rows) == n
                    hist[v] = collections.Counter(
                        pair
                        for r in rows
                        for pair, dist in recheck[r["id"]].items()
                        if dist <= rad
                    )
                if rad == 5:
                    for a, b in sorted(set().union(*hist.values())):
                        region = (
                            "CDR"
                            if b in cdr
                            else "FR"
                            if b <= len(spec["v"]["WT"])
                            else "extension"
                        )
                        counts.append(
                            [
                                k,
                                phase,
                                n,
                                a + q["offset"],
                                a,
                                b,
                                region,
                                *[
                                    hist[v][a, b] if v in hist else None
                                    for v in variants
                                ],
                            ]
                        )
                for t in sorted({minimum(n, f) for f in (6, 7, 8)}):
                    sets = {
                        v: {p for p, m in freq.items() if m >= t}
                        for v, freq in hist.items()
                    }
                    pairs = [("WT", v) for v in spec["v"]]
                    if "S" in sets and "F2" in sets:
                        pairs.append(("S", "F2"))
                    for orig, v in pairs:
                        x, y = sets[orig], sets[v]
                        common = x & y
                        identical = sum(
                            spec["v"][orig][j - 1] == spec["v"][v][j - 1]
                            for i, j in common
                        )
                        results.append(
                            [
                                k,
                                phase,
                                n,
                                rad,
                                t,
                                orig,
                                v,
                                len(x),
                                len(y),
                                len(common),
                                100 * len(common) / len(x) if x else None,
                                identical,
                            ]
                        )
    for file, head, body in [
        (
            "sensitivity",
            "candidate,phase,n,cutoff_A,repeat_min,baseline,other,n_baseline,n_other,common,retained_pct,common_identical",
            results,
        ),
        (
            "counts",
            "candidate,phase,n,target_position,fragment,VHH,region,"
            + ",".join(variants),
            counts,
        ),
    ]:
        with open(work / (file + ".csv"), "w") as f:
            w = csv.writer(f)
            w.writerow(head.split(","))
            w.writerows(body)
    q["sensitivity"] = results
    q["counts"] = counts
