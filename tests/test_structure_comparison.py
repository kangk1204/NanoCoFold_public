"""Saved-structure comparisons run without GPU engines or a live PDB request."""
import http.client
import subprocess
from pathlib import Path

from test_exception_ui_browser import exception_app as comparison_app  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]


def test_saved_structure_comparisons():
    subprocess.run(["node", "--test", str(ROOT / "tests/test_structure_assessment.mjs")], check=True)


def test_reference_lookup_and_local_assets(comparison_app, monkeypatch):
    import httpx

    app, url = comparison_app
    calls = []

    class Response:
        status = 200

        def read(self, size):
            assert size == 32 * 1024 * 1024 + 1
            return b"data_mock\n#"

    class Connection:
        def __init__(self, host, timeout):
            assert host == "files.rcsb.org" and timeout > 0

        def request(self, method, path):
            calls.append((method, path))

        def getresponse(self):
            return Response()

        def close(self):
            pass

    monkeypatch.setattr(http.client, "HTTPSConnection", Connection)
    with httpx.Client(base_url=url, trust_env=False) as client:
        for name in ("structure_assessment.js", "structure_comparison.js", "comparison-workbook.js"):
            assert client.get("/assets/" + name).content == (ROOT / "nanocofold/templates" / name).read_bytes()
        path = "/api/comparison/reference/"
        assert client.get(path + "4KRL").status_code == 403
        client.headers["X-Platform-Token"] = app.state.token
        assert client.get(path + "BAD").status_code == 400
        assert client.get(path + "4krl").text == "data_mock\n#"
        assert calls == [("GET", "/download/4KRL.cif")]
        Response.status = 302
        assert client.get(path + "4KRL").status_code == 502
