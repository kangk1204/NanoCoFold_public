"""Real API/UI failure paths; no workers, GPU probing or inference are started."""
import json
import os
import socket
import subprocess
import threading
import time
from pathlib import Path
from urllib.request import Request, urlopen

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_environment_ui_state_and_translation_contracts():
    subprocess.run(["node", "--test", str(ROOT / "tests/precision_environment_ui_contract.mjs")],
                   check=True, capture_output=True, text=True)


@pytest.fixture
def idle_platform(tmp_path):
    import uvicorn
    from nanocofold.install import init_workspace
    from nanocofold.platform.app import create_app
    init_workspace(tmp_path)
    app = create_app(tmp_path, start_workers=False)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        for _ in range(100):
            if server.started:
                break
            time.sleep(.05)
        assert server.started
        yield app, f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        assert not thread.is_alive()


def post(app, url, path, payload):
    request = Request(url + path, data=json.dumps(payload).encode(), headers={
        "Content-Type": "application/json", "X-Platform-Token": app.state.token})
    with urlopen(request) as response:
        return json.load(response)


@pytest.mark.skipif(os.environ.get("NANOCOFOLD_BROWSER_TEST") != "1", reason="Real Chromium UI gate")
def test_pending_and_failed_environment_receipts_survive_reload(idle_platform):
    from playwright.sync_api import expect, sync_playwright
    app, url = idle_platform
    presets = json.loads((ROOT / "nanocofold/_data/starter-presets.json").read_text())
    payload = {"mode": "complex", "config": presets["modes"]["complex"]["native_override"]}
    job = post(app, url, "/api/environment/check", payload)
    posts = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--enable-unsafe-swiftshader"])
        page = browser.new_page()
        page.on("request", lambda request: posts.append(request.url) if request.method == "POST" else None)
        for state in ("queued", "running", "cancelling", "failed", "interrupted", "cancelled"):
            app.state.jobs.store.update(job["id"], state=state, diagnostics=None)
            status = post(app, url, "/api/environment/status", payload)
            assert status["ready"] is False and not status["diagnostics"]
            assert page.request.post(url.rstrip("/")+"/personal/open",headers={"x-start-key":app.state.start_key}).status == 204
            page.goto(url)
            expect(page.locator("body")).to_have_attribute("data-startup", "ready")
            expect(page.locator('[data-view="results"]')).to_be_enabled()
            page.locator('[data-view="results"]').click()
            expect(page.locator("#view-results")).to_be_visible()
            page.locator('[data-view="environment"]').click()
            expect(page.locator("#view-environment")).to_be_visible()
            if state in {"queued", "running", "cancelling"}:
                expect(page.locator("#diagnose-environment")).to_be_disabled()
            else:
                expect(page.locator("#diagnose-environment")).to_be_enabled()
            expect(page.locator("#start-job")).to_be_disabled()
            page.locator("#language-select").select_option("ko")
            if state in {"cancelled", "interrupted"}:
                expect(page.locator("#environment-status")).to_contain_text("취소" if state == "cancelled" else "중단")
            page.locator("#language-select").select_option("en")
            if state in {"cancelled", "interrupted"}:
                expect(page.locator("#environment-status")).to_contain_text(state)
        browser.close()
    assert not any(path.endswith(("/api/jobs", "/api/diagnostics", "/api/environment/check")) for path in posts)
    assert len(app.state.jobs.store.list()) == 1


@pytest.mark.skipif(os.environ.get("NANOCOFOLD_BROWSER_TEST") != "1", reason="Real Chromium UI gate")
def test_environment_status_error_does_not_block_existing_result_navigation(idle_platform):
    from playwright.sync_api import expect, sync_playwright
    app, url = idle_platform
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--enable-unsafe-swiftshader"])
        page = browser.new_page()
        page.route("**/api/environment/status", lambda route: route.fulfill(status=503, json={"error": "Readiness temporarily unavailable"}))
        assert page.request.post(url.rstrip("/")+"/personal/open",headers={"x-start-key":app.state.start_key}).status == 204
        page.goto(url)
        expect(page.locator("body")).to_have_attribute("data-startup", "ready")
        page.locator('[data-view="results"]').click()
        expect(page.locator("#view-results")).to_be_visible()
        expect(page.locator("#start-job")).to_be_disabled()
        browser.close()
    assert app.state.jobs.store.list() == []


