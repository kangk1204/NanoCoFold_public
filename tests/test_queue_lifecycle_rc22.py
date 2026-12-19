"""Synthetic queue and outbound transport checks. No engines, GPU or network."""
import io
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from nanocofold.platform import cloud_agent, cloud_results, gpu_admission, jobs, worker

UUID = "GPU-11111111-1111-1111-1111-111111111111"


@pytest.fixture
def queue(tmp_path, monkeypatch):
    manager = jobs.JobManager(tmp_path)
    monkeypatch.setenv("NANOCOFOLD_GPU_LOCK_DIR", str(tmp_path / "locks"))
    monkeypatch.setattr(gpu_admission, "shared_snapshot", lambda _: (UUID, "0", 49152, 49000, 0, {}))
    monkeypatch.setattr(manager, "_start_catalog_recovery", lambda: None)
    monkeypatch.setattr(jobs, "descendants", lambda _: [])
    monkeypatch.setattr(jobs, "process_stamp", lambda _: "fixture")
    yield manager
    manager.close()


def submit(queue, **kwargs):
    return queue.create({"config": {"run": {"mode": "design", "mock": False},
                                    "screen": {"allow_public_msa_server": True},
                                    "target": {"sequence": "ACDEFGHIKLMNPQRSTVWY"}},
                         "reuse_results": False, **kwargs})


def revoke(queue, owner):
    with queue.store.connect() as db:
        db.execute("INSERT INTO msa_consent VALUES(?,0,?)", (owner, time.time()))


@pytest.mark.parametrize("owner", ["local", "user:Alpha"])
def test_revocation_after_submission_blocks_start_and_resume(queue, monkeypatch, owner):
    job = submit(queue, researcher="Alpha")
    assert job["public_msa_enabled"]
    revoke(queue, owner)
    monkeypatch.setattr(jobs.subprocess, "Popen", lambda *a, **kw: pytest.fail("unexpected launch"))
    for attempt in range(2):
        if attempt:
            queue.resume(job["id"])
        queue._tick()
        row = queue.store.get(job["id"])
        assert (row["state"], row["phase"], row["started"]) == ("failed", "msa_consent", None)
        assert not row.get("result_id") and row["can_resume"]
    if owner != "local":
        queue.store.require_msa_consent({"complex": {"allow_public_msa_server": True}}, "Beta")
    queue.store.require_msa_consent({"screen": {"allow_public_msa_server": False}}, "Alpha")


def test_worker_rechecks_frozen_config_before_cli(queue, monkeypatch):
    from nanocofold import cli
    job = submit(queue)
    queue.store.update(job["id"], state="running", started=time.time(), pid=os.getpid(), process_stamp="fixture")
    monkeypatch.setattr(worker, "process_stamp", lambda _: "fixture")
    monkeypatch.setattr(worker.signal, "signal", lambda *_: None)
    invoked = []
    monkeypatch.setattr(cli, "main", lambda args: invoked.append(args))
    revoke(queue, "local")
    assert worker.execute(queue.workspace, job["id"]) == 1
    assert not invoked
    row = queue.store.get(job["id"])
    assert row["state"] == "failed" and "동의" in row["error"] and not row["result_id"]


def test_hung_environment_check_cannot_be_joined_or_release_early(queue, monkeypatch):
    payload = {"mode": "complex", "environment_only": True, "join_pending": True}
    job = queue.create(payload, kind="diagnostics")
    queue.store.update(job["id"], state="running", started=time.time()-601, pid=9999999, process_stamp="fixture")
    replacement = queue.create(payload, kind="diagnostics")
    assert replacement["id"] != job["id"]
    sent = []
    monkeypatch.setattr(jobs.os, "kill", lambda *args: sent.append(args))
    monkeypatch.setattr(jobs.subprocess, "Popen", lambda *a, **kw: pytest.fail("unexpected launch"))
    queue._tick()
    assert sent == [(9999999, jobs.signal.SIGTERM)]
    assert queue.store.get(job["id"])["state"] == "cancelling"
    assert queue.store.get(replacement["id"])["state"] == "queued"
    queue.cancel(replacement["id"])
    monkeypatch.setattr(jobs, "process_stamp", lambda _: None)
    queue._tick()
    row = queue.store.get(job["id"])
    assert (row["state"], row["phase"], row["exit_code"]) == ("failed", "environment_timeout", 124)
    assert not row["can_resume"] and "10분" in row["error"]


