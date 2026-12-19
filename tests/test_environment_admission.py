"""A waiting environment check must respect GPU reservations and stay bounded."""
import fcntl
import os
import time
from types import SimpleNamespace

import pytest

from nanocofold.platform import gpu_admission, jobs
from nanocofold.platform.environment import check_timing

UUID = "GPU-11111111-1111-1111-1111-111111111111"


@pytest.fixture
def queue(tmp_path, monkeypatch):
    monkeypatch.setenv("NANOCOFOLD_GPU_LOCK_DIR", str(tmp_path / "locks"))
    monkeypatch.delenv("NANOCOFOLD_GPU_JOB_MIB", raising=False)
    monkeypatch.setattr(gpu_admission, "shared_snapshot", lambda gpu: (UUID, "0", 16384, 16000, 0, {}))
    q = jobs.JobManager(tmp_path)
    monkeypatch.setattr(q, "_start_catalog_recovery", lambda: None)
    monkeypatch.setattr(jobs, "descendants", lambda pid: [])
    monkeypatch.setattr(jobs, "process_stamp", lambda pid: "fixture")
    handles = []
    def spawn(*args, pass_fds, **kw):
        handles.extend(os.dup(fd) for fd in pass_fds)
        return SimpleNamespace(pid=9000010+len(handles), poll=lambda: None)
    monkeypatch.setattr(jobs.subprocess, "Popen", spawn)
    try:
        yield q
    finally:
        for fd in handles:
            os.close(fd)


def check(q):
    return q.create({"mode":"complex", "environment_only":True}, kind="diagnostics")


def test_check_with_idle_reserved_gpu(queue, tmp_path):
    task = check(queue)
    locks = tmp_path / "locks"
    locks.mkdir(exist_ok=True)
    with gpu_admission.shared_reservation("0",locks) as (_,handles):
        assert handles
        queue._tick()
        current = queue.store.get(task["id"])
        assert current["state"] == "running"
        assert current["gpu_reading"]["reservations"] == 1
        assert current["gpu_reading"]["available_mib"] >= current["gpu_reading"]["job_mib"]
        with (locks / "gpu-0.lock").open("r") as maintenance:
            with pytest.raises(BlockingIOError):
                fcntl.flock(maintenance, fcntl.LOCK_EX | fcntl.LOCK_NB)


def test_same_workspace_active_analysis_admits_check_when_safe(queue, tmp_path):
    active = check(queue)
    queue.store.update(active["id"],kind="analysis",environment_only=False,mock=False,run_dir=str(tmp_path))
    assert queue._spawn(queue.store.get(active["id"]))
    task = check(queue)
    queue._tick()
    assert queue.store.get(task["id"])["state"] == "running"
    assert queue.store.get(active["id"])["state"] == "running"
    second = check(queue)
    queue._tick()
    assert queue.store.get(second["id"])["state"] == "queued"


@pytest.mark.parametrize("reason,free,util", [("capacity", 900, 0),("utilization",16000,99)])
def test_wait_then_recheck(queue,monkeypatch,reason,free,util):
    task=check(queue)
    with monkeypatch.context() as mp:
        mp.setattr(gpu_admission,"shared_snapshot",lambda gpu:(UUID,"0",16384,free,util,{}))
        queue._tick()
        waiting=queue.store.get(task["id"])
        assert waiting["state"]=="queued" and waiting["gpu_reading"]["reason"]==reason
        assert check_timing(waiting)["check_seconds"] is None
    queue.gpu_retry.clear()
    queue._tick()
    assert queue.store.get(task["id"])["state"]=="running"


