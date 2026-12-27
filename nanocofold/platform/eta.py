"""Read-only, within-run duration estimates; never mix hardware/engine conditions."""
from __future__ import annotations

import csv
import json
import math
import re
import statistics
import time
import threading
from collections import OrderedDict
from copy import deepcopy
from pathlib import Path

import yaml

from ..result_schema import check_model_ledger, recorded_failure


def _file_identity(path):
    try:
        stat = Path(path).stat()
        return stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns
    except OSError:
        return None


def _cascade_candidate_budget(settings, ids, candidates_path):
    """Bound the planned second-stage union without changing any selection."""
    final_count = settings.get("final_count")
    if final_count is not None:
        # The exact budget already includes WT and parent controls.
        return min(len(ids), int(final_count))
    controls = {"WT"} & ids
    if candidates_path.is_file():
        with candidates_path.open(encoding="utf-8-sig", newline="") as stream:
            for row in csv.DictReader(stream):
                identifier = row.get("design_id") or row.get("variant_id")
                if identifier in ids and str(row.get("is_parent_control", "")).lower() == "true":
                    controls.add(identifier)
    count = sum(int(settings.get(key, default)) for key, default in
                (("top_n", 20), ("diversity_n", 0), ("audit_n", 2)))
    return min(len(ids), count + len(controls))


class MetadataReadCache:
    """Bound parsed metadata to file identity; never use it as queue control state."""
    def __init__(self, limit=16384):
        self.limit = limit
        self.entries = OrderedDict()
        self._lock = threading.RLock()

    def read(self, path, *, yaml_format=False):
        with self._lock:
            return self._read(path, yaml_format=yaml_format)

    def _read(self, path, *, yaml_format=False):
        path = Path(path)
        key = (str(path), yaml_format)
        identity = _file_identity(path)
        saved = self.entries.get(key)
        if saved is not None and saved[0] == identity:
            self.entries.move_to_end(key)
            return saved[1]
        self.entries.pop(key, None)
        # Cache only successful parses, including explicit null/empty records.
        text = path.read_text()
        value = yaml.safe_load(text) if yaml_format else json.loads(text)
        self.entries[key] = (identity, value)
        while len(self.entries) > self.limit:
            self.entries.popitem(last=False)
        return value