def test_supervisor_marker_visible_to_standby_and_expires(queue, monkeypatch):
    other = jobs.JobManager(queue.workspace)
    assert not other.supervisor_status()["healthy"]
    monkeypatch.setattr(queue, "_tick", queue.stop_event.set)
    queue._loop()
    assert other.supervisor_status()["healthy"]
    path = queue.store.root / "supervisor.heartbeat"
    os.utime(path, (1, 1))
    assert not other.supervisor_status()["healthy"]


def test_restart_preserves_confirmed_time_and_budget(queue, monkeypatch):
    job = submit(queue, budget_seconds=7200)
    queue.store.update(job["id"], state="running", started=time.time()-49*3600, elapsed_seconds=3600,
                       pid=9999999, process_stamp="old")
    queue._tick()
    row = queue.store.get(job["id"])
    assert row["state"] == "interrupted" and row["elapsed_seconds"] == 3600
    resumed = queue.resume(job["id"])
    assert resumed["history"][-1]["elapsed_seconds"] == 3600 and resumed["budget_seconds"] == 7200


def test_numeric_and_uuid_admit_one_per_tick_on_measured_uuid(queue, monkeypatch):
    submitted = [submit(queue, gpu=gpu) for gpu in ("0", UUID, "0")]
    devices = []
    def spawn(*args, env, **kwargs):
        devices.append(env["CUDA_VISIBLE_DEVICES"])
        return SimpleNamespace(pid=9999990+len(devices), poll=lambda: None)
    monkeypatch.setattr(jobs.subprocess, "Popen", spawn)
    for count in range(1, 4):
        queue._tick()
        assert devices == [UUID] * count
        assert queue.store.get(submitted[count-1]["id"])["state"] == "running"


@pytest.fixture
def agent(tmp_path):
    client = SimpleNamespace(upload=lambda *a: None, request=lambda *a: {"ok": True})
    value = cloud_agent.Agent(tmp_path, client)
    yield value
    value.inputs.close()
    value.manager.close()


@pytest.mark.parametrize("failure", ["build", "upload", "resume", "ack", None])
def test_export_only_removes_current_scratch(agent, monkeypatch, failure):
    job = submit(agent.manager)
    root = Path(job["run_dir"])
    root.mkdir(parents=True)
    source = root / "original"
    source.write_text("preserved")
    legacy = agent.root / "bundles" / "cloud-job" / "legacy"
    legacy.mkdir(parents=True)
    job = agent.manager.store.update(job["id"], state="failed", finished=1)
    with agent.manager.store.connect() as db:
        db.execute("INSERT INTO cloud_sync(id, remote_id) VALUES('cloud-job', ?)", (job["id"],))
    def build(original, bundle, **kwargs):
        assert original == root
        (bundle / "index.json").write_text("{}")
        if failure == "build":
            raise OSError("fixture")
        if failure == "resume":
            agent.manager.store.update(job["id"], state="queued")
        return {}
    def fail(*args):
        raise OSError("fixture")
    monkeypatch.setattr(cloud_results, "build_bundle", build)
    if failure in ("upload", "ack"):
        monkeypatch.setattr(agent.client, "upload" if failure == "upload" else "request", fail)
    if failure in ("build", "upload", "ack"):
        with pytest.raises(OSError):
            agent.sync_result("cloud-job", job)
    else:
        assert agent.sync_result("cloud-job", job) is (failure is None)
    assert not list(agent.root.glob("export-*"))
    assert legacy.is_dir() and source.read_text() == "preserved"
    with agent.manager.store.connect() as db:
        assert db.execute("SELECT result_synced FROM cloud_sync").fetchone()[0] == int(failure is None)