def test_exclusive_owner_is_never_displaced_and_only_check_expires(queue,tmp_path):
    task=check(queue)
    p=tmp_path/"locks"/"gpu-0.lock"
    p.parent.mkdir(exist_ok=True)
    with p.open("a+") as owner:
        fcntl.flock(owner, fcntl.LOCK_EX)
        identity=p.stat().st_ino
        queue._tick()
        waiting=queue.store.get(task["id"])
        assert waiting["state"]=="queued" and waiting["gpu_reading"]["reason"]=="exclusive"
        queue.store.update(task["id"],gpu_wait_since=time.time()-601)
        queue._tick()
        expired=queue.store.get(task["id"])
        assert expired["state"]=="failed" and expired["phase"]=="gpu_wait_timeout"
        assert check_timing(expired)["check_seconds"] is None and expired["started"] is None
        assert p.stat().st_ino==identity
        with p.open("r") as reader, pytest.raises(BlockingIOError):
            fcntl.flock(reader,fcntl.LOCK_SH|fcntl.LOCK_NB)
    retry=check(queue)
    queue._tick()
    assert queue.store.get(retry["id"])["state"]=="running"


def test_wait_for_another_workspace_probe_is_bounded_and_alias_safe(queue,tmp_path):
    first=check(queue)
    assert queue._spawn(first)
    other=jobs.JobManager(tmp_path/"another")
    second=other.create({"mode":"complex","gpu":UUID,"environment_only":True},kind="diagnostics")
    assert not other._spawn(second)
    pending=other.store.get(second["id"])
    assert pending["state"]=="queued" and pending["gpu_reading"]["reason"]=="diagnostics"
    other.store.update(second["id"],gpu_wait_since=time.time()-605)
    other._tick()
    assert other.store.get(second["id"])["phase"]=="gpu_wait_timeout"
    assert queue.store.get(first["id"])["state"]=="running"


def test_expired_check_does_not_overwrite_cancellation(queue):
    task=check(queue)
    queue.store.update(task["id"],gpu_wait_since=time.time()-620)
    stale=queue.store.get(task["id"])
    queue.cancel(task["id"])
    queue._gpu_wait(stale,{"reason":"exclusive"})
    assert queue.store.get(task["id"])["state"]=="cancelled"

def test_after_restart_expired_check_cannot_start_when_lock_frees(queue, tmp_path):
    task = check(queue)
    queue._gpu_wait(task, {"reason":"exclusive"})
    queue.store.update(task["id"], gpu_wait_since=time.time()-605)
    restarted = jobs.JobManager(tmp_path)
    restarted._tick()
    row = restarted.store.get(task["id"])
    assert (row["phase"],row["started"]) == ("gpu_wait_timeout",None)


def test_legacy_check_without_wait_fields_gets_a_timer(queue):
    task = check(queue)
    import json
    task.pop("gpu_wait_seconds")
    task.update(phase="waiting_for_gpu",gpu_reading={"reason":"exclusive"})
    with queue.store.connect() as con:
        con.execute("UPDATE jobs SET payload=? WHERE id=?", (json.dumps(task),task["id"]))
    queue._gpu_wait(task, task["gpu_reading"])
    current = queue.store.get(task["id"])
    assert current.get("gpu_wait_since") is not None and current.get("gpu_wait_seconds")==0
    queue.store.update(task["id"],gpu_wait_since=time.time()-605)
    queue._gpu_wait(queue.store.get(task["id"]),task["gpu_reading"])
    assert queue.store.get(task["id"])["phase"] == "gpu_wait_timeout"


def test_check_failure_clears_wait_and_preserves_current_reason(queue):
    task = check(queue)
    queue._gpu_wait(task,{"reason":"exclusive"})
    queue.store.update(task["id"],gpu_measurement_failed_at=time.time()-123)
    queue._gpu_wait(queue.store.get(task["id"]), {"reason":"policy"})
    current = queue.store.get(task["id"])
    assert current["phase"]=="gpu_telemetry"
    assert current["gpu_reading"]["reason"]=="policy" and not current.get("waiting_for")


def test_same_environment_in_different_accounts_is_not_joined(queue):
    def submit(user):
        return queue.create({"mode":"complex", "environment_only":True,
                             "join_pending":True, "researcher":user},kind="diagnostics")
    a = submit("Alpha")
    b = submit("Beta")
    assert a["id"] != b["id"]
    assert submit("Alpha")["id"] == a["id"]
    assert submit("Beta")["id"] == b["id"]