@pytest.mark.skipif(os.environ.get("NANOCOFOLD_BROWSER_TEST") != "1", reason="Real Chromium UI gate")
def test_job_details_offer_preparation_only_for_passed_diagnostics(idle_platform):
    from playwright.sync_api import expect, sync_playwright
    app, url = idle_platform
    job = app.state.jobs.create({"mode": "design", "environment_only": True}, kind="diagnostics")
    failed = {"ok":False, "checks":[{"name":"chai1.env_imports", "required":True, "ok":False},
                                    {"name":"gpu", "required":True, "ok":True}]}
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        for state, diag in [("complete", failed), ("queued", None), ("running", None),
                            ("cancelled", None), ("failed", None), ("complete", None),
                            ("complete", {"ok":True, "checks":[]})]:
            app.state.jobs.store.update(job["id"], state=state, phase=state, diagnostics=diag)
            for lang in ("ko", "en"):
                assert page.request.post(url.rstrip("/")+"/personal/open",headers={"x-start-key":app.state.start_key}).status == 204
                page.goto(url + "/?lang=" + lang)
                expect(page.locator("body")).to_have_attribute("data-startup", "ready")
                page.locator('[data-view="jobs"]').click()
                page.locator("#job-list .job-row").click()
                expect(page.locator("#job-title")).to_have_text("환경 확인" if lang == "ko" else "Environment check")
                success = state == "complete" and diag is not None and diag["ok"]
                go = page.locator("#job-actions").get_by_role("button", name="분석 준비하기" if lang == "ko" else "Prepare analysis")
                expect(go).to_have_count(1 if success else 0)
                if state == "complete" and diag is failed:
                    details = page.locator("#job-actions details")
                    details.locator("summary").click()
                    expect(details).to_contain_text("Chai-1")
                    expect(details).not_to_contain_text("NVIDIA GPU")
                if state == "complete" and diag is None:
                    expect(page.locator("#job-detail")).to_contain_text("점검 결과 미기록" if lang == "ko" else "Check result not recorded")
        browser.close()


def test_installation_help_matches_core_and_all_engine_profiles():
    from html.parser import HTMLParser
    from nanocofold.install import PROFILES
    class Text(HTMLParser):
        def __init__(self):
            super().__init__()
            self.parts = []
        def handle_data(self, data):
            self.parts.append(data)
    text = Text()
    text.feed((ROOT / "nanocofold/templates/platform.html").read_text())
    help_text = " ".join(" ".join(text.parts).split())
    assert not PROFILES["core"]
    assert {"boltz2", "chai1", "colabfold", "opendde"}.issubset(PROFILES["all"])
    assert "all에는 ColabFold와 OpenDDE를 포함한 네 예측 엔진" in help_text


