"""Synthetic HTTP failures only. Never open sockets or use the account's cache."""
import gzip
import hashlib
import http.client
import io
import json
import socket
import sqlite3
import ssl
import tarfile
import urllib.error
import urllib.request

import pytest
from fastapi.testclient import TestClient
from nanocofold import colabfold_msa_acquire as msa
from nanocofold import install, network_support as support
from nanocofold.platform.app import create_app


@pytest.fixture(autouse=True)
def offline(tmp_path, monkeypatch):
    monkeypatch.setattr(socket, "create_connection", lambda *a, **kw: pytest.fail("unexpected socket"))
    monkeypatch.setattr(msa, "PROVIDER_LOCK_PATH", tmp_path / ".lock")
    monkeypatch.setattr(urllib.request, "getproxies", lambda: {})
    monkeypatch.setattr(urllib.request, "proxy_bypass", lambda host: False)


def acquire(tmp_path, transport=None, online=True):
    return msa.acquire_public_monomers(tmp_path, ["ACDEFGHIK"],
        approved_public_sequences={"ACDEFGHIK": "public:fixture"},
        allow_network=online, transport=transport, sleep=lambda _: None)


class Script:
    def __init__(self, *responses):
        self.calls = []
        self.responses = iter(responses)

    def request(self, method, path, **kw):
        self.calls.append((method, path))
        return next(self.responses)


COMPLETE = msa.Response(200, {}, b'{"status":"COMPLETE","id":"a"}')


def archive():
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w:gz") as tar:
        for name in msa.ARCHIVE_NAMES:
            data = b">101\nACDEFGHIK\n>row\nYCDEFGHIK\n"
            member = tarfile.TarInfo(name)
            member.size = len(data)
            tar.addfile(member, io.BytesIO(data))
    return msa.Response(200, {}, output.getvalue())


@pytest.mark.parametrize("error,expected", [
    (ssl.SSLCertVerificationError(1, "SECRET"), "TLS_CERT"),
    (ConnectionRefusedError("SECRET"), "REFUSED"),
    (socket.gaierror("SECRET"), "DNS"),
    (TimeoutError("SECRET"), "TIMEOUT"),
    (OSError("Tunnel connection failed: 407 SECRET"), "HTTP_407"),
])
def test_known_preflight_failure_can_resume(tmp_path, monkeypatch, capsys, error, expected):
    def fail(self):
        raise error
    monkeypatch.setattr(http.client.HTTPSConnection, "connect", fail)
    for _ in range(5):
        with pytest.raises(msa.MSAAcquisitionError, match="다시 시도") as info:
            acquire(tmp_path)
        receipt = json.loads(next(tmp_path.rglob("ticket.json")).read_text())
        assert receipt["status"] == "new" and receipt["requests"]["post"] == 0
        out = capsys.readouterr().err
        assert expected in out and "SECRET" not in out + str(info.value)
    script = Script(COMPLETE, archive())
    acquire(tmp_path, script)
    assert script.calls == [("POST", "/ticket/msa"), ("GET", "/result/download/a")]


def test_same_refusal_after_request_start_is_uncertain(tmp_path, monkeypatch):
    from unittest.mock import Mock
    connection = Mock()
    connection.request.side_effect = ConnectionRefusedError("SECRET")
    monkeypatch.setattr(msa, "_connection", lambda _: (connection, False))
    for _ in range(2):
        with pytest.raises(msa.UncertainSubmission):
            acquire(tmp_path)
    assert connection.request.call_count == 1


@pytest.mark.parametrize("status", [403, 407, 500, 200])
def test_response_ambiguity_still_blocks_post(tmp_path, status):
    script = Script(msa.Response(status, {}, b"<html>"))
    for _ in range(2):
        with pytest.raises(msa.UncertainSubmission):
            acquire(tmp_path, script)
    assert len(script.calls) == 1


