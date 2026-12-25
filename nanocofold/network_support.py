"""Passive connection diagnostics. Also runs standalone with the standard library.

Never initiate requests or write to a workspace. Reports are built from an
allowlist, not from redacting arbitrary exception text, headers or filenames.
"""
import contextlib
import datetime as dt
import errno
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import socket
import sqlite3
import ssl
import stat
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import urllib.parse

# Short, stable codes are also useful in a photograph of the terminal.
_HINTS = {
    "INVALID_RESPONSE": ("응답이 비었거나 손상됐습니다. 연결을 확인한 뒤 다시 받으세요.",
                         "The response was empty or damaged. Check the connection and download again."),
    "MSA_UNCERTAIN": ("공용 MSA 접수 여부가 불확실해 중복 제출을 막았습니다. 원인은 확인되지 않았습니다. 기록을 보존하고 관리자에게 접수 여부를 확인하세요.",
                      "Public MSA submission is uncertain. Cause unknown. Duplicate submission blocked. Keep the receipt and ask the operator to confirm acceptance."),
    "CONNECT": ("서버에 연결하지 못했습니다. 접속 경로와 서비스 상태를 확인하세요.",
                "Connection failed. Check the route and service availability."),
    "DNS": ("서버 이름을 찾지 못했습니다. 관리자에게 DNS 설정을 확인해 달라고 하세요.",
            "Name lookup failed. Ask IT to check DNS resolution."),
    "TLS_EXPIRED": ("인증서가 만료됐습니다. 서버 시각을 확인하고 관리자에게 갱신을 요청하세요.",
                    "Certificate expired. Check the system clock and ask IT about renewal."),
    "TLS_NOT_YET_VALID": ("인증서 유효기간 전입니다. 서버 시각과 인증서를 확인하세요.",
                           "Certificate not yet valid. Check the clock and certificate."),
    "TLS_HOSTNAME": ("인증서의 서버 이름이 일치하지 않습니다. 관리자에게 연결 경로를 문의하세요.",
                     "Certificate hostname mismatch. Ask IT to check the connection route."),
    "TLS_ISSUER": ("인증서 발급자를 확인할 수 없습니다. 관리자에게 인증서 체인을 확인해 달라고 하세요.",
                   "Could not verify the certificate issuer. Ask IT to check the trust chain."),
    "TLS_CERT": ("인증서를 신뢰할 수 없습니다. 서버 시각과 사내 인증서 설정을 확인하세요.",
                 "Certificate verification failed. Check the system clock and corporate trust store."),
    "TLS": ("보안 연결을 맺지 못했습니다. 관리자에게 TLS 연결을 확인해 달라고 하세요.",
            "TLS negotiation failed. Ask IT to check the TLS connection."),
    "HTTP_407": ("프록시가 인증을 요청했습니다. 관리자에게 프록시 로그인을 확인해 달라고 하세요.",
                 "The proxy requires authentication. Ask IT about proxy access."),
    "HTTP_401": ("인증이 필요합니다. 서비스 로그인과 접근 권한을 확인하세요.",
                 "Authentication required. Check sign-in and service access."),
    "HTTP_403": ("접근이 거부됐습니다. 서비스 권한과 사내 접근 정책을 함께 확인하세요.",
                 "Access denied. Check service permissions and company access rules."),
    "HTTP_404": ("요청한 자료를 찾지 못했습니다. 입력 번호나 파일 버전을 확인하세요.",
                 "Resource not found. Check the identifier or file version."),
    "HTTP_429": ("요청 횟수가 제한됐습니다. 로그의 재시도 가능 시각을 확인하세요.",
                 "Rate limited. Check the log for the retry time."),
    "NO_ROUTE": ("연결 경로가 없습니다. 관리자에게 라우팅과 접근 정책을 확인해 달라고 하세요.",
                 "Network unreachable. Ask IT to check routing and access rules."),
    "REFUSED": ("연결이 거부됐습니다. 서비스 상태와 접속 경로를 확인하세요.",
                "Connection refused. Check service availability and access."),
    "RESET": ("연결이 중간에 끊겼습니다. 해당 시각의 서비스·프록시 기록을 확인하세요.",
              "Connection interrupted. Check service and proxy logs for this time."),
    "TIMEOUT": ("제한 시간 안에 응답이 없었습니다. 서버 지연과 통신 차단은 이 기록만으로 구분할 수 없습니다.",
                "Timed out. This alone cannot distinguish a slow service from a blocked connection."),
    "UNEXPECTED_HTML": ("요청한 자료 대신 웹페이지가 왔습니다. 로그인 안내나 접근 제한 페이지인지 관리자에게 확인하세요.",
                        "A web page arrived instead of the requested data. Ask IT to check for a sign-in or access page."),
    "PROXY": ("프록시 연결에 실패했습니다. 관리자에게 프록시 설정을 확인해 달라고 하세요.",
              "Proxy connection failed. Ask IT to check the proxy settings."),
    "HTTP_5XX": ("서비스 또는 중계 서버가 오류를 반환했습니다. 해당 시각의 장애 기록을 확인하세요.",
                 "Service or gateway error. Check availability at the recorded time."),
    "HTTP_OTHER": ("예상과 다른 HTTP 응답입니다. 응답 코드와 접속 권한을 확인하세요.",
                   "Unexpected HTTP response. Check the status code and service access."),
}
_GPU = {
    "exclusive": ("다른 작업이 GPU를 단독 예약했습니다. 사용률이 낮아도 기다릴 수 있습니다.", "Another job reserved the GPU exclusively, even if utilization is low."),
    "setup": ("설치가 끝나기를 기다립니다.", "Waiting for installation."),
    "diagnostics": ("다른 점검이 끝나기를 기다립니다.", "Waiting for another check."),
    "capacity": ("예약분을 제외한 GPU 메모리가 부족합니다.", "Insufficient GPU memory after reservations."),
    "utilization": ("GPU 사용률이 높습니다.", "GPU utilization is high."),
    "reservation_limit": ("GPU 메모리 예약량이 한도를 넘었습니다.", "The GPU reservation exceeds the limit."),
    "admission": ("다른 작업의 GPU 예약을 처리하고 있습니다.", "Processing a different GPU reservation."),
    "telemetry": ("GPU 상태를 읽지 못했습니다. 드라이버를 확인하세요.", "GPU status unavailable. Check the driver."),
    "lock_path": ("GPU 잠금 폴더의 경로와 권한을 확인하세요.", "Check the GPU lock directory and permissions."),
    "policy": ("GPU 예약 설정을 확인하세요.", "Check the GPU reservation policy."),
}
_SERVICES = {"MSA": "MSA (api.colabfold.com)", "PDB": "RCSB PDB", "MODEL": "MODEL"}
_OPERATIONS = {"SUBMIT", "POLL", "DOWNLOAD", "LOOKUP"}
_STAMP = r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ"
_MARKER = re.compile(r"^\[NCF-NET\] (" + _STAMP + r") ([A-Z]+) ([A-Z]+) ([A-Z0-9_]+) (\d{1,10})ms$")
_LIMIT = 128 * 1024


