"""Exercise the standalone reporting code without inference or stored sample data."""

import os
import sys

import pytest
from openpyxl import load_workbook

from scripts.paired_report import analyze, report, sensitivity


def metadata(count=1, length=19):
    return {
        f"example_{i}": {
            "target": "A" * length,
            "cdr": {"loop": [2]},
            "v": {"WT": "A" * 5, "test_a": "G" + "A" * 4},
        }
        for i in range(count)
    }


def test_empty_pair_is_not_zero_retention():
    points = [[i + 1, "CA", "C", [i, i % 2, i % 3]] for i in range(5)]
    a = {"k": "example_0", "atoms": [points, points], "pairs": []}
    b = dict(a, pairs=[[1, 2, 3.1]])
    assert report.comp(a, a, metadata())["overlap"] is None
    assert report.comp(a, b, metadata())["ret"] is None
    assert report.comp(b, a, metadata())["ret"] == 0
    assert report.med([{"x": None}, {"x": 0}]) == {"x": 0}


@pytest.mark.parametrize("count,length", [(1, 17), (3, 18), (4, 123)])
def test_unrestricted_group_sizes(count, length):
    analyze.validate(metadata(count, length))


@pytest.mark.parametrize(
    "n,expected", [(1, 1), (4, 4), (6, 5), (9, 7), (18, 14), (27, 21)]
)
def test_default_recurrence_rounds_up(n, expected):
    assert sensitivity.minimum(n) == expected


def test_invalid_input():
    for key in ("=cmd", "<tag>", "a/b"):
        with pytest.raises(ValueError):
            analyze.validate({key: metadata()["example_0"]})
    m = metadata()
    m["example_0"]["cdr"]["loop"] = [1, 1]
    with pytest.raises(ValueError):
        analyze.validate(m)


def test_balanced_grid_and_multi_digit_indices(tmp_path):
    m = metadata()
    for v in ("WT", "test_a"):
        stem = "example_0_" + v
        folder = tmp_path / "results" / "5" / stem / "predictions" / stem
        folder.mkdir(parents=True)
        for i in range(11):
            (folder / f"{stem}_model_{i}.cif").touch()
    paths = analyze.model_paths(tmp_path, m, [5])
    assert len(paths) == 22
    paths[-1].unlink()
    with pytest.raises(ValueError):
        analyze.model_paths(tmp_path, m, [5])


def test_workbook_without_node_or_contact(tmp_path):
    from scripts.paired_report.workbook import export

    m = metadata(3)
    data = {
        "meta": m,
        "phases": {"all": [4]},
        "period": {"all": {}},
        "offset": 8,
        "sensitivity": [],
        "counts": [],
        "models": [],
    }
    for k, spec in m.items():
        data["period"]["all"][k] = {}
        for v in spec["v"]:
            data["period"]["all"][k][v] = {"iptm": 0.0, "cdr": None}
            data["sensitivity"].append([k, "all", 1, 5, 1, "WT", v, 0, 0, 0, None, 0])
            data["models"].append(
                {
                    "k": k,
                    "v": v,
                    "seed": 4,
                    "i": 0,
                    "id": k + v,
                    "sha": "mock",
                    "mt": {"iptm": 0.0, "cdr": None},
                    "p": [],
                }
            )
    out = tmp_path / "comparison.xlsx"
    export(data, out)
    book = load_workbook(out)
    assert len(book.sheetnames) == 7
    rows = list(book["한눈에 보기"].values)
    assert any("example_2" in row for row in rows)
    assert any(m["example_0"]["target"] in row for row in rows)
    assert not any(c.data_type == "e" for ws in book for row in ws for c in row)
    assert book["구조별 지표"].max_row == 7


def test_invalid_seed_groups_leave_no_output(tmp_path, monkeypatch):
    out = tmp_path / "out"
    monkeypatch.setattr(
        sys, "argv", ["report", str(tmp_path), str(out), "--old", "1", "--new", "1"]
    )
    with pytest.raises(SystemExit):
        report.main()
    assert not out.exists()


