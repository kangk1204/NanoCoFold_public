"""Minimal, opt-in MMseqs2 acquisition with explicit sequence-upload consent.

The public-preset entry point still rejects generated/private sequences. The
separate authorized-upload entry point requires explicit consent and records
that its sequences are not declared public. The default is offline cache reuse.
A persisted ticket is resumed; ambiguous POST outcomes are never reposted.
"""
from __future__ import annotations

import base64
import fcntl
import gzip
import hashlib
import http.client
import io
import json
import math
import os
import re
import tarfile
import tempfile
import time
import urllib.request
import zlib
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Mapping
from urllib.parse import unquote_to_bytes, urlencode, urlsplit

from .network_support import (ProxyConfigurationError, is_html, network_code, request_failure,
                              transfer, validate_response_length)
from .colabfold_msa import cached_monomer, promote_monomer, read_monomer, sequence_hash

PROVIDER = "colabfold_mmseqs2_public"
MODE = "mmseqs2_uniref_env"
HOST = "api.colabfold.com"
MAX_BYTES = 64 * 1024 * 1024
ARCHIVE_NAMES = ("uniref.a3m", "bfd.mgnify30.metaeuk30.smag30.a3m")
PROVIDER_LOCK_PATH = Path.home() / ".cache/nanocofold/public_msa_api.lock"


class MSAAcquisitionError(ValueError):
    pass


class UncertainSubmission(MSAAcquisitionError):
    """POST may have reached the provider; automatic resubmission is forbidden."""


@dataclass(frozen=True)
class Response:
    status: int
    headers: Mapping[str, str]
    body: bytes


def _connection(timeout):
    proxies = urllib.request.getproxies()
    raw = proxies.get("https") or proxies.get("all")
    if not raw or urllib.request.proxy_bypass(HOST):
        return http.client.HTTPSConnection(HOST, timeout=timeout), False
    # Only an HTTP CONNECT proxy. Never downgrade a TLS proxy URL to HTTP,
    # silently bypass an invalid proxy, or forward proxy credentials to HOST.
    try:
        proxy = urlsplit(raw if "://" in raw else "http://" + raw)
        if (proxy.scheme != "http" or not proxy.hostname or proxy.port == 0
                or proxy.path not in ("", "/") or proxy.query or proxy.fragment
                or any(ord(c) <= 32 or ord(c) == 127 for c in raw)):
            raise ValueError
        headers = {}
        if proxy.username is not None:
            credentials = unquote_to_bytes(proxy.username) + b":" + unquote_to_bytes(proxy.password or "")
            headers["Proxy-Authorization"] = "Basic " + base64.b64encode(credentials).decode("ascii")
        connection = http.client.HTTPSConnection(proxy.hostname, proxy.port or 80, timeout=timeout)
        connection.set_tunnel(HOST, 443, headers=headers)
        return connection, True
    except (ValueError, http.client.InvalidURL):
        raise ProxyConfigurationError("MSA requires an HTTP CONNECT proxy for HTTPS.") from None