def _http(status):
    if type(status) is int and 300 <= status <= 599:
        return "HTTP_" + str(status)
    return None


def _hint(code, en):
    key = code if code in _HINTS else ("HTTP_5XX" if code.startswith("HTTP_5") else "HTTP_OTHER")
    return _HINTS[key][int(en)]


class ProxyConfigurationError(ValueError):
    """The selected route cannot be used securely."""


class InvalidResponse(ValueError):
    """The remote body is empty, truncated or corrupt."""


def validate_response_length(response, total):
    """Check an entire body after bounded reads, including clean early EOF."""
    headers = getattr(response, "headers", None) or {}
    declared = headers.get("Content-Length", headers.get("content-length"))
    if not total or (declared is not None and str(declared).strip().lstrip("0") != str(total)):
        raise InvalidResponse(_hint("INVALID_RESPONSE", False))


class UnexpectedHTML(ValueError):
    """An HTML document was returned where a binary file was required."""


def is_html(data):
    """Observe only the prefix of an existing response. Do not store its contents."""
    return isinstance(data, (bytes, bytearray)) and bool(re.match(
        rb"^(?:\xef\xbb\xbf)?\s*(?:<!doctype\s+html|<html)(?:[\s>])", data[:256], re.I))


def network_code(exc):
    """Only call on a known external transfer. Do not classify generic OS failures."""
    if isinstance(exc, ProxyConfigurationError) or getattr(exc, "ncf_proxy_failure", False):
        return "PROXY"
    if isinstance(exc, InvalidResponse):
        return "INVALID_RESPONSE"
    if isinstance(exc, UnexpectedHTML):
        return "UNEXPECTED_HTML"
    if isinstance(exc, urllib.error.HTTPError):
        return _http(exc.code)
    if isinstance(exc, urllib.error.URLError):
        exc = exc.reason
    if isinstance(exc, ssl.SSLCertVerificationError):
        return {9: "TLS_NOT_YET_VALID", 10: "TLS_EXPIRED", 18: "TLS_ISSUER", 19: "TLS_ISSUER",
                20: "TLS_ISSUER", 21: "TLS_ISSUER", 64: "TLS_HOSTNAME",
                62: "TLS_HOSTNAME"}.get(getattr(exc, "verify_code", None), "TLS_CERT")
    for cls, code in ((socket.gaierror, "DNS"),
                      (ssl.SSLError, "TLS"), (TimeoutError, "TIMEOUT"),
                      (ConnectionRefusedError, "REFUSED"),
                      ((ConnectionResetError, ConnectionAbortedError, http.client.IncompleteRead), "RESET")):
        if isinstance(exc, cls):
            return code
    if isinstance(exc, OSError):
        if exc.errno in (errno.ENETUNREACH, errno.EHOSTUNREACH):
            return "NO_ROUTE"
        if exc.errno == errno.ETIMEDOUT:
            return "TIMEOUT"
    match = re.search(r"Tunnel connection failed:\s*([45]\d\d)\b", str(exc), re.I)
    if match:
        return _http(int(match[1]))
    return None


