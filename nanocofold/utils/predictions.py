"""Enumerate current prediction manifests without following archive or symlink trees."""
from pathlib import Path
import contextlib
import contextvars
import hashlib
import os

ARCHIVE_DIRECTORIES = {".history", ".compact", "source_snapshot"}
_ATTEMPT = contextvars.ContextVar("prediction_manifest_attempt", default=None)


@contextlib.contextmanager
def prediction_attempt(root, configuration=None):
    """Collect only manifests actually produced or validated by this attempt."""
    token = _ATTEMPT.set({"root": Path(root).resolve(), "manifests": {}, "configuration": dict(configuration or {})})
    try:
        yield
    finally:
        _ATTEMPT.reset(token)


def record_manifest(path):
    attempt = _ATTEMPT.get()
    if attempt is None:
        return
    path = Path(path)
    relative = path.resolve().relative_to(attempt["root"]).as_posix()
    if path.is_symlink():
        raise ValueError("예측 단계 기록은 심볼릭 링크일 수 없습니다.")
    attempt["manifests"][relative] = {"path": relative, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def discard_manifest(path):
    """Withdraw only a manifest deliberately moved by the current producer."""
    attempt = _ATTEMPT.get()
    if attempt is None:
        return
    relative = Path(path).resolve().relative_to(attempt["root"]).as_posix()
    attempt["manifests"].pop(relative, None)


def attempt_manifests(root):
    attempt = _ATTEMPT.get()
    if attempt is None or attempt["root"] != Path(root).resolve():
        return None
    records = []
    for item in attempt["manifests"].values():
        path = attempt["root"] / item["path"]
        # A stage may commit a compact checkpoint after inference. Refresh only
        # paths that this attempt actually used; never discover old stages here.
        value = dict(item)
        if path.is_file() and not path.is_symlink():
            value["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        records.append(value)
    return records


def attempt_configuration(root):
    attempt = _ATTEMPT.get()
    if attempt is None or attempt["root"] != Path(root).resolve():
        return None
    return dict(attempt["configuration"])


def verified_receipts(root, state):
    """Return the exact set of input and prediction files for this attempt.

    Only an absent legacy receipt permits directory discovery.
    """
    run_dir = Path(root).resolve()
    if "prediction_stages" not in state:
        return None
    recorded = state["prediction_stages"]
    if not isinstance(recorded, dict) or not isinstance(recorded.get("manifests"), list):
        raise ValueError("예측 단계 기록이 손상되었습니다. 원본 상태 파일을 복구하세요.")
    if not recorded["manifests"]:
        # Absence of a receipt is a legacy format. An explicit empty receipt
        # is a failed producer contract, never permission to use old stages
        # or design coordinates. A fresh prediction attempt repairs it.
        raise ValueError("예측 단계 기록이 비어 있습니다. 최신 코드로 분석을 재개한 뒤 score를 다시 실행하세요. 기존 결과는 유지됩니다.")
    used = {}
    for item in recorded["manifests"]:
        if not isinstance(item, dict) or not isinstance(item.get("path"), str):
            raise ValueError("예측 단계 기록이 손상되었습니다. 원본 상태 파일을 복구하세요.")
        relative = Path(item["path"])
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("예측 단계 기록은 실행 폴더 안의 상대 경로여야 합니다.")
        path = run_dir / relative
        if path.resolve() in used:
            raise ValueError("예측 단계 기록에 중복된 경로가 있습니다.")
        if (path.resolve() != path or not path.is_relative_to(run_dir)
                or not path.is_file() or path.is_symlink()
                or hashlib.sha256(path.read_bytes()).hexdigest() != item.get("sha256")):
            raise ValueError("기록된 예측 목록이 없거나 변경됐습니다. 원본을 복구하거나 분석을 재개하세요.")
        used[path.resolve()] = item
    return used


def current_manifests(root, warn=None):
    root = Path(root).resolve()
    for directory, children, files in os.walk(root, followlinks=False):
        parent = Path(directory)
        for name in list(children):
            path = parent / name
            if name in ARCHIVE_DIRECTORIES or path.is_symlink():
                children.remove(name)
                if warn and path.is_symlink():
                    warn(f"예측 목록의 심볼릭 폴더를 제외했습니다: {path.relative_to(root)}")
        if "predictions.csv" in files:
            path = parent / "predictions.csv"
            if path.is_symlink():
                if warn:
                    warn(f"예측 목록의 심볼릭 파일을 제외했습니다: {path.relative_to(root)}")
                continue
            yield path
