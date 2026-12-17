import re

import pytest
from fastapi.testclient import TestClient

from nanocofold.platform.app import create_app
from nanocofold.platform.environment import check_timing
from nanocofold.platform.lab import LabAccounts


def test_receipt_tracks_active_alias_and_survives_reload(tmp_path):
    app = create_app(tmp_path, start_workers=False)
    with TestClient(app, base_url="http://127.0.0.1") as c:
        headers = {"x-platform-token": app.state.token}
        def post(key, name, reuse=True):
            r = c.post("/api/jobs", headers=headers,json={"name":name,"mode":"complex","mock":True,
                "submission_id":key,"reuse_results":reuse,
                "config":{"run":{"mode":"complex","mock":True},"target":{"sequence":"ACDEFG"},
                          "complex":{"proteins":[{"sequence":"ACDEFG"},{"sequence":"KLMNPQ"}]}}})
            assert r.status_code == 200, r.text
            return r.json()
        root="first-submission-01"; alias="alias-submission-02"
        first=post(root,"first"); linked=post(alias,"second")
        assert first["submission_outcome"]=="new_job"
        assert linked["submission_outcome"]=="existing_job" and linked["id"]==first["id"]
        assert post(alias,"second")["id"]==first["id"]
        receipt = c.get("/api/submissions/"+alias,headers=headers).json()["job"]
        assert (receipt["id"],receipt["submission_outcome"])==(first["id"],"existing_job")
        fresh=post("fresh-submission-03","third",False)
        assert fresh["submission_outcome"]=="new_job" and fresh["id"]!=first["id"]
        assert c.get("/api/submissions/unknown-submission-00",headers=headers).json()=={"job":None}
        # A shared catalog does not share private submission receipts.
        users=LabAccounts(tmp_path); users.set_password("Beta","test-beta-private")
        login = c.post("/lab/login",headers={"origin":"http://127.0.0.1"},data={"name":"Beta","password":"test-beta-private"},follow_redirects=False)
        assert login.status_code==303
        token=re.search(r'window.PLATFORM_TOKEN = "([0-9a-f]+)"',c.get("/").text)[1]
        response=c.get("/api/submissions/"+alias, headers={"x-platform-token":token})
        assert response.status_code==200 and response.json()=={"job":None}


@pytest.mark.parametrize("job, expected", [
    ({"state":"queued","gpu_wait_seconds":0}, (0,None)),
    ({"state":"queued","gpu_wait_seconds":2,"gpu_wait_since":94}, (8,None)),
    ({"state":"cancelled","gpu_wait_seconds":2,"gpu_wait_since":94,"finished":98}, (6,None)),
    ({"state":"running","gpu_wait_seconds":12,"started":95}, (12,5)),
    ({"state":"complete","started":80,"finished":90}, (None,10)),
    ({"state":"failed"}, (None,None)),
])
def test_wait_and_check_are_disjoint_even_for_old_records(job, expected):
    timing=check_timing(job,now=100)
    assert (timing["gpu_wait_seconds"],timing["check_seconds"])==expected

def test_submission_after_cancel_has_a_live_destination(tmp_path):
    app = create_app(tmp_path, start_workers=False)
    with TestClient(app, base_url="http://127.0.0.1") as c:
        headers = {"x-platform-token": app.state.token}
        def post(key):
            r = c.post("/api/jobs", headers=headers,json={"name":key,"mode":"complex","mock":True,
                "submission_id":key,"reuse_results":True,
                "config":{"run":{"mode":"complex","mock":True},"target":{"sequence":"ACDEFG"},
                          "complex":{"proteins":[{"sequence":"ACDEFG"},{"sequence":"KLMNPQ"}]}}})
            assert r.status_code == 200, r.text
            return r.json()
        first = post("submission-cancelled-01")
        manager=app.state.jobs
        manager.store.update(first["id"],state="running")
        manager.cancel(first["id"])
        second=post("submission-retry-02")
        assert second["id"]!=first["id"] and second["state"]=="queued"
        assert post("submission-retry-02")["id"]==second["id"]
        assert manager.store.get(first["id"])["state"]=="cancelling"


def test_catalog_hashes_each_file_input_once_and_rejects_changes(tmp_path):
    import hashlib
    from nanocofold.platform import result_catalog as catalog
    fields = catalog._CONTENT_FIELDS
    assert len(fields) == len(set(fields))
    path = tmp_path / "reference.pdb"
    path.write_bytes(b"REMARK fixture A\n")
    cfg = {"run":{"mode":"screen", "mock":True},
           "screen":{"engine":"boltz2"}, "structure":{"provider":"none"},
           "specificity":{"enabled":True, "cleaved_pdb":str(path)}}
    original = catalog.build_identity(tmp_path, cfg, "0")
    assert original["reusable"], original["reasons"]
    receipt = original["document"]["inputs"]["specificity.cleaved_pdb"]
    assert receipt["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert original["document"]["config"]["specificity"]["cleaved_pdb"] == {"content":receipt}
    assert catalog._scientific_config_matches(cfg, original)
    assert catalog.build_identity(tmp_path, cfg, "0")["digest"] == original["digest"]
    path.write_bytes(b"REMARK fixture B\n")
    assert catalog.build_identity(tmp_path, cfg, "0")["digest"] != original["digest"]
    path.unlink()
    assert not catalog.build_identity(tmp_path, cfg, "0")["reusable"]