SUPERVISOR_STALE_SECONDS = 60


def queue_health(root):
    try:
        last = (root / "supervisor.heartbeat").stat().st_mtime
    except OSError:
        last = None
    return {"healthy": last is not None and 0 <= time.time() - last < SUPERVISOR_STALE_SECONDS,
            "last_tick": last, "stale_after_seconds": SUPERVISOR_STALE_SECONDS}


def _iso(ts):
    if isinstance(ts, (int, float)) and 0 < ts < 32503680000:
        return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return "-"


# Platform workers run one job per process. All request threads share its
# bounded journal. No URLs, proxy credentials, query strings or job names.
_journal = None
_journal_lock = threading.Lock()


def _attempt_path(root, job):
    ident, started = job.get("id"), job.get("started")
    if not isinstance(ident, str) or not re.fullmatch("[a-f0-9]{32}", ident):
        return None
    if type(started) not in (float, int) or not started:
        return None
    folder = Path(root).resolve() / ".nanocofold" / "jobs" / ident
    if folder.resolve() != folder or not folder.is_dir():
        return None
    attempt = hashlib.sha256(str(started).encode()).hexdigest()[:20]
    return folder / f"network-{attempt}.log"


@contextlib.contextmanager
def record_attempt(root, job):
    """Bind sanitized storage only in a registered worker, never in the API."""
    global _journal
    path = None
    with contextlib.suppress(OSError, RuntimeError):
        path = _attempt_path(root, job)
    with _journal_lock:
        previous = _journal
        _journal = (os.getpid(), path, []) if path else None
    try:
        yield
    finally:
        with _journal_lock:
            _journal = previous


def _save_event(marker):
    # Keep the first cause and latest 63 observations, with a cumulative count.
    # Diagnostic failure must not affect delivery or trigger another request.
    with _journal_lock:
        if not _journal or _journal[0] != os.getpid():
            return
        _, path, state = _journal
        if path.parent.resolve() != path.parent or path.is_symlink():
            return
        if not state:
            state.extend([0, []])
        state[0] += 1
        state[1].append(marker)
        if len(state[1]) > 64:
            del state[1][1]
        fd, name = tempfile.mkstemp(prefix=".network-", dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="ascii") as stream:
                stream.write(str(state[0]) + "\n" + "\n".join(state[1]) + "\n")
            os.replace(name, path)
        finally:
            with contextlib.suppress(OSError):
                os.unlink(name)


def _journal_events(root, job, *, first_only=False):
    try:
        path = _attempt_path(root, job)
        if not path or not stat.S_ISREG(path.lstat().st_mode):
            return 0, []
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        with os.fdopen(fd, "rb") as f:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return 0, []
            rows = f.read(16385)
        if len(rows) > 16384:
            return 0, []
        header, *markers = rows.decode("ascii").splitlines()
        if not re.fullmatch(r"[1-9][0-9]{0,9}", header) or len(markers) != min(int(header), 64):
            return 0, []
        if not all(_MARKER.fullmatch(m) for m in markers):
            return 0, []
        # Parse through the same service, operation and error allowlist as stderr.
        first = _events(markers[0])
        if first_only:
            return (int(header), first) if first else (0, [])
        events = _events("\n".join(markers))
        if first and first[0] not in events:
            events += first
        return (int(header), events) if events else (0, [])
    except (OSError, RuntimeError, ValueError):
        return 0, []