def test_invalid_lock_root_is_terminal_and_does_not_starve_queue(queue, monkeypatch):
    from nanocofold.platform.environment import check_wait_reason
    first, second = check(queue), check(queue)
    queue.store.update(first["id"], phase="waiting_for_gpu", gpu_wait_since=time.time()-81660,
                       gpu_reading={"reason": "exclusive"})
    with monkeypatch.context() as bad:
        bad.setenv("NANOCOFOLD_GPU_LOCK_DIR", "relative")
        queue._tick()
    for job in (first, second):
        row = queue.store.get(job["id"])
        assert (row["state"], row["phase"], check_wait_reason(row)) == ("failed", "gpu_policy", "lock_path")
        assert row["started"] is None and not row.get("waiting_for")
    fresh = check(queue)
    queue._tick()
    assert queue.store.get(fresh["id"])["state"] == "running"


@pytest.mark.parametrize("analysis", [False, True])
def test_impossible_gpu_request_never_waits_for_more_memory(queue, monkeypatch, analysis):
    job = check(queue)
    if analysis:
        queue.store.update(job["id"], kind="analysis", environment_only=False, mock=False)
    monkeypatch.setenv("NANOCOFOLD_GPU_JOB_MIB", "30000")
    monkeypatch.setattr(gpu_admission, "shared_snapshot", lambda gpu: (UUID,"0",32607,32600,0,{}))
    queue._tick()
    row = queue.store.get(job["id"])
    assert (row["state"], row["phase"], row["started"]) == ("failed", "gpu_policy", None)
    assert row["gpu_reading"]["reason"] == "reservation_limit"
    assert row["can_resume"] is analysis


def test_gpu_budget_ceiling_is_inclusive_and_transient_shortage_stays_queued():
    budget = gpu_admission.reservation_budget
    assert budget(32607, 32607, {}, {}, 29346)["reason"] is None
    assert budget(32607, 32600, {}, {}, 29346)["reason"] == "capacity"
    assert budget(32607, 32607, {}, {}, 29347)["reason"] == "reservation_limit"
    assert budget(1024, 1024, {}, {})["reason"] == "reservation_limit"


def test_deadline_is_checked_under_the_write_lock(queue, monkeypatch, tmp_path):
    from contextlib import contextmanager
    task = check(queue)
    now = time.time()
    queue.store.update(task["id"], gpu_wait_since=now - 599.5, phase="waiting_for_gpu",
                       gpu_reading={"reason":"exclusive"})
    connect = queue.store.connect
    clock = [now]
    @contextmanager
    def delayed_write():
        with connect() as con:
            con.set_trace_callback(lambda sql: clock.__setitem__(0, now+1) if sql == "BEGIN IMMEDIATE" else None)
            yield con
    with monkeypatch.context() as mp:
        mp.setattr(queue.store,"connect",delayed_write)
        mp.setattr(jobs.time,"time",lambda: clock[0])
        queue._tick()
    row = queue.store.get(task["id"])
    assert row["phase"] == "gpu_wait_timeout" and row["started"] is None
    assert row["gpu_wait_seconds"] == 600.5 and row["gpu_reading"]["reason"] == "exclusive"
    assert not queue.children
    with gpu_admission.shared_reservation("0", tmp_path/"locks") as (reading, handles):
        assert handles and reading["reservations"] == 0


def _analysis_job(q):
    return q.create({"mode":"complex", "mock":False, "reuse_results":False,
                     "config":{"run":{"mode":"complex","mock":False},
                               "target":{"sequence":"ACDEFG"},
                               "complex":{"proteins":[{"sequence":"ACDEFG"},{"sequence":"KLMNPQ"}]}}})


