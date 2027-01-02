"""Durable queue and detached CLI workers. GPU slots and run locks span servers."""
from __future__ import annotations

import codecs
import contextlib
import json
import os
import re
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

import yaml

from ..install import PROFILES as INSTALL_PROFILES
from .inputs import INPUT_PATHS, normalized_config
from .paths import contained, sha256

TERMINAL = {"cancelled", "interrupted", "failed", "partial_failure", "budget_exhausted", "complete"}
ACTIVE = {"queued", "running", "cancelling"}
PROFILES = set(INSTALL_PROFILES)


# Waiting and running are separate clocks for short environment receipts.
# Neither limit applies to analyses or full input diagnostics.
ENVIRONMENT_WAIT_LIMIT = 600
ENVIRONMENT_RUN_LIMIT = 600
ENVIRONMENT_TIMEOUT_ERROR = "환경 확인 실행이 10분을 초과했습니다. 실행 로그를 확인하고 환경 확인을 다시 시작하세요."
MSA_REVOKED_ERROR = "공용 MSA 전송 동의가 해제되어 있습니다. 환경·설치에서 다시 동의하거나 MSA 준비 방식을 캐시·로컬 검색으로 바꿔 입력을 다시 검토하세요."


def public_msa_enabled(config):
    return not config.get("run", {}).get("mock") and any(
        config.get(section, {}).get("allow_public_msa_server")
        for section in ("screen", "structure", "complex")
    )


def _msa_revoked(connection, researcher=None):
    # A cloud submission has no researcher account. Explicit local revocation
    # applies to the installation, including cloud jobs. Absent rows retain
    # the requirement for explicit opt-in in the reviewed input itself.
    owner = "user:" + researcher if researcher else "local"
    return connection.execute(
        "SELECT 1 FROM msa_consent WHERE owner IN ('local',?) AND allowed=0", (owner,)
    ).fetchone() is not None


def _run_expired(job, now):
    return (_environment_check(job) and job.get("started") is not None
            and now - job["started"] >= ENVIRONMENT_RUN_LIMIT)


def _environment_check(job):
    return job["kind"] == "diagnostics" and job.get("environment_only") is True


def _end_gpu_wait(job, now):
    """Close the live wait without losing its duration or last recorded reason."""
    job["waiting_for"] = None
    job.pop("gpu_measurement_failed_at", None)
    since = job.pop("gpu_wait_since", None)
    if since is not None:
        job["gpu_wait_seconds"] = (job.get("gpu_wait_seconds") or 0) + max(0, now - since)


def cancellation_snapshot(job):
    """Stable attempt identity reviewed by a cancellation confirmation."""
    return {"job_id": job["id"], "state": job["state"], "pid": job.get("pid"),
            "process_stamp": job.get("process_stamp"), "started": job.get("started"),
            "resume": job.get("resume") is True, "history_length": len(job.get("history") or [])}


def _check_cancellation_snapshot(job, expected):
    if expected is None:  # Older API callers remain compatible.
        return
    snapshot = cancellation_snapshot(job)
    if (not isinstance(expected, dict) or set(expected) != set(snapshot)
            or type(expected.get("resume")) is not bool
            or type(expected.get("history_length")) is not int
            or expected["history_length"] < 0
            or (expected.get("pid") is not None and type(expected["pid"]) is not int)
            or (expected.get("started") is not None and type(expected["started"]) not in (int, float))
            or job["state"] not in ACTIVE or expected != snapshot):
        raise ValueError("작업 상태가 바뀌었습니다. 현재 상태를 확인한 뒤 취소를 다시 선택하세요.")


def _private_process_guard(pid, stamp):
    """Recognize our owned cleanup guardian, never an arbitrary process group."""
    if not pid or not stamp or process_stamp(pid) != stamp:
        return False
    guard = str(Path(__file__).resolve().parents[1] / "utils/process_guard.py")
    try:
        if Path("/proc").is_dir():
            command = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
            found = os.fsencode(guard) in command
        else:
            command = subprocess.run(["ps", "-p", str(pid), "-o", "command="],
                                     capture_output=True, text=True, timeout=2).stdout
            found = guard in command
        return found and process_stamp(pid) == stamp
    except (OSError, subprocess.SubprocessError):
        return False