def site_log(root, job, sanitized_tail):
    """Carry one allowlisted error across the Site's bounded log transfer."""
    header = ""
    if job.get("state") != "queued" and not job.get("reused_result_id"):
        count, first = _journal_events(root, job, first_only=True)
        if first:
            code, detail = first[0]
            header = (f"[최초 통신 오류 / First network error] {code} · {detail} · "
                      f"총 {count}건 / {count} total\n"
                      f"{_hint(code, False)} {_hint(code, True)}\n")
    limit = 64000 - len(header.encode("utf-8"))
    tail = sanitized_tail.encode("utf-8", errors="replace")
    return header + tail[-limit:].decode("utf-8", errors="ignore")


@contextlib.contextmanager
def transfer(service, operation, *, url=None):
    """Observe the actual request, without changing its parameters or retry policy."""
    start = time.monotonic()
    outcome = {}
    try:
        yield outcome
    except Exception as exc:
        with contextlib.suppress(Exception):
            code = network_code(exc)
            if (url and code in ("REFUSED", "DNS", "NO_ROUTE") and isinstance(exc, urllib.error.URLError)
                    and urllib.request.getproxies().get("https")
                    and not urllib.request.proxy_bypass(urllib.parse.urlsplit(url).hostname)):
                code = "PROXY"
            if code:
                outcome["error"] = code
                exc.ncf_network = (service, operation, code)
        raise
    finally:
        with contextlib.suppress(Exception):
            code = outcome.get("error") or _http(outcome.get("status"))
            if (service in _SERVICES and operation in _OPERATIONS and isinstance(code, str)
                    and (code in _HINTS or re.fullmatch(r"HTTP_[345]\d\d", code))):
                ms = max(0, int((time.monotonic() - start) * 1000))
                marker = f"[NCF-NET] {_iso(time.time())} {service} {operation} {code} {ms}ms"
                with contextlib.suppress(Exception):
                    _save_event(marker)
                print(marker, file=sys.stderr, flush=True)


def request_failure(exc):
    # Only attach evidence from the explicitly instrumented request, never from
    # an arbitrary value error that happens to contain a network keyword.
    for _ in range(6):
        event = getattr(exc, "ncf_network", None)
        if event:
            service, operation, code = event
            if (service in _SERVICES and operation in _OPERATIONS and
                    (code in _HINTS or re.fullmatch(r"HTTP_[345]\d\d", code))):
                return {"service": service, "operation": operation, "code": code,
                        "ko": _hint(code, False), "en": _hint(code, True)}
        exc = getattr(exc, "__cause__", None)
        if not exc:
            break


# Historical logs and third-party tools have no structured event. Match only
# specific signatures. "timeout" alone could be the local GPU queue or a tool.
# A candidate name or path can contain arbitrary error-like substrings.
# Require a tool/error prefix or an exact leading network phrase. Never use
# bare status numbers, generic timeouts, or keywords embedded in identifiers.
_CONTEXT = re.compile(
    r"^(?:curl: \(\d+\)|fatal: unable to access |error: (?:RPC failed|failed to download|failed to fetch)|"
    r"(?:[\w.]+\.)?(?:URLError|HTTPError|SSLError|SSLCertVerificationError|ProxyError|"
    r"ConnectionRefusedError|ConnectionResetError|ConnectionError|gaierror|RemoteDisconnected|"
    r"ReadTimeout|ConnectTimeout|UncertainSubmission|MSAAcquisitionError|IncompleteRead):|"
    r"requests\.exceptions\.Timeout:|socket\.timeout:|<urlopen error |"
    r"(?:\[오류\]|\[설치 오류\]|\[실행 오류\]) (?:모델 다운로드|(?:Previous |Overlapping )?MSA |<urlopen error )|"
    r"\[다운로드 재시도\] |"
    r"(?:RuntimeError: )?모델 다운로드|(?:[╰├│─\s]+)?Caused by: |"
    r"WARNING: Retrying |(?:ERROR: )?Could not fetch URL |invalid peer certificate: )", re.I)