def test_resume_has_a_new_gpu_measurement_window(queue, monkeypatch):
    task = _analysis_job(queue)
    def offline(gpu):
        raise OSError("unavailable")
    with monkeypatch.context() as mp:
        mp.setattr(gpu_admission, "shared_snapshot", offline)
        queue._tick()
        assert queue.store.get(task["id"])["phase"] == "waiting_for_gpu"
        queue.store.update(task["id"],gpu_measurement_failed_at=time.time()-130)
        queue._tick()
    assert queue.store.get(task["id"])["phase"] == "gpu_telemetry"
    resumed = queue.resume(task["id"])
    assert resumed["state"] == "queued"
    queue._tick()  # The device is healthy again but the last denial may still be cached.
    live = queue.store.get(task["id"])
    assert live["state"] in {"running","queued"} and live.get("error") is None
    if live["state"] == "queued":
        assert live["gpu_measurement_failed_at"] > time.time()-10
        queue.gpu_retry.clear()
        queue._tick()
    assert queue.store.get(task["id"])["state"] == "running"


@pytest.mark.parametrize("batch", [False, True])
def test_cancelled_queue_item_cannot_still_wait_for_gpu(queue, batch):
    task = _analysis_job(queue)
    queue._gpu_wait(task, {"reason":"capacity"})
    pending = queue.store.get(task["id"])
    if batch:
        queue.cancel_many([jobs.cancellation_snapshot(pending)])
    else:
        queue.cancel(task["id"])
    cancelled = queue.store.get(task["id"])
    assert cancelled["state"] == "cancelled" and not cancelled.get("waiting_for")
    resumed = queue.resume(task["id"])
    assert not resumed.get("waiting_for") and not resumed.get("gpu_reading")


def test_check_queued_before_first_tick_obeys_deadline(queue, monkeypatch):
    task = check(queue)
    # The server was stopped after the queue commit, before a first GPU poll.
    with monkeypatch.context() as mp:
        mp.setattr(jobs.time, "time", lambda: task["created"] + 601)
        queue._tick()
    row = queue.store.get(task["id"])
    assert row["phase"] == "gpu_wait_timeout" and row["started"] is None
    assert not queue.children
    assert row.get("gpu_wait_seconds") == 0  # No GPU contention was measured.


def test_pre_upgrade_failed_attempt_and_new_transient_failure(queue, monkeypatch):
    task = _analysis_job(queue)
    queue.store.update(task["id"], state="failed", phase="gpu_telemetry", finished=time.time())
    queue.store.update(task["id"], gpu_measurement_failed_at=time.time()-600,
                       waiting_for="gpu", gpu_reading={"reason":"telemetry"})
    resumed = queue.resume(task["id"])
    assert not resumed.get("waiting_for") and not resumed.get("gpu_measurement_failed_at")
    queue._gpu_wait(resumed, {"reason":"telemetry"})
    row = queue.store.get(task["id"])
    assert row["state"] == "queued" and row["gpu_measurement_failed_at"] >= resumed["updated"]
    queue._tick()
    running = queue.store.get(task["id"])
    assert running["state"] == "running" and not running.get("gpu_measurement_failed_at")


@pytest.mark.parametrize("delay, check_started", [(599.9, True), (600, False)])
def test_queue_age_bound_only_applies_to_unstarted_checks(queue, monkeypatch, delay, check_started):
    task = check(queue)
    with monkeypatch.context() as mp:
        mp.setattr(jobs.time, "time", lambda: task["created"] + delay)
        queue._tick()
        row = queue.store.get(task["id"])
        assert (row["state"] == "running") == check_started
        # Starting a check resets the queue clock. Stay just below the
        # independent 600-second running limit.
        mp.setattr(jobs.time, "time", lambda: task["created"] + 1199)
        queue._tick()
        assert queue.store.get(task["id"])["state"] == ("running" if check_started else "failed")


def test_long_queued_analysis_keeps_its_place(queue, monkeypatch):
    task = _analysis_job(queue)
    with monkeypatch.context() as mp:
        mp.setattr(jobs.time, "time", lambda: task["created"] + 81660)
        queue._tick()
    assert queue.store.get(task["id"])["state"] == "running"
