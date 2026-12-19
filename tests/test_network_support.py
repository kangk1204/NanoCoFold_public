"""Support reports are passive. All transports and job folders below are isolated."""
import errno
import json
import socket
import ssl
import subprocess
import sys
import urllib.error
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from nanocofold import network_support as support
from nanocofold.platform.app import create_app
from nanocofold.platform.jobs import JobStore

SECRET = "https://bnc-user:private@internal.example:8118/path?token=TOPSECRET"
ID = "abcdef0123456789" * 2


def record(**kwargs):
    return dict(dict(id=ID, state="failed", kind="analysis", mode="complex", started=100,
                     created=98, updated=122, finished=122, phase="failed", name=SECRET,
                     error=SECRET, config_path=SECRET, log_path=SECRET), **kwargs)


def log(root, text):
    path = root / ".nanocofold/jobs" / ID / "worker.log"
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(text)
    return path


def private(text):
    assert all(key not in text for key in ["bnc-user", "internal.example", "TOPSECRET", ID,
                                            "PRIVATESEQUENCE", "192.168.1.2", "/Users/"])


@pytest.mark.parametrize("exc,reason", [
    (socket.gaierror(-2, SECRET), "DNS"),
    (ssl.SSLCertVerificationError(1, SECRET), "TLS_CERT"),
    (ssl.SSLError(1, SECRET), "TLS"),
    (urllib.error.URLError(OSError("Tunnel connection failed: 407 Proxy Authentication Required " + SECRET)), "HTTP_407"),
    (urllib.error.HTTPError(SECRET, 429, "Slow", {}, None), "HTTP_429"),
    (urllib.error.HTTPError(SECRET, 403, "No", {}, None), "HTTP_403"),
    (socket.timeout(SECRET), "TIMEOUT"),
    (ConnectionRefusedError(SECRET), "REFUSED"),
    (ConnectionResetError(SECRET), "RESET"),
    (OSError(errno.ENETUNREACH, SECRET), "NO_ROUTE"),
    (OSError(28, SECRET), None),
    (ValueError("GPU worker timeout"), None),
])
def test_typed_failures(exc, reason):
    assert support.network_code(exc) == reason


def test_real_transport_layer_retains_cause_without_request(monkeypatch, capsys, tmp_path):
    from nanocofold.colabfold_msa_acquire import OfficialTransport
    import http.client
    def reject(self):
        raise ssl.SSLCertVerificationError(1, SECRET)
    monkeypatch.setattr(http.client.HTTPSConnection, "connect", reject)
    with pytest.raises(ssl.SSLCertVerificationError):
        OfficialTransport().request("POST","/ticket/msa", data={"q": "PRIVATESEQUENCE"})
    out = capsys.readouterr().err
    private(out)
    assert "TLS_CERT" in out and "MSA" in out
    log(tmp_path, SECRET + "\n" + out)
    text = support.summary(tmp_path, record(), "ko")
    assert "TLS_CERT" in text and "인증서" in text and "MSA" in text
    private(text)


def test_gpu_wait_has_priority_over_earlier_log(tmp_path):
    log(tmp_path, "urllib.error.URLError: certificate verify failed\n" + SECRET)
    report = support.summary(tmp_path, record(kind="diagnostics", started=None, environment_only=True,
        phase="gpu_wait_timeout", gpu_wait_seconds=600, gpu_reading={"reason":"exclusive","owner":SECRET}), "ko")
    assert "600" in report and "단독" in report and "시작 전" in report
    assert "TLS_CERT" not in report
    private(report)


def test_proxy_and_non_network_and_no_cross_attempt(tmp_path):
    path=log(tmp_path, "urllib.error.URLError: <urlopen error Tunnel connection failed: 407 "+SECRET+">\n")
    summary=support.summary(tmp_path,record(),"en")
    assert "HTTP_407" in summary and "proxy" in summary.lower()
    private(summary)
    path.write_text(path.read_text()+"[platform] analysis "+ID+" · complex · mock=False\nGPU timeout\n")
    report=support.summary(tmp_path, record(),"en")
    assert "HTTP_407" not in report and "TIMEOUT" not in report
    path.write_text("requests.exceptions.SSLError: CERTIFICATE_VERIFY_FAILED "+SECRET)
    assert "TLS_CERT" in support.summary(tmp_path,record(),"ko")
    assert "TLS_CERT" not in support.summary(tmp_path,record(state="complete"),"ko").splitlines()[0]
    path.rename(tmp_path/"escape")
    path.symlink_to(tmp_path/"escape")
    assert "TLS_CERT" not in support.summary(tmp_path,record(),"ko")