class OfficialTransport:
    """Pinned HTTPS host, bounded body, separate connection/read timeouts."""
    def request(self, method, path, *, data=None, timeout=(6.02, 60.0)):
        if method not in ("GET", "POST") or not path.startswith("/"):
            raise MSAAcquisitionError("Unsupported MSA transport request")
        operation = "SUBMIT" if method == "POST" else "POLL" if path.startswith("/ticket/") else "DOWNLOAD"
        with transfer("MSA", operation) as event:
            response = self._request(method, path, data, timeout)
            event["status"] = response.status
            if response.status == 200 and is_html(response.body):
                event["error"] = "UNEXPECTED_HTML"
            return response

    def _request(self, method, path, data, timeout):
        connection = None
        proxied = False
        try:
            try:
                connection, proxied = _connection(timeout[0])
                connection.connect()
                connection.sock.settimeout(timeout[1])
            except (OSError, ValueError, http.client.HTTPException) as exc:
                # No request bytes have left for the origin. Never infer this
                # from an exception type once request() has begun.
                exc.ncf_before_request = True
                if proxied and network_code(exc) in ("REFUSED", "DNS", "NO_ROUTE"):
                    exc.ncf_proxy_failure = True
                raise
            body = urlencode(data).encode() if data is not None else None
            headers = {"User-Agent": "NanoCoFold-public-MSA/1", "Accept": "application/json"}
            if body is not None:
                headers["Content-Type"] = "application/x-www-form-urlencoded"
            connection.request(method, path, body=body, headers=headers)
            response = connection.getresponse()
            chunks, size = [], 0
            while chunk := response.read(65536):
                size += len(chunk)
                if size > MAX_BYTES:
                    raise MSAAcquisitionError("MSA response exceeds bounded download size")
                chunks.append(chunk)
            if response.status == 200:
                validate_response_length(response, size)
            return Response(response.status, {key.lower(): value for key, value in response.getheaders()}, b"".join(chunks))
        finally:
            if connection is not None:
                connection.close()


