"""The job can finish before its log writer exits. Do not lose the last bytes."""

import pytest

from nanocofold.platform import jobs


@pytest.fixture
def stream(tmp_path, monkeypatch):
    manager = jobs.JobManager(tmp_path)
    path = tmp_path / "log.txt"
    job = {"id": "log-example", "state": "complete", "log_path": str(path),
           "pid": 1234, "process_stamp": "this-attempt"}
    monkeypatch.setattr(manager.store, "get", lambda key: dict(job))
    life = {"stamp": None}
    monkeypatch.setattr(jobs, "process_stamp", lambda pid: life["stamp"] if pid == 1234 else None)
    try:
        yield manager, job, path, life
    finally:
        manager.close()


def test_terminal_job_log_waits_for_same_worker_then_delivers_each_byte_once(stream):
    manager, job, path, life = stream
    life["stamp"] = "this-attempt"
    path.write_bytes(b"first\n")
    first = manager.logs(job["id"])
    assert first["text"] == "first\n" and not first["done"]
    assert not manager.logs(job["id"], first["next_offset"])["done"]
    with path.open("ab") as handle:
        handle.write(b"[platform] state=complete\n")
    life["stamp"] = "different-process-on-same-pid"
    second = manager.logs(job["id"], first["next_offset"])
    assert second["done"] and second["text"] == "[platform] state=complete\n"
    assert second["next_offset"] == path.stat().st_size
    assert manager.logs(job["id"], second["next_offset"])["text"] == ""


@pytest.mark.parametrize("size", [256 * 1024 - 1, 256 * 1024, 256 * 1024 + 1])
def test_done_is_true_only_after_the_final_byte(stream, size):
    manager, job, path, _ = stream
    content = b"x" * size
    path.write_bytes(content)
    first = manager.logs(job["id"])
    assert first["done"] is (size <= 256 * 1024)
    second = manager.logs(job["id"], first["next_offset"])
    assert second["done"] and second["next_offset"] == size
    assert (first["text"] + second["text"]).encode() == content


@pytest.mark.parametrize("width", [2, 256 * 1024 - 1])
def test_poll_cannot_consume_half_a_character_even_after_earlier_bad_byte(stream, width):
    manager, job, path, _ = stream
    job["state"] = "running"
    prefix = b"\xff" + b"q" * (width - 1)
    suffix = "끝🙂".encode("utf-8")
    path.write_bytes(prefix + suffix[:1])
    first = manager.logs(job["id"])
    assert first["next_offset"] == len(prefix)
    assert not first["done"]
    with path.open("ab") as f:
        f.write(suffix[1:])
    job["state"] = "complete"
    second = manager.logs(job["id"], first["next_offset"])
    assert first["text"] + second["text"] == (prefix + suffix).decode("utf-8", errors="replace")
    assert second["next_offset"] == path.stat().st_size and second["done"]


def test_terminal_truncated_character_cannot_stall_the_cursor(stream):
    manager, job, path, _ = stream
    path.write_bytes(b"z" * (256 * 1024 - 1) + b"\xe2")
    last = manager.logs(job["id"])
    assert last["done"] and last["text"].endswith("\ufffd")
    assert last["next_offset"] == path.stat().st_size
    assert manager.logs(job["id"], last["next_offset"])["text"] == ""