def test_api_and_standalone_dont_export_raw_fields_or_connect(tmp_path, monkeypatch):
    app=create_app(tmp_path,start_workers=False)
    app.state.jobs.store.insert(record())
    log(tmp_path,"socket.gaierror: [Errno -2] Name or service not known "+SECRET+"\n")
    monkeypatch.setenv("HTTPS_PROXY", SECRET)
    with TestClient(app,base_url="http://127.0.0.1") as client:
        assert client.get("/api/support?job="+ID).status_code==403
        client.headers['x-platform-token']=app.state.token
        monkeypatch.setattr(socket,"create_connection",lambda *a,**k:pytest.fail("network probe"))
        r = client.get("/api/support?job="+ID+"&lang=en")
        assert r.status_code==200 and "DNS" in r.json()["summary"]
        assert "no-store" in r.headers["cache-control"]
        private(r.text)
        assert client.get("/api/support?job=../bad").status_code in [400,404,422]
        assert client.get("/assets/network-support.js").status_code==200
    proc = subprocess.run([sys.executable,"-B",support.__file__],cwd=tmp_path,
                          capture_output=True,text=True,timeout=5,check=True)
    files=list(tmp_path.glob("NanoCoFold*.txt"))
    assert len(files)==1 and "DNS" in files[0].read_text() and "DNS" in proc.stdout
    assert files[0].stat().st_mode & 0o077 == 0
    private(proc.stdout+files[0].read_text())


def test_lab_cli_does_not_mix_users(tmp_path):
    JobStore(tmp_path).insert(record(researcher="other"))
    log(tmp_path,"socket.gaierror: [Errno -2] Name or service not known\n")
    (tmp_path/".nanocofold/lab-enabled").touch()
    output=subprocess.run([sys.executable,"-B",support.__file__],cwd=tmp_path,
                          capture_output=True,text=True,timeout=5)
    assert "DNS" not in output.stdout and "계정" in output.stdout


def test_rcsb_api_error_preserves_cause_but_not_url(tmp_path, monkeypatch, capsys):
    app=create_app(tmp_path, start_workers=False)
    def denied(*a,**kw):
        raise urllib.error.HTTPError(SECRET,407,"proxy secret",{},None)
    monkeypatch.setattr("urllib.request.urlopen",denied)
    with TestClient(app,base_url="http://127.0.0.1") as client:
        client.headers["x-platform-token"]=app.state.token
        response=client.post("/api/inputs/load", json={"pdb_id":"1abc"})
        assert response.status_code==400
        assert response.json()["network"]["code"]=="HTTP_407"
        assert "프록시" in response.json()["error"]
        assert "DOWNLOAD HTTP_407" in capsys.readouterr().err
        private(response.text)


def test_model_download_403_recorded_once_without_credentials(tmp_path,monkeypatch,capsys):
    from nanocofold.install import _download
    def denied(*a,**kw):
        raise urllib.error.HTTPError(SECRET,403,"Denied",{},None)
    monkeypatch.setattr("urllib.request.urlopen",denied)
    with pytest.raises(RuntimeError):
        _download({"sha256":"0"*64,"url":SECRET},tmp_path/"model")
    data=capsys.readouterr().err
    private(data)
    assert data.count("MODEL DOWNLOAD HTTP_403")==1


def test_scoped_support_denies_shared_and_admin(tmp_path,monkeypatch):
    from nanocofold.platform.lab import LabAccounts
    from test_lab_candidate_permissions import sign_in
    monkeypatch.setenv("HOME",str(tmp_path/"home"))
    ws=tmp_path/"work"
    lab=LabAccounts(ws)
    lab.activate(lab.initialize_admin(),"safe-password-for-test")
    lab.set_password("First","local-password-1")
    lab.set_password("Second","local-password-2")
    lab.set_shared("admin",True)
    app=create_app(ws,start_workers=False)
    app.state.jobs.store.insert(record(researcher="First"))
    for name,pw,status in [("First","local-password-1",200),("Second","local-password-2",404),
                           ("admin","safe-password-for-test",404)]:
        client=sign_in(app,name,pw)
        try:
            response=client.get("/api/support?job="+ID)
            assert response.status_code==status
            private(response.text)
        finally:
            client.close()


@pytest.mark.parametrize("number,reason",[(9,"TLS_NOT_YET_VALID"),(10,"TLS_EXPIRED"),(20,"TLS_ISSUER"),(62,"TLS_HOSTNAME")])
def test_certificate_reasons(number,reason):
    exc=ssl.SSLCertVerificationError(1,SECRET)
    exc.verify_code=number
    assert support.network_code(urllib.error.URLError(exc))==reason


def test_finished_diagnostic_can_still_have_a_missing_requirement(tmp_path):
    job=record(kind="diagnostics",state="complete",phase="complete",diagnostics={"ok":False,"checks":[
        {"name":"boltz2.weights","ok":False,"required":True, "evidence":SECRET},
        {"name":SECRET,"ok":False,"required":True},
        {"name":"gpu","ok":False,"required":False}]})
    result=support.summary(tmp_path,job)
    assert "필수 점검 미통과" in result and "boltz2 모델 파일" in result and "GPU 인식" not in result
    private(result)