def _atomic(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=path.name + ".", suffix=".partial", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        descriptor = os.open(path.parent, os.O_RDONLY)
        try:
            try:
                os.fsync(descriptor)
            except OSError as exc:
                import warnings
                warnings.warn(f"MSA 저장 후 디렉터리 동기화 미지원: {exc}", RuntimeWarning)
        finally:
            os.close(descriptor)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _save(path, value):
    _atomic(path, (json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n").encode())


@contextmanager
def _lock(path, *, sleep, timeout=120, check_budget=lambda: None):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise MSAAcquisitionError("MSA lock must not be a symbolic link")
    descriptor = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    start = time.monotonic()
    try:
        while True:
            check_budget()
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() - start >= timeout:
                    raise MSAAcquisitionError("MSA cache is being acquired by another process")
                sleep(.05)
        yield
    finally:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)


def _retry_seconds(response, attempt):
    raw = next((value for key, value in response.headers.items() if key.lower() == "retry-after"), None)
    delay = min(60.0, 2.0 * 2 ** min(attempt, 5))
    if raw is not None:
        try:
            delay = float(raw)
        except ValueError:
            try:
                delay = (parsedate_to_datetime(raw) - datetime.now(timezone.utc)).total_seconds()
            except (ValueError, TypeError, OverflowError):
                pass
    return max(.1, delay) if math.isfinite(delay) else 60.0


def _delay(response, attempt, sleep):
    sleep(min(60.0, _retry_seconds(response, attempt)))


def _record_poll_delay(state, response):
    # Store a deadline with the accepted ticket. A relative delay otherwise
    # starts over after a restart, or is truncated to the local sleep cap.
    raw = next((v for k, v in response.headers.items() if k.lower() == "retry-after"), None)
    state.pop("retry_after", None)
    if raw is not None and state["status"] in ("PENDING", "RUNNING", "RATELIMIT", "UNKNOWN"):
        delay = _retry_seconds(response, 0)
        state["poll_after"] = min(32503679999, math.ceil(time.time() + delay))
        return delay
    return None


def _retry_notice(until, status=429):
    when = datetime.fromtimestamp(until, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    return MSAAcquisitionError(f"MSA HTTP {status} · 재시도 가능 시각 / Retry after {when}")


def _wait_for_retry(state, path, response, attempt, sleep, *, exhausted=False):
    # Save before sleeping so a restart cannot bypass the provider's deadline.
    delay = _retry_seconds(response, attempt)
    if exhausted and response.status == 429:
        delay = max(3600, delay)
    now = time.time()
    state["retry_at"] = min(32503679999, math.ceil(now + delay))
    state["retry_status"] = response.status
    _save(path, state)
    if exhausted or delay > 60:
        raise _retry_notice(state["retry_at"], response.status)
    sleep(delay)
    state.pop("retry_at", None)
    state.pop("retry_status", None)
    _save(path, state)


def _document(response):
    if len(response.body) > 65536:
        raise MSAAcquisitionError("MSA ticket response exceeds bounded size")
    try:
        value = json.loads(response.body)
    except (ValueError, UnicodeError) as exc:
        raise MSAAcquisitionError("Malformed MMseqs2 ticket response") from exc
    if not isinstance(value, dict) or value.get("status") not in {"UNKNOWN", "RATELIMIT", "PENDING", "RUNNING", "COMPLETE", "ERROR", "MAINTENANCE"}:
        raise MSAAcquisitionError("Unsupported MMseqs2 ticket state")
    return value


def _safe_alignments(archive, queries):
    """Read only regular bounded A3M members; never extract a tar filesystem."""
    if not archive or len(archive) > MAX_BYTES:
        raise MSAAcquisitionError("Empty or oversized MMseqs2 archive")
    files, expanded = {}, 0
    try:
        # Bound the complete gzip expansion before tar parses PAX/long-name
        # headers: those metadata payloads are read before yielding a member.
        with gzip.GzipFile(fileobj=io.BytesIO(archive), mode="rb") as compressed:
            unpacked = compressed.read(MAX_BYTES + 1)
        if len(unpacked) > MAX_BYTES:
            raise MSAAcquisitionError("MMseqs2 archive exceeds expanded size limit")
        with tarfile.open(fileobj=io.BytesIO(unpacked), mode="r:") as package:
            for count, member in enumerate(package, 1):
                if count > 100:
                    raise MSAAcquisitionError("Too many MMseqs2 archive members")
                if (member.name.startswith("/") or ".." in Path(member.name).parts or "\\" in member.name
                        or not member.isfile() or member.size < 0):
                    raise MSAAcquisitionError("Unsafe MMseqs2 archive member")
                expanded += member.size
                if expanded > MAX_BYTES:
                    raise MSAAcquisitionError("MMseqs2 archive exceeds expanded size limit")
                if member.name in ARCHIVE_NAMES:
                    if member.name in files:
                        raise MSAAcquisitionError("Duplicate MMseqs2 archive member")
                    with package.extractfile(member) as stream:
                        content = stream.read(MAX_BYTES + 1)
                    if len(content) != member.size:
                        raise MSAAcquisitionError("Truncated MMseqs2 archive member")
                    files[member.name] = content.decode("utf-8")
    except (tarfile.TarError, UnicodeError, OSError, EOFError, zlib.error) as exc:
        raise MSAAcquisitionError("Damaged MMseqs2 archive") from exc
    if set(files) != set(ARCHIVE_NAMES):
        raise MSAAcquisitionError("MMseqs2 archive lacks required alignment databases")
    rows = {101 + i: [] for i in range(len(queries))}
    for text in files.values():
        seen = set()
        for block in text.split("\x00"):
            lines = [line for line in block.splitlines() if line.strip()]
            if not lines:
                continue
            if not re.fullmatch(r">\d+", lines[0]):
                raise MSAAcquisitionError("MMseqs2 A3M query ID missing")
            identifier = int(lines[0][1:])
            if identifier not in rows or identifier in seen:
                raise MSAAcquisitionError("Unknown or duplicate MMseqs2 query ID")
            seen.add(identifier)
            # Each DB block contains the exact query; merge its homologs only.
            split = next((i for i in range(1, len(lines)) if lines[i].startswith(">")), len(lines))
            sequence = "".join(lines[1:split])
            if sequence != queries[identifier - 101]:
                raise MSAAcquisitionError("MMseqs2 returned a different query sequence")
            rows[identifier].extend(lines[split:])
        if seen != set(rows):
            raise MSAAcquisitionError("MMseqs2 alignment lacks a requested query")
    return {sequence: ">query\n" + sequence + "\n" + "\n".join(rows[101 + i]) + "\n" for i, sequence in enumerate(queries)}


def _cached(cache_dir, sequence, provider, mode, authorization_kind="public_source", source_id=None):
    directory = cache_dir / sequence_hash(sequence)
    if not directory.exists():
        return None
    if directory.is_symlink() or (directory / "query.a3m").is_symlink() or (directory / "receipt.json").is_symlink():
        raise MSAAcquisitionError("MSA cache must not contain symbolic links")
    value = cached_monomer(cache_dir, sequence)  # Existing corruption is never a miss.
    provenance = value["receipt"].get("source_provenance", {})
    expected_public = authorization_kind == "public_source"
    if (not isinstance(provenance, dict) or provenance.get("provider") != provider or provenance.get("mode") != mode
            or provenance.get("public_sequence") is not expected_public
            or (not expected_public and (provenance.get("authorization_kind") != authorization_kind
                                        or provenance.get("explicit_sequence_upload_authorized") is not True))
            or (source_id is not None and provenance.get("public_source_id" if expected_public else "source_id") != source_id)):
        raise MSAAcquisitionError("Cached MSA provider/mode/public-source identity differs; use a separate cache")
    return {**value, "receipt_path": str(directory / "receipt.json")}


def acquire_public_monomers(cache_dir, queries, *, approved_public_sequences, allow_network=False,
                            provider=PROVIDER, mode=MODE, transport=None, sleep=time.sleep,
                            max_polls=120, connect_timeout=6.02, read_timeout=60.0, check_budget=None):
    """Batch only missing unique approved public sequences, returning verified cache.

    ``approved_public_sequences`` is a trusted server-side exact sequence ->
    public source ID mapping, never accepted from browser input. Provider and
    mode are pinned. GET retries reuse a durable ticket. HTTP 429 without a
    ticket is the only bounded retryable POST rejection; ambiguous outcomes
    remain recorded as uncertain and require human/provider reconciliation.
    """
    return _acquire_monomers(cache_dir, queries, approved_sequences=approved_public_sequences,
        allow_network=allow_network, provider=provider, mode=mode, transport=transport, sleep=sleep,
        max_polls=max_polls, connect_timeout=connect_timeout, read_timeout=read_timeout,
        check_budget=check_budget, authorization_kind="public_source")


def acquire_authorized_monomers(cache_dir, queries, *, approved_sequences, allow_sequence_upload=False,
                               allow_network=False, **kwargs):
    """Acquire exact private/generated queries only with explicit upload consent.

    The caller constructs an exact sequence -> reviewed source ID mapping.
    Entries are never labeled public and cannot share public-preset cache
    entries. Consent is required even for a cache hit, so a configuration change
    cannot silently retain the public-upload execution mode.
    """
    if allow_sequence_upload is not True:
        raise MSAAcquisitionError("Explicit consent to upload target/generated sequences is required")
    return _acquire_monomers(cache_dir, queries, approved_sequences=approved_sequences,
        allow_network=allow_network, authorization_kind="explicit_sequence_upload", **kwargs)


def _acquire_monomers(cache_dir, queries, *, approved_sequences, authorization_kind,
                     allow_network=False, provider=PROVIDER, mode=MODE, transport=None, sleep=time.sleep,
                     max_polls=120, connect_timeout=6.02, read_timeout=60.0, check_budget=None):
    if provider != PROVIDER or mode != MODE:
        raise MSAAcquisitionError("Only the approved public MMseqs2 provider/mode is supported")
    if type(allow_network) is not bool or type(max_polls) is not int or not 1 <= max_polls <= 1000:
        raise MSAAcquisitionError("Invalid MSA acquisition policy")
    if (type(connect_timeout) not in (int, float) or type(read_timeout) not in (int, float)
            or not 1 <= connect_timeout <= 30 or not 1 <= read_timeout <= 120):
        raise MSAAcquisitionError("Invalid MSA connection/read timeout")
    if not isinstance(approved_sequences, Mapping):
        raise MSAAcquisitionError("Explicit public-sequence authorization mapping required")
    queries = list(queries)
    if not 1 <= len(queries) <= 25:
        raise MSAAcquisitionError("Public MSA acquisition accepts 1..25 base queries, never mutant batches")
    if any(not isinstance(seq, str) or not 1 <= len(seq) <= 2000 or not re.fullmatch("[ACDEFGHIKLMNPQRSTVWY]+", seq) for seq in queries):
        raise MSAAcquisitionError("Public MSA query must be an exact canonical sequence")
    unique = sorted(set(queries))
    if any(seq not in approved_sequences or not isinstance(approved_sequences[seq], str)
           or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", approved_sequences[seq]) for seq in unique):
        raise MSAAcquisitionError("A query is not an expressly approved public source sequence")
    cache_dir = Path(cache_dir).resolve()
    cache_dir.mkdir(parents=True, exist_ok=True)
    stats = {"cache_hits": 0, "unique_missing": 0, "post_requests": 0, "poll_requests": 0,
             "download_requests": 0, "source": provider, "mode": mode}
    entries = {}
    check_budget = check_budget or (lambda: None)
    public = authorization_kind == "public_source"
    sources_key = "public_sources" if public else "reviewed_sources"
    # Sorted per-sequence locks make overlapping batches single-flight too.
    with ExitStack() as locks:
        for seq in sorted(unique, key=sequence_hash):
            locks.enter_context(_lock(cache_dir / ".acquisition" / "locks" / (sequence_hash(seq) + ".lock"),
                                      sleep=sleep, check_budget=check_budget))
        missing = []
        for seq in unique:
            entry = _cached(cache_dir, seq, provider, mode, authorization_kind, approved_sequences[seq])
            if entry is None:
                missing.append(seq)
            else:
                entries[seq] = entry
                stats["cache_hits"] += 1
        stats["unique_missing"] = len(missing)
        if not missing:
            return {"cache_dir": str(cache_dir), "entries": entries, "stats": stats}
        if allow_network:
            # Disjoint runs/caches for this local account submit serially. This
            # is a provider lock, separate from per-query cache single-flight.
            locks.enter_context(_lock(PROVIDER_LOCK_PATH, sleep=sleep, check_budget=check_budget))
        identity = {"provider": provider, "mode": mode, "queries": missing,
                    sources_key: [approved_sequences[seq] for seq in missing]}
        if not public:
            identity["authorization_kind"] = authorization_kind
        batch_key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
        # A crash can publish one member of a batch before the next. Reuse the
        # original downloaded batch, rather than submit its remaining members.
        # Any overlapping uncertain/unfinished submission blocks a changed
        # batch too: changing its input list must not bypass the POST safeguard.
        previous = sorted((cache_dir / ".acquisition" / "tickets").glob("*/ticket.json"))
        if len(previous) > 10000:
            raise MSAAcquisitionError("Too many MSA ticket receipts; inspect the cache")
        for existing_path in previous:
            try:
                candidate = json.loads(existing_path.read_text())
                old = candidate["identity"]
                old_queries = old["queries"]
                if not isinstance(old_queries, list) or any(not isinstance(seq, str) for seq in old_queries):
                    raise ValueError("Invalid ticket query list")
            except (OSError, ValueError, KeyError, TypeError) as exc:
                raise MSAAcquisitionError("Existing MSA ticket receipt damaged; preserve it") from exc
            if old.get("provider") != provider or old.get("mode") != mode or not set(missing).intersection(old_queries):
                continue
            if candidate.get("status") == "new" and candidate.get("requests", {}).get("post") == 0:
                continue
            if candidate.get("status") in ("submitting", "uncertain"):
                raise UncertainSubmission("Overlapping MSA submission outcome is uncertain; automatic POST retry is disabled. 접수 여부가 불확실합니다. 기록을 보존하고 관리자에게 접수 여부를 확인하세요.")
            if set(missing).issubset(old_queries) and set(old_queries).issubset(unique):
                if (old.get(sources_key) != [approved_sequences[seq] for seq in old_queries]
                        or (not public and old.get("authorization_kind") != authorization_kind)):
                    raise MSAAcquisitionError("Persisted MSA public-source authorization differs")
                expected_key = hashlib.sha256(json.dumps(old, sort_keys=True).encode()).hexdigest()
                if existing_path.parent.name != expected_key:
                    raise MSAAcquisitionError("Persisted MSA ticket identity hash differs")
                identity, batch_key = old, expected_key
                break
            if candidate.get("status") != "published":
                raise MSAAcquisitionError("An overlapping MSA ticket is unfinished; resume its original public query set first")
        batch_queries = identity["queries"]
        directory = cache_dir / ".acquisition" / "tickets" / batch_key
        receipt_path, archive_path = directory / "ticket.json", directory / "out.tar.gz"
        if receipt_path.exists():
            try:
                state = json.loads(receipt_path.read_text())
            except (ValueError, OSError) as exc:
                raise MSAAcquisitionError("MSA ticket receipt is damaged; preserve it") from exc
            if (state.get("identity") != identity or state.get("schema_version") != 1
                    or not isinstance(state.get("requests"), dict)
                    or any(type(state["requests"].get(key)) is not int or state["requests"][key] < 0 for key in ("post", "poll", "download"))):
                raise MSAAcquisitionError("MSA ticket identity differs")
        else:
            state = {"schema_version": 1, "identity": identity, "status": "new", "requests": {"post": 0, "poll": 0, "download": 0}}
        if state["status"] in ("submitting", "uncertain"):
            raise UncertainSubmission("Previous MSA submission outcome is uncertain; automatic POST retry is disabled. 접수 여부가 불확실합니다. 기록을 보존하고 관리자에게 접수 여부를 확인하세요.")
        if state["status"] in ("ERROR", "MAINTENANCE", "failed"):
            raise MSAAcquisitionError("Previous MSA ticket failed; preserve its receipt for investigation")
        if state.get("status") not in {"new", "rate_limited", "PENDING", "RUNNING", "COMPLETE", "UNKNOWN", "RATELIMIT", "published"}:
            raise MSAAcquisitionError("Persisted MSA ticket state is invalid; preserve its receipt")
        if "ticket_id" not in state and state["status"] not in {"new", "rate_limited"}:
            raise MSAAcquisitionError("Persisted MSA ticket ID missing; automatic POST retry is disabled. 접수 여부가 불확실합니다. 기록을 보존하고 관리자에게 접수 여부를 확인하세요.")
        if not archive_path.exists() and not allow_network:
            raise MSAAcquisitionError("Verified public MSA cache missing; explicit public acquisition is disabled")
        transport = transport or OfficialTransport()
        retry_at = state.get("retry_at")
        if "retry_at" in state:
            until = retry_at
            if type(until) is not int or not 0 < until < 32503680000 or state.get("retry_status") not in (429,502,503,504):
                raise MSAAcquisitionError("Invalid MSA retry receipt")
            if until > time.time():
                raise _retry_notice(until, state["retry_status"])
            state.pop("retry_at")
            state.pop("retry_status")
        poll_delay = None
        if "poll_after" in state:
            until = state["poll_after"]
            if type(until) is not int or not 0 < until < 32503680000 or "ticket_id" not in state:
                raise MSAAcquisitionError("Invalid MSA poll deadline")
            if until > time.time():
                raise _retry_notice(until, 200)
            state.pop("poll_after")
            poll_delay = 0
        elif state.get("retry_after") is not None and "ticket_id" in state:
            # Upgrade a relative wait recorded by a previous release once.
            poll_delay = _record_poll_delay(state, Response(200, {"retry-after": state["retry_after"]}, b""))
            _save(receipt_path, state)
        if "ticket_id" not in state:
            # Only a definitive HTTP rejection opens another window. Never
            # erase cumulative counts, ambiguous submissions or accepted IDs.
            total = state["requests"]["post"]
            start = state.get("window_start", 0)
            if type(start) is not int or not 0 <= start <= total:
                raise MSAAcquisitionError("Invalid MSA retry window")
            if total - start >= 4:
                if state["status"] != "rate_limited":
                    raise MSAAcquisitionError("Invalid MSA submission history")
                # Pre-upgrade rejections have no deadline. Use receipt time.
                until = retry_at or math.ceil(receipt_path.stat().st_mtime + 3600)
                if until > time.time():
                    raise _retry_notice(until)
                state["window_start"] = start = total
            for attempt in range(total - start, 4):
                check_budget()
                state["status"] = "submitting"
                state["requests"]["post"] += 1
                stats["post_requests"] += 1
                _save(receipt_path, state)  # Crash after POST begins is uncertain.
                try:
                    response = transport.request("POST", "/ticket/msa", data={"q": "".join(f">{101+i}\n{seq}\n" for i, seq in enumerate(batch_queries)), "mode": "env"}, timeout=(connect_timeout, read_timeout))
                    if response.status == 429:
                        state["status"] = "rate_limited"
                        _wait_for_retry(state, receipt_path, response, attempt, sleep, exhausted=attempt == 3)
                        continue
                    if response.status != 200:
                        raise UncertainSubmission("MSA POST outcome is uncertain; no automatic resubmission")
                    document = _document(response)
                    ticket = document.get("id")
                    if not isinstance(ticket, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", ticket):
                        raise UncertainSubmission("MSA POST returned no usable ticket; no automatic resubmission")
                    state.update(ticket_id=ticket, status=document["status"])
                    poll_delay = _record_poll_delay(state, response)
                    _save(receipt_path, state)
                    break
                except Exception as exc:
                    if state["status"] == "rate_limited":
                        raise
                    if getattr(exc, "ncf_before_request", False):
                        state["requests"]["post"] -= 1
                        state["status"] = "rate_limited" if state["requests"]["post"] else "new"
                        _save(receipt_path, state)
                        failure = request_failure(exc)
                        hint = failure["ko"] if failure else "연결 설정을 확인하세요."
                        raise MSAAcquisitionError(f"공용 MSA 전송 전 연결 실패. {hint} 수정 후 다시 시도하세요.") from None
                    state["status"] = "uncertain"
                    _save(receipt_path, state)
                    raise UncertainSubmission("MSA submission may have reached the service; preserved uncertain receipt, no automatic POST retry. 중복 제출을 막았습니다. 관리자에게 접수 여부를 확인하세요.") from None
        ticket = state["ticket_id"]
        if not isinstance(ticket, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", ticket):
            raise MSAAcquisitionError("Invalid persisted MSA ticket ID")

        def get(path, counter):
            for attempt in range(5):
                check_budget()
                state["requests"][counter] += 1
                stats[counter + "_requests"] += 1
                _save(receipt_path, state)
                try:
                    response = transport.request("GET", path, timeout=(connect_timeout, read_timeout))
                except (OSError, http.client.HTTPException) as exc:
                    code = network_code(exc) or "CONNECT"
                    if attempt == 4 or code.startswith("TLS") or code in ("PROXY", "HTTP_407"):
                        failure = MSAAcquisitionError(
                            f"MSA {counter} failed ({code}); ticket retained for resume"
                        )
                        failure.ncf_network = ("MSA", counter.upper(), code)
                        raise failure from None
                    _delay(Response(503, {}, b""), attempt, sleep)
                    continue
                if response.status in (429, 502, 503, 504):
                    _wait_for_retry(state, receipt_path, response, attempt, sleep, exhausted=attempt == 4)
                    continue
                if response.status != 200:
                    raise MSAAcquisitionError(f"MSA GET failed HTTP {response.status}; ticket retained")
                return response

        alignments = None
        if archive_path.exists():
            archive = archive_path.read_bytes()
            if len(archive) > MAX_BYTES or state.get("archive_sha256") != hashlib.sha256(archive).hexdigest():
                raise MSAAcquisitionError("Persisted MSA download hash mismatch")
            try:
                alignments = _safe_alignments(archive, batch_queries)
            except MSAAcquisitionError:
                # Older builds persisted damaged responses under a valid hash.
                # Recover only a completed, unpublished ticket with consent.
                if not allow_network or state["status"] != "COMPLETE":
                    raise
        if alignments is None:
            for attempt in range(max_polls):
                check_budget()
                if state["status"] == "COMPLETE":
                    break
                if state["status"] in ("ERROR", "MAINTENANCE"):
                    raise MSAAcquisitionError("MMseqs2 ticket failed; no automatic resubmission")
                if poll_delay is None:
                    _delay(Response(200, {}, b""), attempt, sleep)
                elif poll_delay > 60:
                    raise _retry_notice(state["poll_after"], 200)
                elif poll_delay:
                    sleep(poll_delay)
                state.pop("poll_after", None)
                response = get("/ticket/" + ticket, "poll")
                document = _document(response)
                if "id" in document and document["id"] != ticket:
                    raise MSAAcquisitionError("MSA poll returned a different ticket")
                state["status"] = document["status"]
                poll_delay = _record_poll_delay(state, response)
                _save(receipt_path, state)
            if state["status"] != "COMPLETE":
                raise MSAAcquisitionError("MSA polling budget exhausted; same ticket retained for resume")
            archive = get("/result/download/" + ticket, "download").body
            with transfer("MSA", "DOWNLOAD") as event:
                try:
                    alignments = _safe_alignments(archive, batch_queries)
                except MSAAcquisitionError:
                    event["error"] = "UNEXPECTED_HTML" if is_html(archive) else "INVALID_RESPONSE"
                    raise
            # Publish only validated bytes. A crash while replacing a damaged
            # legacy file must leave a resumable GET, never a mismatched pair.
            if archive_path.exists():
                archive_path.unlink()
            state["archive_sha256"] = hashlib.sha256(archive).hexdigest()
            _save(receipt_path, state)
            _atomic(archive_path, archive)
        with tempfile.TemporaryDirectory(prefix="validated-", dir=directory) as temporary:
            sources = {}
            # Validate all returned queries before publishing any cache entries.
            for seq, text in alignments.items():
                source = Path(temporary) / (sequence_hash(seq) + ".a3m")
                source.write_text(text)
                read_monomer(source, seq, max_sequences=10000)
                sources[seq] = source
            for seq, source in sources.items():
                origin = {"public_sequence": True, "public_source_id": approved_sequences[seq],
                          "public_source_sha256": hashlib.sha256(approved_sequences[seq].encode()).hexdigest()} if public else {
                          "public_sequence": False, "source_id": approved_sequences[seq],
                          "authorization_kind": authorization_kind, "explicit_sequence_upload_authorized": True}
                promote_monomer(cache_dir, seq, source, provenance={"provider": provider, "mode": mode, **origin,
                    "endpoint": "https://" + HOST, "database_revision": None,
                    "ticket_id": ticket, "batch_key": batch_key, "archive_sha256": state["archive_sha256"]})
                entries[seq] = _cached(cache_dir, seq, provider, mode, authorization_kind, approved_sequences[seq])
        state["status"] = "published"
        _save(receipt_path, state)
    return {"cache_dir": str(cache_dir), "entries": entries, "stats": stats}