def _resume_action_json(action_id, payload):
    if not isinstance(action_id, str) or not action_id.strip() or len(action_id) > 200:
        raise ValueError("A stable cloud action ID of 1–200 characters is required.")
    if not isinstance(payload, dict):
        raise ValueError("The cloud action payload must be an object.")
    try:
        return json.dumps(payload, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise ValueError("The cloud action payload must contain finite JSON values.") from exc


@contextlib.contextmanager
def catalog_registration_lock(store, identifier):
    """Serialize one job's index recovery with its resume transition."""
    import fcntl
    import stat
    path = store.root / "jobs" / identifier / "catalog.lock"
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
            raise ValueError("결과 색인 잠금 파일을 확인할 수 없습니다. 서버 로그를 확인하세요.")
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("결과 목록을 복구 중입니다. 잠시 뒤 재개하세요. 원본 결과는 보존됩니다.") from exc
        yield
    finally:
        os.close(descriptor)


def gpu_identifier(value) -> str:
    value = str(value)
    if re.fullmatch(r"[0-9]+", value):
        return str(int(value))
    if re.fullmatch(r"GPU-[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", value):
        return value.lower().replace("gpu-", "GPU-", 1)
    raise ValueError("GPU는 0 이상의 번호 또는 전체 GPU UUID여야 합니다.")


def allowed_gpu(value) -> str:
    gpu = gpu_identifier(value)
    if "NANOCOFOLD_ALLOWED_GPUS" in os.environ:
        raw = os.environ["NANOCOFOLD_ALLOWED_GPUS"].split(",")
        if any(not item.strip() for item in raw):
            raise ValueError("서버의 허용 GPU 설정이 비어 있거나 손상되었습니다.")
        permitted = {gpu_identifier(item.strip()) for item in raw}
        if gpu not in permitted:
            raise ValueError("이 GPU는 현재 계산 서버에서 허용되지 않았습니다.")
    return gpu


def gpu_lock_path(gpu: str) -> Path:
    # A persistent inode coordinates every workspace for this Unix user.
    # Never unlink this file: a replaced inode could permit concurrent holders.
    directory = os.environ.get("NANOCOFOLD_GPU_LOCK_DIR")
    root = Path(directory) if directory else Path.home() / ".cache" / "nanocofold"
    if not root.is_absolute():
        raise ValueError("서버 GPU 잠금 경로는 절대 경로여야 합니다.")
    return root / f"gpu-{gpu_identifier(gpu)}.lock"


def msa_acquisition_status(run_dir) -> dict:
    path = Path(run_dir) / "01_msa/public_acquisition.json"
    if not path.exists():
        return {}
    try:
        document = json.loads(path.read_text())
        stats = document["stats"]
        result = {}
        for key in ("cache_hits", "unique_missing", "post_requests", "poll_requests", "download_requests"):
            value = stats[key]
            if type(value) is not int or value < 0:
                raise ValueError("MSA 요청 수 형식 오류")
            result[key] = value
        for key in ("source", "mode"):
            if isinstance(stats.get(key), str):
                result[key] = stats[key][:80]
        return {"msa_acquisition": {"stats": result}}
    except (OSError, ValueError, KeyError, TypeError):
        return {"msa_acquisition": {"error": "MSA 요청 기록을 읽지 못했습니다."}}


def write_platform_status(job: dict):
    """Persist portable terminal provenance beside this platform job's artifacts."""
    if job.get("reused_result_id") or job.get("kind") != "analysis" or job.get("state") not in TERMINAL or not job.get("run_dir"):
        return
    root = Path(job["run_dir"])
    if not root.is_dir():
        return
    payload = {"schema_version": 1, "job_id": job["id"], "state": job["state"],
               "updated": job.get("updated", time.time()), "created": job.get("created"),
               "started": job.get("started"), "finished": job.get("finished"),
               "elapsed_seconds": job.get("elapsed_seconds", 0), "budget_seconds": job.get("budget_seconds"),
               "history": job.get("history", []), "error": job.get("error"),
               "mode": job.get("mode"), "mock": job.get("mock"), "source": "platform_job"}
    path = root / "platform_status.json"
    temporary = root / (".platform_status-" + uuid.uuid4().hex + ".tmp")
    try:
        with temporary.open("w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2, allow_nan=False)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def process_stamp(pid: int | None) -> str | None:
    if not pid:
        return None
    try:
        path = Path(f"/proc/{pid}/stat")
        if path.exists():
            fields = path.read_text().rsplit(")", 1)[1].split()
            if fields[0] == "Z":
                return None
            return fields[19]  # Linux starttime, insensitive to pid reuse.
        result = subprocess.run(["ps", "-p", str(pid), "-o", "stat=,lstart="], capture_output=True, text=True, timeout=2)
        fields = result.stdout.strip().split(None, 1)
        return fields[1].strip() if len(fields) == 2 and not fields[0].startswith("Z") else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def descendants(pid: int) -> list[tuple[int, str | None]]:
    """Snapshot descendants before SIGTERM, including tools in new process groups."""
    try:
        result = subprocess.run(["ps", "-eo", "pid=,ppid="], capture_output=True, text=True, timeout=3)
        pairs = [tuple(map(int, line.split())) for line in result.stdout.splitlines() if len(line.split()) == 2]
        found = {pid}
        while True:
            added = {child for child, parent in pairs if parent in found} - found
            if not added:
                break
            found.update(added)
        return [(child, process_stamp(child)) for child in found]
    except (ValueError, OSError, subprocess.SubprocessError):
        return [(pid, process_stamp(pid))]


class JobStore:
    def __init__(self, workspace: Path):
        from .eta import ComplexJobReadCache
        self._complex_read_cache = ComplexJobReadCache()
        self.workspace = Path(workspace).resolve()
        self.root = self.workspace / ".nanocofold"
        self.root.mkdir(parents=True, exist_ok=True)
        self.db = self.root / "jobs.sqlite3"
        with self.connect() as connection:
            connection.execute("""CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, kind TEXT NOT NULL, state TEXT NOT NULL,
                created REAL NOT NULL, updated REAL NOT NULL, payload TEXT NOT NULL)""")
            connection.execute("CREATE INDEX IF NOT EXISTS jobs_state ON jobs(state,created)")
            columns = {row["name"] for row in connection.execute("PRAGMA table_info(jobs)")}
            if "needs_cleanup" not in columns:
                connection.execute("ALTER TABLE jobs ADD COLUMN needs_cleanup INTEGER NOT NULL DEFAULT 0")
                connection.execute("UPDATE jobs SET needs_cleanup=1 WHERE json_array_length(json_extract(payload,'$.descendants'))>0")
            connection.execute("CREATE INDEX IF NOT EXISTS jobs_cleanup ON jobs(needs_cleanup) WHERE needs_cleanup=1")
            connection.execute("CREATE INDEX IF NOT EXISTS jobs_catalog_pending ON jobs(json_extract(payload, '$.catalog_pending')) WHERE json_extract(payload, '$.catalog_pending')=1")
            connection.execute("CREATE INDEX IF NOT EXISTS jobs_history ON jobs(created DESC,id DESC)")
            connection.execute("CREATE INDEX IF NOT EXISTS jobs_identity_active ON jobs(json_extract(payload,'$.execution_identity.digest')) WHERE state IN ('queued','running','cancelling')")
            connection.execute("CREATE INDEX IF NOT EXISTS jobs_run_dir ON jobs(json_extract(payload,'$.run_dir'))")
            connection.execute("CREATE INDEX IF NOT EXISTS jobs_active_run_dir ON jobs(json_extract(payload,'$.run_dir')) WHERE state IN ('queued','running','cancelling')")
            connection.execute("""CREATE TABLE IF NOT EXISTS lab_usage (
                request_id TEXT PRIMARY KEY, job_id TEXT NOT NULL, result_id TEXT NOT NULL,
                researcher TEXT NOT NULL, submitted REAL NOT NULL, request_name TEXT)""")
            if not any(col[1] == "request_name" for col in connection.execute("PRAGMA table_info(lab_usage)")):
                connection.execute("ALTER TABLE lab_usage ADD COLUMN request_name TEXT")
            connection.execute("CREATE INDEX IF NOT EXISTS lab_usage_owner ON lab_usage(researcher,result_id)")
            connection.execute("CREATE INDEX IF NOT EXISTS lab_usage_time ON lab_usage(submitted DESC,request_id DESC)")
            connection.execute("CREATE INDEX IF NOT EXISTS lab_usage_owner_time ON lab_usage(researcher,submitted DESC,request_id DESC)")
            connection.execute("CREATE INDEX IF NOT EXISTS lab_usage_result ON lab_usage(result_id,researcher)")
            connection.execute("CREATE TABLE IF NOT EXISTS msa_consent (owner TEXT PRIMARY KEY, allowed INTEGER NOT NULL, updated REAL NOT NULL)")
            connection.execute("CREATE TABLE IF NOT EXISTS submission_links (id TEXT PRIMARY KEY,submission_hash TEXT NOT NULL,job_id TEXT NOT NULL)")
            connection.execute("""CREATE TABLE IF NOT EXISTS job_processes (
                job_id TEXT NOT NULL, pid INTEGER NOT NULL, stamp TEXT NOT NULL,
                owner_pid INTEGER NOT NULL, owner_stamp TEXT NOT NULL,
                PRIMARY KEY(job_id,pid,stamp))""")
            connection.execute("""CREATE TABLE IF NOT EXISTS job_resume_actions (
                action_id TEXT PRIMARY KEY, job_id TEXT NOT NULL,
                request_json TEXT NOT NULL, history_length INTEGER NOT NULL,
                applied REAL NOT NULL)""")

    @contextlib.contextmanager
    def connect(self):
        connection = sqlite3.connect(self.db, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA journal_mode=WAL")
        try:
            yield connection
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    def require_msa_consent(self, config, researcher=None):
        if public_msa_enabled(config):
            with self.connect() as db:
                if _msa_revoked(db, researcher):
                    raise ValueError(MSA_REVOKED_ERROR)

    def count(self) -> int:
        """Heartbeat statistics must not parse/reconcile every result directory."""
        with self.connect() as connection:
            return connection.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]

    def register_process(self, identifier, owner_pid, owner_stamp, pid, stamp):
        """Commit command ownership before its launch gate can be opened."""
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT payload FROM jobs WHERE id=?", (identifier,)).fetchone()
            job = json.loads(row["payload"]) if row else {}
            if (job.get("state") != "running" or job.get("pid") != owner_pid
                    or not owner_stamp or job.get("process_stamp") != owner_stamp
                    or process_stamp(owner_pid) != owner_stamp
                    or not stamp or process_stamp(pid) != stamp):
                raise RuntimeError("작업 소유권 또는 실행 상태가 바뀌어 외부 명령을 시작하지 않았습니다.")
            connection.execute("INSERT INTO job_processes VALUES (?,?,?,?,?)",
                               (identifier, pid, stamp, owner_pid, owner_stamp))

    def registered_processes(self, identifier, connection=None, *, owner=None):
        if connection is None:
            with self.connect() as current:
                return self.registered_processes(identifier, current, owner=owner)
        query, values = "SELECT pid,stamp FROM job_processes WHERE job_id=?", (identifier,)
        if owner is not None:
            query += " AND owner_pid=? AND owner_stamp=?"
            values += tuple(owner)
        return [(row["pid"], row["stamp"]) for row in connection.execute(query, values)]

    def registered_jobs(self):
        with self.connect() as connection:
            return {row[0] for row in connection.execute("SELECT DISTINCT job_id FROM job_processes")}

    def forget_process(self, identifier, pid, stamp):
        # A signal request alone is not proof of death. Retain live identities
        # across worker/server restarts until cleanup is actually observable.
        if process_stamp(pid) == stamp:
            return
        with self.connect() as connection:
            connection.execute("DELETE FROM job_processes WHERE job_id=? AND pid=? AND stamp=?",
                               (identifier, pid, stamp))

    def list(self, *, states=None, kind=None, limit=None, before=None, before_id=None, cleanup=False, catalog_pending=False, researcher=None) -> list[dict]:
        clauses, values = [], []
        if researcher:
            clauses.append("(json_extract(payload,'$.researcher')=? OR id IN (SELECT job_id FROM lab_usage WHERE researcher=?))")
            values.extend((researcher,researcher))
        if kind is not None:
            clauses.append("json_extract(payload, '$.kind')=?")
            values.append(kind)
        if states is not None:
            if not states:
                return []
            clauses.append("state IN (" + ",".join("?" for _ in states) + ")")
            values.extend(sorted(states))
        if cleanup:
            clauses.append("needs_cleanup=1")
        if catalog_pending:
            clauses.append("json_extract(payload, '$.catalog_pending')=1")
        if before is not None:
            if before_id is not None:
                clauses.append("(created<? OR (created=? AND id<?))")
                values.extend((before, before, before_id))
            else:
                clauses.append("created<?")
                values.append(before)
        query = "SELECT payload FROM jobs" + (" WHERE " + " AND ".join(clauses) if clauses else "") + " ORDER BY created DESC,id DESC"
        if limit is not None:
            if type(limit) is not int or not 1 <= limit <= 1000:
                raise ValueError("작업 페이지 크기는 1–1,000이어야 합니다.")
            query += " LIMIT ?"
            values.append(limit)
        with self.connect() as connection:
            return [self._read_payload(row["payload"]) for row in connection.execute(query, values)]

    def _read_payload(self, payload):
        from .errors import public_error_data
        return public_error_data(self._complex_read_cache.read(json.loads(payload), record_key=payload, terminal_states=TERMINAL))

    def usage(self, researcher="", before=None, before_id="", limit=25):
        if not 1 <= limit <= 100 or len(researcher) > 48 or (before is None) != (not before_id):
            raise ValueError("사용 기록 검색 조건을 확인하세요. / Check the usage history filters.")
        conditions, values = [], []
        if researcher:
            conditions.append("u.researcher=?")
            values.append(researcher)
        if before is not None:
            conditions.append("(u.submitted,u.request_id)<(?,?)")
            values.extend((before,before_id))
        where = " WHERE " + " AND ".join(conditions) if conditions else ""
        with self.connect() as db:
            rows = db.execute("""SELECT u.request_id,u.researcher,u.submitted,u.job_id,j.state,
                COALESCE(u.request_name,json_extract(j.payload,'$.name')) AS name,
                (u.request_id != u.job_id OR u.job_id != u.result_id) AS reused,
                json_extract(j.payload,'$.result_id') AS result_id
                FROM lab_usage u JOIN jobs j ON j.id=u.job_id""" + where +
                " ORDER BY u.submitted DESC,u.request_id DESC LIMIT ?", (*values,limit+1)).fetchall()
        items = [dict(row) for row in rows[:limit]]
        cursor = {"before":items[-1]["submitted"], "before_id":items[-1]["request_id"]} if len(rows)>limit else None
        return {"items": items, "next_cursor": cursor}

    def get(self, identifier: str) -> dict:
        with self.connect() as connection:
            row = connection.execute("SELECT payload FROM jobs WHERE id=?", (identifier,)).fetchone()
        if row is None:
            raise KeyError("작업이 없습니다.")
        return self._read_payload(row["payload"])

    def submitted(self, identifier: str):
        with self.connect() as connection:
            row = connection.execute("SELECT submission_hash,job_id FROM submission_links WHERE id=?", (identifier,)).fetchone()
        if row:
            return row["submission_hash"], self.get(row["job_id"])
        return None

    def resume_action_applied(self, identifier, action_id, payload, connection=None):
        """A receipt binds one cloud action to one job and the full request."""
        if action_id is None:
            return False  # Legacy cancel/acknowledgement records may lack an ID.
        request_json = _resume_action_json(action_id, payload)
        if connection is None:
            with self.connect() as current:
                return self.resume_action_applied(identifier, action_id, payload, current)
        receipt = connection.execute("SELECT job_id,request_json FROM job_resume_actions WHERE action_id=?",
                                     (action_id,)).fetchone()
        if receipt and (receipt["job_id"] != identifier or receipt["request_json"] != request_json):
            raise ValueError("This cloud action ID was already applied to a different job or payload.")
        return receipt is not None

    def update(self, identifier: str, *, expected_states=None, expected_attempt=None, expected_history_length=None, **changes) -> dict:
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT payload FROM jobs WHERE id=?", (identifier,)).fetchone()
            if row is None:
                raise KeyError(identifier)
            job = json.loads(row["payload"])
            if expected_states is not None and job["state"] not in expected_states:
                return job
            if expected_attempt is not None and (job.get("pid"), job.get("process_stamp")) != expected_attempt:
                return job
            if expected_history_length is not None and len(job.get("history", [])) != expected_history_length:
                return job
            leaving_queue = job["state"] == "queued" and changes.get("state") in TERMINAL
            job.update(changes, updated=time.time())
            if leaving_queue:
                _end_gpu_wait(job, job.get("finished") or job["updated"])
            connection.execute("UPDATE jobs SET state=?,updated=?,payload=?,needs_cleanup=? WHERE id=?",
                               (job["state"], job["updated"], json.dumps(job), int(bool(job.get("descendants"))), identifier))
        return job

    def finish(self, identifier: str, *, state: str, expected_attempt=None, expected_history_length=None, launch_failure=False, **changes) -> dict:
        """Finish only the current running attempt; a persisted cancel wins.

        The worker's last read and the HTTP cancellation request are independent
        transactions. Decide both the terminal state and its metadata together
        so a stale completion, heartbeat, or reconciliation cannot revive work.
        """
        if state not in TERMINAL:
            raise ValueError("작업 종료 상태가 올바르지 않습니다.")
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT payload FROM jobs WHERE id=?", (identifier,)).fetchone()
            if row is None:
                raise KeyError(identifier)
            job = json.loads(row["payload"])
            if job["state"] not in {"running", "cancelling"}:
                return job
            if expected_attempt is not None and (job.get("pid"), job.get("process_stamp")) != expected_attempt:
                return job
            if expected_history_length is not None and len(job.get("history", [])) != expected_history_length:
                return job
            registered = self.registered_processes(identifier, connection)
            if any(process_stamp(pid) == stamp for pid, stamp in registered):
                return job  # Never publish terminal state before owned-command cleanup.
            if job["state"] == "cancelling":
                if (job.get("pid") and job.get("process_stamp")
                        and process_stamp(job["pid"]) == job["process_stamp"]):
                    # A late cancellation may win a worker's completion write.
                    # Only the supervisor observing actual worker exit may
                    # publish cancellation and release the next attempt.
                    return job
                # Failed registration uses SIGTERM to reap the owned worker,
                # which records "cancelling" even without a user request. Decide
                # the cause under this same transaction: an actual concurrent
                # cancellation or budget limit must still win over launch failure.
                if not (launch_failure and state == "failed" and not job.get("cancel_requested")
                        and not job.get("budget_exceeded")):
                    state = "budget_exhausted" if job.get("budget_exceeded") else "cancelled"
                    changes.update(exit_code=130, can_resume=job["kind"] == "analysis",
                                   error="실행 시간 한도에 도달했습니다." if state == "budget_exhausted" else "사용자가 작업을 취소했습니다.")
            # A delayed supervisor must not let an overdue receipt become valid
            # if the worker races its next tick. Preserve earlier user cancels.
            timed_out = _environment_check(job) and (
                job.get("environment_timeout") or
                (job["state"] == "running" and state == "complete" and _run_expired(job, time.time()))
            )
            if timed_out:
                state = "failed"
                changes.update(exit_code=124, can_resume=False, error=ENVIRONMENT_TIMEOUT_ERROR,
                               environment_timeout=True)
            if registered:
                # A guard can exit after the supervisor's final cleanup pass.
                # BEGIN IMMEDIATE keeps new registrations out until commit.
                connection.execute("DELETE FROM job_processes WHERE job_id=?", (identifier,))
            if job.get("kind") == "analysis" and job.get("run_dir") and not job.get("reused_result_id"):
                # Commit recovery intent with the terminal state. SIGKILL during
                # subsequent artifact hashing cannot lose the result from the index.
                changes["catalog_pending"] = Path(job["run_dir"]).is_dir()
            job.update(changes, state=state, phase="environment_timeout" if timed_out else state, updated=time.time())
            connection.execute("UPDATE jobs SET state=?,updated=?,payload=?,needs_cleanup=? WHERE id=?",
                               (state, job["updated"], json.dumps(job), int(bool(job.get("descendants"))), identifier))
        return job

    @staticmethod
    def _record_usage(connection, request, accepted):
        if request.get("researcher") and request["kind"] == "analysis":
            result_id = accepted.get("result_id") or accepted["id"]
            connection.execute("""INSERT INTO lab_usage(request_id,job_id,result_id,researcher,submitted,request_name)
                                  VALUES (?,?,?,?,?,?)""",
                               (request["id"], accepted["id"], result_id, request["researcher"],
                                request["created"], request.get("name")))

    def insert(self, job: dict):
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            identity = job.get("execution_identity", {})
            if job.get("reused_result_id"):
                current_source = connection.execute("SELECT payload FROM jobs WHERE state IN ('queued','running','cancelling') AND json_extract(payload,'$.run_dir')=? LIMIT 1", (job["run_dir"],)).fetchone()
                if current_source:
                    source = json.loads(current_source["payload"])
                    current_identity = source.get("execution_identity", {})
                    if (source.get("researcher", "") != job.get("researcher", "") or source.get("kind") != "analysis" or not identity.get("digest")
                            or current_identity.get("digest") != identity["digest"]
                            or current_identity.get("reusable") is not True):
                        raise ValueError("원본 결과가 다른 조건으로 재개되었습니다. 결과를 다시 확인한 후 제출하세요.")
                    if source["state"] == "cancelling":
                        raise ValueError("이전 작업을 취소하고 있습니다. 취소가 끝나면 다시 제출하세요.")
                    if job.get("submission_hash"):
                        connection.execute("INSERT INTO submission_links VALUES(?,?,?)", (job["id"], job["submission_hash"], source["id"]))
                    self._record_usage(connection, job, source)
                    return source
            if job["kind"] == "analysis" and job["state"] in ACTIVE and job.get("reuse_results") and identity.get("reusable"):
                same = connection.execute("SELECT payload FROM jobs WHERE state IN ('queued','running','cancelling') AND state!='cancelling' AND kind='analysis' AND json_extract(payload,'$.execution_identity.digest')=? AND COALESCE(json_extract(payload,'$.researcher'),'')=? LIMIT 1",
                                          (identity["digest"], job.get("researcher",""))).fetchone()
                if same:
                    # Serialize simultaneous exact requests inside SQLite;
                    # callers follow the original queued/running job ID.
                    source = json.loads(same["payload"])
                    if job.get("submission_hash"):
                        connection.execute("INSERT INTO submission_links VALUES(?,?,?)", (job["id"], job["submission_hash"], source["id"]))
                    self._record_usage(connection, job, source)
                    return source
            if job["kind"] == "setup":
                conflict = connection.execute("SELECT 1 FROM jobs WHERE kind='setup' AND state IN ('queued','running','cancelling')").fetchone()
            else:
                conflict = connection.execute("SELECT 1 FROM jobs WHERE state IN ('queued','running','cancelling') AND json_extract(payload,'$.run_dir')=?",
                                              (job.get("run_dir"),)).fetchone() if job.get("run_dir") else None
            if conflict:
                raise ValueError("같은 작업 공간의 설치 또는 분석이 이미 실행·대기 중입니다.")
            connection.execute("INSERT INTO jobs(id,kind,state,created,updated,payload) VALUES(?,?,?,?,?,?)",
                               (job["id"], job["kind"], job["state"], job["created"], job["updated"], json.dumps(job)))
            if job.get("submission_hash"):
                connection.execute("INSERT INTO submission_links VALUES(?,?,?)", (job["id"], job["submission_hash"], job["id"]))
            self._record_usage(connection, job, job)
        return job


def submission_key(submission):
    if not isinstance(submission, str) or not re.fullmatch(r"[A-Za-z0-9_-]{12,100}", submission):
        raise ValueError("잘못된 제출 ID입니다.")
    return uuid.uuid5(uuid.NAMESPACE_URL, "nanocofold-sites:" + submission).hex


def check_key(researcher, request_id):
    if not isinstance(request_id, str) or not re.fullmatch(r"[0-9a-f]{32}", request_id):
        raise ValueError("Invalid environment check request ID")
    return uuid.uuid5(uuid.NAMESPACE_URL, f"nanocofold-check:{researcher or ''}:{request_id}").hex


class JobManager:
    def __init__(self, workspace: Path, *, interval: float = .3):
        self.workspace = Path(workspace).resolve()
        self.store = JobStore(self.workspace)
        from .result_catalog import ResultCatalog
        self.catalog = ResultCatalog(self.workspace)
        self.interval = interval
        self.stop_event = threading.Event()
        self.thread = None
        self.children: dict[str, subprocess.Popen] = {}
        self.failed_launches: dict[str, subprocess.Popen] = {}
        self.pending_kills: dict[str, tuple[float, list[tuple[int, str | None]]]] = {}
        self.pending_kill_attempts = {}
        self.observed_descendants: dict[str, list[tuple[int, str | None]]] = {}
        self.lockfile = None
        self.watchdog = None
        self.catalog_thread = None
        self.catalog_retry_after = {}
        self.next_vhh_backfill = 0.0
        self.gpu_retry = {}

    def supervisor_status(self):
        # Only the elected supervisor writes this marker after successful ticks.
        # A standby HTTP server can report the same health without owning the lock.
        from ..network_support import queue_health
        return queue_health(self.store.root)

    def _expire_stalled_checks(self):
        # A stalled scheduler cannot enforce its own deadline. Never launch,
        # cancel or retry anything here. The queued-state guard races safely
        # with normal dispatch, cancellation and a second web server.
        status = self.supervisor_status()
        if status["healthy"]:
            return
        for job in self.store.list(kind="diagnostics", states={"queued"}):
            timeout = self._check_timeout(job, time.time(), job.get("gpu_reading"))
            if timeout:
                self.store.update(job["id"], expected_states={"queued"},
                                  expected_history_length=len(job.get("history", [])),
                                  queue_stalled=True, queue_last_tick=status["last_tick"], **timeout)

    def _watch_deadlines(self):
        while not self.stop_event.wait(5):
            try:
                self._expire_stalled_checks()
            except Exception as exc:
                print(f"[queue watchdog] {type(exc).__name__}", file=sys.stderr, flush=True)

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.stop_event.clear()
        self.thread = threading.Thread(target=self._loop, name="nanocofold-queue", daemon=True)
        self.thread.start()
        self.watchdog = threading.Thread(target=self._watch_deadlines, name="check-deadlines", daemon=True)
        self.watchdog.start()

    def close(self):
        # Workers deliberately survive an HTTP server shutdown.
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=5)
        if self.watchdog:
            self.watchdog.join(timeout=5)
        if self.catalog_thread:
            self.catalog_thread.join(timeout=5)

    def create(self, payload: dict, *, kind: str = "analysis") -> dict:
        from .maintenance import maintenance_lock
        with maintenance_lock(self.workspace):
            if kind == "diagnostics" and payload.get("environment_only") is True and payload.get("join_pending") is True:
                # Serialize the status lookup and insertion across tabs and servers.
                # This is a short submission lock, never held during a GPU check.
                import fcntl
                with (self.store.root / "environment-submit.lock").open("a+") as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX)
                    if "check_request" in payload:
                        import hashlib
                        key = check_key(payload.get("researcher"), payload["check_request"])
                        digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
                        linked = self.store.submitted(key)
                        if linked:
                            if linked[0] != digest or linked[1].get("researcher") != payload.get("researcher"):
                                raise ValueError("Environment request already used with different settings")
                            return linked[1]
                        return self._create(payload, kind=kind, identifier=key, submission_hash=digest)
                    return self._submit(payload, kind=kind)
            return self._submit(payload, kind=kind)

    def _submit(self, payload: dict, *, kind: str = "analysis") -> dict:
        submission = payload.get("submission_id")
        if not submission:
            return self._create(payload, kind=kind)
        if kind != "analysis" or not isinstance(submission, str) or not re.fullmatch(r"[A-Za-z0-9_-]{12,100}", submission):
            raise ValueError("잘못된 제출 ID입니다.")
        import fcntl, hashlib
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        identifier = submission_key(submission)
        path = self.store.root / ("submission-" + identifier + ".lock")
        with path.open("a+") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            linked = self.store.submitted(identifier)
            if linked:
                if linked[0] != digest:
                    raise ValueError("같은 제출 ID의 입력 또는 조건이 변경되었습니다.")
                return linked[1]
            try:
                existing = self.store.get(identifier)
            except KeyError:
                existing = None
            if existing:
                if existing.get("submission_hash") != digest:
                    raise ValueError("같은 제출 ID의 입력 또는 조건이 변경되었습니다.")
                return existing
            return self._create(payload, kind=kind, identifier=identifier, submission_hash=digest)

    def _create(self, payload: dict, *, kind: str = "analysis", identifier=None, submission_hash=None) -> dict:
        if kind == "setup" and (not isinstance(payload.get("profile"), str) or payload["profile"] not in PROFILES):
            raise ValueError("설치 프로필은 " + "/".join(sorted(PROFILES)) + " 중 하나입니다.")
        identifier = identifier or uuid.uuid4().hex
        folder = self.store.root / "jobs" / identifier
        override = payload.get("config")
        if kind == "diagnostics" and payload.get("environment_only") is True:
            from .environment import normalized_installation_config
            cfg = normalized_installation_config(self.workspace, override, mode=payload.get("mode"))
        else:
            cfg = normalized_config(self.workspace, override)
        if payload.get("mode"):
            if payload["mode"] not in {"complex", "design", "screen", "mature"}:
                raise ValueError("지원하지 않는 모드입니다.")
            cfg["run"]["mode"] = payload["mode"]
        if "mock" in payload:
            if not isinstance(payload["mock"], bool):
                raise ValueError("mock는 true/false여야 합니다.")
            cfg["run"]["mock"] = bool(payload["mock"])
        if payload.get("name"):
            cfg["run"]["name"] = str(payload["name"])[:120]
        if cfg["run"].get("dry_run"):
            raise ValueError("플랫폼 실행은 실제 분석 또는 mock 데모를 사용하세요.")
        if kind == "analysis":
            if cfg["run"]["mode"] == "complex":
                from ..complex import proteins, validate_settings
                proteins(cfg.get("complex", {}).get("proteins"))
                validate_settings(cfg.get("complex", {}))
            target = cfg.get("target", {})
            if not (target.get("sequence") or target.get("fasta") or target.get("pdb")):
                raise ValueError("검토한 표적 구조 또는 FASTA가 필요합니다.")
            if cfg["run"]["mode"] == "screen" and not cfg["run"].get("mock") and not cfg["screen"].get("vhh_fasta"):
                raise ValueError("VHH 라이브러리 FASTA가 필요합니다.")
            if cfg["run"]["mode"] == "mature" and not (cfg["mature"].get("wt_sequence") or cfg["mature"].get("wt_fasta")):
                raise ValueError("WT VHH 서열이 필요합니다.")
        gpu = allowed_gpu(payload.get("gpu", os.environ.get("NANOCOFOLD_GPU", "0")))
        budget = payload.get("budget_seconds")
        if budget is not None and (isinstance(budget, bool) or not isinstance(budget, (int, float)) or not 0 < budget <= 604800):
            raise ValueError("실행 시간 한도는 0초 초과, 7일 이하여야 합니다.")
        if "reuse_results" in payload and type(payload["reuse_results"]) is not bool:
            raise ValueError("reuse_results는 true/false여야 합니다.")
        scope = None
        if kind == "diagnostics" and payload.get("environment_only") is True:
            from .environment import environment_scope
            scope = environment_scope(self.workspace, cfg, gpu=gpu)
            if payload.get("join_pending") is True:
                for pending in self.store.list(states={"queued", "running"}, kind="diagnostics"):
                    if (_environment_check(pending) and not _run_expired(pending, time.time())
                            and not (pending["state"] == "queued" and self._check_timeout(pending, time.time(), None))
                            and pending.get("researcher") == payload.get("researcher")
                            and pending.get("mock") == bool(cfg["run"].get("mock"))
                            and pending.get("mode") == cfg["run"]["mode"]
                            and pending.get("environment_scope") == scope):
                        if submission_hash:
                            # Record a second tab joining an existing check.
                            with self.store.connect() as db:
                                db.execute("INSERT INTO submission_links VALUES(?,?,?)",
                                           (identifier, submission_hash, pending["id"]))
                        return pending
        run_dir = self.workspace / "runs" / identifier if kind == "analysis" else None
        folder.mkdir(parents=True, exist_ok=True)
        manifest = []
        # Store independent input snapshots; never read a changed upload midway through inference.
        for dotted in INPUT_PATHS:
            section, key = dotted.split(".")
            if cfg.get(section, {}).get(key):
                import shutil
                original = contained(self.workspace, cfg[section][key], exists=True)
                snapshot = folder / (dotted.replace(".", "_") + original.suffix)
                shutil.copy2(original, snapshot)
                cfg[section][key] = str(snapshot)
                manifest.append({"field": dotted, "source": str(original), "snapshot": snapshot.name, "sha256": sha256(snapshot)})
                if dotted in {"target.pdb", "input_review.reference_path"}:
                    for auxiliary in ("residue_mapping.csv", "input_review.json"):
                        source = original.parent / auxiliary
                        if source.is_file():
                            source = contained(self.workspace, source)
                            shutil.copy2(source, folder / auxiliary)
                            manifest.append({"field": auxiliary, "source": str(source), "snapshot": auxiliary, "sha256": sha256(folder / auxiliary)})
        config_path = folder / "config.yaml"
        config_path.write_text(yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False))
        provenance = {"schema_version": 1, "inputs": manifest, "config_sha256": sha256(config_path),
                      "python": sys.version, "mode": cfg["run"]["mode"], "mock": bool(cfg["run"].get("mock"))}
        (folder / "manifest.json").write_text(json.dumps(provenance, indent=2))
        now = time.time()
        job = {"id": identifier, "kind": kind, "state": "queued", "created": now, "updated": now,
               "name": cfg["run"]["name"] if kind == "analysis" else kind,
               "mode": cfg["run"]["mode"], "mock": bool(cfg["run"].get("mock")), "gpu": gpu,
               "run_dir": str(run_dir) if run_dir else None, "config_path": str(config_path),
               "log_path": str(folder / "worker.log"), "result_id": None,
               "public_msa_enabled": public_msa_enabled(cfg),
               "budget_seconds": budget, "elapsed_seconds": 0, "phase": "queued", "progress": {"completed": 0, "total": None},
               "pid": None, "process_stamp": None, "pgid": None, "started": None, "finished": None,
               "error": None, "can_resume": False, "history": [], "resume": False,
               "profile": payload.get("profile"), "submission_id": payload.get("submission_id"), "submission_hash": submission_hash}
        if payload.get("researcher"):
            from .lab import account_name
            job["researcher"] = account_name(payload["researcher"])
        if kind == "diagnostics" and payload.get("environment_only") is True:
            job["environment_only"] = True
            job["gpu_wait_seconds"] = 0.0
            job["environment_scope"] = scope
        if kind == "analysis":
            from .result_catalog import build_identity
            # Preserve the requested selector for policy checks and locks.
            # Only a measured device UUID can authorize reuse on a numbered GPU.
            device = gpu
            if gpu.isdigit() and not job["mock"]:
                from xml.etree.ElementTree import ParseError
                from .gpu_admission import shared_snapshot
                with contextlib.suppress(OSError, subprocess.SubprocessError, ValueError, ParseError):
                    device = shared_snapshot(gpu)[0]
            identity = build_identity(self.workspace, cfg, device, planned_worker=True)
            self.catalog.store_identity(identity)
            job["execution_identity"] = {key: identity[key] for key in ("digest", "reusable", "reasons")}
            job["reuse_results"] = payload.get("reuse_results", True)
            if job["reuse_results"] and identity["reusable"]:
                with self.catalog.reuse_lease(identity["digest"], researcher=job.get("researcher")) as source:
                    if source:
                        job.update(state="complete", phase="reused", finished=now, result_id=source["id"],
                                   run_dir=source["run_root"], reused_result_id=source["id"],
                                   reuse_kind=source["reuse_kind"], full_execution_available=source["full_execution_available"],
                                   reused=True, can_resume=False, source_elapsed_seconds=source.get("elapsed_seconds"))
                        # Keep source ownership through the alias transaction.
                        # Canonical artifacts/status are never rewritten.
                        return self.store.insert(job)
        return self.store.insert(job)

    def resume(self, identifier: str, additional_budget_seconds=None, *, action_id=None, action_payload=None) -> dict:
        from .maintenance import maintenance_lock
        self.store.get(identifier)  # Preserve the missing-job contract before opening its lock.
        if action_id is not None:
            if additional_budget_seconds is not None and (isinstance(additional_budget_seconds, bool)
                    or not isinstance(additional_budget_seconds, (int, float)) or not 0 < additional_budget_seconds <= 604800):
                raise ValueError("추가 실행 시간은 0초 초과, 7일 이하여야 합니다.")
            if action_payload is None:
                action_payload = {"kind": "resume", "budget_seconds": additional_budget_seconds}
            if (not isinstance(action_payload, dict) or action_payload.get("kind") != "resume"
                    or action_payload.get("budget_seconds") != additional_budget_seconds):
                raise ValueError("The cloud resume action payload must match its additional budget.")
            action_payload = json.loads(_resume_action_json(action_id, action_payload))
            if self.store.resume_action_applied(identifier, action_id, action_payload):
                return self.store.get(identifier)
        elif action_payload is not None:
            raise ValueError("A cloud resume action payload requires a stable action ID.")
        with maintenance_lock(self.workspace), catalog_registration_lock(self.store, identifier):
            return self._resume(identifier, additional_budget_seconds, action_id=action_id, action_payload=action_payload)

    def _resume(self, identifier: str, additional_budget_seconds=None, *, action_id=None, action_payload=None) -> dict:
        job = self.store.get(identifier)
        if action_id is not None and self.store.resume_action_applied(identifier, action_id, action_payload):
            return job
        if job.get("run_dir") and (Path(job["run_dir"]) / "retained").exists():
            raise ValueError("정리 보관본은 재개할 수 없습니다. 원본 계산이 필요하면 새 분석으로 재실행하세요.")
        allowed_gpu(job["gpu"])
        if job["kind"] != "analysis" or job["state"] not in {"interrupted", "failed", "partial_failure", "budget_exhausted", "cancelled"}:
            raise ValueError("이 작업은 재개할 수 없습니다.")
        if identifier in self.pending_kills or self._live_attempt_processes(job):
            raise ValueError("앞선 실행 프로세스를 정리 중입니다. 잠시 뒤 재개하세요.")
        if additional_budget_seconds is not None and (isinstance(additional_budget_seconds, bool)
                or not isinstance(additional_budget_seconds, (int, float)) or not 0 < additional_budget_seconds <= 604800):
            raise ValueError("추가 실행 시간은 0초 초과, 7일 이하여야 합니다.")
        if job["state"] == "budget_exhausted" and additional_budget_seconds is None:
            raise ValueError("시간 한도가 소진되었습니다. 재개할 추가 시간(분)을 입력하세요.")
        manifest = json.loads((Path(job["config_path"]).parent / "manifest.json").read_text())
        if sha256(Path(job["config_path"])) != manifest["config_sha256"]:
            raise ValueError("저장된 실행 설정이 바뀌었습니다. 새 작업을 생성하세요.")
        for entry in manifest["inputs"]:
            path = Path(job["config_path"]).parent / entry["snapshot"]
            if not path.is_file() or sha256(path) != entry["sha256"]:
                raise ValueError("입력 스냅샷이 없거나 변경되었습니다. 새 작업을 생성하세요.")
        with self.store.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT payload FROM jobs WHERE id=?", (identifier,)).fetchone()
            current = json.loads(row["payload"])
            if action_id is not None and self.store.resume_action_applied(identifier, action_id, action_payload, connection):
                return current
            if current["state"] not in {"interrupted", "failed", "partial_failure", "budget_exhausted", "cancelled"}:
                raise ValueError("작업이 이미 대기 또는 실행 중입니다.")
            if identifier in self.pending_kills or self._live_attempt_processes(current, connection):
                raise ValueError("앞선 실행 프로세스를 정리 중입니다. 잠시 뒤 재개하세요.")
            if current["state"] == "budget_exhausted" and additional_budget_seconds is None:
                raise ValueError("시간 한도가 소진되었습니다. 재개할 추가 시간(분)을 입력하세요.")
            previous = {"state": current["state"], "finished": current.get("finished"), "elapsed_seconds": current.get("elapsed_seconds", 0)}
            if additional_budget_seconds is not None:
                previous["budget_extension"] = {"previous_budget_seconds": current.get("budget_seconds"),
                                                 "additional_budget_seconds": additional_budget_seconds}
                current["budget_seconds"] = current.get("elapsed_seconds", 0) + additional_budget_seconds
                previous["budget_extension"]["budget_seconds"] = current["budget_seconds"]
            history = current.get("history", []) + [previous]
            # Also reset pre-upgrade rows. A transient read error in a previous
            # attempt must not consume this attempt's 120-second retry window.
            for field in ("waiting_for", "gpu_reading", "gpu_measurement_failed_at", "gpu_wait_since", "gpu_lock"):
                current.pop(field, None)
            current.update(state="queued", resume=Path(current["run_dir"]).exists(), started=None, finished=None,
                           pid=None, pgid=None, process_stamp=None, error=None, history=history, can_resume=False,
                           budget_exceeded=False, catalog_pending=False, cancel_requested=False, updated=time.time())
            current.update(phase="resume_validation", progress={"completed": 0, "total": current.get("progress", {}).get("total")})
            connection.execute("UPDATE jobs SET state='queued',updated=?,payload=? WHERE id=?", (current["updated"], json.dumps(current), identifier))
            if action_id is not None:
                # Both changes commit or roll back together. A crash before the
                # cloud_sync acknowledgement cannot grant another attempt or
                # another budget extension, even if this attempt ends quickly.
                connection.execute("INSERT INTO job_resume_actions VALUES(?,?,?,?,?)",
                                   (action_id, identifier, _resume_action_json(action_id, action_payload),
                                    len(history), current["updated"]))
        return current

    def _live_attempt_processes(self, job: dict, connection=None) -> bool:
        targets = [(job.get("pid"), job.get("process_stamp")), *job.get("descendants", []),
                   *self.store.registered_processes(job["id"], connection)]
        return any(pid and stamp and process_stamp(pid) == stamp for pid, stamp in targets)

    def _cleanup_commands(self, job, targets):
        """Signal only birth-matched owned groups and keep live registry rows."""
        identifier = job["id"]
        for pid, stamp in self.store.registered_processes(identifier):
            self.store.forget_process(identifier, pid, stamp)
        registered = self.store.registered_processes(identifier, owner=(job.get("pid"), job.get("process_stamp")))
        targets = list(dict.fromkeys((pid, stamp) for pid, stamp in [*targets, *registered]))
        guards = {pid for pid, stamp in registered if _private_process_guard(pid, stamp)}
        for pid, stamp in reversed(targets):
            if stamp and process_stamp(pid) == stamp:
                with contextlib.suppress(ProcessLookupError):
                    if pid in guards:
                        # The private subreaper must reap detached descendants
                        # before it releases inherited core/GPU reservations.
                        os.kill(pid, signal.SIGUSR1)
                    else:
                        group = os.getpgid(pid)
                        if group in guards:
                            os.kill(pid, signal.SIGKILL)
                        else:
                            os.killpg(group, signal.SIGKILL)
        for pid, stamp in registered:
            self.store.forget_process(identifier, pid, stamp)
        return [(pid, stamp) for pid, stamp in targets if stamp and process_stamp(pid) == stamp]

    def cancel(self, identifier: str, *, expected_cancel=None) -> dict:
        # Dispatch and worker completion can happen between an API read and
        # write. Decide the transition from the current row under the same
        # transaction that persists it, keeping a live worker cancellable.
        self.store.get(identifier)  # Preserve the public missing-job error.
        with self.store.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT payload FROM jobs WHERE id=?", (identifier,)).fetchone()
            if row is None:
                raise KeyError("작업이 없습니다.")
            job = json.loads(row["payload"])
            _check_cancellation_snapshot(job, expected_cancel)
            if job["state"] == "queued":
                job.update(state="cancelled", phase="cancelled", finished=time.time(),
                           cancel_requested=True,
                           can_resume=job["kind"] == "analysis",
                           catalog_pending=bool(job.get("run_dir") and Path(job["run_dir"]).is_dir()))
                _end_gpu_wait(job, job["finished"])
            elif job["state"] in {"running", "cancelling"}:
                job.update(state="cancelling", phase="cancelling", cancel_requested=True)
            else:
                return job
            job["updated"] = time.time()
            connection.execute("UPDATE jobs SET state=?,updated=?,payload=? WHERE id=?",
                               (job["state"], job["updated"], json.dumps(job), identifier))
        write_platform_status(job)
        return job

    def cancel_many(self, expected_jobs, *, batch_job_ids=None):
        """Validate all reviewed attempts before cancelling any batch member."""
        if (not isinstance(expected_jobs, list) or not 1 <= len(expected_jobs) <= 200
                or any(not isinstance(item, dict) or not isinstance(item.get("job_id"), str)
                       for item in expected_jobs)
                or len({item["job_id"] for item in expected_jobs}) != len(expected_jobs)):
            raise ValueError("작업 상태가 바뀌었습니다. 현재 상태를 확인한 뒤 취소를 다시 선택하세요.")
        current = []
        with self.store.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if batch_job_ids is not None:
                if (not isinstance(batch_job_ids, list) or not 1 <= len(batch_job_ids) <= 200
                        or any(not isinstance(item, str) for item in batch_job_ids)
                        or len(set(batch_job_ids)) != len(batch_job_ids)):
                    raise ValueError("작업 상태가 바뀌었습니다. 현재 상태를 확인한 뒤 취소를 다시 선택하세요.")
                # Single-job resume does not take the batch document lock.
                # Read the entire batch's active set under this write lock,
                # so a concurrent resume cannot bypass full-set approval.
                placeholders = ",".join("?" for _ in batch_job_ids)
                rows = connection.execute(f"SELECT id,state FROM jobs WHERE id IN ({placeholders})", batch_job_ids).fetchall()
                active_ids = {row["id"] for row in rows if row["state"] in ACTIVE}
                if (len(rows) != len(batch_job_ids)
                        or active_ids != {item["job_id"] for item in expected_jobs}):
                    raise ValueError("작업 상태가 바뀌었습니다. 현재 상태를 확인한 뒤 취소를 다시 선택하세요.")
            for expected in expected_jobs:
                row = connection.execute("SELECT payload FROM jobs WHERE id=?", (expected["job_id"],)).fetchone()
                if row is None:
                    raise ValueError("작업 상태가 바뀌었습니다. 현재 상태를 확인한 뒤 취소를 다시 선택하세요.")
                job = json.loads(row["payload"])
                _check_cancellation_snapshot(job, expected)
                current.append(job)
            now = time.time()
            for job in current:
                if job["state"] == "queued":
                    job.update(state="cancelled", phase="cancelled", finished=now, cancel_requested=True,
                               can_resume=job["kind"] == "analysis",
                               catalog_pending=bool(job.get("run_dir") and Path(job["run_dir"]).is_dir()))
                    _end_gpu_wait(job, now)
                else:
                    job.update(state="cancelling", phase="cancelling", cancel_requested=True)
                job["updated"] = now
                connection.execute("UPDATE jobs SET state=?,updated=?,payload=? WHERE id=?",
                                   (job["state"], now, json.dumps(job), job["id"]))
        for job in current:
            write_platform_status(job)
        return current

    def logs(self, identifier: str, offset: int = 0) -> dict:
        job = self.store.get(identifier)
        path = Path(job["log_path"])
        # The worker commits the outcome before indexing results and flushing
        # its final log line. Check the writer before taking the read snapshot.
        closed = job["state"] in TERMINAL and not self._live_attempt_processes(job)
        offset = max(0, offset)
        if path.exists():
            with path.open("rb") as handle:
                offset = min(offset, os.fstat(handle.fileno()).st_size)
                handle.seek(offset)
                data = handle.read(256 * 1024)
                final = closed and handle.tell() >= os.fstat(handle.fileno()).st_size
            # Only advance over whole characters while more bytes can arrive.
            # A malformed byte earlier in the chunk must not consume a valid
            # split character at the end. At true EOF, consume truncated bytes.
            decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
            text = decoder.decode(data, final=final)
            pending, _ = decoder.getstate()
            next_offset = offset + len(data) - len(pending)
        else:
            text, next_offset, final = "", offset, closed
        return {"offset": offset, "next_offset": next_offset, "text": text, "done": final}

    def _spawn(self, job: dict) -> bool:
        try:
            return self._spawn_worker(job)
        except OSError as exc:
            # Storage or process-launch failure belongs to this queue item. A
            # permanently unwritable lock/log must not starve unrelated jobs.
            print(f"[platform launch {job['id']}] {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
            if job["id"] in self.failed_launches:
                return False  # Reconciliation still owns a child awaiting cleanup.
            from .errors import public_error
            message = public_error(ValueError(
                "작업을 시작하지 못했습니다. 서버 저장 공간·잠금 폴더·로그 파일의 쓰기 권한을 확인한 뒤 재개하세요."))
            current = self.store.get(job["id"])
            generation = len(job.get("history", []))
            if len(current.get("history", [])) != generation:
                return False  # An old launch failure cannot consume a resumed attempt.
            if current["state"] == "queued":
                terminal = self.store.update(job["id"], expected_states={"queued"}, expected_history_length=generation, state="failed", phase="launch_failed",
                                             error=message, finished=time.time(), can_resume=job["kind"] == "analysis")
            elif current["state"] == "cancelled" and not current.get("cancel_requested"):
                # Reaping a worker after a registration-write error sends
                # SIGTERM, which that worker can record as cancellation. The
                # cause is still launch failure; preserve actual user cancels.
                terminal = self.store.update(job["id"], expected_states={"cancelled"},
                                             expected_history_length=generation,
                                             expected_attempt=(current.get("pid"), current.get("process_stamp")),
                                             state="failed", phase="launch_failed", error=message,
                                             finished=time.time(), can_resume=job["kind"] == "analysis")
            else:
                terminal = self.store.finish(job["id"], state="failed", launch_failure=True, expected_history_length=generation, expected_attempt=(current.get("pid"), current.get("process_stamp")),
                                             error=message, finished=time.time(), can_resume=job["kind"] == "analysis")
            write_platform_status(terminal)
            return False

    @staticmethod
    def _check_timeout(job, now, reading):
        if not _environment_check(job):
            return None
        since = job.get("gpu_wait_since")
        elapsed = (job.get("gpu_wait_seconds") or 0) + (max(0, now - since) if since is not None else 0)
        # A restart can delay even the first poll. Bound queue age separately
        # so time without a scheduler is never counted as measured GPU contention.
        age = now - job["created"] if job.get("created") is not None else 0
        if max(age, elapsed) < ENVIRONMENT_WAIT_LIMIT:
            return None
        return dict(state="failed", phase="gpu_wait_timeout", waiting_for=None,
                    gpu_reading=reading, gpu_wait_since=None, gpu_wait_seconds=elapsed,
                    error="환경 확인이 10분 안에 시작되지 않았습니다. 환경 확인을 다시 시작하세요.",
                    finished=now, can_resume=False)

    def _fail_gpu_policy(self, job, reading, message):
        self.store.update(job["id"], expected_states={"queued"},
                          expected_history_length=len(job.get("history", [])),
                          state="failed", phase="gpu_policy", waiting_for=None,
                          gpu_reading=reading, error=message, finished=time.time(),
                          can_resume=job["kind"] == "analysis")

    def _gpu_wait(self, job, reading=None):
        now = time.time()
        timeout = self._check_timeout(job, now, reading)
        if timeout:
            self.store.update(job["id"], expected_states={"queued"},
                              expected_history_length=len(job.get("history", [])), **timeout)
            return
        if reading and reading.get("reason") in {"telemetry", "policy"}:
            first = job.get("gpu_measurement_failed_at") or now
            if now - first >= 120:
                message = "GPU 상태를 120초 동안 확인하지 못했습니다. GPU 번호와 nvidia-smi를 확인하고 재개하세요."
                if reading["reason"] == "policy":
                    message = "GPU 메모리 예약 설정을 관리자에게 확인해 주세요."
                elif _environment_check(job):
                    message = "GPU 상태를 읽지 못했습니다. 관리자에게 GPU 연결을 확인해 달라고 요청하세요."
                self.store.update(job["id"], expected_states={"queued"}, expected_history_length=len(job.get("history", [])),
                                  state="failed", phase="gpu_telemetry", waiting_for=None, gpu_reading=reading,
                                  error=message, finished=now, can_resume=job["kind"]=="analysis")
                return
            self.store.update(job["id"], expected_states={"queued"}, expected_history_length=len(job.get("history", [])), gpu_measurement_failed_at=first)
        elif job.get("gpu_measurement_failed_at"):
            self.store.update(job["id"], expected_states={"queued"}, expected_history_length=len(job.get("history", [])), gpu_measurement_failed_at=None)
        # Legacy queue entries may predate timing fields. Start measuring at
        # first observation without inventing a wait for historical records.
        timer = {}
        if _environment_check(job):
            if job.get("gpu_wait_seconds") is None:
                timer["gpu_wait_seconds"] = 0.0
            if job.get("gpu_wait_since") is None:
                timer["gpu_wait_since"] = now
        if timer or job.get("phase") != "waiting_for_gpu" or job.get("gpu_reading") != reading:
            self.store.update(job["id"], expected_states={"queued"}, expected_history_length=len(job.get("history", [])),
                              phase="waiting_for_gpu", waiting_for="gpu", gpu_reading=reading, **timer)

    def _spawn_worker(self, job: dict) -> bool:
        import fcntl
        try:
            allowed_gpu(job["gpu"])
        except ValueError as exc:
            self.store.update(job["id"], expected_states={"queued"}, expected_history_length=len(job.get("history", [])), state="failed", phase="gpu_policy", error=str(exc),
                              finished=time.time(), can_resume=False)
            return False
        try:
            path = gpu_lock_path(job["gpu"])
            path.parent.mkdir(parents=True, exist_ok=True)
        except (ValueError, OSError):
            self._fail_gpu_policy(job, {"reason": "lock_path"},
                                  "관리자에게 GPU 잠금 폴더의 경로와 쓰기 권한을 확인해 달라고 요청하세요.")
            return False
        from .gpu_admission import is_shared_analysis, shared_reservation
        with contextlib.ExitStack() as lifetime:
            gpu = job["gpu"]
            reading = None
            checking = _environment_check(job)
            if is_shared_analysis(job) or checking:
                # Retry per check. A previous analysis may have cached a denial
                # just before a lock was released or this check was resubmitted.
                retry_key = ("check", job["id"]) if checking else gpu
                until, previous = self.gpu_retry.get(retry_key, (0, None))
                if time.monotonic() < until:
                    self._gpu_wait(job, previous)
                    return False
                reading, handles = lifetime.enter_context(shared_reservation(gpu, path.parent))
                if reading["reason"] == "reservation_limit":
                    self.gpu_retry.pop(retry_key, None)
                    self._fail_gpu_policy(job, reading,
                                          "예약할 수 있는 GPU 메모리를 초과했습니다. 관리자에게 예약량 조정을 요청하세요.")
                    return False
                if checking and handles:
                    # Serialize probes across workspaces and numeric/UUID aliases.
                    # Do not unlock another worker or skip the memory reservation.
                    guard = path.parent / ("gpu-" + reading["uuid"] + ".check.lock")
                    guard_fd = os.open(guard, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
                    probe = lifetime.enter_context(os.fdopen(guard_fd, "r+b"))
                    try:
                        fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        reading = {**reading, "reason": "diagnostics"}
                    else:
                        handles = [*handles, probe]
                if reading["reason"]:
                    self.gpu_retry[retry_key] = (time.monotonic() + (3 if checking else 10), reading)
                    self._gpu_wait(job, reading)
                    return False
                self.gpu_retry.pop(retry_key, None)
                lock = handles[0]
            else:
                lock = lifetime.enter_context(path.open("a+"))
                handles = [lock]
                try:
                    fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    self._gpu_wait(job, {"reason": "exclusive"})
                    return False
            identity = os.fstat(lock.fileno())
            with self.store.connect() as connection:
                connection.execute("BEGIN IMMEDIATE")
                row = connection.execute("SELECT payload FROM jobs WHERE id=?", (job["id"],)).fetchone()
                current = json.loads(row["payload"])
                if current["state"] != "queued" or len(current.get("history", [])) != len(job.get("history", [])):
                    return False
                # Waiting for the SQLite writer can itself cross the deadline.
                # Decide using the locked row and the exact proposed start time.
                now = time.time()
                timeout = self._check_timeout(current, now, current.get("gpu_reading"))
                if timeout:
                    current.update(timeout, updated=now)
                    connection.execute("UPDATE jobs SET state='failed',updated=?,payload=? WHERE id=?",
                                       (now, json.dumps(current), current["id"]))
                    return False
                # Serialize the launch decision with a concurrent revocation.
                # Pre-upgrade jobs lack this flag; also check the actual config
                # again in the detached worker before any CLI entrypoint.
                if current.get("public_msa_enabled") and _msa_revoked(connection, current.get("researcher")):
                    _end_gpu_wait(current, now)
                    current.update(state="failed", phase="msa_consent", updated=now, finished=now,
                                   error=MSA_REVOKED_ERROR, can_resume=current["kind"] == "analysis")
                    connection.execute("UPDATE jobs SET state='failed',updated=?,payload=? WHERE id=?",
                                       (now, json.dumps(current), current["id"]))
                    return False
                current.update(state="running", phase="starting", started=now, finished=None, updated=now,
                               waiting_for=None, gpu_reading=reading, gpu_lock={"path": str(path), "device": identity.st_dev,
                                                         "inode": identity.st_ino, "scope": "user_host"})
                _end_gpu_wait(current, now)
                if reading is not None:
                    # The primary shared lock uses the NVIDIA UUID, even when the user selected its index.
                    current["gpu_lock"]["path"] = str(path.parent / ("gpu-" + reading["uuid"] + ".lock"))
                connection.execute("UPDATE jobs SET state='running',updated=?,payload=? WHERE id=?", (current["updated"], json.dumps(current), job["id"]))
                job = current
            environment = os.environ.copy()
            package_root = str(Path(__file__).resolve().parents[2])
            # Bootstrap discovery belongs only to the core worker interpreter.
            # A wheel's package_root is its Python-version-specific site-packages;
            # adding it to PYTHONPATH would also contaminate engine subprocesses
            # that intentionally use another Python ABI and dependency set.
            bootstrap = "import runpy,sys;sys.path.insert(0,sys.argv.pop(1));runpy.run_module(sys.argv.pop(1),run_name='__main__',alter_sys=True)"
            environment["NANOCOFOLD_ROOT"] = str(self.workspace)
            environment["PYTHONUNBUFFERED"] = "1"
            environment["CUDA_VISIBLE_DEVICES"] = reading["uuid"] if reading else job["gpu"]
            environment["NANOCOFOLD_GPU_LOCK_FD"] = str(lock.fileno())
            inherited = tuple(handle.fileno() for handle in handles)
            if len(handles) > 1:
                environment["NANOCOFOLD_GPU_RESERVATION_FDS"] = ",".join(map(str, inherited[1:]))
            else:
                environment.pop("NANOCOFOLD_GPU_RESERVATION_FDS", None)
            with Path(job["log_path"]).open("ab", buffering=0) as log:
                child = subprocess.Popen([sys.executable, "-u", "-c", bootstrap, package_root, "nanocofold.platform.worker", "--workspace", str(self.workspace), "--job", job["id"]],
                                         cwd=self.workspace, env=environment, stdout=log, stderr=subprocess.STDOUT,
                                         start_new_session=True, pass_fds=inherited)
            self.children[job["id"]] = child
            try:
                stamp = process_stamp(child.pid)
                if not stamp:
                    raise RuntimeError("작업 등록에 필요한 프로세스 시작 식별자를 확인하지 못했습니다.")
                self.store.update(job["id"], pid=child.pid, pgid=child.pid, process_stamp=stamp)
            except BaseException:
                # The DB write can fail before or after its commit. In either
                # case the Popen handle still owns this child: stop and reap it
                # before allowing reconciliation to call the launch interrupted.
                self.failed_launches[job["id"]] = child
                self._reap_failed_launch(job["id"], child)
                raise
            return True

    def _reap_failed_launch(self, identifier: str, child: subprocess.Popen):
        targets = list(self.observed_descendants.get(identifier, []))
        if child.poll() is None:
            targets = list(dict.fromkeys(targets + descendants(child.pid)))
            self.observed_descendants[identifier] = targets
            with contextlib.suppress(ProcessLookupError):
                child.terminate()
        try:
            child.wait(timeout=3)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(ProcessLookupError):
                child.kill()
            child.wait(timeout=3)
        # A write may have committed before raising, allowing the registered
        # worker to begin. Retain and verify independent-session descendants as
        # well; numeric PIDs alone never authorize signalling another process.
        for pid, stamp in targets:
            if pid != child.pid and stamp and process_stamp(pid) == stamp:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(os.getpgid(pid), signal.SIGKILL)
        self.observed_descendants.pop(identifier, None)
        self.children.pop(identifier, None)
        self.failed_launches.pop(identifier, None)

    def _terminate(self, job: dict):
        identifier = job["id"]
        attempt = (job.get("pid"), job.get("process_stamp"))
        if (identifier in self.pending_kills
                and self.pending_kill_attempts.get(identifier, attempt) != attempt):
            self.pending_kills.pop(identifier, None)
            self.pending_kill_attempts.pop(identifier, None)
            return
        if identifier not in self.pending_kills:
            owned = bool(job.get("process_stamp")) and process_stamp(job.get("pid")) == job["process_stamp"]
            targets = descendants(job["pid"]) if owned else self.observed_descendants.get(identifier, job.get("descendants", []))
            targets = [*targets, *self.store.registered_processes(identifier, owner=(job.get("pid"), job.get("process_stamp")))]
            # Save the child birth identities before signalling their parent.
            # A browser/server restart during the grace period must retain the
            # authority to clean independent-session engine children.
            current = self.store.update(identifier, expected_states={"running", "cancelling"},
                                        expected_attempt=(job.get("pid"), job.get("process_stamp")), descendants=targets)
            if (current["state"] not in {"running", "cancelling"}
                    or (current.get("pid"), current.get("process_stamp")) != (job.get("pid"), job.get("process_stamp"))):
                return
            self.pending_kills[identifier] = (time.monotonic(), targets)
            self.pending_kill_attempts[identifier] = attempt
            if owned and process_stamp(job["pid"]) == job["process_stamp"]:
                with contextlib.suppress(ProcessLookupError):
                    os.kill(job["pid"], signal.SIGTERM)
        started, targets = self.pending_kills[identifier]
        if time.monotonic() - started < 3:
            return
        # A worker stuck inside an extension may not react to SIGTERM. Include
        # its birth identity in hard cleanup and wait for its death as well.
        remaining = self._cleanup_commands(job, [*targets, (job.get("pid"), job.get("process_stamp"))])
        if remaining:
            self.pending_kills[identifier] = (started, remaining)
            return
        self.pending_kills.pop(identifier, None)
        self.pending_kill_attempts.pop(identifier, None)
        latest = self.store.get(identifier)
        state = "budget_exhausted" if latest.get("budget_exceeded") else "cancelled"
        now = time.time()
        elapsed = latest.get("elapsed_seconds", 0)
        terminal = self.store.finish(identifier, state=state, expected_attempt=(job.get("pid"), job.get("process_stamp")), finished=now, elapsed_seconds=elapsed,
                                     can_resume=job["kind"] == "analysis")
        write_platform_status(terminal)

    def _tick(self):
        # A failed cleanup must retain the known Popen owner, even when the
        # registration write never produced a durable PID/birth stamp.
        for identifier, child in list(self.failed_launches.items()):
            self._reap_failed_launch(identifier, child)
        for identifier in list(self.pending_kills):
            self._terminate(self.store.get(identifier))
        jobs_by_id = {job["id"]: job for job in self.store.list(states=ACTIVE)}
        for job in self.store.list(states=TERMINAL, cleanup=True):
            jobs_by_id[job["id"]] = job
        for identifier in set(self.children) | set(self.observed_descendants) | self.store.registered_jobs():
            if identifier not in jobs_by_id:
                with contextlib.suppress(KeyError):
                    jobs_by_id[identifier] = self.store.get(identifier)
        jobs = list(jobs_by_id.values())
        for job in jobs:
            if job["state"] in TERMINAL:
                child = self.children.get(job["id"])
                if child and child.poll() is not None:
                    self.children.pop(job["id"], None)
                recorded = self.observed_descendants.pop(job["id"], job.get("descendants", []))
                remaining = self._cleanup_commands(job, [(pid, stamp) for pid, stamp in recorded if pid != job.get("pid")])
                if recorded:
                    self.store.update(job["id"], expected_attempt=(job.get("pid"), job.get("process_stamp")), descendants=remaining, last_descendants=recorded)
                continue
            if job["state"] not in {"running", "cancelling"}:
                continue
            identifier = job["id"]
            child = self.children.get(identifier)
            alive = bool(job.get("process_stamp")) and process_stamp(job.get("pid")) == job["process_stamp"]
            if child:
                child.poll()  # reap our child; worker itself persists successful completion.
            if not alive:
                current = self.store.get(identifier)
                if (current.get("pid"), current.get("process_stamp")) != (job.get("pid"), job.get("process_stamp")):
                    continue
                # Tool processes can use independent sessions. Reap descendants
                # recorded before a forced worker death, even after reparenting.
                remaining = self._cleanup_commands(job, self.observed_descendants.get(identifier, job.get("descendants", [])))
                if remaining:
                    self.observed_descendants[identifier] = remaining
                    continue
                self.observed_descendants.pop(identifier, None)
                if current["state"] in {"running", "cancelling"}:
                    state = "cancelled" if current["state"] == "cancelling" else "interrupted"
                    if current.get("budget_exceeded"):
                        state = "budget_exhausted"
                    now = time.time()
                    # Recovery time is not evidence of time spent computing.
                    # Use the last confirmed cumulative worker/supervisor reading.
                    elapsed = current.get("elapsed_seconds", 0)
                    terminal = self.store.finish(identifier, state=state, expected_attempt=(job.get("pid"), job.get("process_stamp")), finished=now, elapsed_seconds=elapsed,
                                                 error="실행 프로세스가 종료되었습니다. 기록된 완료 단계만 재개할 수 있습니다.", can_resume=job["kind"] == "analysis")
                    write_platform_status(terminal)
                # A dead worker may leave tool children; finish pending cleanup.
                if identifier in self.pending_kills:
                    self._terminate(job)
                self.children.pop(identifier, None)
                continue
            previous_elapsed = job.get("history", [])[-1].get("elapsed_seconds", 0) if job.get("history") else 0
            elapsed = previous_elapsed + time.time() - (job["started"] or time.time())
            observed = descendants(job["pid"])
            self.observed_descendants[identifier] = observed
            if _run_expired(job, time.time()) and job["state"] == "running":
                attempt = (job.get("pid"), job.get("process_stamp"))
                job = self.store.update(identifier, expected_states={"running"}, expected_attempt=attempt,
                                        state="cancelling", phase="environment_timeout",
                                        environment_timeout=True, elapsed_seconds=elapsed,
                                        error=ENVIRONMENT_TIMEOUT_ERROR)
                if (job.get("pid"), job.get("process_stamp")) != attempt:
                    continue
            elif job.get("budget_seconds") and elapsed >= job["budget_seconds"]:
                attempt = (job.get("pid"), job.get("process_stamp"))
                job = self.store.update(identifier, expected_states={"running"}, expected_attempt=attempt, state="cancelling", phase="budget_exhausted", budget_exceeded=True, elapsed_seconds=elapsed)
                if (job.get("pid"), job.get("process_stamp")) != attempt:
                    continue
            if job["state"] == "cancelling":
                self._terminate(job)
            else:
                progress = {**self._progress(job), **msa_acquisition_status(job["run_dir"])} if job.get("run_dir") else self._progress(job)
                self.store.update(identifier, expected_states={"running"}, expected_attempt=(job.get("pid"), job.get("process_stamp")), elapsed_seconds=elapsed, descendants=observed, **progress)
        jobs = self.store.list(states=ACTIVE)
        from .gpu_admission import is_shared_analysis
        active_checks = {j["id"] for j in jobs if _environment_check(j) and j["state"] == "queued"}
        for key in list(self.gpu_retry):
            if isinstance(key, tuple) and key[1] not in active_checks:
                self.gpu_retry.pop(key)
        exclusive = {job["gpu"] for job in jobs if job["state"] in {"running","cancelling"} and not is_shared_analysis(job)}
        occupied = {job["gpu"] for job in jobs if job["kind"] in {"analysis", "diagnostics"} and job["state"] in {"running", "cancelling"}}
        cpu_kinds = {job["kind"] for job in jobs if job["kind"] != "analysis" and job["state"] in {"running", "cancelling"}}
        admitted = set()
        for job in reversed(jobs):
            if job["state"] != "queued":
                continue
            if _environment_check(job):
                reason = ("setup" if "setup" in cpu_kinds else
                          "diagnostics" if "diagnostics" in cpu_kinds else
                          "exclusive" if job["gpu"] in exclusive else None)
                if reason:
                    self._gpu_wait(job, {"reason": reason})
                    continue
            elif job["kind"] in {"analysis", "diagnostics"} and job["gpu"] in (exclusive if is_shared_analysis(job) else occupied):
                self._gpu_wait(job, {"reason": "exclusive"})
                continue
            if job.get("gpu_wait_since") is not None and ("setup" in cpu_kinds or job["kind"] in cpu_kinds):
                self.store.update(job["id"], expected_states={"queued"}, expected_history_length=len(job.get("history", [])),
                                  phase="queued", waiting_for=None, gpu_wait_since=None,
                                  gpu_wait_seconds=job["gpu_wait_seconds"] + max(0, time.time() - job["gpu_wait_since"]))
            if job["kind"] in {"analysis", "diagnostics"} and "setup" in cpu_kinds:
                continue
            if job["kind"] == "setup" and occupied:
                continue
            if job["kind"] != "analysis" and job["kind"] in cpu_kinds:
                continue
            # Stagger starts so a large card cannot admit an entire backlog
            # in one pass. The next tick takes a fresh NVIDIA snapshot.
            if is_shared_analysis(job) and job["gpu"] in admitted:
                self._gpu_wait(job, {"reason": "admission"})
                continue
            if not self._spawn(job):
                continue
            if is_shared_analysis(job):
                admission = self.store.get(job["id"]).get("gpu_reading") or {}
                admitted.update((job["gpu"], admission.get("uuid"), admission.get("index")))
            if job["kind"] in {"analysis", "diagnostics"}:
                if job["kind"] == "diagnostics":
                    cpu_kinds.add("diagnostics")
                occupied.add(job["gpu"])
                if not is_shared_analysis(job):
                    exclusive.add(job["gpu"])
            else:
                cpu_kinds.add(job["kind"])

        self._start_catalog_recovery()

    def _start_catalog_recovery(self):
        # One bounded background task at a time; hashing never blocks queue
        # cancellation/dispatch. Only newly persisted recovery markers are read.
        if self.catalog_thread and self.catalog_thread.is_alive():
            return
        for job in self.store.list(states=TERMINAL, catalog_pending=True):
            if self.catalog_retry_after.get(job["id"], 0) > time.monotonic() or self._live_attempt_processes(job):
                continue
            self.catalog_thread = threading.Thread(target=self._recover_catalog, args=(job,),
                                                   name="nanocofold-result-index", daemon=True)
            self.catalog_thread.start()
            return

        if time.monotonic() >= self.next_vhh_backfill:
            self.next_vhh_backfill = time.monotonic() + 10
            self.catalog_thread = threading.Thread(target=self._backfill_vhh, name="nanocofold-sequence-index", daemon=True)
            self.catalog_thread.start()

    def _backfill_vhh(self):
        try:
            if not self.catalog.backfill_vhh():
                self.next_vhh_backfill = float("inf")  # New registrations maintain the index in their transaction.
        except (OSError, sqlite3.Error) as exc:
            print(f"[platform sequence index] {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)

    def _recover_catalog(self, snapshot):
        identifier = snapshot["id"]
        attempt = (snapshot.get("pid"), snapshot.get("process_stamp"))
        try:
            with catalog_registration_lock(self.store, identifier):
                job = self.store.get(identifier)
                if (not job.get("catalog_pending") or job["state"] not in TERMINAL
                        or (job.get("pid"), job.get("process_stamp")) != attempt or self._live_attempt_processes(job)):
                    return
                root = Path(job["run_dir"])
                if root.is_dir():
                    from ..config import load_config
                    from .result_catalog import assigned_gpu, build_identity
                    reference = job.get("execution_identity")
                    identity = self.catalog.get_identity(reference["digest"]) if reference else None
                    if identity:
                        current = build_identity(self.workspace, load_config(job["config_path"]),
                                                 assigned_gpu(job), planned_worker=True)
                        if current["digest"] != identity["digest"]:
                            identity = {**identity, "reusable": False,
                                        "reasons": identity.get("reasons", []) + ["Runtime or inputs changed during execution"]}
                    self.catalog.register(identifier, root, identity, state=job["state"])
                self.store.update(identifier, expected_states=TERMINAL, expected_attempt=attempt,
                                  catalog_pending=False, catalog_error=None)
                self.catalog_retry_after.pop(identifier, None)
        except Exception as exc:
            # Preserve the durable retry marker; a new server can retry too.
            self.catalog_retry_after[identifier] = time.monotonic() + 30
            from .errors import public_error
            with contextlib.suppress(Exception):
                self.store.update(identifier, expected_states=TERMINAL, expected_attempt=attempt,
                                  catalog_error=public_error(exc))
            print(f"[platform catalog {identifier}] {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)

    def _progress(self, job: dict) -> dict:
        from .eta import RuntimeEstimator
        if not hasattr(self, "_runtime_estimator"):
            self._runtime_estimator = RuntimeEstimator()
        eta = self._runtime_estimator.estimate(job)
        if not job.get("run_dir"):
            return {}
        path = Path(job["run_dir"]) / "run_state.json"
        try:
            state = self._runtime_estimator.metadata_cache.read(path)
            if not isinstance(state, dict) or not isinstance(state.get("phases", {}), dict):
                raise ValueError("진행 상태 형식 오류")
            phases = state.get("phases", {})
            stages = {"complex": ("input", "prediction", "final"), "design": ("target", "design", "tier2", "final"), "screen": ("target", "screen", "final"), "mature": ("target", "mature", "final")}[job["mode"]]
            execution = state.get("execution", {})
            # These files are observations, not queue control inputs. A
            # malformed nested record must not abort this tick and starve
            # otherwise independent queued work on another GPU.
            if (not all(isinstance(value, dict) for value in phases.values())
                    or not isinstance(execution, dict)):
                raise ValueError("진행 단계/실행 상태 형식 오류")
            completed_phases = execution.get("completed_phases", list(phases))
            if (not isinstance(completed_phases, list)
                    or not all(isinstance(value, str) for value in completed_phases)):
                raise ValueError("완료 단계 목록 형식 오류")
            if job.get("resume") and (execution.get("state") != "running" or "completed_phases" not in execution):
                return {"phase": "resume_validation", "progress": {"completed": None, "total": len(stages)}, "eta": eta}
            completed = set(completed_phases) if execution.get("state") == "running" else set(phases)
            if job["mode"] == "complex":
                from .eta import complex_model_observations
                observation = complex_model_observations(job, state=state, metadata_cache=self._runtime_estimator.metadata_cache)
                return {"phase": "prediction" if "final" not in completed else "complete",
                        "progress": observation["progress"], "eta": eta}
            if state.get("current_phase") is not None and not isinstance(state["current_phase"], str):
                raise ValueError("현재 단계 이름은 문자열이어야 합니다.")
            phase = state.get("current_phase") or next((name for name in stages if name not in completed), "complete")
            comparison_path = Path(job["run_dir"]) / "02_comparison/comparison_status.json"
            if comparison_path.is_file():
                comparison = json.loads(comparison_path.read_text())
                if not isinstance(comparison, dict):
                    raise ValueError("엔진 비교 진행 상태는 객체여야 합니다.")
                rows = comparison.get("rows")
                total = comparison.get("expected_rows")
                if (not isinstance(rows, list) or type(total) is not int or total < 0
                        or len(rows) > total or any(not isinstance(row, dict)
                            or not isinstance(row.get("status"), str)
                            or row["status"] not in {"complete", "failed"} for row in rows)):
                    raise ValueError("엔진 비교 진행 상태 형식 오류")
                return {"phase": "engine_comparison" if comparison.get("status") == "running" else phase,
                        "progress": {"completed": len(rows), "total": total,
                                     "succeeded": sum(row["status"] == "complete" for row in rows),
                                     "failed": sum(row["status"] == "failed" for row in rows)}, "eta": eta}
            if phase in {"colabfold_screen", "boltz_rescore"} and eta.get("total") is not None:
                return {"phase": phase, "progress": {"completed": eta.get("completed", 0), "total": eta["total"]}, "eta": eta}
            return {"phase": phase, "progress": {"completed": sum(name in completed for name in stages), "total": len(stages)}, "eta": eta}
        except FileNotFoundError:
            return {"eta": eta}
        except (ValueError, OSError):
            return {"phase": "state_unreadable", "error": "진행 상태 파일을 읽지 못했습니다. 로그를 확인하세요.",
                    "eta": {**eta, "status": "unavailable", "remaining_seconds": None, "lower_seconds": None, "upper_seconds": None}}

    def _loop(self):
        import fcntl
        self.lockfile = (self.store.root / "supervisor.lock").open("a+")
        while not self.stop_event.is_set():
            try:
                fcntl.flock(self.lockfile.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                # Standby servers can take over after the current supervisor exits.
                self.stop_event.wait(self.interval)
        else:
            self.lockfile.close()
            return
        next_heartbeat = 0.0
        try:
            while not self.stop_event.is_set():
                try:
                    self._tick()
                    if time.monotonic() >= next_heartbeat:
                        marker = self.store.root / "supervisor.heartbeat"
                        fd = os.open(marker, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
                        try:
                            os.utime(fd)
                        finally:
                            os.close(fd)
                        next_heartbeat = time.monotonic() + 5
                except Exception as exc:
                    print(f"[platform queue] {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
                self.stop_event.wait(self.interval)
        finally:
            fcntl.flock(self.lockfile.fileno(), fcntl.LOCK_UN)
            self.lockfile.close()