def test_export_failure_does_not_rebuild_every_tick(agent, monkeypatch):
    job = {"state": "complete", "finished": 1}
    calls = []
    def fail(*args):
        calls.append(1)
        raise TimeoutError("fixture")
    monkeypatch.setattr(agent, "sync_result", fail)
    for _ in range(3):
        agent.schedule_result("cloud-job", job)
        agent.export_thread.join(1)
    assert len(calls) == 1
    agent.schedule_result("cloud-job", {**job, "finished": 2})
    agent.export_thread.join(1)
    assert len(calls) == 2


@pytest.mark.parametrize("size,declared", [(180, "600"), (100001, None), (180, "invalid")])
def test_uniprot_rejects_partial_or_overlong_response(agent, monkeypatch, size, declared):
    stream = io.BytesIO(b">record\n" + b"A" * size + b"\n")
    stream.headers = {"Content-Length": declared}
    monkeypatch.setattr(cloud_agent.urllib.request, "urlopen", lambda *a, **kw: stream)
    from nanocofold.network_support import InvalidResponse
    with pytest.raises(InvalidResponse):
        agent.operation({"id": "test", "kind": "uniprot", "payload": json.dumps({"accession": "P12345"})})


def test_late_environment_success_cannot_beat_supervisor(queue):
    job = queue.create({"mode": "complex", "environment_only": True}, kind="diagnostics")
    queue.store.update(job["id"], state="running", started=time.time()-601)
    row = queue.store.finish(job["id"], state="complete", finished=time.time(), diagnostics={"ok": True})
    assert (row["state"], row["phase"]) == ("failed", "environment_timeout")


@pytest.mark.parametrize("code", [0, 1])
def test_worker_respects_stage_failure_and_no_empty_result_link(queue, monkeypatch, code):
    from nanocofold import cli
    from nanocofold.platform import results, result_catalog
    job = submit(queue, mock=True)
    queue.store.update(job["id"], state="running", started=time.time(), pid=os.getpid(), process_stamp="fixture")
    monkeypatch.setattr(worker, "process_stamp", lambda _: "fixture")
    monkeypatch.setattr(worker.signal, "signal", lambda *_: None)
    monkeypatch.setattr(cli, "main", lambda args: code)
    root = Path(job["run_dir"])
    if code == 0:
        root.mkdir(parents=True)
        (root / "run_state.json").write_text("{}")
        monkeypatch.setattr(results.ResultReader, "summary", lambda self: {
            "status": "partial_failure", "complete": False, "issues": [], "failed_candidates": 0})
        monkeypatch.setattr(result_catalog.ResultCatalog, "register", lambda *a, **kw: None)
    assert worker.execute(queue.workspace, job["id"]) == code
    row = queue.store.get(job["id"])
    assert (row["state"], row["result_id"]) == (
        ("partial_failure", job["id"]) if code == 0 else ("failed", None)
    )


def test_cloud_refuses_revoked_submission_before_queueing(agent, monkeypatch):
    revoke(agent.manager, "local")
    queue = {"operations": [], "jobs": [{"id": "test-cloud-12345", "agent_id": agent.agent_id,
             "request": json.dumps({"input_id": "example", "name": "example",
                                    "mode": "design", "budget_seconds": None})}]}
    cfg = {"run": {"mode": "design", "mock": False}, "screen": {"allow_public_msa_server": True}}
    monkeypatch.setattr(agent, "reviewed_diagnostics_config", lambda *_: (cfg, {}))
    monkeypatch.setattr(agent, "heartbeat", lambda: None)
    statuses = []
    monkeypatch.setattr(agent.client, "request",
                        lambda path, payload=None: queue if path == "agent/queue" else statuses.append(payload))
    agent.tick()
    assert agent.manager.store.count() == 0
    assert statuses[0]["status"]["state"] == "failed" and "동의" in statuses[0]["status"]["error"]
