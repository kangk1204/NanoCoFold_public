import concurrent.futures
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
from Bio.PDB import MMCIFParser, ShrakeRupley
from Bio.SeqUtils import seq1


def identities(meta):
    names = {}
    for key, item in meta.items():
        for label in item["v"]:
            name = f"{key}_{label}"
            if name in names:
                raise ValueError(f"Ambiguous candidate/variant name: {name}")
            names[name] = (key, label)
    return names


def validate(meta):
    if (
        not isinstance(meta, dict)
        or not meta
        or len({a["target"] for a in meta.values()}) != 1
    ):
        raise ValueError("Expected one common target per report")
    for key, item in meta.items():
        v = item["v"]
        if not all(
            re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", name) for name in [key, *v]
        ):
            raise ValueError("Use letters, digits, hyphens and underscores for IDs")
        if "WT" not in v or len(v) < 2:
            raise ValueError("Each candidate needs WT and at least one comparison")
        wt = v["WT"]
        if "S" in v and v["S"] != wt + "S":
            raise ValueError(
                "The S label is reserved for the WT with a terminal serine"
            )
        if not all(
            re.fullmatch("[A-Z]+", seq) for seq in [item["target"], *v.values()]
        ):
            raise ValueError("Invalid sequence")
        cdr = [pos for loop in item["cdr"].values() for pos in loop]
        if (
            not cdr
            or any(type(i) is not int or not 1 <= i <= len(wt) for i in cdr)
            or len(cdr) != len(set(cdr))
        ):
            raise ValueError("Check CDR numbering")
        if any(len(seq) < len(wt) for seq in v.values()):
            raise ValueError(
                "Expected WT-indexed sequences with optional C-terminal additions"
            )
        if len(wt) - len(cdr) < 3:
            raise ValueError("Too few framework positions")
        for label in {"F1", "F2"}.intersection(v):
            if any(wt[i - 1] != v[label][i - 1] for i in cdr):
                raise ValueError(
                    "Framework comparisons must conserve the annotated loops"
                )
    identities(meta)


def setup(source, script, metadata):
    global d, scorer, meta, names
    d, scorer, meta = source, script, metadata
    names = identities(meta)


def _unique_fields(items):
    obj = dict(items)
    if len(obj) != len(items):
        raise ValueError("Duplicate confidence field")
    return obj


def _command(path, seed):
    args = json.loads(path.read_bytes())
    if not isinstance(args, list):
        raise ValueError("Expected a command argument list")

    def integer(name, optional=False):
        values = []
        for i, token in enumerate(args):
            if token == name:
                values.append(args[i + 1] if i + 1 < len(args) else None)
            elif isinstance(token, str) and token.startswith(name + "="):
                values.append(token[len(name) + 1:])
        if not values and optional:
            return None
        if len(values) != 1 or type(values[0]) not in (int, str) or not re.fullmatch(
            r"[+-]?[0-9]+", str(values[0])
        ):
            raise ValueError(f"Missing, invalid or ambiguous command option {name}")
        return int(values[0])

    steps = integer("--sampling_steps")
    count = integer("--diffusion_samples", optional=True)
    if integer("--seed") != seed or steps <= 0 or (count is not None and count <= 0):
        raise ValueError("Unexpected seed or sampling settings")
    return steps, count


def score_pair(script, f, sidecars):
    # Use fixed filenames because the upstream script derives sibling paths by name.
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        shutil.copyfile(f, root / "m.cif")
        for label, path in sidecars.items():
            shutil.copyfile(path, root / (label + "_m" + path.suffix))
        result = subprocess.run(
            [sys.executable, str(script), "pae_m.npz", "m.cif", "10", "15"],
            cwd=root,
            check=False,
            capture_output=True,
            timeout=180,
        )
        if result.returncode:
            raise ValueError(f"ipSAE failed for {f.name} (exit {result.returncode})")
        for line in (root / "m_10_15.txt").read_text().splitlines():
            parts = line.split()
            if len(parts) >= 12 and parts[4] == "max" and set(parts[:2]) == {"A", "B"}:
                values = float(parts[5]), float(parts[11])
                if not all(0 <= value <= 1 for value in values):
                    raise ValueError(f"Invalid external score for {f.name}")
                return values
        raise ValueError(f"Missing ipSAE chain pair for {f.name}")