def test_proxy_auth_confined_to_tunnel_and_bypass(monkeypatch, capsys):
    from unittest.mock import Mock
    raw = "http://user:p%40ss@private.invalid:9876"
    monkeypatch.setattr(urllib.request, "getproxies", lambda: {"https": raw})
    conn, proxied = msa._connection(1)
    assert proxied and conn.host == "private.invalid" and conn.port == 9876
    assert conn._tunnel_host == msa.HOST and conn._tunnel_port == 443
    assert conn._context.check_hostname and conn._context.verify_mode == ssl.CERT_REQUIRED
    assert conn._tunnel_headers["Proxy-Authorization"] == "Basic dXNlcjpwQHNz"
    client = Mock()
    client.getresponse.side_effect = TimeoutError("SECRET")
    with monkeypatch.context() as patch:
        patch.setattr(http.client, "HTTPSConnection", lambda *a, **kw: client)
        with pytest.raises(TimeoutError):
            msa.OfficialTransport().request("POST", "/ticket/msa", data={"q":"SECRET"})
    assert "Proxy-Authorization" not in client.request.call_args.kwargs["headers"]
    out = capsys.readouterr().err
    assert all(s not in out for s in ("SECRET", "private.invalid", "dXNlcjpwQHNz"))
    monkeypatch.setattr(urllib.request, "proxy_bypass", lambda host: host == msa.HOST)
    conn, proxied = msa._connection(1)
    assert not proxied and conn.host == msa.HOST and not conn._tunnel_host


@pytest.mark.parametrize("proxy", ["https://private.invalid", "socks5://private.invalid", "http://:99", "bad:port"])
def test_invalid_proxy_never_connects_direct(tmp_path, monkeypatch, capsys, proxy):
    monkeypatch.setattr(urllib.request, "getproxies", lambda: {"https": proxy})
    with pytest.raises(msa.MSAAcquisitionError):
        acquire(tmp_path)
    out = capsys.readouterr().err
    assert "PROXY" in out and proxy not in out