@pytest.mark.skipif(os.environ.get("NANOCOFOLD_BROWSER_TEST") != "1", reason="Real Chromium UI gate")
def test_gpu_wait_reasons_follow_polling_and_expiry_in_both_languages(idle_platform):
    from playwright.sync_api import expect, sync_playwright
    app, url = idle_platform
    presets = json.loads((ROOT / "nanocofold/_data/starter-presets.json").read_text())
    payload = {"mode":"complex","config":presets["modes"]["complex"]["native_override"]}
    job=post(app,url,"/api/environment/check",payload)
    manager=app.state.jobs
    manager._gpu_wait(job,{"reason":"capacity","uuid":"do-not-expose"})
    status=post(app,url,"/api/environment/status",payload)
    assert status["wait_reason"]=="capacity" and "do-not-expose" not in json.dumps(status)
    with sync_playwright() as pw:
        browser=pw.chromium.launch()
        page=browser.new_page(viewport={"width":390,"height":844})
        errors=[]
        page.on("pageerror",lambda exc: errors.append(str(exc)))
        assert page.request.post(url.rstrip("/")+"/personal/open",headers={"x-start-key":app.state.start_key}).status == 204
        page.goto(url+"/?lang=ko")
        expect(page.locator("body")).to_have_attribute("data-startup","ready")
        page.locator('[data-view="environment"]').click()
        message=page.locator("#environment-status")
        button=page.locator("#diagnose-environment")
        expect(message).to_contain_text("GPU 메모리")
        expect(page.locator("#environment-timing")).to_contain_text("10분")
        expect(button).to_be_disabled()
        page.locator("#language-select").select_option("en")
        expect(message).to_contain_text("free GPU memory")
        manager._gpu_wait(manager.store.get(job["id"]),{"reason":"exclusive"})
        expect(message).to_contain_text("exclusive use",timeout=10000)
        manager.store.update(job["id"],gpu_wait_since=time.time()-601)
        manager._gpu_wait(manager.store.get(job["id"]),{"reason":"exclusive"})
        expect(message).to_contain_text("10 minutes",timeout=10000)
        expect(message).to_contain_text("exclusive use")
        expect(button).to_be_enabled()
        page.locator("#language-select").select_option("ko")
        expect(message).to_contain_text("다시 시도")
        expect(message).to_contain_text("단독")
        button.click()
        expect(button).to_be_disabled()
        expect(message).to_contain_text("접수되었습니다")
        assert manager.store.count()==2 and not errors
        browser.close()


def test_concurrent_environment_requests_follow_one_active_check(idle_platform):
    from concurrent.futures import ThreadPoolExecutor
    app, url = idle_platform
    manager = app.state.jobs
    def submit(gpu="0"):
        return post(app, url, "/api/environment/check", {"mode":"complex", "gpu":gpu})
    with ThreadPoolExecutor(2) as pool:
        a, b = pool.map(submit, ("0","0"))
    assert a["id"] == b["id"] and manager.store.count() == 1
    manager.store.update(a["id"], state="running")
    assert submit()["id"] == a["id"]
    manager.cancel(a["id"])
    retry = submit()
    assert retry["id"] != a["id"]
    manager.cancel(retry["id"])
    assert submit()["id"] != retry["id"]


@pytest.mark.parametrize("reason,ko,en", [
    ("lock_path", "잠금 폴더", "lock folder"),
    ("reservation_limit", "예약량 조정", "reduce the reservation"),
])
@pytest.mark.skipif(os.environ.get("NANOCOFOLD_BROWSER_TEST") != "1", reason="Real Chromium UI gate")
def test_gpu_configuration_failure_is_actionable_in_both_languages(idle_platform, reason, ko, en):
    from playwright.sync_api import expect, sync_playwright
    app, url = idle_platform
    presets = json.loads((ROOT / "nanocofold/_data/starter-presets.json").read_text())
    payload = {"mode": "complex", "config": presets["modes"]["complex"]["native_override"]}
    job = post(app, url, "/api/environment/check", payload)
    app.state.jobs._fail_gpu_policy(job, {"reason": reason}, "test")
    assert post(app, url, "/api/environment/status", payload)["wait_reason"] == reason
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 320, "height": 720})
        assert page.request.post(url.rstrip("/")+"/personal/open",headers={"x-start-key":app.state.start_key}).status == 204
        page.goto(url + "/?lang=ko")
        expect(page.locator("body")).to_have_attribute("data-startup", "ready")
        page.locator('[data-view="environment"]').click()
        expect(page.locator("#environment-status")).to_contain_text(ko)
        expect(page.locator("#diagnose-environment")).to_be_enabled()
        page.locator("#language-select").select_option("en")
        expect(page.locator("#environment-status")).to_contain_text(en)
        browser.close()
