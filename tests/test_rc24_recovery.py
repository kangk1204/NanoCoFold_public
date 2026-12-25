"""Concurrency and fault injection. All services are local or simulated."""

import json
import os
import ssl
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest

from nanocofold import colabfold_msa_acquire as msa
from nanocofold.install import init_workspace
from nanocofold.platform.app import create_app
from test_lab_candidate_permissions import LabAccounts, sign_in
from test_paired_report import _toy_runs, report
from test_precision_environment_ui import idle_platform as _idle_platform, post

idle_platform = _idle_platform

ROOT = Path(__file__).resolve().parents[1]
browser = pytest.mark.skipif(
    os.environ.get("NANOCOFOLD_BROWSER_TEST") != "1", reason="Chromium gate"
)


def settings():
    modes = json.loads((ROOT / "nanocofold/_data/starter-presets.json").read_text())[
        "modes"
    ]
    return {"mode": "complex", "config": modes["complex"]["native_override"]}


def test_concurrent_shared_accounts_track_own_receipts(tmp_path):
    init_workspace(tmp_path)
    lab = LabAccounts(tmp_path)
    lab.activate(lab.initialize_admin(), "test-admin-password")
    users = ["First", "Second", "Third"]
    for name in users:
        lab.set_password(name, "test-password-" + name)
    lab.set_shared("admin", True)
    app = create_app(tmp_path, start_workers=False)
    clients = [sign_in(app, n, "test-password-" + n) for n in users]
    payload = dict(settings(), check_request="1" * 32)

    def submit(c):
        return c.post("/api/environment/check", json=payload).json()["id"]

    try:
        with ThreadPoolExecutor(max_workers=3) as pool:
            ids = list(pool.map(submit, clients))
        assert len(set(ids)) == 3
        for i, c in enumerate(clients):
            assert (
                c.post("/api/environment/status", json=settings()).json()["job_id"]
                == ids[i]
            )
            assert c.get("/api/support?job=" + ids[i]).status_code == 200
            assert c.get("/api/support?job=" + ids[i - 1]).status_code == 404
            other = dict(payload, check_request="2" * 32)
            assert c.post("/api/environment/check", json=other).json()["id"] == ids[i]
            app.state.jobs.store.update(ids[i], state="cancelled", finished=time.time())
            new = c.post("/api/environment/check", json=settings()).json()["id"]
            assert new != ids[i]
            for data in (payload, other):
                assert (
                    c.post("/api/environment/status", json=data).json()["job_id"]
                    == ids[i]
                )
            assert submit(c) == ids[i]
    finally:
        for c in clients:
            c.close()


def test_expire_only_stalled_waiting_checks_and_report_last_tick(idle_platform):
    app, url = idle_platform
    mgr = app.state.jobs
    j = post(app, url, "/api/environment/check", settings())
    mgr._gpu_wait(j, {"reason": "exclusive", "utilization": 0})
    stamp = mgr.store.root / "supervisor.heartbeat"
    stamp.touch()
    old = time.time() - 81660
    os.utime(stamp, (old, old))
    mgr.store.update(j["id"], created=old, gpu_wait_since=old)
    from urllib.request import Request, urlopen

    def summary():
        req = Request(
            url + "/api/support?lang=en&job=" + j["id"],
            headers={"X-Platform-Token": app.state.token},
        )
        with urlopen(req) as response:
            return json.load(response)["summary"]

    assert "QUEUE_STALE" in summary() and "Last queue" in summary()
    mgr._expire_stalled_checks()
    assert mgr.store.get(j["id"])["phase"] == "gpu_wait_timeout"
    assert "QUEUE_STALE" in summary()
    fresh = post(app, url, "/api/environment/check", settings())
    mgr.store.update(fresh["id"], created=old, state="running", started=time.time())
    mgr._expire_stalled_checks()
    assert mgr.store.get(fresh["id"])["state"] == "running"
    stamp.touch()
    assert "QUEUE_STALE" not in summary()