def _toy_runs(source):
    """Generated, nonphysical points for file/label checks only."""
    import json

    import numpy as np
    from Bio.SeqUtils import seq3

    meta = metadata(3, 19)
    meta["example_2"]["v"]["other"] = "A" * 5 + "S"
    source.mkdir()
    (source / "meta.json").write_text(json.dumps(meta))
    fields = "group_PDB id type_symbol label_atom_id label_alt_id label_comp_id label_asym_id label_entity_id label_seq_id pdbx_PDB_ins_code Cartn_x Cartn_y Cartn_z occupancy B_iso_or_equiv auth_seq_id auth_asym_id pdbx_PDB_model_num"
    head = "data_test\nloop_\n" + "".join(
        "_atom_site." + x + "\n" for x in fields.split()
    )
    for k, spec in meta.items():
        for v, seq in spec["v"].items():
            stem = k + "_" + v
            run = source / "results" / "7" / stem
            folder = run / "predictions" / stem
            folder.mkdir(parents=True)
            (run / "command.json").write_text(
                json.dumps(
                    ["--seed", "7", "--sampling_steps", "1", "--diffusion_samples", "1"]
                )
            )
            tag = stem + "_model_0"
            serial = 0
            rows = []
            for chain, letters in [("A", spec["target"]), ("B", seq)]:
                for pos, res in enumerate(letters, 1):
                    for atom in ("CA",) if res == "G" else ("CA", "CB"):
                        serial += 1
                        z = (pos % 3) + int(atom == "CB") + (100 if chain == "B" else 0)
                        rows.append(
                            f"ATOM {serial} C {atom} . {seq3(res).upper()} {chain} 1 {pos} ? {pos * 3} {pos % 2} {z} 1 10 {pos} {chain} 1\n"
                        )
            (folder / (tag + ".cif")).write_text(head + "".join(rows) + "#\n")
            n = len(spec["target"]) + len(seq)
            np.savez(folder / f"pae_{tag}.npz", pae=np.full((n, n), 20.0))
            np.savez(folder / f"plddt_{tag}.npz", plddt=np.full(n, 0.5))
            (folder / f"confidence_{tag}.json").write_text(
                json.dumps({"pair_chains_iptm": {"0": {"1": 0.2}, "1": {"0": 0.3}}})
            )


@pytest.fixture
def toy_report(tmp_path):
    import subprocess

    source = tmp_path / "source"
    _toy_runs(source)
    out = tmp_path / "out"
    subprocess.run(
        [
            sys.executable,
            report.__file__,
            str(source),
            str(out),
            "--first-position",
            "31",
        ],
        check=True,
    )
    return out


def test_no_contact_cli_and_exports(toy_report):
    import json
    import zipfile

    q = json.loads((toy_report / "data.json").read_text())
    assert len(q["models"]) == 7
    assert all(x["mt"]["count"] == 0 and x["mt"]["cdr"] is None for x in q["models"])
    assert all(row[10] is None for row in q["sensitivity"])
    assert q["period"]["all"]["example_2"]["WT"]["iptm"] == 0.3
    assert q["counts"] == []
    with zipfile.ZipFile(toy_report / "coordinates.zip") as z:
        assert z.testzip() is None
        assert len(z.read("contacts.csv").splitlines()) == 1
    sheet = load_workbook(toy_report / "comparison.xlsx")["한눈에 보기"]
    assert sheet.cell(6, 4).value is None
    assert sheet.cell(6, 5).value == 0.3
    assert "DATA_INJECT" not in (toy_report / "comparison.html").read_text()


@pytest.mark.skipif(
    os.environ.get("NANOCOFOLD_BROWSER_TEST") != "1",
    reason="browser opt-in",
)
def test_single_seed_browser(toy_report):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"]
        )
        page = browser.new_page(viewport={"width": 320, "height": 860})
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.set_default_timeout(5000)
        page.goto((toy_report / "comparison.html").as_uri())
        assert not errors
        assert page.locator("#map .aa").count() == 19
        assert page.locator("#map .aa").last.inner_text().endswith("49")
        page.locator('[data-k="example_2"]').click()
        page.locator("#variant").select_option("other")
        assert page.locator("#focus").is_disabled()
        page.locator("#metric").select_option("cdr")
        assert "계산할 수" in page.locator("#plot").inner_text()
        for width in (320, 390, 1280):
            page.set_viewport_size({"width": width, "height": 860})
            page.wait_for_timeout(100)
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            assert "NaN" not in page.locator("main").inner_text()
        assert not errors
        browser.close()


def test_candidate_filter_does_not_include_other_sequences(tmp_path, monkeypatch):
    import json
    import zipfile

    source = tmp_path / "source"
    _toy_runs(source)
    out = tmp_path / "selected"
    monkeypatch.setattr(
        sys, "argv", ["report", str(source), str(out), "--candidate", "example_2"]
    )
    report.main()
    data = json.loads((out / "data.json").read_text())
    assert list(data["meta"]) == ["example_2"]
    assert len(data["models"]) == 3
    assert "example_0" not in (out / "comparison.html").read_text()
    with zipfile.ZipFile(out / "coordinates.zip") as archive:
        assert not any(
            "example_0" in path or "example_1" in path for path in archive.namelist()
        )
    # A repeated invocation must preserve the completed export.
    before = (out / "data.json").read_bytes()
    with pytest.raises(SystemExit):
        report.main()
    assert (out / "data.json").read_bytes() == before