_LEGACY = [
    ("MSA_UNCERTAIN", r"(?:previous |overlapping )?MSA submission (?:outcome is uncertain|may have reached the service)|MSA POST (?:outcome is uncertain|returned no usable ticket)"),
    ("HTTP_407", r"(?:tunnel connection failed:|connect tunnel failed, response|received HTTP code)\s*407\b|407 proxy authentication required"),
    ("TLS_CERT", r"certificate[_ ]verify[_ ]failed|sslcertverificationerror|curl: \(60\)|unknownissuer|invalid peer certificate|SSL certificate problem|server certificate verification failed|unable to get local issuer certificate|self.signed certificate"),
    ("PROXY", r"proxyerror|could not resolve proxy|curl: \(5\)|cannot connect to proxy|failed to connect to proxy|proxy connect"),
    ("DNS", r"socket.gaierror:|name or service not known|temporary failure in name resolution|could not resolve host|dns error|curl: \(6\)"),
    ("NO_ROUTE", r"network is unreachable|no route to host"),
    ("REFUSED", r"connectionrefusederror|connection refused"),
    ("RESET", r"connection reset by peer|remotedisconnected:|incompleteread|curl: \((?:18|52|55|56)\)"),
    ("TIMEOUT", r"connecttimeout|readtimeout|connection timed out|read (?:operation )?timed out|curl: \(28\)|urlopen error timed out|socket.timeout:|operation timed out"),
    ("TLS", r"sslerror:|ssl handshake|curl: \(35\)|TLS handshake|gnutls_handshake"),
    ("CONNECT", r"curl: \(7\)|failed to connect to"),
]
_SIGNATURES = [(key, re.compile(r"(?<![\w.])(?:" + pattern + r")(?!\w)", re.I)) for key, pattern in _LEGACY]
_STATUS = re.compile(r"(?<![\w.])(?:HTTP(?:/[\d.]+)?(?: Error)?[ :]+|status code[: ]+|"
                     r"requested URL returned error[: ]+|CONNECT tunnel failed, response )([45]\d\d)\b", re.I)


def _legacy_code(line):
    line = line.lstrip(" ╰├│─▶×\t").rstrip()
    if not line:
        return None
    context = _CONTEXT.match(line)
    status = _STATUS.search(line) if context else _STATUS.match(line)
    if status:
        return "HTTP_" + status[1]
    for key, pattern in _SIGNATURES:
        match = pattern.search(line) if context else pattern.match(line)
        if match:
            return key
    return None


def _tail(root, identifier, started=None):
    """Read a bounded tail only from the job's canonical regular worker log."""
    if not isinstance(identifier, str) or not re.fullmatch("[a-f0-9]{32}", identifier):
        return "", "unknown"
    path = Path(root).resolve() / ".nanocofold" / "jobs" / identifier / "worker.log"
    try:
        if path.resolve() != path or not stat.S_ISREG(path.lstat().st_mode):
            return "", "unavailable"
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        with os.fdopen(fd, "rb") as f:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                return "", "unavailable"
            if isinstance(started, (int, float)) and info.st_mtime < started:
                return "", "unavailable"
            f.seek(max(0, info.st_size - _LIMIT))
            data = f.read(_LIMIT).decode(errors="replace")
        return data, "tail" if info.st_size > _LIMIT else "full"
    except (OSError, RuntimeError):
        return "", "unavailable"


def _events(text):
    lines = text[-_LIMIT:].splitlines()
    recent = []
    for line in reversed(lines):
        if line.startswith(("[platform] analysis ", "[platform] diagnostics ", "[platform] setup ")):
            break
        m = _MARKER.fullmatch(line)
        if m:
            stamp, service, op, code, ms = m.groups()
            if (service in _SERVICES and op in _OPERATIONS and
                    (code in _HINTS or re.fullmatch(r"HTTP_[345]\d\d", code))):
                recent.append((code, f"{stamp} · {_SERVICES[service]} · {op} · {ms} ms"))
                if len(recent) == 3:
                    break
    if recent:
        return recent
    # Keep legacy clues distinct from direct request records.
    for line in reversed(lines):
        if line.startswith(("[platform] analysis ", "[platform] diagnostics ", "[platform] setup ")):
            break
        code = _legacy_code(line)
        if code:
            return [(code, "LOG")]
    return []


def _timing(job):
    end = time.time() if job.get("state") in ("queued","running","cancelling") else job.get("finished")
    wait, since, started = (job.get(k) for k in ("gpu_wait_seconds", "gpu_wait_since", "started"))
    safe = lambda x: type(x) in (int,float) and 0 <= x < 32503680000
    if safe(wait) and safe(since) and safe(end):
        wait += max(0, end-since)
    duration = int(max(0, end-started)) if safe(end) and safe(started) else None
    return (int(wait) if safe(wait) else None), duration