def acquire(tmp, transport):
    with patch.object(msa, "PROVIDER_LOCK_PATH", tmp / ".lock"):
        return msa.acquire_public_monomers(
            tmp,
            ["ACDEFGHIK"],
            approved_public_sequences={"ACDEFGHIK": "public:fixture"},
            allow_network=True,
            transport=transport,
            sleep=lambda _: None,
        )


@pytest.mark.parametrize(
    "error,code,count",
    [
        (ssl.SSLCertVerificationError(1, "private"), "TLS_CERT", 1),
        (ConnectionRefusedError("private"), "REFUSED", 5),
        (OSError("Tunnel connection failed: 407 private"), "HTTP_407", 1),
    ],
)
def test_download_preserves_error(tmp_path, error, code, count):
    complete = msa.Response(200, {}, b'{"status":"COMPLETE","id":"a"}')
    with patch.object(
        msa.OfficialTransport, "_request", side_effect=[complete] + [error] * 5
    ) as req:
        with pytest.raises(msa.MSAAcquisitionError, match="download.*" + code) as info:
            acquire(tmp_path, msa.OfficialTransport())
        assert "private" not in str(info.value) and req.call_count == count + 1


def test_long_retry_after_survives_restart(tmp_path):
    response = msa.Response(429, {"Retry-After": "3600"}, b"")
    with patch.object(msa.OfficialTransport, "_request", return_value=response) as req:
        for _ in range(2):
            with pytest.raises(msa.MSAAcquisitionError, match="429.*UTC"):
                acquire(tmp_path, msa.OfficialTransport())
        assert req.call_count == 1


def test_existing_ticket_download_resumes_without_another_post(tmp_path):
    complete = msa.Response(200, {}, b'{"status":"COMPLETE","id":"a"}')
    limited = msa.Response(429, {"Retry-After": "3600"}, b"")
    with patch.object(
        msa.OfficialTransport,
        "_request",
        side_effect=[complete, limited, ConnectionRefusedError()]
        + [ConnectionRefusedError()] * 4,
    ) as req:
        for _ in range(2):
            with pytest.raises(msa.MSAAcquisitionError, match="429.*UTC"):
                acquire(tmp_path, msa.OfficialTransport())
        assert req.call_count == 2
        with patch.object(msa.time, "time", return_value=time.time() + 3700):
            with pytest.raises(msa.MSAAcquisitionError, match="REFUSED"):
                acquire(tmp_path, msa.OfficialTransport())
        assert [c.args[0] for c in req.call_args_list] == ["POST"] + ["GET"] * 6


def test_four_rejections_recover_only_after_cooldown(tmp_path):
    response = msa.Response(429, {}, b"")
    with patch.object(msa.OfficialTransport, "_request", return_value=response) as req:
        for _ in range(2):
            with pytest.raises(msa.MSAAcquisitionError, match="429"):
                acquire(tmp_path, msa.OfficialTransport())
        assert req.call_count == 4
        future = time.time() + 86400
        with patch.object(msa.time, "time", return_value=future):
            with pytest.raises(msa.MSAAcquisitionError, match="429"):
                acquire(tmp_path, msa.OfficialTransport())
        assert req.call_count == 8
        data = json.loads(next(tmp_path.rglob("ticket.json")).read_text())
        assert data["requests"]["post"] == 8


@pytest.mark.parametrize("bad", ["iptm", "reverse", "pae"])
def test_invalid_report_inputs_never_published(tmp_path, bad):
    src = tmp_path / "synthetic"
    _toy_runs(src)
    if bad == "pae":
        f = next(src.rglob("pae_example_0_WT*.npz"))
        np.savez(f, pae=-np.ones_like(np.load(f)["pae"]))
    else:
        f = next(src.rglob("confidence_example_0_WT*.json"))
        conf = json.loads(f.read_text())
        i, j = ("1", "0") if bad == "iptm" else ("0", "1")
        conf["pair_chains_iptm"][i][j] = 1.37
        f.write_text(json.dumps(conf))
    out = tmp_path / "out"
    res = subprocess.run(
        [sys.executable, report.__file__, str(src), str(out), "--first-position", "31"],
        capture_output=True,
        text=True,
    )
    assert res.returncode and ("PAE" if bad == "pae" else "ipTM") in res.stderr
    assert not (out / "comparison.xlsx").exists()