def test_slow_gpu_has_concrete_evidence(tmp_path):
    data=support.summary(tmp_path,record(kind="diagnostics",state="queued",phase="waiting_for_gpu",
       gpu_reading={"reason":"capacity","utilization":0,"available_mib":128,"job_mib":2048,"user":SECRET}))
    assert "GPU_CAPACITY" in data and "0%" in data and "128 / 2048 MiB" in data
    private(data)


def test_standalone_log_and_limited_size(tmp_path):
    file=tmp_path/"test.log"
    file.write_text("socket.gaierror: [Errno -2] "+SECRET+"\n"+"x"*150000+"\ncurl: (60) "+SECRET)
    out=subprocess.run([sys.executable,"-B",support.__file__,"--log",str(file)],cwd=tmp_path,
                       capture_output=True,text=True,timeout=5,check=True)
    assert "TLS_CERT" in out.stdout and "DNS" not in out.stdout
    private(out.stdout)


def test_resume_with_stale_log_does_not_report_old_failure(tmp_path):
    log(tmp_path,"[platform] analysis "+ID+" · complex · mock=False\nconnection refused 192.168.1.2\n")
    text=support.summary(tmp_path,record(state="queued", started=None, phase="queued",history=[{}],resume=True))
    assert "REFUSED" not in text


def test_success_status_with_html_sign_in_page_is_not_a_pdb_number_error(tmp_path, monkeypatch, capsys):
    import io
    app = create_app(tmp_path, start_workers=False)
    body = ("  <!DOCTYPE html><html>" + SECRET + "</html>").encode()
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **kw: io.BytesIO(body))
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.headers["x-platform-token"] = app.state.token
        response = client.post("/api/inputs/load", json={"pdb_id": "1abc"})
        assert response.status_code == 400
        assert response.json()["network"]["code"] == "UNEXPECTED_HTML"
        assert "웹페이지" in response.json()["error"]
        event = capsys.readouterr().err
        assert "PDB DOWNLOAD UNEXPECTED_HTML" in event
        private(response.text + event)


def test_html_observation_retains_transport_response_and_download_hash_check(tmp_path, monkeypatch, capsys):
    import io
    from nanocofold.install import _download
    from nanocofold.colabfold_msa_acquire import OfficialTransport, Response
    body = ("<HTML lang=en>" + SECRET + "</HTML>").encode()
    received = Response(200, {}, body)
    transport = OfficialTransport()
    monkeypatch.setattr(transport, "_request", lambda *a: received)
    assert transport.request("GET", "/ticket/abc") is received
    out = capsys.readouterr().err
    assert "MSA POLL UNEXPECTED_HTML" in out
    private(out)

    class Download(io.BytesIO):
        headers = {}
        def getcode(self):
            return 200

    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **kw: Download(body))
    with pytest.raises(ValueError, match="해시 불일치"):
        _download({"sha256": "0"*64, "url": SECRET}, tmp_path/"model")
    assert not (tmp_path/"model").exists()
    out = capsys.readouterr().err
    assert "MODEL DOWNLOAD UNEXPECTED_HTML" in out
    private(out)
    assert not support.is_html(b"\x1f\x8b<HTML>")
    assert not support.is_html(b'{"detail":"<html>"}')


def test_attempt_journal_survives_long_worker_log_and_stays_private(tmp_path):
    target = log(tmp_path, "output" * 30000)
    job = record()
    with support.record_attempt(tmp_path, job):
        with support.transfer("PDB", "LOOKUP", url=SECRET) as event:
            event["status"] = 407
        for _ in range(70):
            with support.transfer("MSA", "POLL") as event:
                event["error"] = "TIMEOUT"
        with support.transfer("MODEL", "DOWNLOAD") as event:
            event["error"] = SECRET
    journal, = target.parent.glob("network-*.log")
    assert journal.stat().st_mode & 0o077 == 0
    assert journal.stat().st_size < 16384
    private(journal.read_text())
    for lang in ("ko", "en"):
        text = support.summary(tmp_path, job, lang)
        private(text)
        assert "HTTP_407" in text and "TIMEOUT" in text and "71" in text
    assert "HTTP_407" not in support.summary(tmp_path, record(started=202,history=[{}]))
    assert "TIMEOUT" not in support.summary(tmp_path, record(phase="waiting_for_gpu"))


def test_attempt_journal_untrusted_marker_and_link_are_ignored(tmp_path):
    parent = log(tmp_path, "").parent
    with support.record_attempt(tmp_path, record()):
        with support.transfer("PDB","LOOKUP") as event:
            event["status"] = 407
    path, = parent.glob("network-*.log")
    path.write_text(SECRET)
    private(support.summary(tmp_path, record()))
    path.unlink()
    other = tmp_path / "other"
    other.write_text(SECRET)
    path.symlink_to(other)
    with support.record_attempt(tmp_path, record()):
        with support.transfer("PDB","LOOKUP") as event:
            event["status"] = 403
    assert other.read_text() == SECRET
    private(support.summary(tmp_path, record()))