def sh(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def analyze(f):
    f = Path(f)
    base = f.stem
    idx = int(base.rsplit("_", 1)[1])
    seed = int(f.relative_to(d / "results").parts[0])
    k, v = names[f.parent.name]
    rt = d / "results" / str(seed) / (k + "_" + v)
    command = rt / "command.json"
    command_digest = sh(command)
    _command(command, seed)
    if base != f"{k}_{v}_model_{idx}" or not f.is_relative_to(rt):
        raise ValueError("Unexpected model identity or sampling settings")

    def fn(ty, ext="npz"):
        return f.with_name(ty + "_" + base + "." + ext)

    hashes = {
        s.name: sh(s) for s in [f, fn("confidence", "json"), fn("pae"), fn("plddt")]
    }
    ann = meta[k]
    seq = ann["v"][v]
    target = ann["target"]
    cdr = [pos for loop in ann["cdr"].values() for pos in loop]
    m = MMCIFParser(QUIET=True).get_structure("x", str(f))
    if len(m) != 1:
        raise ValueError(f"{base}: expected a single structure")
    model = m[0]
    if [c.id for c in model] != ["A", "B"]:
        raise ValueError(f"{base}: expected target A and binder B in that order")
    for chain, exp in zip(model, (target, seq)):
        if seq1("".join(r.resname for r in chain)) != exp:
            raise ValueError(f"{base}: sequence mismatch in chain {chain.id}")
        for i, r in enumerate(chain):
            if r.id[1] != i + 1 or "CA" not in r:
                raise ValueError(f"{base}: nonconsecutive residue IDs or missing CA")
            for atom in list(r):
                if atom.element in ["H", "D"]:
                    r.detach_child(atom.id)
                else:
                    if (
                        not atom.occupancy
                        or atom.occupancy < 0
                        or not np.isfinite(atom.coord).all()
                    ):
                        raise ValueError(f"{base}: invalid atom")
    a, b = model["A"], model["B"]
    conf = json.loads(fn("confidence", "json").read_bytes(), object_pairs_hook=_unique_fields)
    with np.load(fn("pae")) as archive:
        pae = archive["pae"]
    with np.load(fn("plddt")) as archive:
        pl = archive["plddt"]
    if any(array.dtype.kind not in "ifu" for array in (pae, pl)):
        raise ValueError(f"{base}: expected real numeric arrays")
    if pae.shape != (len(target) + len(seq),) * 2 or pl.shape != (len(pae),):
        raise ValueError(f"{base}: incorrect PAE or pLDDT dimensions")
    if np.any((pl < 0) | (pl > 100)):
        raise ValueError(f"{base}: invalid pLDDT scale")
    pl_scale = 100 if pl.max() <= 1 else 1
    if not np.isfinite(pae).all() or not np.isfinite(pl).all():
        raise ValueError(f"Nonfinite input in {base}")
    if np.any(pae < 0):
        raise ValueError(f"{fn('pae').name}: invalid PAE (negative value)")
    for left, right in (("0", "1"), ("1", "0")):
        try:
            value = conf["pair_chains_iptm"][left][right]
        except (KeyError, TypeError) as exc:
            raise ValueError(f"{base}: missing pair ipTM {left} to {right}") from exc
        if type(value) not in (int, float) or not 0 <= value <= 1:
            raise ValueError(f"{base}: invalid pair ipTM {left} to {right} (expected 0–1)")
    ipsae, pdockq2 = score_pair(
        scorer,
        f,
        {
            "pae": fn("pae"),
            "plddt": fn("plddt"),
            "confidence": fn("confidence", "json"),
        },
    )
    n = len(a)

    def atoms(chain):
        return [
            (r.id[1], at.name, at.element, at.coord.tolist()) for r in chain for at in r
        ]

    atomsA, atomsB = atoms(a), atoms(b)

    def xyz(at):
        return np.array([v[3] for v in at])

    X, Y = xyz(atomsA), xyz(atomsB)
    # Bound temporary distance arrays for long targets.
    pairs = {}
    last = np.inf
    tail = [row[0] == len(seq) for row in atomsB]
    for start in range(0, len(X), 256):
        ds = np.linalg.norm(X[start : start + 256, None] - Y, axis=-1)
        last = min(last, np.min(ds[:, tail]))
        for i, j in zip(*np.where(ds <= 5.0)):
            key = (atomsA[start + i][0], atomsB[j][0])
            pairs[key] = min(pairs.get(key, 99), float(ds[i, j]))

    def cb(chain):
        return np.array([(r["CB"] if "CB" in r else r["CA"]).coord for r in chain])

    u, w = np.where(np.linalg.norm(cb(a)[:, None] - cb(b), axis=-1) <= 8)
    w = w + n
    q = float((pae[u, w].mean() + pae[w, u].mean()) / 2) if len(u) else None
    sasa = ShrakeRupley(probe_radius=1.4, n_points=480)
    sasa.compute(model, level="R")
    before = np.array([res.sasa for res in b])
    sasa.compute(b, level="R")
    areas = np.maximum(0, np.array([res.sasa for res in b]) - before)
    total = sum(areas)
    ac = sum(areas[i - 1] for i in cdr)
    frac = ac / total * 100 if total else None
    metrics = {
        "iptm": conf["pair_chains_iptm"]["1"]["0"],
        "rev": conf["pair_chains_iptm"]["0"]["1"],
        "ipsae": ipsae,
        "pdockq2": pdockq2,
        "pae": q,
        "plddt": pl_scale * float(pl[np.unique(np.r_[u, w])].mean())
        if len(u)
        else None,
        "area": float(total),
        "cdrArea": float(ac),
        "cdr": frac,
        "count": len(pairs),
        "nCDR": sum(j in cdr for i, j in pairs),
        "nA": len({i for i, j in pairs}),
        "nB": len({j for i, j in pairs}),
        "clash": sum(v < 2 for v in pairs.values()),
        "last": float(last),
    }
    data = {
        "k": k,
        "v": v,
        "seed": seed,
        "idx": idx,
        "id": f"{k}_{v}_{seed}_{idx}",
        "hashes": hashes,
        "metrics": metrics,
        "pairs": [[i, j, round(x, 3)] for (i, j), x in pairs.items()],
        "atoms": [atomsA, atomsB],
        "areas": areas.tolist(),
        "path": str(f.relative_to(d)),
    }
    if sh(command) != command_digest or any(
        sh(f.with_name(name)) != digest for name, digest in hashes.items()
    ):
        raise ValueError(f"{base}: source files changed during comparison")
    return data


def model_paths(source, meta, seeds, *, selected=None):
    """Reject missing/duplicate outputs, including missing trailing model indexes."""
    root = source / "results"
    labels = identities(meta)
    expected = {
        (seed, label)
        for seed in seeds
        for label, (k, _) in labels.items()
        if selected is None or k in selected
    }
    grid = {key: {} for key in expected}
    steps = set()
    for p in sorted(root.rglob("*.cif")):
        seed = int(p.relative_to(root).parts[0])
        stem = p.parent.name
        if stem not in labels or seed not in seeds:
            raise ValueError("Unexpected candidate or seed in results")
        if (seed, stem) not in grid:
            continue
        match = re.fullmatch(re.escape(stem) + r"_model_([0-9]+)", p.stem)
        if not match or not p.is_relative_to(root / str(seed) / stem):
            raise ValueError("Incorrect model path")
        idx = int(match[1])
        bucket = grid[seed, stem]
        if idx in bucket:
            raise ValueError("Duplicate model index")
        bucket[idx] = p
    for (seed, stem), models in grid.items():
        if not models or sorted(models) != list(range(len(models))):
            raise ValueError(f"Missing models for {stem}, seed {seed}")
        path = root / str(seed) / stem / "command.json"
        if path.exists():
            sampling_steps, count = _command(path, seed)
            steps.add(sampling_steps)
            if count is not None and count != len(models):
                raise ValueError("Model count differs from the command record")
    if len({len(bucket) for bucket in grid.values()}) != 1 or len(steps) > 1:
        raise ValueError("Unbalanced model counts or sampling settings")
    return [path for bucket in grid.values() for path in bucket.values()]


def calculate(source, script, phases, metadata, selected):
    validate(metadata)
    paths = model_paths(source, metadata, phases["all"], selected=selected)
    with concurrent.futures.ProcessPoolExecutor(
        max_workers=4, initializer=setup, initargs=(source, script, metadata)
    ) as pool:
        return list(pool.map(analyze, paths))