def summary(root, job, lang="ko", version="unknown", *, supervisor=None):
    """Generate plain text. No raw job fields or log lines cross the boundary."""
    en = lang == "en"
    def tr(ko, english):
        return english if en else ko
    def field(name, allowed):
        value = job.get(name)
        return value if value in allowed else "-"
    state = field("state", ("queued","running","cancelling","complete","cancelled","failed","partial_failure","budget_exhausted","interrupted"))
    kind = field("kind", ("diagnostics","analysis","setup"))
    phase = field("phase", ("environment_timeout","waiting_for_gpu","gpu_wait_timeout","gpu_telemetry","gpu_policy","starting","launch_failed","queued","running","complete","failed","prediction","target","design","evaluation","report","cancelled","partial_failure","interrupted"))
    wait, duration = _timing(job)
    reading = job.get("gpu_reading")
    reading = reading if isinstance(reading, dict) else {}
    reason = reading.get("reason")
    version = version if re.fullmatch(r"\d{1,3}\.\d{1,3}\.\d{1,3}(?:rc\d{1,4})?", version) else "?"
    lines = []
    if supervisor is not None:
        if supervisor.get("healthy") is False:
            lines.append(tr("대기열 상태 갱신 지연 · 관리자 확인 필요", "Queue updates delayed. Contact the administrator.") + " · QUEUE_STALE")
        lines.append(tr("마지막 대기열 처리", "Last queue update") + " " + _iso(supervisor.get("last_tick")))
    if job.get("queue_stalled"):
        lines.append(tr("대기 한도 도달 당시 대기열 갱신 지연", "Queue stalled at check deadline") +
                     " · " + _iso(job.get("queue_last_tick")))
    if phase in ("waiting_for_gpu","gpu_wait_timeout","gpu_telemetry","gpu_policy"):
        if job.get("queue_stalled") or (supervisor and not supervisor.get("healthy")):
            lines.append(tr("마지막 관측 기록입니다. 현재 GPU 상태는 확인되지 않았습니다.",
                            "Last observation only. Current GPU status is unknown."))
        key = reason if isinstance(reason,str) and reason in _GPU else None
        label = {"gpu_wait_timeout":tr("점검 시작 전 대기 한도 도달","Wait limit reached before check"),
                 "gpu_policy":tr("GPU 설정 확인 필요","GPU configuration issue"),
                 "gpu_telemetry":tr("GPU 상태 확인 실패","GPU status unavailable")}.get(phase, tr("GPU 대기","Waiting for GPU"))
        lines.append(f"{label} · GPU_{key.upper() if key else 'UNKNOWN'}")
        lines.append(_GPU[key][en] if key else tr("대기 사유가 기록되지 않았습니다.","No wait reason was recorded."))
        if phase == "gpu_wait_timeout":
            lines.append(tr("원인을 확인한 뒤 환경 확인을 다시 시작하세요.", "Check the cause, then restart the check."))
        if type(reading.get("utilization")) in (int, float) and 0 <= reading["utilization"] <= 100:
            lines.append(tr("마지막 GPU 사용률", "Last GPU utilization") + f" {reading['utilization']:.0f}%")
        if all(type(reading.get(k)) is int and 0 <= reading[k] <= 10000000000 for k in ("available_mib","job_mib")):
            lines.append(tr("예약 가능 / 필요", "Available / requested") + f" {reading['available_mib']} / {reading['job_mib']} MiB")
    elif not job:
        lines.append(tr("서버가 응답했습니다. 선택된 작업이 없습니다.","Server responded. No job selected."))
    else:
        raw, source = "", "unavailable"
        if state != "queued" and (job.get("started") or not job.get("history")):
            raw, source = _tail(root, job.get("id"), job.get("started") if job.get("history") else None)
        total, events = _journal_events(root, job) if state != "queued" else (0, [])
        if not events:
            events = _events(raw)
        if not events and state in ("failed","partial_failure","interrupted") and not job.get("history"):
            events = _events(str(job.get("error") or "")[:4096])
        diagnostics = job.get("diagnostics") or {}
        if phase == "environment_timeout":
            lines.append(tr("점검 시간 한도 10분을 넘겼습니다. 시작 후 점검이 끝나지 않았습니다.",
                            "The check started but exceeded its 10-minute execution limit.") + " · ENVIRONMENT_TIMEOUT")
        elif kind == "diagnostics" and isinstance(diagnostics, dict) and diagnostics.get("ok") is False:
            lines.append(tr("필수 점검 미통과 · 환경 확인 세부 항목을 여세요.", "Check failed. Open the environment check details."))
            labels = {"gpu":tr("GPU 인식","GPU detection"), "env_imports":tr("프로그램 불러오기","Imports"),
                      "weights":tr("모델 파일","Model files"), "jax_cuda":tr("GPU 실행 환경","GPU runtime"),
                      "headless_plot":tr("그림 저장","Plot rendering"), "binary":tr("실행 파일","Executable"),
                      "msa":"MSA", "input_msa":"MSA", "changed":tr("설치 변경","Installation changed")}
            missing = []
            for row in diagnostics.get("checks") or ():
                if not isinstance(row, dict) or row.get("required") is not True or row.get("ok") is not False:
                    continue
                engine, _, step = str(row.get("name")).partition(".")
                stage = labels.get(step.split(".")[0] if step else engine)
                prefix = engine+" " if engine in ("boltz2","chai1","colabfold","opendde","rfantibody","boltzgen") else ""
                if stage and prefix+stage not in missing:
                    missing.append(prefix+stage)
            if missing:
                lines.append(" · ".join(missing[:6]))
        elif job.get("reused_result_id"):
            lines.append(tr("저장된 결과를 열었습니다. 새 계산은 없습니다.","Saved result opened. No new computation."))
        elif state == "queued":
            lines.append(tr("작업이 접수됐습니다. 실행 전입니다.", "Job accepted. Execution has not started."))
        elif state == "complete":
            lines.append(tr("작업이 완료됐습니다.","Job completed."))
        elif events and events[0][0] == "MSA_UNCERTAIN":
            lines.append(tr("공용 MSA 접수 확인 필요", "Check public MSA submission status"))
        elif events:
            lines.append(tr("통신 오류 기록", "Connection error recorded") + " · " + events[0][0])
        elif state in ("failed","partial_failure","interrupted"):
            lines.append(tr("작업이 중단됐습니다. 기록에서 원인을 확인할 수 없습니다. 통신 장애 가능성은 남아 있습니다.","Job stopped. The cause is unknown. The logs do not rule out a connection issue."))
        else:
            lines.append(tr("이 작업에서 확인된 통신 오류가 없습니다.","No connection error recorded for this job."))
        if events:
            if state == "complete":
                lines.append(tr("완료 전 오류 기록","Earlier events before completion"))
            if total:
                lines.append(tr(f"이번 실행의 통신 오류 {total}건 · 최근 3건 이내와 최초 오류",
                                f"Connection errors this attempt: {total} · up to three latest and the first"))
            lines.append(_hint(events[0][0], en))
            if total > 3 and events[-1][0] != events[0][0]:
                lines.append(tr("최초 오류", "First error") + " · " + _hint(events[-1][0], en))
            for code, evidence in events:
                if evidence == "LOG":
                    evidence = tr("이전 로그의 오류 문구에서 추정", "Inferred from log text")
                elif not en:
                    for token, label in (("SUBMIT","접수"),("DOWNLOAD","다운로드"),("MODEL","모델 파일"),
                                         ("LOOKUP","조회"),("POLL","상태 확인")):
                        evidence = evidence.replace(token, label)
                lines.append(f"[{code}] {evidence}")
        if events or state not in ("complete","queued"):
            lines.append(tr("로그 범위","Log coverage")+" · "+{
                "full":tr("현재 실행","Current attempt"),"tail":tr("최근 128 KiB","Last 128 KiB")
            }.get(source,tr("읽지 못함","Unavailable")))
    if job:
        kind_label = {"analysis":"분석","diagnostics":"환경 확인","setup":"설치"}.get(kind,kind)
        state_label = {"running":"실행 중","queued":"대기","complete":"완료","cancelled":"취소",
                       "failed":"실패","partial_failure":"부분 실패","cancelling":"취소 중",
                       "interrupted":"중단","budget_exhausted":"실행 한도 도달"}.get(state,state)
        lines.append(f"{kind} · {state}" if en else f"{kind_label} · {state_label}")
        times = [tr("접수","Submitted")+" "+_iso(job.get("created"))]
        if job.get("finished"):
            times.append(tr("종료","Ended")+" "+_iso(job.get("finished")))
        lines.append(" · ".join(times))
        seconds = tr("초","s")
        elapsed = str(duration)+seconds if duration is not None else tr("시작 전","Not started") if not job.get("started") else "-"
        lines.append(tr("GPU 대기","GPU wait")+" "+(str(wait)+seconds if wait is not None else tr("미기록","Unknown"))+
                     " · "+(tr("점검","Check") if kind=="diagnostics" else tr("실행","Run"))+" "+elapsed)
    lines.append(f"NanoCoFold {version} · {_iso(time.time())} · UTC")
    return "\n".join(lines)