def complex_model_observations(job, *, state=None, metadata_cache=None):
    """Read recorded model attempts; terminal failures count as attempted models.

    Actual run-state totals outrank a config plan. Missing/corrupt counters are
    not manufactured into completion, and returned observations never rewrite
    the queue payload, state, configuration or result table.
    """
    root = Path(job["run_dir"])
    settings, rows, rows_recorded = {}, [], False
    try:
        config = (metadata_cache.read(job["config_path"], yaml_format=True) if metadata_cache is not None
                  else yaml.safe_load(Path(job["config_path"]).read_text())) if job.get("config_path") else {}
        if isinstance(config, dict) and isinstance(config.get("complex"), dict):
            settings = config["complex"]
    except (OSError, ValueError, yaml.YAMLError):
        pass
    if state is None:
        path = root / "run_state.json"
        state = (metadata_cache.read(path) if metadata_cache is not None else json.loads(path.read_text())) if path.is_file() else {}
    if not isinstance(state, dict) or not isinstance(state.get("phases", {}), dict):
        raise ValueError("Invalid complex run state")
    prediction = state.get("phases", {}).get("prediction", {})
    if not isinstance(prediction, dict):
        raise ValueError("Invalid complex prediction state")
    result_path = root / "complex_results.json"
    if result_path.is_file():
        payload = metadata_cache.read(result_path) if metadata_cache is not None else json.loads(result_path.read_text())
        if not isinstance(payload, dict) or not isinstance(payload.get("rows"), list):
            raise ValueError("Invalid complex result observations")
        check_model_ledger(payload, allow_anonymous=True)
        rows, rows_recorded = payload["rows"], True
        if any(row.get("evaluated") is True and recorded_failure(row) for row in rows):
            raise ValueError("Conflicting complex model outcome")
        if any(not isinstance(row, dict) or type(row.get("evaluated")) is not bool for row in rows):
            raise ValueError("Invalid complex model outcome")
        if not settings and isinstance(payload.get("settings"), dict):
            settings = payload["settings"]
    comparison = settings.get("comparison_engines")
    if comparison is not None:
        if (not isinstance(comparison, list) or not comparison or any(not isinstance(e, str) or not e for e in comparison)
                or len(set(comparison)) != len(comparison)):
            raise ValueError("Invalid comparison engine plan")
        engines = list(comparison)
    else:
        engines = [settings.get("engine", "boltz2")] if settings else []
    total = prediction.get("total_models")
    total_source = "recorded_run_state" if "total_models" in prediction else "configured_plan"
    if total is not None and (type(total) is not int or total < 0):
        raise ValueError("Invalid recorded model total")
    if "total_models" not in prediction and settings:
        seeds, models = settings.get("seeds", [42, 123, 2026]), settings.get("models_per_seed", 1)
        if (not isinstance(seeds, list) or not seeds or any(type(seed) is not int for seed in seeds)
                or len(set(seeds)) != len(seeds) or type(models) is not int or models < 1):
            raise ValueError("Invalid complex model plan")
        total = len(engines) * len(seeds) * models
    completed = len(rows) if rows_recorded else prediction.get("completed_models", 0)
    if completed is not None and (type(completed) is not int or completed < 0):
        raise ValueError("Invalid recorded completed model count")
    progress = {"completed": completed, "total": total}
    if rows_recorded:
        progress.update(succeeded=sum(row["evaluated"] for row in rows),
                        failed=sum(not row["evaluated"] for row in rows))
    elif "failed_models" in prediction:
        failed = prediction["failed_models"]
        if type(failed) is not int or failed < 0 or completed is None or failed > completed:
            raise ValueError("Invalid recorded failed model count")
        progress.update(succeeded=completed - failed, failed=failed)
    inconsistent = total is not None and completed is not None and completed > total
    if inconsistent:
        # Keep all observed successful and failed rows; an invalid denominator
        # must not clamp the model outcomes down to a stale planned count.
        progress["total"] = None
    return {"progress": progress, "rows": rows, "settings": settings, "engines": engines,
            "total_source": total_source, "count_status": "inconsistent" if inconsistent else "recorded"}


def refresh_complex_job(job, *, estimator=None):
    """Reconcile API reads with actual observations, preserving stored records."""
    if job.get("kind") != "analysis" or job.get("mode") != "complex" or not job.get("run_dir"):
        return job
    try:
        estimator = estimator if estimator is not None else RuntimeEstimator()
        observation = complex_model_observations(job, metadata_cache=estimator.metadata_cache)
        job["progress"] = observation["progress"]
        job["eta"] = estimator.estimate(job, complex_observation=observation)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
        job["progress"] = {"completed": None, "total": None}
        job["eta"] = {"scope": "complex_prediction", "sample_count": 0, "completed": None, "total": None, "status": "unavailable",
                      "remaining_seconds": None, "lower_seconds": None, "upper_seconds": None}
    return job