def test_swapped_input_aborts_before_publication(tmp_path, monkeypatch):
    import json

    source = tmp_path / "source"
    _toy_runs(source)
    path = source / "meta.json"
    m = json.loads(path.read_text())
    labels = m["example_0"]["v"]
    labels["test_a"], labels["WT"] = labels["WT"], labels["test_a"]
    path.write_text(json.dumps(m))
    out = tmp_path / "invalid"
    monkeypatch.setattr(
        sys, "argv", ["report", str(source), str(out), "--candidate", "example_0"]
    )
    with pytest.raises(ValueError, match="sequence mismatch"):
        report.main()
    assert not out.exists()


def test_incomplete_batch_rejected_before_export(tmp_path, monkeypatch):
    source = tmp_path / "source"
    _toy_runs(source)
    out = tmp_path / "invalid"
    next((source / "results").rglob("*.cif")).unlink()
    monkeypatch.setattr(sys, "argv", ["report", str(source), str(out)])
    with pytest.raises(ValueError, match="Missing models"):
        report.main()
    assert not out.exists()


@pytest.mark.skipif(
    os.environ.get("NANOCOFOLD_BROWSER_TEST") != "1",
    reason="browser opt-in",
)
def test_metric_change_keeps_camera_and_models(toy_report):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"]
        )
        page = browser.new_page(offline=True)
        page.set_default_timeout(5000)
        page.goto((toy_report / "comparison.html").as_uri())
        page.locator("#viewer").scroll_into_view_if_needed()
        page.wait_for_function("viewer && viewer.getModel(0)")
        page.evaluate("""() => {
            const view = viewer.getView();
            view[0] += 3.25;
            viewer.setView(view);
            window.beforeView = viewer.getView().slice();
            window.beforeMol = viewer.getModel(0);
        }""")
        page.locator("#metric").select_option("cdr")
        assert "계산할 수" in page.locator("#plot").inner_text()
        page.locator("#metric").select_option("iptm")
        page.evaluate("""() => new Promise(done =>
            requestAnimationFrame(() => requestAnimationFrame(done)))""")
        assert page.evaluate("viewer.getView()") == page.evaluate("window.beforeView")
        assert page.evaluate("viewer.getModel(0) === window.beforeMol")
        assert page.locator('#plot circle[stroke-width="2.5"]').count() == 2
        browser.close()


@pytest.mark.skipif(
    os.environ.get("NANOCOFOLD_BROWSER_TEST") != "1",
    reason="browser opt-in",
)
def test_deferred_view_draws_latest_pair_only(toy_report):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"]
        )
        page = browser.new_page(viewport={"width": 320, "height": 650}, offline=True)
        page.set_default_timeout(5000)
        page.goto((toy_report / "comparison.html").as_uri())
        assert page.locator("#viewer").bounding_box()["y"] > 650
        page.locator('[data-k="example_2"]').click()
        page.locator("#variant").select_option("other")
        assert page.locator("#focus").is_disabled()
        # A thin strip of the stage may appear when scrolling to the controls.
        page.evaluate("""() => {
            const top = document.getElementById("viewer").getBoundingClientRect().top;
            window.scrollBy(0, top - innerHeight + 16);
        }""")
        page.evaluate("""() => new Promise(done =>
            requestAnimationFrame(() => requestAnimationFrame(() => requestAnimationFrame(done))))""")
        assert 0 < 650 - page.locator("#viewer").bounding_box()["y"] < 32
        assert page.locator("#viewer canvas").count() == 0
        page.evaluate("""() => {
            window.added = [];
            const proto = $3Dmol.GLViewer.prototype, add = proto.addModel;
            proto.addModel = function(text, ...other) {
                window.added.push(text);
                return add.call(this, text, ...other);
            };
        }""")
        page.locator("#viewer").scroll_into_view_if_needed()
        page.wait_for_function("window.added.length >= 2")
        assert page.evaluate("window.added.length") == 2
        assert page.evaluate("window.added[0] === ref.pdb && alt.v === 'other'")
        assert page.evaluate("""window.added[1] ===
            transform(alt.pdb, cp(ref, alt).tf[+document.getElementById('align').value])""")
        assert page.locator("#viewer canvas").is_visible()
        browser.close()


@pytest.mark.skipif(
    os.environ.get("NANOCOFOLD_BROWSER_TEST") != "1",
    reason="browser opt-in",
)
def test_sparse_models_show_chain_traces_instead_of_an_empty_cartoon(toy_report):
    """This fixture has Cα points but no carbonyl O for orienting a ribbon."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"]
        )
        page = browser.new_page(viewport={"width": 1260, "height": 900}, offline=True)
        page.set_default_timeout(5000)
        page.goto((toy_report / "comparison.html").as_uri())
        page.locator("#viewer").scroll_into_view_if_needed()
        page.wait_for_function("viewer && viewer.models.length === 2")
        assert "Cα" in page.locator("#hint").inner_text()
        assert page.evaluate("""viewer.models.every(m => ["A", "B"].every(chain => {
            const atoms = m.selectedAtoms({chain, atom:"CA"});
            return atoms.length > 1 && atoms.every(a => a.style.cartoon.style === "trace");
        }))""")
        browser.close()