def _installed_version(workspace):
    installed = (workspace / ".venv-dev/lib").glob("python*/site-packages/nanocofold/__init__.py")
    for source in [*installed, workspace / "nanocofold/__init__.py"]:
        with contextlib.suppress(OSError):
            with source.open("rb") as f:
                match = re.search(rb'__version__\s*=\s*["\x27]([0-9.rc]+)', f.read(2048))
                if match:
                    return match[1].decode("ascii")
    return "?"


@contextlib.contextmanager
def _read_jobs(db):
    # mode=ro alone can create -wal and -shm in the user's workspace.
    # immutable ignores WAL, so include committed but uncheckpointed jobs by
    # opening a private snapshot when there is an active WAL.
    wal = db.with_name(db.name + "-wal")
    def fingerprint():
        result = []
        for path in (db, wal):
            try:
                info = path.lstat()
            except FileNotFoundError:
                result.append(None)
                continue
            if not stat.S_ISREG(info.st_mode):
                raise ValueError
            result.append((info.st_ino, info.st_size, info.st_mtime_ns))
        return result
    with tempfile.TemporaryDirectory(prefix="ncf-diagnostic-") as directory:
        snapshot = Path(directory) / db.name
        for _ in range(3):
            before = fingerprint()
            shutil.copyfile(db, snapshot)
            shadow = snapshot.with_name(wal.name)
            if before[1]:
                try:
                    shutil.copyfile(wal, shadow)
                except FileNotFoundError:
                    continue
            else:
                shadow.unlink(missing_ok=True)
            if before == fingerprint():
                break
        else:
            raise sqlite3.OperationalError
        with contextlib.closing(sqlite3.connect(snapshot.as_uri()+"?mode=ro", uri=True, timeout=2)) as conn:
            yield conn


