"""Actual loopback server and Chromium. Never contact an external service."""
import json
import os
from pathlib import Path
import pytest
from test_precision_environment_ui import idle_platform, post, ROOT


@pytest.mark.skipif(os.getenv("NANOCOFOLD_BROWSER_TEST")!="1",reason="Real Chromium UI gate")
def test_support_download_and_browser_only_fallback(idle_platform, tmp_path, monkeypatch):
    from playwright.sync_api import sync_playwright,expect
    import urllib.error
    app, url = idle_platform
    presets = json.loads((ROOT / "nanocofold/_data/starter-presets.json").read_text())
    payload={"mode":"complex","config":presets["modes"]["complex"]["native_override"]}
    job=post(app,url,"/api/environment/check",payload)
    app.state.jobs._gpu_wait(job,{"reason":"exclusive","owner":"DO_NOT_EXPORT","utilization":0})
    def deny(*args,**kwargs):
        raise urllib.error.HTTPError("https://user:DO_NOT_EXPORT@corp.internal",407,"proxy",{},None)
    monkeypatch.setattr("urllib.request.urlopen",deny)
    with sync_playwright() as pw:
        browser=pw.chromium.launch()
        for lang,width in [("ko",390),("en",320)]:
            page=browser.new_page(viewport={"width":width,"height":844})
            errors,external=[],[]
            page.on("pageerror",lambda exc:errors.append(str(exc)))
            page.on("request",lambda r:external.append(r.url) if r.url.startswith("http") and not r.url.startswith(url+"/") else None)
            assert page.request.post(url.rstrip("/")+"/personal/open",headers={"x-start-key":app.state.start_key}).status == 204
            page.goto(url+"/?lang="+lang)
            expect(page.locator("body")).to_have_attribute("data-startup","ready",timeout=20000)
            page.locator('[data-view="environment"]').click()
            expect(page.locator("#environment-status")).to_contain_text("단독" if lang=="ko" else "exclusive")
            def check_save(scope,token,capture):
                page.locator("#"+scope+"-support").click()
                expect(page.locator("#support-save")).to_be_enabled(timeout=10000)
                content=page.locator("#support-text").inner_text()
                assert token in content and not any(x in content for x in ["DO_NOT_EXPORT","corp.internal",job["id"],"1ABC"])
                assert page.locator('#support-dialog').evaluate("n=>n.scrollWidth<=n.clientWidth+1")
                if shot:=os.getenv('NCF_TEST_SCREENSHOTS'):
                    page.screenshot(path=str(Path(shot)/(capture+"-"+lang+".png")))
                with page.expect_download() as info:
                    page.locator("#support-save").click()
                download=info.value
                assert download.suggested_filename.startswith("NanoCoFold_support_") and download.suggested_filename.endswith(".txt")
                assert download.path().read_text().strip()==content.strip()
                page.keyboard.press("Escape")
                return content
            clean=check_save("environment","GPU_EXCLUSIVE","gpu")
            assert "0%" in clean and "HTTP_" not in clean
            page.evaluate("""async () => {try { await api('/api/inputs/load',{pdb_id:'1ABC'}) }catch{}}""")
            result=check_save("environment","GPU_EXCLUSIVE","environment")
            assert "HTTP_407" in result and "PDB" in result
            page.locator('[data-view="jobs"]').click()
            page.locator('.job-row').first.click()
            assert "GPU_EXCLUSIVE" in check_save("job","GPU_EXCLUSIVE","selected")
            page.route("**/api/support?*",lambda route:route.fulfill(status=200, content_type="text/html",body="<html>DO_NOT_EXPORT</html>"),times=1)
            assert "NON_JSON" in check_save("job","NON_JSON","gateway")
            page.route("**/api/support?*",lambda route:route.abort())
            assert "NO_RESPONSE" in check_save("job","NO_RESPONSE","job")
            assert not errors and not external
            page.close()
        browser.close()