class RuntimeEstimator:
    def __init__(self):
        self.cache = {}
        self.metadata_cache = MetadataReadCache()

    def _seconds(self, path):
        try:
            stat = path.stat()
            key = str(path)
            identity = (stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
            cached = self.cache.get(key)
            if cached is None or cached[0] != identity:
                with path.open("rb") as stream:
                    stream.seek(max(0, stat.st_size - 1024))
                    tail = stream.read().decode("utf-8", errors="replace")
                if identity != _file_identity(path):
                    return None
                match = re.search(r"# exit=0 elapsed=([0-9]+(?:\.[0-9]+)?)s\s*\Z", tail)
                value = float(match[1]) if match else None
                cached = (identity, value if value and math.isfinite(value) else None)
                self.cache[key] = cached
            return cached[1]
        except (OSError, ValueError):
            return None

    def estimate(self, job, *, now=None, complex_observation=None):
        result = {"scope": "complex_prediction", "remaining_seconds": None, "lower_seconds": None,
                  "upper_seconds": None, "completed": 0, "total": None, "sample_count": 0,
                  "basis": "within_run_successful_tool_logs", "includes_postprocessing": False,
                  "note": "표적 준비·후보 생성·후처리·대기 시간은 포함하지 않습니다."}
        if job.get("mode") == "complex" and job.get("kind") == "analysis" and job.get("run_dir"):
            try:
                return self._complex(job, result, now, observation=complex_observation,
                                     metadata_cache=self.metadata_cache)
            except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
                return {**result, "completed": None, "total": None, "status": "unavailable"}
        if job.get("state") == "complete":
            return {**result, "remaining_seconds": 0, "lower_seconds": 0, "upper_seconds": 0, "status": "complete"}
        if job.get("state") != "running" or job.get("kind") != "analysis" or job.get("mock"):
            return {**result, "status": "unavailable"}
        root = Path(job["run_dir"])
        try:
            comparison_path = root / "02_comparison/comparison_status.json"
            if comparison_path.is_file():
                return self._comparison(json.loads(comparison_path.read_text()), result, now)
            plan = None
            plans = [p for p in root.glob("02*/prediction_plan.json") if not p.parent.is_symlink() and not p.is_symlink()]
            if plans:
                source = max(plans, key=lambda p: p.stat().st_mtime_ns)
                plan = json.loads(source.read_text())
                ids, engine = set(plan["candidate_ids"]), plan["engine"]
                progress = json.loads((source.parent / "prediction_progress.json").read_text())
                matches = (progress.get("fingerprint") == plan.get("fingerprint") if plan.get("compact") else progress.get("attempt_id") == plan.get("attempt_id"))
                approved = set(progress["completed"]) if matches else set()
            else:
                cfg = yaml.safe_load(Path(job["config_path"]).read_text())
                source = root / "02_screen/candidates.csv"
                if not source.exists():
                    return {**result, "status": "awaiting_candidate_pool"}
                with source.open(encoding="utf-8-sig", newline="") as stream:
                    ids = {r.get("design_id") or r.get("variant_id") for r in csv.DictReader(stream)}
                ids.discard(None)
                engine = cfg.get("screen", {}).get("engine", "chai1")
                approved = ids
            if engine == "colabfold":
                if plan is None:
                    # The candidate pool can be published before its verified
                    # batch plan. ETA must wait for the attempt identity.
                    return {**result, "status": "awaiting_prediction_plan"}
                if plan.get("compact"):
                    compact = json.loads((source.parent / "compact_progress.json").read_text())
                    batches = compact.get("batches", []) if compact.get("fingerprint") == plan.get("fingerprint") else []
                    rates = [b["wall_seconds"] / b["completed"] for b in batches if b.get("completed", 0) > 0 and b["completed"] == b.get("attempted") and _valid_duration(b.get("wall_seconds"))]
                    result.update(total=len(ids), completed=len(ids & approved), sample_count=len(rates), engine=engine, stage=source.parent.name)
                    if not rates:
                        return {**result, "status": "awaiting_first_batch"}
                    rate = statistics.median(rates[-8:])
                    seconds = rate * max(0, len(ids) - result["completed"])
                    calibration = root / "03_score/cascade_calibration.json"
                    if calibration.is_file():
                        control = json.loads(calibration.read_text())
                        cfg = yaml.safe_load(Path(job["config_path"]).read_text())
                        cascade = cfg.get("screen", {}).get("cascade", {})
                        # The selection union can contain top, diversity, audit and WT rows.
                        count = _cascade_candidate_budget(cascade, ids, source.parent / "candidates.csv")
                        if cascade.get("enabled") and control.get("valid") and not control.get("mock") and _valid_duration(control.get("seconds_per_candidate")):
                            seconds += count * control["seconds_per_candidate"]
                            result.update(includes_second_stage=True, second_stage_count_basis="selection_union_upper_bound", note="ColabFold 완료 배치와 같은 설정의 WT Boltz-2 실측으로 두 단계 잔여 시간을 추정합니다. 결과 저장·전송과 GPU 대기는 제외합니다.")
                    return {**result, "status": "estimated", "seconds_per_candidate": round(rate, 2),
                            "remaining_seconds": round(seconds), "lower_seconds": round(seconds * .7), "upper_seconds": round(seconds * 1.4),
                            "estimated_finish": (time.time() if now is None else now) + seconds,
                            "range_kind": "heuristic_budget_range_not_confidence_interval"}
                completed = 0
                for identifier in ids & approved:
                    marker = source.parent / identifier / "colabfold_complete.json"
                    if marker.is_file() and not marker.is_symlink() and json.loads(marker.read_text()).get("status") == "complete":
                        completed += 1
                durations = []
                for path in (source.parent / "_batches").glob(str(plan["attempt_id"]) + "*/timing.json"):
                    if path.is_symlink():
                        continue
                    batch = json.loads(path.read_text())
                    seconds = batch.get("wall_seconds")
                    batch_ids = batch.get("candidate_ids", [])
                    if batch.get("returncode") == 0 and batch_ids and set(batch_ids) <= approved and isinstance(seconds, (int, float)) and seconds > 0 and math.isfinite(seconds):
                        durations.append(seconds / len(batch_ids))
                result.update(total=len(ids), completed=completed, sample_count=len(durations), engine=engine, stage=source.parent.name,
                              note="현재 ColabFold 단계의 완료 배치 실측입니다. 후속 Boltz-2·후처리·대기 시간은 포함하지 않습니다.")
                if not durations:
                    return {**result, "status": "awaiting_first_batch"}
                rate = statistics.median(durations[-10:])
                seconds = rate * max(0, len(ids) - completed)
                return {**result, "status": "estimated", "seconds_per_candidate": round(rate, 2),
                        "remaining_seconds": round(seconds), "lower_seconds": round(seconds * .5), "upper_seconds": round(seconds * 1.5),
                        "range_kind": "heuristic_batch_budget_range_not_confidence_interval"}
            if engine not in {"chai1", "boltz2"}:
                return {**result, "status": "unavailable"}
            filename = "boltz2.log" if engine == "boltz2" else "chai1.log"
            # One direct child per candidate. Never follow arbitrary paths from CSV.
            durations = []
            completed = 0
            for folder in source.parent.iterdir():
                if folder.name in ids & approved and folder.is_dir() and not folder.is_symlink():
                    marker = folder / ("boltz_complete.json" if engine == "boltz2" else "prediction_complete.json")
                    if marker.is_symlink() or not marker.is_file():
                        continue
                    try:
                        if json.loads(marker.read_text()).get("status") != "complete":
                            continue
                    except (ValueError, AttributeError):
                        continue
                    completed += 1
                    logs = [folder / filename]
                    if engine == "chai1":
                        logs.append(folder / "chai1_retry.log")
                    values = [(p.stat().st_mtime_ns, self._seconds(p)) for p in logs if p.is_file() and not p.is_symlink()]
                    successful = [v for v in values if v[1] is not None]
                    if successful:
                        # A successful retry is the measured sample; failures do
                        # not become zero-duration samples.
                        durations.append(max(successful))
            durations.sort()
            result.update(total=len(ids), completed=completed, sample_count=len(durations), engine=engine, stage=source.parent.name)
            if not durations:
                return {**result, "status": "awaiting_first_sample"}
            recent = [v[1] for v in durations[-10:]]
            remaining = max(0, len(ids) - completed)
            rate = statistics.median(recent)
            spread = max(rate * .30, statistics.pstdev(recent) * 2)
            seconds = rate * remaining
            return {**result, "status": "estimated", "seconds_per_candidate": round(rate, 2),
                    "remaining_seconds": round(seconds), "lower_seconds": round(max(0, rate - spread) * remaining),
                    "upper_seconds": round((rate + spread) * remaining),
                    "estimated_finish": (time.time() if now is None else now) + seconds,
                    "range_kind": "heuristic_budget_range_not_confidence_interval"}
        except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError, yaml.YAMLError):
            return {**result, "status": "unavailable"}

    @staticmethod
    def _complex(job, base, now, *, observation=None, metadata_cache=None):
        observation = observation if observation is not None else complex_model_observations(job, metadata_cache=metadata_cache)
        progress, rows, engines = observation["progress"], observation["rows"], observation["engines"]
        result = {**base, **progress, "count_source": observation["total_source"],
                  "count_status": observation["count_status"], "engines": engines,
                  "basis": "within_run_successful_same_engine_observations"}
        total, completed = progress["total"], progress["completed"]
        durations = [row["elapsed_seconds"] for row in rows if row["evaluated"] and _valid_duration(row.get("elapsed_seconds"))]
        result["sample_count"] = len(durations)
        if len(engines) == 1:
            result["engine"] = engines[0]
        if observation["count_status"] != "recorded" or total is None or completed is None:
            return {**result, "status": "unavailable"}
        if job.get("state") not in {"running", "complete"} or job.get("mock"):
            return {**result, "status": job.get("state", "unavailable")}
        if completed == total:
            return {**result, "status": "complete", "remaining_seconds": 0, "lower_seconds": 0, "upper_seconds": 0}
        if not engines or total % len(engines):
            return {**result, "status": "unavailable"}
        per_engine = total // len(engines)
        groups = {engine: [] for engine in engines}
        for row in rows:
            engine = row.get("engine", engines[0] if len(engines) == 1 else None)
            if engine not in groups:
                return {**result, "status": "unavailable"}
            groups[engine].append(row)
        if any(len(group) > per_engine for group in groups.values()):
            return {**result, "status": "unavailable"}
        active = next((engine for engine in engines if len(groups[engine]) < per_engine), None)
        pending, seconds = [], 0.
        for engine in engines:
            remaining = per_engine - len(groups[engine])
            samples = [row["elapsed_seconds"] for row in groups[engine] if row["evaluated"] and _valid_duration(row.get("elapsed_seconds"))][-10:]
            if remaining and not samples:
                pending.append(engine)
            elif remaining:
                seconds += statistics.median(samples) * remaining
        result.update(engine=active, unestimated_engines=pending)
        if pending:
            return {**result, "status": "awaiting_engine_samples" if len(engines) > 1 else "awaiting_first_sample"}
        if not all(math.isfinite(value) for value in (seconds, seconds * .7, seconds * 1.3)):
            return {**result, "status": "unavailable"}
        if len(engines) == 1 and durations:
            result["seconds_per_candidate"] = round(statistics.median(durations[-10:]), 2)
        return {**result, "status": "estimated", "remaining_seconds": round(seconds),
                "lower_seconds": round(seconds * .7), "upper_seconds": round(seconds * 1.3),
                "estimated_finish": (time.time() if now is None else now) + seconds,
                "range_kind": "heuristic_budget_range_not_confidence_interval"}

    @staticmethod
    def _comparison(snapshot, base, now):
        engines, rows = snapshot["engines"], snapshot["rows"]
        per_engine = snapshot["input_candidates"]
        if (not isinstance(engines, list) or not engines or len(set(engines)) != len(engines)
                or type(per_engine) is not int or per_engine < 0 or not isinstance(rows, list)
                or snapshot["expected_rows"] != per_engine * len(engines)):
            raise ValueError("Invalid comparison progress")
        groups = {engine: [row for row in rows if row["engine"] == engine] for engine in engines}
        if any(len(group) > per_engine for group in groups.values()):
            raise ValueError("Comparison count exceeds submitted pool")
        active = next((engine for engine in engines if len(groups[engine]) < per_engine), None)
        result = {**base, "scope": "engine_comparison", "completed": len(rows),
                  "total": snapshot["expected_rows"], "basis": "within_run_successful_same_engine_observations",
                  "unestimated_engines": [], "note": "각 엔진의 완료 관측만 사용합니다. MSA 검색·후처리·대기 시간은 제외합니다."}
        pending, seconds, samples = [], 0., 0
        for engine in engines:
            group = groups[engine]
            remaining = per_engine - len(group)
            durations = [row["elapsed_seconds"] for row in group if row.get("status") == "complete"
                         and _valid_duration(row.get("elapsed_seconds"))][-10:]
            samples += len(durations)
            if remaining and not durations:
                pending.append(engine)
            elif remaining:
                seconds += statistics.median(durations) * remaining
        result.update(sample_count=samples, engine=active, unestimated_engines=pending)
        if not active:
            return {**result, "status": "complete", "remaining_seconds": 0,
                    "lower_seconds": 0, "upper_seconds": 0}
        if pending:
            # Never extrapolate a ColabFold duration to a Boltz/Chai job.
            group = groups[active]
            durations = [row["elapsed_seconds"] for row in group if row.get("status") == "complete"
                         and _valid_duration(row.get("elapsed_seconds"))][-10:]
            result["current_engine_remaining_seconds"] = (
                round(statistics.median(durations) * (per_engine - len(group))) if durations else None)
            return {**result, "status": "awaiting_engine_samples"}
        return {**result, "status": "estimated", "remaining_seconds": round(seconds),
                "lower_seconds": round(seconds * .7), "upper_seconds": round(seconds * 1.4),
                "estimated_finish": (time.time() if now is None else now) + seconds,
                "range_kind": "heuristic_budget_range_not_confidence_interval"}