def _local_summary(directory):
    receipt = directory / ".nanocofold/install-location.json"
    workspace = Path(json.loads(receipt.read_text())["workspace"]).resolve() if receipt.is_file() else directory.resolve()
    base = workspace / ".nanocofold"
    key = hashlib.sha256(os.fsencode(workspace)).hexdigest()[:32]
    if (base / "lab-enabled").exists() or (Path.home() / ".config/nanocofold/labs" / key / "accounts.sqlite3").exists():
        return "연구실 계정으로 로그인한 뒤 작업·로그에서 본인의 진단 요약을 저장하세요."
    db = base / "jobs.sqlite3"
    if not db.is_file():
        return "작업 기록을 찾지 못했습니다. NanoCoFold 설치 폴더에서 실행하세요."
    with _read_jobs(db) as conn:
        # Do not read named lab users even if a lab marker is missing.
        items = conn.execute("SELECT payload FROM jobs WHERE json_extract(payload,'$.researcher') IS NULL "
                             "ORDER BY updated DESC LIMIT 5").fetchall()
    version = _installed_version(workspace)
    health = queue_health(base)
    reports = [summary(workspace, json.loads(row[0]), version=version, supervisor=health) for row in items]
    return "최근 작업 · 수정 시각순\n\n" + "\n\n".join(reports) if reports else "표시할 개인 작업이 없습니다."


def main():
    import argparse
    parser = argparse.ArgumentParser(description="설치 폴더에서 실행하세요. 외부 접속 없이 진단 요약을 저장합니다.")
    parser.add_argument("--log", type=Path, help="설치 중에 저장한 로그 파일 한 개를 점검합니다.")
    args = parser.parse_args()
    try:
        if args.log:
            if not args.log.is_file():
                raise ValueError
            with args.log.open("rb") as f:
                f.seek(max(0, os.fstat(f.fileno()).st_size - _LIMIT))
                events = _events(f.read(_LIMIT).decode(errors="replace"))
            report = "\n".join(f"[{k}] {'로그 문구에서 추정' if e == 'LOG' else e} · {_hint(k, False)}" for k,e in events) or "설치 로그 끝부분에서 통신 오류를 특정하지 못했습니다."
        else:
            report = _local_summary(Path.cwd())
    except (sqlite3.Error, ValueError, OSError, AttributeError, KeyError, TypeError, RuntimeError):
        print("기록을 읽지 못했습니다. 실행 폴더와 읽기 권한을 확인하세요.")
        return 1
    print(report)
    name = "NanoCoFold_support_" + dt.datetime.now().strftime("%Y%m%d_%H%M%S_%f") + ".txt"
    try:
        with os.fdopen(os.open(name, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600),"w",encoding="utf-8") as f:
            f.write(report+"\n")
    except OSError:
        print("파일을 저장하지 못했습니다. 위 화면을 확인하세요.")
        return 1
    print("저장한 파일 · "+name)
    return 0


if __name__ == "__main__":
    sys.exit(main())