def test_dead_proxy(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(urllib.request, "getproxies", lambda: {"https": "http://private.invalid:123"})
    def fail(self):
        raise ConnectionRefusedError()
    monkeypatch.setattr(http.client.HTTPSConnection, "connect", fail)
    with pytest.raises(msa.MSAAcquisitionError):
        acquire(tmp_path)
    assert "SUBMIT PROXY" in capsys.readouterr().err


@pytest.mark.parametrize("body", [b"", b"<html>login", gzip.compress(b"broken")[:-2]])
@pytest.mark.parametrize("legacy", [True, False])
def test_bad_archive_recovers_via_get_only(tmp_path, body, legacy):
    script = Script(COMPLETE, msa.Response(200, {}, body))
    with pytest.raises(msa.MSAAcquisitionError):
        acquire(tmp_path, script)
    receipt = next(tmp_path.rglob("ticket.json"))
    path = receipt.parent / "out.tar.gz"
    assert not path.exists()
    if legacy:
        state = json.loads(receipt.read_text())
        state["archive_sha256"] = hashlib.sha256(body).hexdigest()
        receipt.write_text(json.dumps(state))
        path.write_bytes(body)
    retry = Script(archive())
    with pytest.raises(msa.MSAAcquisitionError):
        acquire(tmp_path, retry, False)
    assert not retry.calls
    acquire(tmp_path, retry)
    assert retry.calls == [("GET", "/result/download/a")]


@pytest.mark.parametrize("body,expected", [
    (TimeoutError("SECRET"), "TIMEOUT"), (b"", "INVALID_RESPONSE"),
    (gzip.compress(b""), "INVALID_RESPONSE"), (gzip.compress(b"data")[:-2], "INVALID_RESPONSE"),
    (gzip.compress(b"truncated", mtime=0), "INVALID_RESPONSE"),
])
def test_pdb_invalid_response_never_published(tmp_path, monkeypatch, body, expected):
    def respond(*a, **kw):
        if isinstance(body, Exception):
            raise body
        response = io.BytesIO(body)
        if body == gzip.compress(b"truncated", mtime=0):
            response.headers = {"Content-Length": "4096"}
        return response
    monkeypatch.setattr(urllib.request, "urlopen", respond)
    app = create_app(tmp_path, start_workers=False)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.headers["x-platform-token"] = app.state.token
        response = client.post("/api/inputs/load", json={"pdb_id":"1abc"})
        assert response.status_code == 400
        assert response.json()["network"]["code"] == expected
        assert "SECRET" not in response.text
    assert not list(tmp_path.rglob("*.cif.gz"))


@pytest.mark.parametrize("line,expected", [
    ("[오류] Overlapping MSA submission outcome is uncertain; automatic POST retry is disabled", "MSA_UNCERTAIN"),
    ("[오류] MSA submission may have reached the service; preserved uncertain receipt, no automatic POST retry", "MSA_UNCERTAIN"),
    ("curl: (22) The requested URL returned error: 407", "HTTP_407"),
    ("curl: (7) Failed to connect to server", "CONNECT"),
    ("curl: (56) CONNECT tunnel failed, response 407", "HTTP_407"),
    ("fatal: unable to access 'SECRET': SSL certificate problem: self signed certificate", "TLS_CERT"),
    ("fatal: unable to access 'SECRET': Could not resolve proxy: private.invalid", "PROXY"),
    ("  ╰─▶ invalid peer certificate: UnknownIssuer", "TLS_CERT"),
    ("requests.exceptions.Timeout: Read timed out.", "TIMEOUT"),
    ("socket.timeout: timed out", "TIMEOUT"),
    ("candidate: a_certificate_verify_failed_b", None),
    ("[오류] 후보명 abc.certificate_verify_failed.1", None),
    ("[오류] 후보명 abc-certificate_verify_failed-1", None),
    ("candidate: certificate_verify_failed", None),
    ("[result] candidate=my.http:407", None),
    ("GPU timeout", None),
])
def test_legacy_evidence_only(line, expected):
    assert support._events(line) == ([(expected, "LOG")] if expected else [])


@pytest.mark.parametrize("wal", [False, True])
def test_standalone_does_not_create_db_files(tmp_path, wal):
    db = tmp_path / ".nanocofold/jobs.sqlite3"
    db.parent.mkdir()
    conn = sqlite3.connect(db)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE jobs (payload TEXT, updated REAL)")
        conn.execute("INSERT INTO jobs VALUES (?,1)", (json.dumps({"state":"failed","error":"curl: (7)"}),))
        conn.commit()
        if not wal:
            conn.close()
        before = sorted(path.name for path in db.parent.iterdir())
        assert "CONNECT" in support._local_summary(tmp_path)
        assert before == sorted(path.name for path in db.parent.iterdir())
    finally:
        conn.close()


def test_model_tls_requires_configuration(tmp_path, monkeypatch, capsys):
    def fail(*args, **kw):
        error = ssl.SSLCertVerificationError(1, "SECRET")
        error.verify_code = 19
        raise urllib.error.URLError(error)
    monkeypatch.setattr(urllib.request, "urlopen", fail)
    monkeypatch.setattr(install.time, "sleep", lambda _: pytest.fail("retry"))
    with pytest.raises(RuntimeError, match="TLS_ISSUER") as caught:
        install._download({"url":"https://private.invalid", "sha256":"0"*64}, tmp_path / "model")
    output = capsys.readouterr()
    assert "SECRET" not in output.err + output.out + str(caught.value)


def test_installer_digest_precedes_script_execution(tmp_path, monkeypatch):
    import subprocess
    from pathlib import Path
    from scripts import install_runtime as bootstrap
    monkeypatch.setattr(bootstrap, "ROOT", tmp_path)
    monkeypatch.setattr(bootstrap.shutil, "which", lambda name, **kw: None if name == "uv" else name)
    def download(args, **kw):
        assert args[0] == "curl"
        Path(args[-1]).write_bytes(b"untrusted")
    monkeypatch.setattr(bootstrap.subprocess, "run", download)
    monkeypatch.setattr(bootstrap, "run_uv_installer", lambda *a, **kw: pytest.fail("unexpected execution"))
    with pytest.raises(ValueError, match="SHA-256"):
        bootstrap.ensure_uv({"NANOCOFOLD_UV_INSTALLER_SHA256":"0"*64})
    for name, code, hint in [("curl",22,"407"), ("curl",60,"TLS_CERT"), ("uv",1,"UV_SYSTEM_CERTS")]:
        message = bootstrap.install_error(subprocess.CalledProcessError(code, [name, "SECRET"]))
        assert hint in message and "SECRET" not in message


def test_network_docs_cover_model_hosts():
    from pathlib import Path
    from urllib.parse import urlsplit
    root = Path(__file__).resolve().parents[1]
    assets = json.loads((root / "nanocofold/_data/model-assets.json").read_text())["assets"]
    hosts = {urlsplit(asset["url"]).hostname for asset in assets.values()}
    for name in ("NETWORK.md", "NETWORK.ko.md"):
        doc = (root / "docs" / name).read_text()
        assert all(host in doc for host in hosts)