def terminal_eta(job):
    """Do not display a stale running estimate after cancellation or completion."""
    if isinstance(job.get("eta"), dict) and job.get("state") != "running":
        unknown_complex_counts = (job.get("mode") == "complex" and job.get("kind") == "analysis"
                                  and job["eta"].get("status") == "unavailable" and job["eta"].get("total") is None)
        value = 0 if job.get("state") == "complete" and not unknown_complex_counts else None
        job["eta"] = {**job["eta"], "remaining_seconds": value, "lower_seconds": value,
                      "upper_seconds": value,
                      "status": "unavailable" if unknown_complex_counts else job.get("state")}
    return job


class ComplexJobReadCache:
    """Reconcile once, then reuse terminal observations while all sources match.

    Queue payloads remain immutable. A changed payload, file timestamp, inode,
    size, creation/deletion or lifecycle state forces fresh reconciliation.
    Running ETA is recomputed from cached parses so finish times stay current.
    """
    def __init__(self, limit=4096):
        self.limit = limit
        self.entries = OrderedDict()
        self._lock = threading.RLock()
        self.estimator = RuntimeEstimator()

    def read(self, job, *, record_key, terminal_states):
        with self._lock:
            return self._read(job, record_key=record_key, terminal_states=terminal_states)

    def _read(self, job, *, record_key, terminal_states):
        if job.get("kind") != "analysis" or job.get("mode") != "complex" or not job.get("run_dir"):
            return terminal_eta(job)
        root = Path(job["run_dir"])
        paths = [root / "run_state.json", root / "complex_results.json"]
        if job.get("config_path"):
            paths.append(Path(job["config_path"]))
        signature = (record_key, tuple(_file_identity(path) for path in paths))
        key = (job.get("id"), str(root))
        saved = self.entries.get(key)
        if job.get("state") in terminal_states and saved is not None and saved[0] == signature:
            self.entries.move_to_end(key)
            job.update(deepcopy(saved[1]))
            return terminal_eta(job)
        self.entries.pop(key, None)
        refreshed = terminal_eta(refresh_complex_job(job, estimator=self.estimator))
        if job.get("state") in terminal_states:
            self.entries[key] = (signature, deepcopy({name: refreshed[name] for name in ("progress", "eta") if name in refreshed}))
            while len(self.entries) > self.limit:
                self.entries.popitem(last=False)
        return refreshed


def _valid_duration(value):
    return type(value) in (int, float) and math.isfinite(value) and value > 0