def open_tab(pw, app, url):
    b = pw.chromium.launch()
    p = b.new_page()
    assert (
        p.request.post(
            url + "/personal/open", headers={"x-start-key": app.state.start_key}
        ).status
        == 204
    )
    return p


@browser
def test_slow_results_do_not_block_startup(idle_platform):
    from playwright.sync_api import sync_playwright, expect

    app, url = idle_platform
    with sync_playwright() as pw:
        p = open_tab(pw, app, url)
        held = []
        p.route("**/api/results", lambda r: held.append(r))
        p.goto(url + "/?lang=ko", wait_until="domcontentloaded")
        expect(p.locator("body")).to_have_attribute(
            "data-startup", "ready", timeout=4500
        )
        expect(p.locator('[data-view="jobs"]')).to_be_enabled()
        assert held
        held[0].continue_()


@browser
def test_missing_check_reply_recovers_exact_timeout(idle_platform):
    from playwright.sync_api import sync_playwright, expect

    app, url = idle_platform
    with sync_playwright() as pw:
        p = open_tab(pw, app, url)
        p.clock.install()
        p.goto(url + "/?lang=ko")
        expect(p.locator("body")).to_have_attribute("data-startup", "ready")
        p.locator('[data-view="environment"]').click()
        replies = []

        def delayed(route):
            replies.append(route.fetch().json()["id"])

        p.route("**/api/environment/check", delayed)
        p.locator("#diagnose-environment").click()
        expect(p.locator("#environment-status")).to_contain_text("접수 중")
        for _ in range(50):
            p.wait_for_timeout(100)
            if replies:
                break
        now = time.time()
        app.state.jobs.store.update(
            replies[0],
            state="failed",
            phase="environment_timeout",
            started=now - 605,
            finished=now,
            environment_timeout=True,
        )
        p.clock.fast_forward(35000)
        expect(p.locator("#environment-status")).to_contain_text("점검 시간")
        expect(p.locator("#diagnose-environment")).to_be_enabled()
        p.locator("#environment-support").click()
        expect(p.locator("#support-text")).to_contain_text("점검 시간")
        assert len(replies) == 1


@browser
def test_old_batch_response_cannot_restore_submit(idle_platform):
    from playwright.sync_api import sync_playwright, expect

    app, url = idle_platform
    with sync_playwright() as pw:
        p = open_tab(pw, app, url)
        batch = {
            "id": "e" * 32,
            "name": "Review",
            "review_sha256": "review",
            "rows": [{"id": "one", "job_id": None}],
        }
        latest = dict(
            batch,
            selected=["one"],
            rows=[
                {
                    "id": "one",
                    "job_id": "a" * 32,
                    "job": {
                        "id": "a" * 32,
                        "state": "complete",
                        "name": "A",
                        "kind": "analysis",
                        "phase": "complete",
                    },
                }
            ],
        )
        pending = []

        def delay(route):
            if route.request.url.endswith("/api/batches"):
                route.fulfill(json={"batches": [batch]})
            elif not pending:
                route.fulfill(json=batch)
                pending.append(None)
            else:
                pending.append(route)

        p.route("**/api/batches**", delay)
        p.clock.install()
        p.goto(url + "/?view=batch&lang=ko")
        expect(p.locator("body")).to_have_attribute("data-startup", "ready")
        p.locator("#batch-history button").click()
        expect(p.locator("#batch-next-step")).to_contain_text("미제출")
        for _ in range(2):
            p.clock.fast_forward(4100)
            p.wait_for_timeout(250)
        assert len(pending) == 2  # only one automatic GET at a time
        p.locator("#batch-refresh").click()
        p.wait_for_timeout(250)
        pending[2].fulfill(json=latest)
        expect(p.locator("#batch-submit")).to_be_disabled()
        pending[1].fulfill(json=batch)
        p.wait_for_timeout(250)
        expect(p.locator("#batch-next-step")).to_contain_text("제출했습니다")
        expect(p.locator("#batch-submit")).to_be_disabled()
