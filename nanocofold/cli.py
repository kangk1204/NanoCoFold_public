from __future__ import annotations

import argparse
import copy
import contextlib
import contextvars
import hashlib
import json
import math
import subprocess
import sys
import warnings
from decimal import Decimal, InvalidOperation
from pathlib import Path
from . import __version__

from .console_progress import ConsoleProgress, activity, batch_detail, elapsed_text

import pandas as pd
from .utils.candidate_tables import (read_candidates, check_keys, check_response_ids, model_number,
                                     prediction_failure, prediction_outcomes)
import numpy as np

from . import design_rfantibody, developability, handoff, mature, provenance, rank_select, report, screen, target_prep
from . import score_complex as scorer
from .config import (
    PROJECT_ROOT, cfg_get, dump_resolved, load_config, resolve_path, resolve_run_artifact,
    resolve_run_dir, read_config_file, apply_overrides, require_input_file,
)
from .utils.atomic import write_csv, write_json
from .utils.spreadsheet import csv_cell
from .state import RunState
from .utils import msa as msa_utils, pdb_io, seq as seq_utils, shell
from .utils.misc import format_seconds

_PLATFORM_COMPUTATION_ORIGIN = contextvars.ContextVar("nanocofold_platform_computation_origin", default=None)


@contextlib.contextmanager
def new_platform_computation(job: dict):
    """Bind a registered fresh worker without exposing a user-settable CLI/version option."""
    origin = None
    if (job.get("kind") == "analysis" and job.get("resume") is False and job.get("history") == []
            and not job.get("reused_result_id") and not job.get("reused")
            and isinstance(job.get("id"), str) and job["id"] and job.get("run_dir")):
        root = Path(job["run_dir"]).resolve()
        if root.name == job["id"]:
            origin = {"kind": "fresh_platform_job", "job_id": job["id"], "run_dir": root}
    token = _PLATFORM_COMPUTATION_ORIGIN.set(origin)
    try:
        yield
    finally:
        _PLATFORM_COMPUTATION_ORIGIN.reset(token)


def _fresh_computation_origin(run_dir: Path, state: RunState, args, new: bool, had_config: bool) -> dict | None:
    """An input-only directory is fresh only with an explicit new-worker identity."""
    if (not new or getattr(args, "command", None) not in {"run", "complex", "design", "screen", "mature", "prepare"}
            or (getattr(args, "_existing_run_requested", bool(getattr(args, "run_dir", None)))
                and not getattr(args, "_fresh_empty_explicit_run_dir", False))
            or state.path.exists()):
        return None
    for path in run_dir.iterdir():
        if path.is_symlink() or path.name not in {"run_config.yaml", ".run.lock"} or not path.is_file():
            return None
    origin = _PLATFORM_COMPUTATION_ORIGIN.get()
    if origin and origin["run_dir"] == run_dir.resolve():
        return {"kind": origin["kind"], "job_id": origin["job_id"]}
    if not had_config:
        return {"kind": "new_cli_computation"}
    return None


def build_parser(*, handoff_help_language: str = "en") -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="nanocofold",
        description="Target and binding-site nanobody design, screening and maturation pipeline (commercially compatible licenses only)",
    )
    parser.add_argument("--version", action="version", version=f"NanoCoFold {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="Prepare a researcher workspace and CPU demo")
    p_init.add_argument("--workspace", type=Path, default=Path.cwd(), help="Workspace folder for inputs, jobs and saved results (default: current folder)")
    p_setup = sub.add_parser("setup", help="Install environments and verified models for an analysis mode")
    p_setup.add_argument("--workspace", type=Path, default=Path.cwd())
    p_setup.add_argument("--profile", choices=["core", "complex", "design", "screen", "mature", "all", "colabfold", "boltzgen", "opendde"], default="core")
    p_setup.add_argument("--yes", action="store_true", help="Run the selected installation profile")
    p_serve = sub.add_parser("serve", help="Start the browser app for setup, analysis and results")
    p_serve.add_argument("--workspace", type=Path, default=Path.cwd(), help="Existing researcher workspace (default: current folder)")
    p_serve.add_argument("--port", type=int, default=18765, help="Local web port (default: 18765)")
    p_serve.add_argument("--host", default="127.0.0.1", choices=["127.0.0.1", "localhost", "::1"], help="Loopback address. Use SSH port forwarding for remote access.")
    p_serve.add_argument("--no-browser", action="store_true", help="Print the URL without opening a browser")
    p_catalog = sub.add_parser("catalog", help="Search or index saved results without computation")
    p_catalog.add_argument("--workspace", type=Path, default=Path.cwd())
    p_catalog.add_argument("--register", type=Path, help="Index one result inside the workspace")
    p_catalog.add_argument("--index-existing", action="store_true", help="Index existing runs once (no inference)")
    p_catalog.add_argument("--limit", type=int, default=25)
    p_catalog.add_argument("--cursor")
    p_catalog.add_argument("--search", default="")
    p_catalog.add_argument("--mode", default="")
    p_catalog.add_argument("--retention", choices=["", "full", "minimal"], default="")
    p_retention = sub.add_parser("retention", help="Preview storage retention or apply a reviewed plan")
    p_retention.add_argument("--workspace", type=Path, default=Path.cwd())
    p_retention.add_argument("--run-dir", required=True, type=Path)
    p_retention.add_argument("--apply", action="store_true", help="Remove intermediate files listed in the plan")
    p_retention.add_argument("--plan-digest", help="plan_digest from the reviewed preview")
    p_retention.add_argument("--yes", action="store_true", help="Confirm removal of the listed files")

    p_batch = sub.add_parser("batch", help="Review, submit or inspect batches for all four modes")
    p_batch.add_argument("action", choices=["review", "submit", "status", "cancel"])
    p_batch.add_argument("--workspace", type=Path, default=Path.cwd())
    p_batch.add_argument("--manifest", type=Path, help="review: JSON batch input")
    p_batch.add_argument("--id", help="Batch ID returned by review")
    p_batch.add_argument("--review-sha256", help="submit: digest of the reviewed batch")
    p_batch.add_argument("--selected", nargs="+", help="Entry IDs to run (default: all)")
    p_batch.add_argument("--budget-seconds", type=int, default=36000, help="Runtime limit per entry in seconds")
    p_batch.add_argument("--wait", action="store_true", help="submit: process the queue and wait for selected entries to finish")

    p_wizard = sub.add_parser("wizard", help="Guided PDB, chain and binding-site input (local browser; no GPU use)")
    p_wizard.add_argument("--port", type=int, default=8766, help="Local port (0: select an available port automatically)")
    p_wizard.add_argument("--output", type=Path, default=Path("prepared_targets"), help="Directory for reviewed inputs")
    p_wizard.add_argument("--no-browser", action="store_true", help="Do not open a browser automatically")

    def add_common(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--config", "-c", help="YAML configuration file")
        sp.add_argument("--set", action="append", default=[], help="Configuration override (a.b=c)")
        sp.add_argument("--run-id", help="Run ID (default: timestamp)")
        sp.add_argument("--run-dir", help="Existing run directory for resume or later stages")
        sp.add_argument("--mock", action="store_true", help="Use synthetic data without GPUs or models")
        sp.add_argument("--confirm-protein", action="store_true",
                        help="Confirm an ambiguous DNA-like FASTA is a protein sequence")
        sp.add_argument("--dry-run", action="store_true", help="Generate commands without executing them")
        sp.add_argument("--reuse-workspace", type=Path, help="Results workspace for exact execution-identity comparison")
        sp.add_argument("--force-rerun", action="store_true", help="Run fresh computation instead of reusing saved results")

    p_run = sub.add_parser("run", help="Run preparation, candidate generation, scoring, selection and reporting")
    add_common(p_run)
    p_run.add_argument("--mode", choices=["complex", "design", "screen", "mature"], help="Analysis mode (overrides configuration)")
    p_run.add_argument("--vhh-fasta", help="screen: candidate nanobody FASTA")
    p_run.add_argument("--wt-fasta", help="mature: wild-type VHH FASTA")

    p_complex = sub.add_parser("complex", help="Predict general protein complexes and assess chain pairs")
    add_common(p_complex)

    p_prep = sub.add_parser("prepare", help="Prepare the target structure, binding sites and truncation")
    add_common(p_prep)

    p_design = sub.add_parser("design", help="RFantibody de novo design")
    add_common(p_design)

    p_screen = sub.add_parser("screen", help="Screen an existing VHH library with complex predictions")
    add_common(p_screen)
    p_screen.add_argument("--vhh-fasta", required=False, help="Candidate nanobody FASTA")

    p_mature = sub.add_parser("mature", help="Generate and assess single-mutant variants of an existing binder")
    add_common(p_mature)
    p_mature.add_argument("--wt-fasta", required=False, help="Wild-type VHH FASTA")

    p_score = sub.add_parser("score", help="Score saved predictions, assess developability, rank and report",
        description="Re-score recorded predictions without running an engine. See docs/rescoring.en.md (Korean: docs/rescoring.ko.md) for stage-record errors and recovery.")
    add_common(p_score)

    p_report = sub.add_parser("report", help="Regenerate only the HTML report of an existing run")
    add_common(p_report)

    p_specificity = sub.add_parser("specificity", help="Paired truncated and full-length specificity campaign")
    add_common(p_specificity)
    p_specificity.add_argument("--vhh-fasta", help="Existing VHH FASTA (run.mode=screen)")
    p_specificity.add_argument("--wt-fasta", help="Wild-type VHH FASTA (run.mode=mature)")
    p_doctor = sub.add_parser("doctor", help="Inspect environments, GPUs, tools and licenses")
    p_doctor.add_argument("--config", "-c", help="Inspect requirements for the supplied run configuration")
    p_doctor.add_argument("--set", action="append", default=[])
    p_doctor.add_argument("--json", action="store_true", help="Machine-readable diagnostics")
    p_doctor.add_argument("--smoke", action="store_true", help="Run a small real inference using local weights")
    korean_handoff_help = handoff_help_language == "ko"
    p_handoff = sub.add_parser("validate-handoff", help=("주문 전 서열·검토 상태 확인" if korean_handoff_help else "Check sequences and reviews before ordering"))
    p_handoff.add_argument("--run", required=True, type=Path,
                          help="저장된 실행 폴더" if korean_handoff_help else "Saved run directory")
    p_handoff.add_argument("--lang", choices=("ko", "en"), default="en",
                           help="안내 언어: ko 또는 en (기본: en)" if korean_handoff_help else "Diagnostic language (default: en)")
    p_license = sub.add_parser("license", help="Print the license manifest or audit installed packages")
    p_license.add_argument("--audit", action="store_true", help="Audit installed package licenses in each environment")
    return parser


def main(argv: list[str] | None = None) -> int:
    from .utils.shell import cancellation_signals
    from .platform.maintenance import installed_core_lease
    arguments = list(sys.argv[1:] if argv is None else argv)
    try:
        with installed_core_lease(arguments[0] if arguments else None), cancellation_signals():
            return _main(arguments)
    except KeyboardInterrupt:
        print("[취소] 사용자 요청으로 실행을 중단했습니다.", file=sys.stderr)
        return 130
    except (OSError, ValueError) as error:
        print("[오류] " + str(error), file=sys.stderr)
        return 1


def _main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    help_language = "en"
    command_arguments = arguments[1:]
    help_arguments = command_arguments[:command_arguments.index("--")] if "--" in command_arguments else command_arguments
    if arguments and arguments[0] == "validate-handoff" and any(value in {"-h", "--help"} for value in help_arguments):
        # Probe only help presentation; the full parser owns ordinary validation
        # and malformed-option diagnostics, including their command-specific usage.
        language_probe = argparse.ArgumentParser(add_help=False, exit_on_error=False)
        language_probe.add_argument("--lang", default="en")
        try:
            help_language = language_probe.parse_known_args(command_arguments)[0].lang
        except argparse.ArgumentError:
            pass
    args = build_parser(handoff_help_language=help_language).parse_args(arguments)
    try:
        if args.command == "init":
            from .install import init_workspace
            print(json.dumps(init_workspace(args.workspace), ensure_ascii=False, indent=2))
            return 0
        if args.command == "setup":
            from .install import setup_profile
            with ConsoleProgress("환경·모델 설치: " + args.profile):
                print(json.dumps(setup_profile(args.workspace, args.profile), ensure_ascii=False, indent=2))
            return 0
        if args.command == "serve":
            from .platform.app import serve
            serve(args.workspace, host=args.host, port=args.port, no_browser=args.no_browser)
            return 0
        if args.command == "batch":
            from .platform.batches import BatchManager
            from .platform.inputs import InputManager
            from .platform.jobs import JobManager, TERMINAL
            workspace = args.workspace.resolve()
            inputs, jobs = InputManager(workspace), JobManager(workspace)
            try:
                batches = BatchManager(inputs, jobs)
                if args.action == "review":
                    if not args.manifest:
                        raise ValueError("review에는 --manifest JSON 파일이 필요합니다.")
                    if args.manifest.stat().st_size > 20*1024*1024:
                        raise ValueError("배치 입력은 20MB 이하입니다.")
                    with ConsoleProgress("배치 입력 검토"):
                        batch = batches.review(json.loads(args.manifest.read_text()))
                elif not args.id:
                    raise ValueError("--id로 검토한 배치를 지정하세요.")
                elif args.action == "submit":
                    payload = {"review_sha256": args.review_sha256, "budget_seconds": args.budget_seconds}
                    if args.selected is not None:
                        payload["selected"] = args.selected
                    with ConsoleProgress("배치 제출"):
                        batch = batches.submit(args.id, payload)
                    if args.wait:
                        import time
                        jobs.start()
                        wait_started = time.monotonic()
                        next_progress = 0
                        while any(row.get("job") and row["job"]["state"] not in TERMINAL for row in batch["rows"]):
                            if time.monotonic() >= next_progress:
                                print(f"[배치 진행] 경과 {elapsed_text(time.monotonic() - wait_started)} · {batch_detail(batch, TERMINAL)}", file=sys.stderr, flush=True)
                                next_progress = time.monotonic() + 10
                            time.sleep(.5)
                            batch = batches.get(args.id)
                elif args.action == "cancel":
                    batch = batches.cancel(args.id)
                else:
                    batch = batches.get(args.id)
                print(json.dumps(batch, ensure_ascii=False, indent=2))
                return 1 if any(row.get("error") or row.get("submission_error") or row.get("job", {}).get("state") in TERMINAL - {"complete"} for row in batch["rows"]) else 0
            finally:
                jobs.close()
                inputs.close()
        if args.command == "catalog":
            from .platform.result_catalog import ResultCatalog
            from .platform.retention import retained_record
            workspace = args.workspace.resolve()
            catalog = ResultCatalog(workspace)
            paths = [args.register] if args.register else []
            if args.index_existing and (workspace / "runs").is_dir():
                paths.extend(path for path in (workspace / "runs").iterdir() if path.is_dir() and not path.is_symlink())
            for path in paths:
                root = path if path.is_absolute() else workspace / path
                # Historical records have no retrospective runtime claim.
                previous = None
                try:
                    previous = catalog.get(root.name)
                except KeyError:
                    pass
                catalog.register(root.name, root, previous.get("identity") if previous else None,
                                 retention="minimal" if retained_record(root) else "full")
            print(json.dumps(catalog.list(limit=args.limit, cursor=args.cursor, search=args.search,
                                          mode=args.mode, retention=args.retention), ensure_ascii=False, indent=2))
            return 0
        if args.command == "retention":
            from .platform.retention import RetentionManager
            from .platform.result_catalog import ResultCatalog
            workspace = args.workspace.resolve()
            root = args.run_dir if args.run_dir.is_absolute() else workspace / args.run_dir
            manager = RetentionManager(workspace)
            if not args.apply:
                result = manager.plan(root)
            else:
                catalog = ResultCatalog(workspace)
                identity = None
                try:
                    identity = catalog.get(root.name).get("identity")
                except KeyError:
                    pass
                result = manager.apply(root, args.plan_digest, args.yes)
                catalog.register(root.name, root, identity, retention="minimal")
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 1 if result.get("state") == "partial_failure" else 0
        if args.command == "wizard":
            from .wizard import serve
            serve(args.output, port=args.port, open_browser=not args.no_browser)
            return 0
        if args.command == "doctor":
            with ConsoleProgress("실행 환경·GPU·모델 점검"):
                return cmd_doctor(args)
        if args.command == "validate-handoff":
            from .handoff_i18n import localize_handoff
            result = localize_handoff(handoff.validate_handoff(args.run), args.lang)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result["ok"] else 1
        if args.command == "specificity":
            return cmd_specificity(args)
        if args.command == "license":
            return cmd_license(args)
        if args.command in {"run", "prepare", "complex", "design", "screen", "mature", "score", "report"}:
            return _execute_command(args)
    except shell.ExecutionCancelled as exc:
        print(f"[중단] {exc}", file=sys.stderr)
        return 130
    except Exception as exc:  # noqa: BLE001
        print(f"[오류] {exc}", file=sys.stderr)
        if "DEBUG" in str(__import__("os").environ.get("NANOCOFOLD_DEBUG", "")):
            raise
        return 1
    return 0


def _normalized_cli_config(cfg: dict, args) -> dict:
    """One independent effective config for reuse identity and actual execution."""
    effective = copy.deepcopy(cfg)
    mode = getattr(args, "mode", None)
    if getattr(args, "command", None) in {"complex", "design", "screen", "mature"}:
        mode = args.command
    if mode:
        effective.setdefault("run", {})["mode"] = mode
    if getattr(args, "mock", False):
        effective.setdefault("run", {})["mock"] = True
    if getattr(args, "dry_run", False):
        effective.setdefault("run", {})["dry_run"] = True
    if getattr(args, "vhh_fasta", None):
        effective.setdefault("screen", {})["vhh_fasta"] = args.vhh_fasta
    if getattr(args, "wt_fasta", None):
        effective.setdefault("mature", {}).update(wt_fasta=args.wt_fasta, wt_sequence="")
    return effective


def _preflight_input_files(cfg: dict, args, *, required=False) -> None:
    """Reject specified unreadable inputs before readiness or target prediction."""
    if getattr(args, "command", None) not in {"run", "prepare", "design", "screen", "mature"}:
        return
    mode = cfg_get(cfg, "run.mode")
    settings = ["target.fasta", "target.pdb"]
    if mode == "screen":
        settings.append("screen.vhh_fasta")
    elif mode == "mature":
        settings.append("mature.wt_fasta")
    for setting in settings:
        value = cfg_get(cfg, setting)
        if value in (None, ""):
            continue
        path = resolve_path(cfg, value)
        require_input_file(path, setting)
        if setting.endswith("fasta"):
            records = seq_utils.read_fasta(path, candidate_ids=setting == "screen.vhh_fasta")
            if setting != "screen.vhh_fasta" and len(records) != 1:
                raise ValueError(f"{setting}에는 서열을 1개만 넣으세요.")
            for identifier, sequence in records.items():
                seq_utils.clean_sequence(sequence)
                if setting in {"screen.vhh_fasta", "mature.wt_fasta"}:
                    _sequence_input_hint(args, setting + "/" + identifier, sequence)
    if mode == "mature" and cfg_get(cfg, "mature.wt_sequence"):
        _sequence_input_hint(args, "mature.wt_sequence", cfg_get(cfg, "mature.wt_sequence"))
        if not required and cfg_get(cfg, "mature.wt_fasta"):
            mature.resolve_wt_sequence(cfg)
    if required and getattr(args, "command", None) != "prepare":
        if mode == "screen" and not cfg_get(cfg, "screen.vhh_fasta") and not _is_mock(cfg):
            raise FileNotFoundError("screen 모드에는 --vhh-fasta (후보 나노바디 FASTA)가 필요합니다.")
        if mode == "mature":
            mature.resolve_wt_sequence(cfg)


def _sequence_input_hint(args, label: str, sequence: str) -> None:
    """Warn once, without rejecting valid A/C/G/T amino-acid input."""
    hint = seq_utils.nucleotide_ambiguity_hint(sequence)
    if hint:
        message = label + ": " + hint
        notices = list(getattr(args, "config_warnings", []))
        if message not in notices:
            notices.append(message)
            args.config_warnings = notices
            print("[경고] " + message)
        if getattr(args, "confirm_protein", None) is False:
            raise ValueError("DNA 서열로 보입니다. 단백질 서열이 맞는 경우에만 --confirm-protein 옵션을 추가하세요.")


def _preflight_comparison_reuse(cfg, run_dir, command):
    """Reject incompatible comparison attempts before touching saved run state."""
    if command in {"report", "score"}:
        return
    saved = run_dir / "run_config.yaml"
    identity_path = run_dir / "02_comparison/comparison_identity.json"
    if not saved.is_file() or not identity_path.is_file():
        return
    previous = load_config(saved)
    keys = ("run.seed", "run.mode", "run.mock", "target", "structure", "design", "mature", "screen", "truncate")
    changed = [key for key in keys if cfg_get(previous, key) != cfg_get(cfg, key)]
    old_boltz = {k:v for k,v in cfg_get(previous,"score",{}).items() if k.startswith("boltz2")}
    new_boltz = {k:v for k,v in cfg_get(cfg,"score",{}).items() if k.startswith("boltz2")}
    if old_boltz != new_boltz:
        changed.append("score.boltz2")
    identity = json.loads(identity_path.read_text())
    from . import engine_comparison
    if identity.get("runner_sha256") and identity["runner_sha256"] != provenance.file_digest(Path(engine_comparison.__file__)):
        changed.append("comparison runner")
    if "source_inputs" in identity and identity["source_inputs"] != engine_comparison.source_input_hashes(cfg):
        changed.append("source input contents")
    if identity.get("runtime"):
        runtime = {engine: provenance.runtime_identity(cfg, engine) for engine in identity["engines"]}
        if runtime != identity["runtime"]:
            changed.append("runtime")
    # File contents can change while their configuration path stays the same.
    if cfg_get(cfg, "run.mode") == "screen" and cfg_get(cfg, "screen.vhh_fasta"):
        candidates = screen.fasta_to_candidates(resolve_path(cfg, cfg_get(cfg, "screen.vhh_fasta")))
        current = [{"id": str(row["design_id"]), "sequence": row["sequence"]} for row in candidates.to_dict("records")]
        if current != identity.get("candidates"):
            changed.append("screen.vhh_fasta contents")
    if cfg_get(cfg, "target.fasta") and not cfg_get(cfg, "target.sequence"):
        records = seq_utils.read_fasta(resolve_path(cfg, cfg_get(cfg, "target.fasta")))
        if len(records) != 1 or next(iter(records.values())) != identity.get("target", {}).get("sequence"):
            changed.append("target.fasta contents")
    if changed:
        raise ValueError("비교 입력·엔진·MSA 조건이 바뀌었습니다. 기존 실행을 보존하고 새 분석으로 제출하세요. 변경: " + ", ".join(changed))


def _execute_command(args) -> int:
    """Shared readiness, run ownership and durable lifecycle for CLI/HTTP workers."""
    import time
    from .state import RunLock
    cfg = _normalized_cli_config(_load(args), args)
    from .config import _validate
    _validate(cfg, historical=args.command == "report")
    directory = getattr(args, "run_dir", None)
    args._existing_run_requested = bool(directory)
    if directory:
        run_dir = resolve_path(cfg, directory)
    else:
        run_dir = resolve_run_dir(cfg, run_id=getattr(args, "run_id", None))
    # Bind ownership to one directory before locking; a mutable "latest"
    # alias must not redirect the subsequent state writes into another run.
    run_dir = run_dir.resolve()
    if args.command in {"score", "report"}:
        # The standalone specificity API writes its own campaign status rather
        # than a core run_state. It is still an existing, inspectable run.
        saved_config = run_dir / "run_config.yaml"
        campaign_status = run_dir / "06_specificity/status.json"
        campaign_run = (saved_config.is_file() and campaign_status.is_file()
                        and bool(cfg_get(load_config(saved_config), "specificity.enabled", False)))
        if not saved_config.is_file() or not ((run_dir / "run_state.json").is_file() or campaign_run):
            raise FileNotFoundError(f"기존 실행의 설정·상태 파일이 없습니다: {run_dir}")
    if (run_dir / "retained").exists():
        raise ValueError("정리 보관본은 읽기 전용입니다. 원본 계산이 필요하면 다른 run-id로 새로 실행하세요.")
    _preflight_input_files(cfg, args)
    catalog, identity = None, None
    if (getattr(args, "reuse_workspace", None) and args.command in {"run", "complex", "design", "screen", "mature"}
            and not _is_dry_run(cfg) and not (run_dir / "run_config.yaml").exists()):
        from .platform.result_catalog import ResultCatalog, build_identity
        catalog = ResultCatalog(args.reuse_workspace)
        effective = _normalized_cli_config(cfg, args)
        import os
        # CLI adapters resolve relative inputs/environments against PROJECT_ROOT;
        # the catalog location controls storage, never scientific file resolution.
        identity = build_identity(PROJECT_ROOT, effective, os.environ.get("NANOCOFOLD_GPU", "0"))
        if not getattr(args, "force_rerun", False) and identity["reusable"]:
            with catalog.reuse_lease(identity["digest"]) as source:
                if source:
                    print(json.dumps({"reused": True, "result_id": source["id"], "run_dir": source["run_root"],
                                      "reuse_kind": source["reuse_kind"], "new_compute_seconds": 0}, ensure_ascii=False, indent=2))
                    return 0
    with RunLock(run_dir), contextlib.ExitStack() as execution_context:
        # Cleanup uses this same lock. Recheck after acquiring it, before
        # progress or state writes, if cleanup finished while we were waiting.
        if (run_dir / "retained").exists():
            raise ValueError("정리 보관본은 읽기 전용입니다. 원본 계산이 필요하면 다른 run-id로 새로 실행하세요.")
        # Only the locked dispatcher can establish a genuinely new explicit
        # directory. A config, state, artifact or symlink makes it historical;
        # neither report/score recovery nor a reused directory is backfilled.
        args._fresh_empty_explicit_run_dir = (
            bool(getattr(args, "_existing_run_requested", False))
            and args.command in {"run", "complex", "design", "screen", "mature", "prepare"}
            and not _is_dry_run(cfg)
            and all(path.name == ".run.lock" and path.is_file() and not path.is_symlink()
                    for path in run_dir.iterdir())
        )
        _preflight_comparison_reuse(cfg, run_dir, args.command)
        execution_context.enter_context(ConsoleProgress("NanoCoFold " + args.command, run_dir=run_dir))
        args.run_dir = str(run_dir)
        run_dir, state = _open_run(cfg, args)
        normalized = _normalized_cli_config(cfg, args)
        cfg.clear()
        cfg.update(normalized)
        _preflight_input_files(cfg, args, required=True)
        dry = _is_dry_run(cfg)
        legacy_reference = (cfg_get(cfg, "run.mode") == "complex" and any(
            entry.get("copies", 1) > 1 and entry.get("reference_chain") is not None
            for entry in cfg_get(cfg, "complex.proteins", []) if isinstance(entry, dict)))
        if args.command == "report" and legacy_reference:
            # Read-only recovery of archived results must neither invent a
            # per-copy reference mapping nor relabel the old computation/state.
            code = cmd_report(args)
            if code == 0 and not dry:
                from .report_delivery import save_result_report
                delivery = save_result_report(run_dir)
                print(f"[전달용 보고서] {delivery} · {delivery.stat().st_size / 1024**2:.2f} MiB", flush=True)
            return code
        started = time.time()
        if not dry and args.command in {"run", "screen", "mature", "design", "complex"}:
            from .utils.predictions import prediction_attempt
            execution_context.enter_context(prediction_attempt(run_dir, {
                "mode": cfg_get(cfg, "run.mode"),
                "cascade": bool(cfg_get(cfg, "screen.cascade.enabled", False)),
                "comparison": bool(cfg_get(cfg, "screen.comparison.enabled", False)),
            }))
        previous_execution = dict(state.data.get("execution", {}))
        previous_final = copy.deepcopy(state.get_phase("final"))
        if previous_execution and not dry:
            state.data["previous_execution"] = previous_execution
            if args.command == "report":
                # Keep the computation's state across repeated failed report
                # attempts. A report failure must not erase a cancellation.
                state.data.setdefault("report_source_execution", previous_execution)
            else:
                state.data.pop("report_source_execution", None)
        try:
            if not dry:
                state.data["execution"] = {"state": "running", "started": started, "command": args.command,
                                           "completed_phases": []}
                state.data.setdefault("attempts", []).append({"command": args.command, "started": started, "application_version": __version__, "config_sha256": __import__("hashlib").sha256(json.dumps(cfg,sort_keys=True,default=str).encode()).hexdigest(), "stages_used": []})
                state.data["current_phase"] = "preflight"
                state.save()
            if args.command in {"run", "complex", "design", "screen", "mature"} and not (_is_mock(cfg) or dry):
                from .diagnostics import doctor
                readiness = doctor(cfg)
                (run_dir / "preflight.json").write_text(json.dumps(readiness, ensure_ascii=False, indent=2))
                if not readiness["ok"]:
                    failed = [item["name"] for item in readiness["checks"] if item.get("required") and not item.get("ok")]
                    raise RuntimeError("실행 전 점검 실패: " + ", ".join(failed) + ". preflight.json과 설치 안내를 확인하세요.")
            functions = {"complex": cmd_complex, "run": cmd_run, "prepare": cmd_prepare, "design": cmd_design, "screen": cmd_screen,
                         "mature": cmd_mature, "score": cmd_score, "report": cmd_report}
            code = functions[args.command](args)
            if not dry:
                state = RunState(run_dir)
                _persist_prediction_stages(state, cfg)
                will_deliver = ("final" in state.data.get("phases", {}) and
                    args.command in {"run", "complex", "design", "screen", "mature", "score", "report"})
                if will_deliver:
                    final = dict(state.get_phase("final"))
                    final.update(delivery_status="pending")
                    final.pop("delivery_error", None)
                    # Publish execution completion and delivery-pending together;
                    # readers must never observe an intervening flushable state.
                    state.data["phases"]["final"] = final
                state.data["execution"] = {"state": "complete" if code == 0 else "failed", "started": started,
                    "finished": time.time(), "command": args.command, "exit_code": code}
                state.save()
                if will_deliver:
                    from .report_delivery import save_result_report
                    try:
                        delivery = save_result_report(run_dir)
                    except Exception as exc:
                        final.update(delivery_status="failed", delivery_error=f"{type(exc).__name__}: {exc}")
                        state.set_phase("final", final)
                        raise
                    final.update(delivery_status="complete", delivery=str(delivery))
                    state.set_phase("final", final)
                    print(f"[전달용 보고서] {delivery} · {delivery.stat().st_size / 1024**2:.2f} MiB", flush=True)
                if catalog and identity:
                    try:
                        from .platform.result_catalog import build_identity
                        current = build_identity(PROJECT_ROOT, cfg, os.environ.get("NANOCOFOLD_GPU", "0"))
                        if current["digest"] != identity["digest"]:
                            identity = {**identity, "reusable": False, "reasons": identity.get("reasons", []) + ["Runtime or inputs changed during execution"]}
                        catalog.register(run_dir.name, run_dir, identity, state="complete" if code == 0 else "failed")
                    except Exception as exc:
                        print(f"[catalog] 색인 실패 · 계산 상태 유지: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
            return code
        except BaseException as exc:
            if not dry:
                state = RunState(run_dir)
                _persist_prediction_stages(state, cfg)
                from .utils.shell import ExecutionCancelled, ExecutionBudgetExceeded
                status = ("cancelled" if isinstance(exc, (KeyboardInterrupt, ExecutionCancelled)) else
                          "budget_exhausted" if isinstance(exc, ExecutionBudgetExceeded) else "failed")
                attempt = {"state": status, "started": started, "finished": time.time(),
                    "command": args.command, "error": f"{type(exc).__name__}: {exc}"}
                source = state.data.get("report_source_execution", {})
                from .publication import tables_available
                if (args.command == "score" and previous_execution.get("state") == "complete"
                        and state.get_phase("final") == previous_final
                        and tables_available(run_dir, previous_final)):
                    # A rejected re-score leaves a completed publication usable.
                    # Once _finalize starts changing it, its checkpoint and hash
                    # guards remain authoritative; never relabel partial work.
                    state.data["execution"] = previous_execution
                    state.data["score_attempt"] = {**attempt, "state": "rejected"}
                elif args.command == "report" and source.get("state") in {"cancelled", "interrupted", "budget_exhausted", "running", "failed", "partial_failure"}:
                    state.data["execution"] = dict(source)
                    state.data["report_attempt"] = {**attempt, "state": "rejected"}
                else:
                    state.data["execution"] = attempt
                state.save()
            raise


def _is_mock(cfg: dict) -> bool:
    return bool(cfg_get(cfg, "run.mock", False))


def _persist_prediction_stages(state, cfg):
    from .utils.predictions import attempt_manifests, attempt_configuration
    records = attempt_manifests(state.run_dir)
    if records is None:
        return
    # Bind the source rows independently of the engine manifest. A changed
    # sequence can otherwise be published against the old prediction ID.
    sources = {"02_screen/predictions.csv": "02_screen/candidates.csv",
               "02b_mature_complex/predictions.csv": "02_mature/prefiltered_candidates.csv",
               "02b_tier2/predictions.csv": "02_design/design_candidates.csv"}
    for entry in list(records):
        source = sources.get(entry["path"])
        if source:
            path = state.run_dir / source
            if path.is_file() and not path.is_symlink():
                records.append({"path": source, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
    state.data["prediction_stages"] = {
        "schema_version": 1, "mode": cfg_get(cfg, "run.mode"),
        "cascade": bool(cfg_get(cfg, "screen.cascade.enabled", False)),
        "comparison": bool(cfg_get(cfg, "screen.comparison.enabled", False)),
        "manifests": records,
    }
    state.data["prediction_stages"].update(attempt_configuration(state.run_dir) or {})
    if state.data.get("attempts"):
        state.data["attempts"][-1]["stages_used"] = records
    state.save()


def _is_dry_run(cfg: dict) -> bool:
    return bool(cfg_get(cfg, "run.dry_run", False))


def _antibody_env_available(cfg: dict) -> bool:
    env = resolve_path(cfg, cfg_get(cfg, "mature.anarci.env"))
    return bool(env and (env / "bin" / "python").exists())


def _load(args) -> dict:
    import warnings
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", UserWarning)
        cfg = _load_unrecorded(args)
    args.config_warnings = list(dict.fromkeys(str(w.message) for w in caught))
    for message in args.config_warnings:
        print("[경고] " + message)
    return cfg


def _load_unrecorded(args) -> dict:
    overrides = list(args.set)
    if getattr(args, "mock", False):
        overrides.append("run.mock=true")
    if getattr(args, "dry_run", False):
        overrides.append("run.dry_run=true")
    mode = getattr(args, "mode", None)
    if not mode and getattr(args, "command", None) in {"complex", "design", "screen", "mature"}:
        mode = args.command
    if mode:
        # Validate the selected CLI mode together with mode-specific options.
        overrides.append(f"run.mode={mode}")
    directory = getattr(args, "run_dir", None)
    saved = resolve_path(None, directory) / "run_config.yaml" if directory else None
    historical = getattr(args, "command", None) == "report"
    if saved is not None and saved.is_file():
        from .config import _deep_merge, _validate
        cfg = load_config(saved, historical=historical)
        if args.config:
            partial = read_config_file(args.config) or {}
            cfg = _deep_merge(cfg, partial)
            if partial.get("target", {}).get("fasta") and not partial.get("target", {}).get("sequence"):
                cfg["target"]["sequence"] = ""
        apply_overrides(cfg, overrides)
        _validate(cfg, historical=historical)
    else:
        cfg = load_config(args.config, overrides, historical=historical)
    if getattr(args, "mode", None):
        cfg["run"]["mode"] = args.mode
    if getattr(args, "mock", False):
        cfg["run"]["mock"] = True
    if getattr(args, "dry_run", False):
        cfg["run"]["dry_run"] = True
    return cfg


def _open_run(cfg: dict, args, new: bool = True) -> tuple[Path, RunState]:
    import warnings
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", UserWarning)
        run_dir, state = _open_run_unrecorded(cfg, args, new)
    messages = list(dict.fromkeys([*getattr(args, "config_warnings", []), *(str(w.message) for w in caught)]))
    if messages and getattr(args, "command", None) != "report":
        state.add_warnings(messages)
    return run_dir, state


def _open_run_unrecorded(cfg: dict, args, new: bool = True) -> tuple[Path, RunState]:
    """run-dir 재개 시 저장된 run_config.yaml 을 기준으로 설정을 복원한다(F08)."""
    run_dir_arg = getattr(args, "run_dir", None)
    run_id = getattr(args, "run_id", None)
    if run_dir_arg:
        run_dir = Path(run_dir_arg)
        if not run_dir.is_absolute():
            run_dir = PROJECT_ROOT / run_dir
        run_dir = run_dir.resolve()
        saved = run_dir / "run_config.yaml"
        if saved.exists():
            from .config import _deep_merge, load_config as _load_saved

            effective = _load_saved(saved, historical=getattr(args, "command", None) == "report")
            if getattr(args, "config", None):
                # 부분 config는 "명시된 키만" 덮어쓴다(H10).
                partial = read_config_file(args.config) or {}
                effective = _deep_merge(effective, partial)
                partial_target = (partial or {}).get("target", {}) or {}
                if partial_target.get("fasta") and not partial_target.get("sequence"):
                    effective["target"]["sequence"] = ""  # 새 FASTA가 무시되지 않도록 교체(I07)
            apply_overrides(effective, list(getattr(args, "set", []) or []))
            from .config import _validate

            effective = _normalized_cli_config(effective, args)
            _validate(effective, historical=getattr(args, "command", None) == "report")  # 보고서에서는 과거 참조 대응을 변경하지 않는다.
            cfg.clear()
            cfg.update(effective)
        effective = _normalized_cli_config(cfg, args)
        cfg.clear()
        cfg.update(effective)
        state = RunState(run_dir)
    else:
        run_dir = resolve_run_dir(cfg, run_id=run_id)
        state = RunState(run_dir)
    had_config = (run_dir / "run_config.yaml").exists()
    origin = _fresh_computation_origin(run_dir, state, args, new, had_config)
    if new and not had_config:
        dump_resolved(cfg, run_dir / "run_config.yaml")
        state.data["run_id"] = run_dir.name
        state.data["mode"] = cfg["run"]["mode"]
        if origin:
            state.data["application_version"] = __version__
            state.data["application_version_source"] = origin
        state.save()
    elif origin:
        # A registered new platform job may have prepared its config before CLI
        # ownership began. Existing states, archives and explicit resumes never
        # qualify, so this does not relabel previously computed predictions.
        state.data.update(run_id=run_dir.name, mode=cfg["run"]["mode"], application_version=__version__,
                          application_version_source=origin)
        state.save()
    return run_dir, state


def _set_run_mode(cfg: dict, state: RunState, mode: str, dry_run: bool = False) -> None:
    cfg["run"]["mode"] = mode
    if dry_run:
        return
    dump_resolved(cfg, state.run_dir / "run_config.yaml")
    state.data["mode"] = mode
    state.save()


def _file_content_hash(value) -> str | None:
    import hashlib

    path = resolve_path(None, value) if isinstance(value, (str, Path)) else None
    if path is None or not path.exists() or not path.is_file():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


def _target_fingerprint(cfg: dict, run_dir: Path | None = None, mock: bool = False) -> str:
    import hashlib
    from . import provenance

    msa_files: dict[str, str] = {}
    if run_dir is not None:
        phase_dir = run_dir / "01_target"
        if phase_dir.exists():
            for path in sorted(phase_dir.rglob("*.a3m")):
                msa_files[str(path.relative_to(phase_dir))] = _file_content_hash(path)
    msa_cfg = cfg_get(cfg, "structure.msa", {}) or {}
    backend = str(msa_cfg.get("backend", "empty"))
    configured_msa = None
    if backend != "empty":
        try:
            sequence = target_prep.resolve_target_sequence(cfg)
        except (OSError, ValueError):
            sequence = ""
        if sequence:
            cache_dir = Path(msa_cfg.get("cache_dir") or "data/msa_cache")
            if not cache_dir.is_absolute():
                cache_dir = PROJECT_ROOT / cache_dir
            configured_msa = cache_dir / f"{msa_utils.sequence_hash(sequence)}.a3m"
    payload = json.dumps({
        "mock": bool(mock),
        "runtime": provenance.runtime_identity(cfg, str(cfg_get(cfg,"structure.provider","chai1"))) if not mock and not _is_dry_run(cfg) else None,
        "msa_files": msa_files,
        "configured_msa_path": str(configured_msa) if configured_msa else None,
        "configured_msa_exists": bool(
            configured_msa and configured_msa.is_file() and configured_msa.stat().st_size > 0
        ),
        "configured_msa_hash": _file_content_hash(configured_msa),
        "sequence": cfg_get(cfg, "target.sequence"),
        "target_name": cfg_get(cfg, "target.name"),
        "fasta": cfg_get(cfg, "target.fasta"),
        "fasta_hash": _file_content_hash(cfg_get(cfg, "target.fasta")),
        "pdb": str(cfg_get(cfg, "target.pdb")),
        "pdb_hash": _file_content_hash(cfg_get(cfg, "target.pdb")),
        "chain": cfg_get(cfg, "target.chain"),
        "hotspots": cfg_get(cfg, "target.hotspots"),
        "hotspot_set": cfg_get(cfg, "target.hotspot_set"),
        "hotspot_auto": cfg_get(cfg, "hotspots.auto"),
        "provider": cfg_get(cfg, "structure.provider"),
        "msa": cfg_get(cfg, "structure.msa"),
        "boltz2": cfg_get(cfg, "structure.boltz2"),
        "chai1": cfg_get(cfg, "structure.chai1"),
        "seed": cfg_get(cfg, "run.seed"),
        "aux_chains": cfg_get(cfg, "target.aux_chains"),
        "truncate": cfg_get(cfg, "truncate"),
    }, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode()).hexdigest()[:16]


def _target_artifact_hashes(run_dir: Path) -> dict[str, str]:
    phase_dir = run_dir / "01_target"
    names = (
        "target_raw.pdb", "target_raw.cif", "target_prepared.pdb", "target_qc.json",
        "hotspot_table.csv", "hotspot_sets.csv", "target_sequence.fasta", "target_msa.a3m",
    )
    return {
        name: _file_content_hash(phase_dir / name)
        for name in names
        if (phase_dir / name).is_file()
    }


def _resolved_target_cache(run_dir: Path, cached: dict) -> dict:
    resolved = dict(cached)
    for key in ("raw_structure", "structure", "target_msa"):
        value = resolved.get(key)
        if key == "target_msa" and value in (None, "", "empty"):
            continue
        path = resolve_run_artifact(run_dir, value)
        if path is not None:
            resolved[key] = str(path)
    return resolved


def _positive_index(value) -> int:
    """Accept exact one-based indices, including integers stored as '1.0'."""
    if isinstance(value, (int, np.integer)) and not isinstance(value, (bool, np.bool_, np.timedelta64)):
        if 0 < value <= sys.maxsize:
            return int(value)
    elif isinstance(value, (float, np.floating)):
        if 0 < value < 2**53 and value.is_integer():
            return int(value)
    elif isinstance(value, str) and value.isascii() and "_" not in value:
        try:
            number = Decimal(value)
        except InvalidOperation:
            pass
        else:
            if number.is_finite() and 0 < number <= sys.maxsize and number == number.to_integral_value():
                return int(number)
    raise ValueError("서열 위치와 길이는 양의 정수여야 합니다.")


def _position_list(raw):
    if not isinstance(raw, (tuple, list)):
        raise ValueError("서열 위치 목록 형식이 잘못되었습니다.")
    return [_positive_index(value) for value in raw]


def _matching_target_records(cached, qc, frame, positions):
    """A hash protects the file, not the independent state used at resume."""
    if "chain_id" in qc and qc["chain_id"] != cached.get("chain_id", "A"):
        return False
    if "hotspot_seq_positions" in qc and _position_list(qc["hotspot_seq_positions"]) != positions:
        return False
    labels = qc.get("hotspots")
    if labels is not None:
        if not isinstance(labels, list) or len(labels) != len(positions):
            return False
        for field in ("hotspot_labels", "hotspot_pdb_labels"):
            if cached.get(field) is not None and cached[field] != labels:
                return False
    if "hotspot_seq_labels" in cached:
        expected = [f"{cached.get('chain_id', 'A')}:{value}" for value in positions]
        if cached["hotspot_seq_labels"] != expected:
            return False
    group = qc.get("hotspot_set_id")
    if group is None:
        # Older receipts do not distinguish sets. Retain the membership test.
        stored = {_positive_index(x) for x in frame["seq_position"].dropna()}
        return set(positions).issubset(stored) and (bool(positions) or frame.empty)
    if not {"set_id", "residue"}.issubset(frame):
        return False
    if "hotspot_sets" in cached:
        sets = cached["hotspot_sets"]
        if not isinstance(sets, list) or not sets or not isinstance(sets[0], dict):
            return False
        chosen = sets[0]
        if (chosen.get("set_id") != group
                or (labels is not None and chosen.get("residues") != labels)
                or (chosen.get("residues_seq") and _position_list(chosen["residues_seq"]) != positions)):
            return False
    if not positions:
        return frame.empty
    rows = frame.loc[frame["set_id"] == str(group)]
    return (_position_list(rows["seq_position"].tolist()) == positions
            and (labels is None or rows["residue"].tolist() == labels))


def _target_cache_valid(
    run_dir: Path, cached: dict, *, no_hotspots: bool = False, cfg: dict | None = None,
) -> bool:
    phase_dir = run_dir / "01_target"
    expected_hashes = cached.get("artifact_hashes")
    if not isinstance(expected_hashes, dict) or not expected_hashes:
        return False
    if _target_artifact_hashes(run_dir) != expected_hashes:
        return False
    try:
        qc = json.loads((phase_dir / "target_qc.json").read_text(encoding="utf-8"))
        if (not isinstance(qc, dict)
                or _positive_index(qc.get("sequence_length")) != len(str(cached.get("sequence", "")))):
            return False
        fasta_path = phase_dir / "target_sequence.fasta"
        if not fasta_path.is_file():
            return False
        fasta_records = seq_utils.read_fasta(fasta_path)
        if (
            not fasta_records
            or seq_utils.clean_sequence(next(iter(fasta_records.values())))
            != str(cached.get("sequence", ""))
        ):
            return False
        positions = _position_list(cached.get("hotspot_seq_positions", []))
        if (not positions and not no_hotspots) or (positions and no_hotspots) or any(
            position < 1 or position > len(str(cached.get("sequence", "")))
            for position in positions
        ):
            return False
        hotspot_path = phase_dir / "hotspot_sets.csv"
        if not hotspot_path.is_file():
            return False
        hotspot_frame = read_candidates(hotspot_path, "set_id", "residue", "seq_position")
        if "seq_position" not in hotspot_frame.columns:
            return False
        if no_hotspots and (cached.get("hotspot_labels") or cached.get("hotspot_seq_labels")):
            return False
        if not _matching_target_records(cached, qc, hotspot_frame, positions):
            return False
        msa_path = cached.get("target_msa")
        if msa_path not in (None, "", "empty"):
            resolved_msa = resolve_run_artifact(run_dir, msa_path)
            if resolved_msa is None or not resolved_msa.is_file():
                return False
            msa_utils.validate_target_a3m(resolved_msa, str(cached.get("sequence", "")))
        if (
            cfg is not None
            and not cfg_get(cfg, "target.pdb")
            and cfg_get(cfg, "structure.provider") in {"boltz2", "boltz", "chai1"}
        ):
            raw_path = resolve_run_artifact(run_dir, cached.get("raw_structure"))
            if raw_path is None or not raw_path.is_file() or raw_path.name not in expected_hashes:
                return False
            records = {"A": target_prep.resolve_target_sequence(cfg)}
            records.update({
                chr(ord("B") + index): entry["sequence"]
                for index, entry in enumerate(target_prep._parse_aux_chains(cfg))
            })
            target_prep.validate_generated_target_identity(raw_path, records)
        structure_path = resolve_run_artifact(run_dir, cached.get("structure"))
        if structure_path is None:
            return cached.get("structure") is None
        if not structure_path.is_file():
            return False
        structure = target_prep.pdb_io.load_structure(structure_path)
        chain_id = str(cached.get("chain_id", "A"))
        chain = target_prep.pdb_io.get_chain(structure, chain_id)
        return bool(list(target_prep.pdb_io.iter_residues(chain)))
    except (OSError, ValueError, TypeError, json.JSONDecodeError, KeyError):
        return False


def _target_phase(cfg: dict, run_dir: Path, state: RunState, mock: bool, dry_run: bool) -> dict:
    for warning in scorer.iptm_availability_warnings(cfg):
        print("[안내] " + warning, file=sys.stderr)
        if not dry_run:
            state.add_warnings(warning)
    if not dry_run: state.begin_phase("target")
    cached = state.get_phase("target")
    fingerprint = _target_fingerprint(cfg, run_dir, mock)
    if cached and cfg_get(cfg, "run.resume", True) and not mock:
        same_inputs = cached.get("fingerprint") == fingerprint
        if not same_inputs:
            if not dry_run:
                state.add_warnings(
                    "타깃 설정/서열/결합 부위가 이전 실행과 달라 target 캐시와 모델 출력을 무효화하고 다시 계산합니다."
                )
                phase_dir = run_dir / "01_target"
                provenance.archive_existing(
                    [phase_dir / "boltz_out", phase_dir / "chai_out"], phase_dir,
                )
        else:
            resolved = _resolved_target_cache(run_dir, cached)
            hotspot_spec = cfg_get(cfg, "target.hotspots", "auto")
            no_hotspots = isinstance(hotspot_spec, list) and not hotspot_spec
            if _target_cache_valid(run_dir, resolved, no_hotspots=no_hotspots, cfg=cfg):
                if not dry_run:
                    state.set_phase("target", resolved)
                return resolved
    info = target_prep.prepare_target(cfg, run_dir, mock=mock, dry_run=dry_run)
    if dry_run:
        return {
            "sequence": info["sequence"],
            "chain_id": info["chain_id"],
            "raw_structure": str(info["raw_structure"]) if info.get("raw_structure") else None,
            "structure": str(info["structure"]) if info.get("structure") else None,
            "target_msa": info.get("target_msa", "empty"),
            "aux_chains": info.get("aux_chains", []),
            "hotspot_labels": info["hotspot_labels"],
            "hotspot_pdb_labels": info.get("hotspot_pdb_labels"),
            "hotspot_seq_positions": info.get("hotspot_seq_positions", []),
            "hotspot_seq_labels": info.get("hotspot_seq_labels", []),
            "hotspot_sets": info["hotspot_sets"],
            "qc": info["qc"],
        }
    state.add_warnings(info.get("warnings", []))
    fingerprint = _target_fingerprint(cfg, run_dir, mock)
    state.set_phase("target", {
        "sequence": info["sequence"],
        "chain_id": info["chain_id"],
        "raw_structure": str(info["raw_structure"]) if info.get("raw_structure") else None,
        "structure": str(info["structure"]) if info.get("structure") else None,
        "target_msa": info.get("target_msa", "empty"),
        "aux_chains": info.get("aux_chains", []),
        "hotspot_labels": info["hotspot_labels"],
        "hotspot_pdb_labels": info.get("hotspot_pdb_labels"),
        "hotspot_seq_positions": info.get("hotspot_seq_positions", []),
        "hotspot_seq_labels": info.get("hotspot_seq_labels", []),
        "hotspot_sets": info["hotspot_sets"],
        "qc": info["qc"],
        "fingerprint": fingerprint,
        "artifact_hashes": _target_artifact_hashes(run_dir),
    })
    return state.get_phase("target")


def _select_boltz_candidates(
    cfg: dict,
    candidates: pd.DataFrame,
    predictions: pd.DataFrame,
    target: dict,
    id_column: str,
    n: int,
) -> pd.DataFrame:
    """1차 엔진 예측을 스코어링해 상위 n종을 고른다 (FASTA 입력 순서 사용 금지)."""
    if n <= 0 or predictions.empty:
        selected = candidates.iloc[0:0].copy()
        selected.attrs["boltz2_selection_policy"] = {"sort": [], "all_iptm_unassessed": True,
            "selected_ids": [], "unavailable_reason": "no_prediction_records" if predictions.empty else "selection_disabled"}
        return selected
    prelim = _score_candidates(cfg, prediction_outcomes(predictions), target, id_column=id_column)
    check_response_ids(predictions, prelim, id_column)
    prelim = prelim.copy()
    iptm = rank_select._numeric_metric(prelim.get("iptm", pd.Series(index=prelim.index, dtype=float)))
    prelim["_selection_iptm"] = iptm.where(np.isfinite(iptm))
    fallback = prelim["_selection_iptm"].isna().all()
    if fallback:
        warnings.warn("Boltz-2 재평가 대상의 ipTM이 모두 미평가입니다. 점수 우선순위를 주장하지 않고 후보 ID 순서로 선택합니다.", UserWarning, stacklevel=2)
        ranked = sorted(set(predictions[id_column]), key=str)
        sort_policy = [id_column + " ascending; unassessed fallback"]
    else:
        sort_cols = ["_selection_iptm"]
        if "ipsae" in prelim.columns:
            ipsae = rank_select._numeric_metric(prelim["ipsae"])
            prelim["_selection_ipsae"] = ipsae.where(np.isfinite(ipsae))
            if prelim["_selection_ipsae"].notna().any():
                sort_cols.append("_selection_ipsae")
        prelim["_selection_id"] = prelim[id_column].astype(str)
        ranked = prelim.sort_values(sort_cols + ["_selection_id"], ascending=[False] * len(sort_cols) + [True], kind="stable", na_position="last")[id_column].drop_duplicates().tolist()
        sort_policy = [column.removeprefix("_selection_") + " descending" for column in sort_cols] + [id_column + " ascending"]
    ranked = ranked[:n]
    selected = candidates[candidates[id_column].isin(ranked)].copy()
    selected = selected.sort_values(id_column, key=lambda column: column.map({identifier: position for position, identifier in enumerate(ranked)}), kind="stable")
    selected.attrs["boltz2_selection_policy"] = {"sort": sort_policy, "all_iptm_unassessed": bool(fallback), "selected_ids": selected[id_column].tolist()}
    return selected


_OBSERVATION_FIELDS = ("pred_dir", "engine", "target_chain", "binder_chain", "model_index",
                       "prediction_error", "prediction_status")


def _predictions_columns(frame: pd.DataFrame, id_column: str) -> pd.DataFrame:
    if id_column not in frame.columns:
        frame = frame.copy()
        frame[id_column] = pd.Series(dtype="object")
    frame = prediction_outcomes(frame)
    keep = [id_column] + [c for c in _OBSERVATION_FIELDS if c in frame.columns]
    recorded = frame[keep].copy()
    recorded["predictor_engine"] = rank_select.prediction_engine_labels(frame)
    return recorded


def _link_predictions(request, predictions, key):
    check_response_ids(request, predictions, key)
    clean = _preserve_input_predictor_engine(request).drop(columns=list(_OBSERVATION_FIELDS), errors="ignore")
    return clean.merge(_predictions_columns(predictions, key), on=key, how="left", validate="one_to_one")


def _replace_predictions(initial, subset, replacements, key):
    check_response_ids(subset, replacements, key)
    # A path, its model number, chain pair and status are one observation.
    kept = initial.loc[~initial[key].isin(subset[key])]
    return pd.concat([kept, replacements], ignore_index=True)


def _preserve_input_predictor_engine(frame: pd.DataFrame) -> pd.DataFrame:
    """A candidate's prior model provenance cannot label its new prediction."""
    if "predictor_engine" not in frame:
        return frame.copy()
    previous = "input_predictor_engine"
    while previous in frame:
        previous = "previous_" + previous
    return frame.rename(columns={"predictor_engine": previous}).copy()


def _score_candidates(cfg: dict, pred_frame: pd.DataFrame, target: dict, id_column: str = "design_id") -> pd.DataFrame:
    rows: list[dict] = []
    for candidate_number, (_, row) in enumerate(pred_frame.iterrows(), start=1):
        candidate_id = str(row[id_column])
        with activity(f"후보 {candidate_number}/{len(pred_frame)} 점수 계산 중 · {candidate_id}"):
            failure = prediction_failure(row)
            if failure is not None:
                rows.append({id_column: candidate_id, "error": failure})
                continue
            target_chain = str(row.get("target_chain", "A"))
            binder_chain = str(row.get("binder_chain", "B"))
            pred_dir = _pick_pred_dir(row)
            if pred_dir is None:
                rows.append({id_column: candidate_id, "error": "예측 경로를 찾을 수 없습니다(존재하지 않는 pred_dir)"})
                continue
            try:
                if pred_dir.is_dir() or pred_dir.is_file():
                    raw_model_index = row.get("model_index")
                    model_index = None
                    if raw_model_index is not None and not pd.isna(raw_model_index):
                        model_index = model_number(raw_model_index)
                    pred = scorer.find_prediction_files(pred_dir, model_index=model_index)
                else:
                    matches = sorted(pred_dir.parent.glob(f"{candidate_id}*.pdb")) if pred_dir.parent.exists() else []
                    if not matches:
                        raise FileNotFoundError(pred_dir)
                    pred = scorer.find_prediction_files(matches[0])
                hotspot_labels = _prediction_hotspot_labels(pred.cif, target_chain, target)
                _validate_candidate_prediction_sequences(pred.cif, target_chain, binder_chain, row, target)
                metrics = scorer.score_complex(
                    pred.cif, target_chain, binder_chain, hotspot_labels, cfg, pred=pred, label=candidate_id
                )
                metrics[id_column] = candidate_id
                rows.append(metrics)
            except (shell.ExecutionCancelled, TimeoutError, subprocess.TimeoutExpired):
                raise
            except Exception as exc:  # noqa: BLE001
                rows.append({id_column: candidate_id, "error": screen.prediction_failure_reason(pred_dir) or str(exc)})
    frame = pd.DataFrame(rows)
    if id_column not in frame.columns:
        frame[id_column] = pd.Series(dtype="object")
    if "label" in frame.columns:
        frame = frame.drop(columns=["label"])
    return frame


def _prediction_hotspot_labels(prediction_path: Path, target_chain: str, target: dict) -> list[str]:
    positions = _target_hotspot_seq_positions(target)
    declared_sequence = seq_utils.clean_sequence(str(target.get("sequence") or ""))
    if not declared_sequence:
        legacy_labels = list(target.get("hotspot_seq_labels") or target.get("hotspot_labels") or [])
        if not positions and not target.get("hotspot_pdb_labels"):
            return legacy_labels
        if legacy_labels and all(str(label).split(":", 1)[0] == target_chain for label in legacy_labels if ":" in str(label)):
            return legacy_labels
        raise ValueError(
            "결합 부위 서열 위치를 예측 구조 라벨로 매핑하려면 target.sequence 가 필요합니다."
        )
    structure = pdb_io.load_structure(prediction_path)
    chain = pdb_io.get_chain(structure, target_chain)
    predicted_residues = list(pdb_io.iter_residues(chain))
    predicted_sequence = pdb_io.chain_sequence(chain)
    if predicted_sequence != declared_sequence and not target.get("structure"):
        raise ValueError(
            "예측 타깃 체인 "
            f"{target_chain} 서열이 target.sequence 와 정확히 일치하지 않아 hotspot_seq_labels 를 매핑할 수 없습니다 "
            f"(target.sequence 길이={len(declared_sequence)}, 예측 길이={len(predicted_sequence)}, "
            f"{_sequence_mismatch_hint(declared_sequence, predicted_sequence)}). "
            "동일한 타깃 서열/체인으로 생성한 예측인지 확인하세요. "
            "절단 타깃은 원래 잔기 ID를 보존한 target.structure 준비 구조가 필요합니다."
        )
    if not positions and not target.get("hotspot_pdb_labels"):
        if predicted_sequence != declared_sequence:
            # Design outputs can contain the resolved prepared primary chain,
            # including coordinate gaps/truncation. Never infer it by alignment
            # or concatenate partner chains to match the full sequence.
            prepared_path = target.get("structure")
            if not prepared_path or not Path(prepared_path).is_file():
                raise ValueError(f"target.structure 준비 구조를 찾을 수 없습니다: {prepared_path}")
            chain_id = target.get("chain_id")
            if not chain_id:
                raise ValueError("준비 구조 서열 검증에는 target.chain_id 가 필요합니다.")
            prepared = pdb_io.load_structure(prepared_path)
            prepared_sequence = pdb_io.chain_sequence(pdb_io.get_chain(prepared, str(chain_id)))
            if predicted_sequence != prepared_sequence:
                raise ValueError(
                    f"예측 타깃 체인 {target_chain} 서열이 target.sequence 또는 준비 구조 체인 {chain_id} "
                    f"서열과 정확히 일치하지 않습니다 ({_sequence_mismatch_hint(prepared_sequence, predicted_sequence)})."
                )
        return list(target.get("hotspot_labels") or target.get("hotspot_seq_labels") or [])
    if predicted_sequence != declared_sequence or not positions:
        positions = _prepared_hotspot_positions(target, declared_sequence, predicted_sequence, positions)
    labels = [pdb_io.residue_label(residue, target_chain) for residue in predicted_residues]
    mapped: list[str] = []
    for position in positions:
        if not 1 <= position <= len(labels):
            raise ValueError(
                f"결합 부위 서열 위치 {position} 이 예측 타깃 체인 {target_chain} 범위(1-{len(labels)})를 벗어났습니다."
            )
        mapped.append(labels[position - 1])
    return mapped


def _validate_candidate_prediction_sequences(
    prediction_path: Path, target_chain: str, binder_chain: str, row: pd.Series, target: dict
) -> None:
    """Bind scoring to the declared candidate and partner sequences, not just their lengths."""
    from collections import Counter

    if target_chain == binder_chain:
        raise ValueError("예측 타깃 체인과 바인더 체인은 서로 달라야 합니다.")
    structure = pdb_io.load_structure(prediction_path)
    # Adapters emit A (target), auxiliary chains, then the binder. A
    # rescored manifest can bypass their cache validation entirely.
    engine = str(row.get("engine", row.get("predictor_engine", "")))
    if engine in {"boltz2", "chai1", "colabfold", "opendde"} and target_chain == "A":
        observed = [chain.id for chain in next(structure.get_models()) if any(pdb_io.iter_residues(chain))]
        canonical = [chr(65+i) for i in range(len(observed))]
        if set(observed) == set(canonical) and observed != canonical:
            raise ValueError("예측 체인 순서와 입력 대응이 다릅니다.")
    binder_sequence = pdb_io.chain_sequence(pdb_io.get_chain(structure, binder_chain))
    # Preliminary engine-only frames have no candidate sequence column. Their
    # exact inputs are validated by the predictor wrapper; final candidate rows
    # carry the sequence and must be checked again before producing scores.
    if "sequence" in row:
        value = row["sequence"]
        if not isinstance(value, str) or not value.strip():
            raise ValueError("후보 sequence 가 없어서 예측 바인더 서열을 검증할 수 없습니다.")
        expected = seq_utils.clean_sequence(value)
        if not expected or binder_sequence != expected:
            raise ValueError(
                f"예측 바인더 체인 {binder_chain} 서열이 후보 sequence 와 정확히 일치하지 않습니다 "
                f"(후보 길이={len(expected)}, 예측 길이={len(binder_sequence)}, "
                f"{_sequence_mismatch_hint(expected, binder_sequence)})."
            )
    expected_partners = Counter(
        seq_utils.clean_sequence(str(entry.get("sequence") or ""))
        for entry in (target.get("aux_chains") or [])
    )
    observed_partners = Counter(
        sequence for chain in next(structure.get_models())
        if chain.id not in {target_chain, binder_chain}
        and (sequence := pdb_io.chain_sequence(chain))
    )
    if observed_partners != expected_partners:
        raise ValueError("예측 보조 체인 서열/개수가 준비된 target.aux_chains 와 정확히 일치하지 않습니다.")


def _prepared_hotspot_positions(
    target: dict, declared_sequence: str, predicted_sequence: str, original_positions: list[int]
) -> list[int]:
    """Map explicit native hotspot IDs through an exactly matching single prepared chain."""
    prepared_path = target.get("structure")
    if not prepared_path or not Path(prepared_path).is_file():
        raise ValueError(
            f"target.structure 준비 구조를 찾을 수 없습니다: {prepared_path}. "
            "이 예측에 사용한 원래 잔기 ID가 보존된 준비 구조를 지정하세요."
        )
    chain_id = target.get("chain_id")
    if not chain_id:
        raise ValueError("준비 구조 매핑에는 원래 체인 ID인 target.chain_id 가 필요합니다.")
    prepared = pdb_io.load_structure(prepared_path)
    protein_chains = [
        chain for chain in next(prepared.get_models()) if any(pdb_io.iter_residues(chain))
    ]
    if len(protein_chains) != 1:
        raise ValueError(
            "준비 구조 매핑은 단백질 체인 1개만 지원합니다 "
            f"(발견: {[chain.id for chain in protein_chains]}). "
            "여러 체인을 합친 예측 타깃은 매핑할 수 없습니다. 단일 타깃 체인으로 준비하고 다시 예측하세요."
        )
    chain = protein_chains[0]
    if chain.id != chain_id:
        raise ValueError(
            f"target.chain_id='{chain_id}' 가 준비 구조의 단백질 체인 '{chain.id}' 와 다릅니다. "
            "변환된 체인 이름을 추측하지 않습니다. 원래 체인/잔기 ID를 보존한 준비 구조를 지정하세요."
        )
    prepared_sequence = pdb_io.chain_sequence(chain)
    if predicted_sequence != prepared_sequence:
        raise ValueError(
            f"예측 타깃 서열이 준비 구조 체인 {chain_id} 서열과 정확히 일치하지 않습니다 "
            f"(준비 길이={len(prepared_sequence)}, 예측 길이={len(predicted_sequence)}, "
            f"{_sequence_mismatch_hint(prepared_sequence, predicted_sequence)}). "
            "target.structure 가 이 예측에 사용한 준비 구조인지 확인하세요."
        )
    native_labels = list(target.get("hotspot_pdb_labels") or [])
    if not native_labels:
        raise ValueError("준비 구조 매핑에는 원래 잔기 ID인 target.hotspot_pdb_labels 가 필요합니다.")
    if original_positions and len(original_positions) != len(native_labels):
        raise ValueError(
            "target.hotspot_pdb_labels 와 hotspot_seq_positions 개수가 다릅니다. "
            "동일한 순서로 대응하는 원래 결합 부위 정보를 확인하세요."
        )
    native_indices = {
        pdb_io.residue_label(residue, chain_id): index
        for index, residue in enumerate(pdb_io.iter_residues(chain))
    }
    mapped_positions: list[int] = []
    for index, label in enumerate(native_labels):
        if label not in native_indices:
            raise ValueError(
                f"원래 결합 부위 {label} 이 준비 구조 체인 {chain_id} 에 없습니다. "
                "target.hotspot_pdb_labels 와 준비 구조의 체인/잔기 ID를 확인하세요."
            )
        prepared_index = native_indices[label]
        if original_positions:
            position = original_positions[index]
            if not 1 <= position <= len(declared_sequence):
                raise ValueError(
                    f"hotspot_seq_positions 의 {position} 이 target.sequence 범위(1-{len(declared_sequence)})를 "
                    "벗어났습니다. 원래 결합 부위 서열 위치를 확인하세요."
                )
            if prepared_sequence[prepared_index] != declared_sequence[position - 1]:
                raise ValueError(
                    f"원래 결합 부위 {label} 의 아미노산 {prepared_sequence[prepared_index]} 이 "
                    f"target.sequence 위치 {position} 의 {declared_sequence[position - 1]} 와 다릅니다. "
                    "원래 서열 위치와 준비 구조의 잔기 변형 여부를 확인하세요."
                )
        mapped_positions.append(prepared_index + 1)
    return mapped_positions


def _target_hotspot_seq_positions(target: dict) -> list[int]:
    raw_positions = target.get("hotspot_seq_positions")
    positions = _position_list(raw_positions) if raw_positions is not None else []
    if positions:
        return positions
    for label in target.get("hotspot_seq_labels") or []:
        text = str(label)
        try:
            positions.append(_positive_index(text.split(":", 1)[1] if ":" in text else text))
        except (TypeError, ValueError, IndexError) as exc:
            raise ValueError(f"결합 부위 서열 라벨을 해석할 수 없습니다: {label}") from exc
    return positions


def _sequence_mismatch_hint(expected: str, observed: str) -> str:
    for index, (left, right) in enumerate(zip(expected, observed), start=1):
        if left != right:
            return f"첫 불일치={index}:{left}->{right}"
    if len(expected) != len(observed):
        return f"공통 접두사 {min(len(expected), len(observed))} aa 뒤 길이 불일치"
    return "서열 불일치"


def _pick_pred_dir(row: pd.Series) -> Path | None:
    """예측 디렉터리/파일 경로를 반환한다. 존재하지 않으면 None (cwd 대체 금지, G07)."""
    for key in ("pred_dir", "pred_dir_y", "pred_dir_x", "pred_dir_boltz"):
        value = row.get(key)
        if value is None or (isinstance(value, float) and pd.isna(value)) or str(value) in ("", "None", "nan"):
            continue
        path = Path(str(value))
        if path.exists():
            return path
    return None


def _esm_zscores(series: pd.Series) -> pd.Series:
    """Normalize measured sequence priors without inventing missing scores."""
    values = rank_select._numeric_metric(series)
    positions = np.flatnonzero(np.isfinite(values).fillna(False).to_numpy(dtype=bool))
    result = np.full(len(values), np.nan)
    # Unlike the composite score, ESM moments exclude unmeasured rows.
    # Use positional scatter: two samples may share a DataFrame label.
    if len(positions):
        result[positions] = rank_select._zscore(values.iloc[positions]).to_numpy()
    return pd.Series(result, index=series.index)


def _attach_measurements(source, measured, key, *, structure=False):
    """Make this stage authoritative without letting suffixes choose a value."""
    if not source.columns.is_unique or not measured.columns.is_unique:
        raise ValueError("점수 병합 전에 중복된 열 이름을 확인하세요.")
    current = measured.copy()
    if structure:
        # The input's library origin and human-facing label describe the
        # candidate. The scorer's namesakes describe its prediction. Keep
        # both roles even when the response arrives in a different order.
        provenance = {name: f"{name}_score" for name in ("source", "label")
                      if name != key and name in source and name in current}
        if (set(source) | set(current)).intersection(provenance.values()):
            raise ValueError("점수 열 이름이 기존 입력 열과 충돌합니다.")
        current = current.rename(columns=provenance)
        # A whole batch can fail before the scorer creates these columns.
        # No inherited path, decision or current score is valid in that case.
        for field in ("cif_path", "iptm", "ipsae", "n_clashes", "hotspot_contact_frac",
                      "pass_clash", "pass_iptm", "pass_ipsae", "pass_plddt", "pass_hotspot",
                      "gray_ipsae", "pass_ipsae_strict", "pass_ipsae_strict_status",
                      "pass_ipsae_strict_role", *sorted(rank_select._INTERFACE_RANK_METRICS)):
            if field in source and field not in current:
                current[field] = None
    overlap = [name for name in source if name != key and name in current]
    renamed = {name: f"input_{name}" for name in overlap}
    occupied = set(source) | set(current)
    if occupied.intersection(renamed.values()):
        raise ValueError("이전 측정값을 보존할 열 이름이 이미 사용 중입니다.")
    # Retain previously published *_score aliases, but only create them
    # for real overlaps. An input field ending in _score is not evidence.
    aliases = {name: f"{name}_score" for name in overlap if structure and name in measured}
    if (occupied | set(renamed.values())).intersection(aliases.values()):
        raise ValueError("점수 열 이름이 기존 입력 열과 충돌합니다.")
    joined = source.rename(columns=renamed).merge(current, on=key, how="left", validate="one_to_one")
    for name, alias in aliases.items():
        joined[alias] = joined[name]
    return joined


def _finalize(
    cfg: dict,
    run_dir: Path,
    state: RunState,
    candidates: pd.DataFrame,
    target: dict,
    cdr_ranges: dict | None = None,
    id_column: str = "design_id",
    sequence_column: str = "sequence",
    *, publish_report: bool = True,
) -> dict:
    """스코어링 결과 병합 → 개발가능성 → 랭킹/선별 → 합성시트 → 리포트."""
    _persist_prediction_stages(state, cfg)
    score_dir = run_dir / "03_score"
    score_dir.mkdir(parents=True, exist_ok=True)
    final_dir = run_dir / "05_final"
    final_dir.mkdir(parents=True, exist_ok=True)

    check_keys(candidates, id_column)
    previous = state.get_phase("final")
    previous_publication = {key: value for key, value in previous.items() if key != "previous_publication"}
    state.set_phase("final", {**previous, "previous_publication": previous_publication,
        "tables_committed": False, "exports_status": "not_started", "report_status": "blocked",
        "delivery_status": "blocked", "report": None, "synthesis": None, "handoff_gate": None})
    metrics = _score_candidates(cfg, candidates, target, id_column)
    check_keys(metrics, id_column)
    if set(metrics[id_column]) != set(candidates[id_column]):
        raise ValueError("후보 목록과 점수 표의 ID가 일치하지 않습니다.")
    state.add_warnings(scorer.iptm_missing_warnings(metrics.to_dict("records")))
    merged = _attach_measurements(candidates, metrics, id_column, structure=True)
    score_errors = merged.get("error", pd.Series(None, index=merged.index, dtype="object")).notna()
    prediction_failed = merged.get("prediction_status", pd.Series("complete", index=merged.index)).eq("failed")
    merged["final_evaluated"] = (
        merged[id_column].isin(metrics[id_column]) & ~score_errors & ~prediction_failed
    )
    if "error" in merged.columns:
        errors = merged[merged["error"].notna()][id_column].tolist()
        if errors:
            state.add_warnings([f"스코어링 실패 {len(errors)}종 (예: {errors[:3]})"])

    esm_frame = _run_sequence_scores(cfg, run_dir, merged, state, sequence_column)
    check_keys(esm_frame, id_column)
    if set(esm_frame[id_column]) != set(merged[id_column]):
        raise ValueError("후보 목록과 서열 점수 표의 ID가 일치하지 않습니다.")
    # Empty scorer output may infer a float key. Normalize only after
    # validation so missing IDs can never turn into the literal string "nan".
    merged[id_column] = merged[id_column].astype(str)
    esm_frame = esm_frame.astype({id_column: str})
    merged = _attach_measurements(merged, esm_frame, id_column)
    if "esm_llr" in merged.columns and merged["esm_llr"].notna().any():
        merged["esm_score"] = rank_select._numeric_metric(merged["esm_llr"]).replace([np.inf, -np.inf], np.nan)
    elif "esm_mean_logprob" in merged.columns and merged["esm_mean_logprob"].notna().any():
        merged["esm_score"] = _esm_zscores(merged["esm_mean_logprob"])
    else:
        merged["esm_score"] = float("nan")

    cdr_by_id = None
    cdr_source = str(cfg_get(cfg, "mature.cdr.source", "auto")).lower()
    if not cdr_ranges and cdr_source == "config":
        configured_ranges = cfg_get(cfg, "mature.cdr.regions", {})
        # Missing annotation remains unassessed; malformed provided coordinates
        # are never truncated or accepted. A genuinely empty post-filter pool
        # has no sequence length against which to assess valid coordinates.
        longest_sequence = None if merged.empty else max(len(str(value)) for value in merged[sequence_column])
        missing_annotation = configured_ranges is None or isinstance(configured_ranges, dict) and not configured_ranges
        cdr_ranges = {} if missing_annotation else mature.validate_cdr_ranges(configured_ranges, longest_sequence)
        if not cdr_ranges:
            state.add_warnings("mature.cdr.source=config 이지만 유효한 CDR 범위가 없어 CDR 개발가능성을 미평가합니다.")
        else:
            # 설정 범위는 서열 하나를 기준으로 검토한 값이다. 길이가 다른 후보(라이브러리 스크리닝)에서는
            # 범위가 서열을 벗어나 조용히 '미평가'가 되고 기본 선별에서 빠진다. 어떤 후보가 왜 빠졌는지 알린다.
            longest = max(int(end) for _, end in cdr_ranges.values())
            too_short = [str(row[id_column]) for _, row in merged.iterrows()
                         if len(str(row[sequence_column])) < longest]
            if too_short:
                shown = ", ".join(too_short[:5]) + ("" if len(too_short) <= 5 else f" 외 {len(too_short) - 5}개")
                state.add_warnings(
                    f"mature.cdr.regions 의 최대 위치({longest})가 후보 {len(too_short)}종의 서열 길이를 넘어 "
                    f"CDR 의존 liability 를 미평가로 기록하고 기본 선별에서 제외합니다({shown}). "
                    "서열마다 길이가 다르면 설정 범위 하나로는 맞출 수 없습니다. "
                    "envs/setup_antibody.sh 로 ANARCI 를 설치해 mature.cdr.source=auto 를 쓰거나, "
                    "각 서열에 맞는 범위를 확인하세요."
                )
    elif not cdr_ranges and not _is_mock(cfg) and not _is_dry_run(cfg) and _antibody_env_available(cfg):
        cdr_by_id = mature.resolve_cdr_ranges_batch(
            cfg,
            {str(row[id_column]): str(row[sequence_column]) for _, row in merged.iterrows()},
            run_dir / "04_developability",
        )
        annotated = sum(1 for value in cdr_by_id.values() if value)
        if annotated < len(merged):
            state.add_warnings(
                f"ANARCI CDR 주석: {annotated}/{len(merged)} 후보 성공. "
                "실패 후보의 CDR 의존 liability 는 '미평가'로 기록됩니다."
            )
    elif not cdr_ranges:
        reason = "mock/dry-run" if _is_mock(cfg) or _is_dry_run(cfg) else "ANARCI 환경 없음"
        state.add_warnings(
            reason + ": CDR 의존 liability 는 미평가로 기록됩니다. "
            "rank.weights.dev_flags가 0이 아니면 CDR 미평가로 종합 순위를 보류합니다. "
            "rank.weights.dev_flags=0으로 바꾸어도 CDR 평가가 없으면 최종 적격은 통과하지 않으며, 기본 선별은 계속 보류합니다. "
            "실제 분석은 envs/setup_antibody.sh로 ANARCI를 설치하거나 "
            "mature.cdr.source=config와 검증한 1-based CDR 범위를 지정하세요. "
            "미평가를 위험 없음으로 처리하지 않습니다."
        )
        if cfg_get(cfg, "rank.fallback_to_ineligible", False):
            state.add_warnings("fallback_to_ineligible=true의 기준 미충족 진단 목록은 발주 승인이 아닙니다.")
    liability_columns = {
        "n_cys", "pI", "net_charge", "mw_kda", "gravy",
        "n_hydrophobic_patches", "cdr_hydrophobic_patches",
    }
    liability_columns.update(column for column in merged.columns if column.startswith("dev_"))
    merged = merged.drop(columns=[column for column in liability_columns if column in merged.columns])
    merged = developability.triage(
        merged, cfg, cdr_ranges, sequence_column=sequence_column,
        cdr_by_id=cdr_by_id, id_column=id_column,
    )

    max_severe = float(cfg_get(cfg, "rank.max_dev_severe", 1))
    fallback = bool(cfg_get(cfg, "rank.fallback_to_ineligible", False))

    def passed(value) -> bool:
        # CSV columns with missing values can contain NaN, strings or 0/1.
        # Their Python truthiness is not a recorded scientific gate decision.
        if isinstance(value, (bool, np.bool_)):
            return bool(value)
        if isinstance(value, str):
            return value.strip().lower() == "true"
        if isinstance(value, (int, float, np.integer, np.floating)):
            return math.isfinite(float(value)) and value == 1
        return False

    def exclusion_reasons(row: pd.Series) -> list[str]:
        reasons: list[str] = []
        if pd.notna(row.get("error")):
            return ["scoring_error"]
        if not passed(row.get("pass_clash", False)):
            reasons.append("clash")
        if not passed(row.get("pass_ipsae", False)):
            reasons.append("ipsae")
        if not passed(row.get("pass_iptm", False)):
            reasons.append("iptm")
        if not passed(row.get("pass_plddt", False)):
            reasons.append("interface_plddt")
        if cfg_get(cfg, "rank.require_hotspot", False) and not passed(row.get("pass_hotspot", False)):
            reasons.append("hotspot")
        if not passed(row.get("dev_cdr_evaluated", False)):
            reasons.append("developability_unassessed")
        dev_reason = developability.gate_reason(row, max_severe)
        if dev_reason:
            reasons.append(dev_reason)
        return reasons

    merged["exclusion_reason"] = merged.apply(lambda row: ";".join(exclusion_reasons(row)), axis=1)
    merged["final_eligible"] = merged["exclusion_reason"].eq("")
    is_mature = str(cfg_get(cfg, "run.mode", "")) == "mature"
    from .cascade import control_flags
    is_control = control_flags(merged, id_column) if is_mature or cfg_get(cfg, "screen.cascade.enabled", False) or cfg_get(cfg, "screen.comparison.enabled", False) else pd.Series(False, index=merged.index)
    merged.loc[is_control, "exclusion_reason"] = "parent_control"
    merged.loc[is_control & merged[id_column].astype(str).eq("WT"), "exclusion_reason"] = "wt_control"
    merged.loc[is_control, "final_eligible"] = False
    # Keep historical quality gates/ranks intact. Versioned structural review
    # adds site-aware eligibility and consensus without averaging engine scores.
    from .pose_integration import annotate_frame
    merged, pose_receipt = annotate_frame(merged, cfg, target, run_dir, id_column, sequence_column)
    if pose_receipt.get("error"):
        state.add_warnings("자세 진단 미평가: " + pose_receipt["error"]["reason"])
    n_eligible = int(merged["final_eligible"].sum())
    if n_eligible == 0:
        state.add_warnings(
            "자동 선별 후보가 0종입니다. 서열 검토 보류와 구조 기준 미통과 사유를 구분해 확인하세요. 서열 검토 보류는 실험적 개발 불가 판정이 아닙니다."
            if merged.get("dev_assessment_status", pd.Series(dtype=str)).eq("review_required").any() else "final_eligible 후보가 0종입니다. "
            + ("rank.fallback_to_ineligible=true는 종합점수가 있는 기준 미충족 후보만 포함하며 미평가 보류 후보에는 적용되지 않습니다." if fallback
               else "합성 목록은 비어 있습니다. 임계값/예측 품질을 점검하세요.")
        )
    from . import engine_comparison
    if engine_comparison.separate_ranking_required(merged, cfg):
        ranked, selected = engine_comparison.rank_and_select(merged, cfg, cdr_ranges, sequence_column)
        # composite_score/rank have meaning only inside their recorded engine.
        scored_sorted = ranked.reset_index(drop=True)
    else:
        ranked = rank_select.rank_candidates(merged, cfg, cdr_ranges, sequence_column=sequence_column)
        # 모든 원본 대조군은 fallback과 무관하게 발주 선별 풀에서 제거한다.
        selection_pool = ranked[~control_flags(ranked, id_column)] if is_control.any() else ranked
        selected = rank_select.select_final(
            selection_pool, cfg, cdr_ranges, sequence_column=sequence_column, allow_fallback=fallback,
            pre_ranked=True,
        )
        scored_sorted = ranked.reset_index(drop=True)
    state.add_warnings(rank_select.ranking_warnings(scored_sorted, cfg))
    for frame in (scored_sorted, selected):
        if "cif_path" in frame.columns:
            frame["cif_path"] = frame["cif_path"].map(lambda value: _portable_run_artifact(run_dir, value))
    # Commit the configuration that actually produced these tables even when
    # a later derived export fails. Report-only recovery must never replace it.
    dump_resolved(cfg, run_dir / "run_config.yaml")
    state.data["scoring_version"] = __version__
    from .utils.mock_exports import marked_frame
    write_csv(score_dir / "scored_candidates.csv", marked_frame(cfg, scored_sorted), root=run_dir)
    write_csv(final_dir / "selected_candidates.csv", marked_frame(cfg, selected), root=run_dir)
    pose_receipt["source_csv_sha256"] = provenance.file_digest(score_dir / "scored_candidates.csv")
    write_json(score_dir / "pose_assessment.json", pose_receipt, root=run_dir)
    from .publication import table_hashes
    final_record = {"scored_csv": str(score_dir / "scored_candidates.csv"),
                    "selected_csv": str(final_dir / "selected_candidates.csv"),
                    "tables_committed": True, "exports_status": "pending", "report_status": "pending",
                    "report": None, "synthesis": None, "n_selected": int(len(selected)),
                    "previous_publication": previous_publication, "table_sha256": table_hashes(run_dir)}
    final_record["ranking_policy_status"] = "pending"
    state.set_phase("final", final_record)
    try:
        applied_ranking_policy = rank_select.ranking_policy(cfg, frame=scored_sorted, selected=selected)
        write_json(score_dir / "ranking_policy.json", applied_ranking_policy, root=run_dir)
        final_record["ranking_policy_status"] = "complete"
        state.set_phase("final", final_record)
        if applied_ranking_policy.get("partial_rescore_limitation"):
            state.add_warnings("부분 재평가 결과는 엔진별로 따로 순위를 계산했습니다. 엔진마다 후보 집합이 달라 "
                               "엔진 성능·친화도 비교나 통합 순위로 해석할 수 없습니다. rank.final_n은 엔진별 상한이며 "
                               "통합 발주 목록은 자동 승인하지 않습니다.")
        exports = _final_exports(cfg, run_dir, state, scored_sorted, selected, id_column, sequence_column)
    except Exception as exc:
        if final_record["ranking_policy_status"] == "pending":
            final_record["ranking_policy_status"] = "failed"
            state.add_warnings("순위 정책 영수증을 저장하지 못했습니다. 계산 CSV와 설정은 보존했으며, "
                               "이전 ranking_policy.json이 남아 있어도 새 표의 정책으로 확정하지 않습니다.")
        final_record.update(exports_status="failed", exports_error=f"{type(exc).__name__}: {exc}")
        state.set_phase("final", final_record)
        raise
    synthesis, pymol_script = exports["synthesis"], exports["pymol_script"]
    gate_summary, gate_blocks = exports["handoff_gate"], exports["gate_blocks"]
    final_record.update(exports_status="complete", synthesis=synthesis, handoff_gate=gate_summary)
    state.set_phase("final", final_record)
    if not publish_report:
        return {"selected": selected, "scored": scored_sorted, "report": None, "synthesis": synthesis,
                "gate_blocks": gate_blocks}

    context = {
        "run_id": run_dir.name,
        "mode": cfg_get(cfg, "run.mode"),
        "handoff_gate": gate_summary,
        "num_candidates": int(len(candidates)),
        "num_clusters": int(selected["cluster_id"].nunique()) if "cluster_id" in selected.columns else 0,
        "hotspots": target.get("hotspot_labels", []),
        "target_qc": target.get("qc", {}),
        "synthesis": synthesis,
        "pymol_script": pymol_script,
        "warnings": state.warnings,
        "n_eligible": n_eligible,
    }
    try:
        report_path = report.generate_report(run_dir, cfg, context, scored=scored_sorted, selected=selected)
    except Exception as exc:
        final_record.update(report_status="failed", report_error=f"{type(exc).__name__}: {exc}")
        state.set_phase("final", final_record)
        state.add_warnings(
            "보고서 생성에 실패했습니다. 계산 CSV와 합성 기록은 저장되었습니다. "
            "원인을 복구한 뒤 `nanocofold report --run-dir`로 보고서만 다시 생성하세요."
        )
        raise
    final_record.update(report=str(report_path), report_status="complete")
    state.set_phase("final", final_record)
    print(f"[완료] 선별 {len(selected)}종 · 리포트: {report_path}")
    if gate_blocks:
        # 진단용 리포트/상태를 남긴 뒤 중단하고, specificity 경로와 같은 종료 코드(3)를 반환한다.
        print(
            f"[중단] handoff.require_gate=true 이지만 게이트 미통과({gate_summary['n_errors']}건)입니다. "
            "05_final/handoff_gate.json 을 확인하세요.",
            file=sys.stderr,
        )
        raise SystemExit(3)
    return {"selected": selected, "scored": scored_sorted, "report": report_path, "synthesis": synthesis}


def _final_exports(cfg, run_dir, state, scored_sorted, selected, id_column="design_id", sequence_column="sequence"):
    """Recover derived exports from committed tables, without scoring or inference."""
    from . import engine_comparison
    final_dir = run_dir / "05_final"

    separate_engines = engine_comparison.separate_ranking_required(scored_sorted, cfg)
    scoped_tables = (rank_select.engine_scopes_recorded(scored_sorted) and "predictor_engine" in selected
                     and rank_select.engine_scopes_recorded(selected, allow_held=False))
    historical_engine_hold = (separate_engines or "ranking_scope" in scored_sorted) and not scoped_tables
    from .utils.mock_exports import MOCK_NOTICE, mock_frame
    declared_mock = _is_mock(cfg)
    practice = mock_frame(cfg, scored_sorted) or mock_frame(cfg, selected)
    if practice:
        state.add_warnings(MOCK_NOTICE.strip())
        cfg = {**cfg, "run": {**cfg.get("run", {}), "mock": True}}
    if scoped_tables:
        synthesis = engine_comparison.write_synthesis_by_engine(selected, cfg, final_dir, sequence_column)
        if not practice:
            state.add_warnings("엔진별 추천 목록을 따로 저장했습니다. 통합 발주 목록은 연구자가 서열을 선택한 뒤 작성해야 합니다.")
    elif historical_engine_hold:
        # Report recovery is read-only with respect to the committed score and
        # selection tables. Never reinterpret an old global selection as new
        # per-engine recommendations, or silently authorize it for handoff.
        synthesis = handoff.write_synthesis_sheet(selected.iloc[:0], cfg, final_dir, sequence_column=sequence_column)
        synthesis.update(status="historical_engine_ranking_requires_reanalysis", requires_reanalysis=True,
                         ranking_scope="held_historical_engine_provenance", raw_tables_preserved=True)
        state.add_warnings("구형 혼합·미확인 엔진 순위의 발주 전달을 보류했습니다. 원본 점수·선별 표는 보존했으며, "
                           "새 실행 또는 재분석으로 엔진별 순위를 계산해야 합니다.")
    else:
        synthesis = handoff.write_synthesis_sheet(selected, cfg, final_dir, sequence_column=sequence_column)
    pymol_script = None
    if bool(cfg_get(cfg, "report.pymol_sessions", True)):
        structures = []
        for _, row in selected.head(20).iterrows():
            path = resolve_run_artifact(run_dir, row.get("cif_path"))
            if path is not None and path.exists():
                structures.append((
                    str(row.get(id_column)),
                    str(path),
                    str(row.get("binder_chain") or "B"),
                ))
        if structures:
            pymol_script = handoff.write_pymol_session_script(
                structures, final_dir / "top_candidates.pml", mock=practice
            )

    # 발주 목록을 만드는 모든 경로에서 handoff 게이트를 평가한다(수동 명령에만 의존하지 않음).
    # The computation commits run_config.yaml with the score tables. Derived
    # export recovery reads that receipt and cannot introduce report-time gates.
    gate = handoff.validate_handoff(run_dir)
    if practice and not any(item.get("code") == "mock_order_blocked" for item in gate.get("errors", [])):
        gate = {**gate, "ok": False, "errors": [*gate.get("errors", []),
            {"code": "mock_order_blocked", "message": "MOCK practice results cannot be used for ordering."}]}
    if historical_engine_hold:
        gate = {**gate, "ok": False, "errors": [*gate.get("errors", []),
            {"code": "historical_engine_ranking_requires_reanalysis",
             "message": "Historical mixed or unrecorded engine rankings require engine-specific reanalysis before synthesis handoff."}]}
    gate_summary = {"ok": bool(gate.get("ok")), "n_errors": len(gate.get("errors", [])),
                    "n_warnings": len(gate.get("warnings", []))}
    write_json(final_dir / "handoff_gate.json", {"ok": gate_summary["ok"], "errors": gate.get("errors", []),
                                               "warnings": gate.get("warnings", [])}, root=run_dir)
    if not gate_summary["ok"] and not practice:
        state.add_warnings(
            f"handoff 게이트 미통과({gate_summary['n_errors']}건): 발주 목록은 확정할 수 없습니다. "
            "`nanocofold validate-handoff` 로 항목을 확인하세요."
        )
    gate_blocks = (
        bool(cfg_get(cfg, "handoff.require_gate", False))
        and not gate_summary["ok"]
        and not declared_mock
    )

    return {"synthesis": synthesis, "pymol_script": pymol_script,
            "handoff_gate": gate_summary, "gate_blocks": gate_blocks}


def _portable_run_artifact(run_dir: Path, value):
    if value is None or (isinstance(value, float) and pd.isna(value)) or not str(value):
        return value
    path = resolve_run_artifact(run_dir, value)
    if path is None:
        return value
    try:
        return str(path.resolve().relative_to(run_dir.resolve()))
    except ValueError:
        return str(path)


def _run_sequence_scores(cfg: dict, run_dir: Path, merged: pd.DataFrame, state: RunState, sequence_column: str) -> pd.DataFrame:
    id_column = next((c for c in ("design_id", "variant_id") if c in merged.columns), merged.columns[0])
    if "esm_pll" in merged.columns:
        cols = [id_column] + [c for c in ("esm_pll", "esm_delta") if c in merged.columns]
        return merged[cols].copy()
    reference = merge_reference_sequence(cfg, merged, sequence_column)
    sequences = {str(row[id_column]): str(row[sequence_column]) for _, row in merged.iterrows()}
    esm_dir = run_dir / "04_developability"
    mock_run = bool(cfg_get(cfg, "run.mock", False))
    dry_run = bool(cfg_get(cfg, "run.dry_run", False))
    if dry_run:
        frame = merged[[id_column]].copy()
        frame["esm_mean_logprob"] = float("nan")
        frame["esm_delta"] = float("nan")
        frame["esm_source"] = "dry_run"
        return frame
    if not mock_run and not _esm_env_available(cfg):
        missing = merged[[id_column]].copy() if id_column in merged.columns else merged[["design_id"]].copy()
        missing = missing.rename(columns={id_column: id_column}) if id_column in missing.columns else missing
        missing["esm_mean_logprob"] = float("nan")
        missing["esm_delta"] = float("nan")
        missing["esm_source"] = "missing_env"
        state.add_warnings(
            "ESM env 를 찾지 못해 ESM 서열 점수를 결측(NaN)으로 기록합니다. envs/setup_esm.sh 를 실행하세요."
        )
        return missing
    frame = developability.run_esm_sequence_scores(
        sequences, reference, cfg, esm_dir, mock=mock_run, dry_run=dry_run
    )
    if id_column != "design_id" and "design_id" in frame.columns:
        frame = frame.rename(columns={"design_id": id_column})
    frame["esm_source"] = "mock" if mock_run else "computed"
    keep = [c for c in (id_column, "esm_mean_logprob", "esm_delta", "esm_source") if c in frame.columns]
    return frame[keep].copy()


def merge_reference_sequence(cfg: dict, merged: pd.DataFrame, sequence_column: str) -> str:
    configured = cfg_get(cfg, "developability.reference_sequence")
    if configured:
        return str(configured)
    if sequence_column in merged.columns and len(merged):
        return str(merged[sequence_column].iloc[0])
    return ""


def _esm_env_available(cfg: dict) -> bool:
    env = resolve_path(cfg, cfg_get(cfg, "mature.esm.env"))
    if env is None:
        return False
    return (env / "bin" / "python").exists()


def _tier2_selection(cfg, candidates, tier1_metrics, id_column):
    """Order finite first-stage scores; ties retain their recorded input order.

    A canonical unavailable pDockQ is never converted back to its raw author
    zero to influence selection. No-interface and missing-confidence rows can
    therefore tie; this is an availability-policy change since audit 67.
    """
    policy = {"schema_version": 1, "method": "first_stage_lexicographic_v1",
              "tie_break": "recorded_tier1_row_order", "missing_values": "last_per_metric; unavailable pdockq remains missing",
              "pdockq_unavailable_statuses_tied": ["no_interface", "missing_contact_atoms", "missing_plddt"],
              "calibrated_binding_probability": False}
    if tier1_metrics is not None and (not tier1_metrics.empty or not candidates.empty):
        check_response_ids(candidates, tier1_metrics, id_column)
    if tier1_metrics is not None and not tier1_metrics.empty and "pdockq" in tier1_metrics:
        columns = ["pdockq"]
        hotspot_weight = float(cfg_get(cfg, "rank.weights.hotspot_contact_frac", 0.5))
        if hotspot_weight > 0 and "hotspot_contact_frac" in tier1_metrics:
            columns.insert(0, "hotspot_contact_frac")
        policy["sort_columns_descending"] = columns
        # Explicit row-order tie breaking also makes multi-key sorting stable.
        ordered = tier1_metrics.assign(_tier1_row_order=np.arange(len(tier1_metrics)))
        for metric in columns:
            values = rank_select._numeric_metric(ordered[metric])
            ordered[metric] = values.where(np.isfinite(values))
        if "hotspot_contact_frac" in columns:
            # Preserve the requested-residue diagnostic in the source table,
            # but do not use an incomplete mapping to prioritize a candidate.
            unavailable = rank_select._hotspot_mapping_unavailable_rows(
                ordered, {"rank": {"weights": {"hotspot_contact_frac": hotspot_weight}}})
            ordered.loc[unavailable, "hotspot_contact_frac"] = np.nan
            policy.update(hotspot_contact_frac_mapping_policy="incomplete_mapping_contact_fraction_not_used",
                          incomplete_mapping_count=int(unavailable.sum()))
        ordered = ordered.sort_values(columns + ["_tier1_row_order"], ascending=[False] * len(columns) + [True], na_position="last")
        return ordered[id_column].tolist(), policy
    policy.update(method="candidate_input_order_v1", tie_break="recorded_candidate_row_order", sort_columns_descending=[])
    return candidates[id_column].tolist(), policy


def _tier2_and_finalize(
    cfg: dict,
    run_dir: Path,
    state: RunState,
    candidates: pd.DataFrame,
    target: dict,
    cdr_ranges: dict | None,
    id_column: str,
    sequence_column: str,
    tier1_metrics: pd.DataFrame | None = None,
) -> dict:
    if not bool(cfg_get(cfg, "run.dry_run", False)): state.begin_phase("tier2")
    from . import engine_comparison
    if engine_comparison.enabled(cfg):
        return engine_comparison.run(cfg, run_dir, state, target, candidates, cdr_ranges,
                                     predict=screen.predict_complexes, finalize=_finalize,
                                     id_column=id_column, sequence_column=sequence_column)
    tier2_n = int(cfg_get(cfg, "screen.tier2_n", 50))
    engine = str(cfg_get(cfg, "screen.engine", "chai1"))
    mock = bool(cfg_get(cfg, "run.mock", False))
    dry_run = bool(cfg_get(cfg, "run.dry_run", False))

    ranked_ids, selection_policy = _tier2_selection(cfg, candidates, tier1_metrics, id_column)
    selected_ids = ranked_ids[:tier2_n]
    if not dry_run:
        policy_path = run_dir / "03_score" / "tier2_selection_policy.json"
        policy_path.parent.mkdir(parents=True, exist_ok=True)
        selection_policy.update(ordered_ids=ranked_ids, selected_ids=selected_ids, tier2_n=tier2_n)
        write_json(policy_path, selection_policy, root=run_dir)
    subset = candidates[candidates[id_column].isin(selected_ids)].copy()

    if (engine.lower() == "chai1" and bool(cfg_get(cfg, "screen.restraint.enabled", True))
            and not mock and not dry_run):
        # Contact restraints can bias the contact metric for any candidate.
        # A restraint-induced contact cannot establish biological binding.
        state.add_warnings(
            "screen.restraint.enabled=true 이므로 결합 부위 접촉률이 restraint 로 유도된 값입니다. "
            "decoy 에서도 함께 오르므로 결합자/비결합자 판별 근거로 쓰지 마세요. "
            "판별이 목적이면 restraint 를 끄고 비교하거나(specificity 캠페인 기본) Boltz-2 재평가를 사용하세요."
        )
    print(f"[tier2] {engine} 복합체 예측: {len(subset)}종")
    predictions = screen.predict_complexes(
        cfg, run_dir / "02b_tier2", target, subset, engine=engine, mock=mock, dry_run=dry_run,
        id_column=id_column, sequence_column=sequence_column,
    )
    check_response_ids(subset, predictions, id_column)
    boltz_top = int(cfg_get(cfg, "screen.boltz2_rescore_top", 0))
    if boltz_top > 0 and engine != "boltz2":
        boltz_subset = _select_boltz_candidates(cfg, candidates, predictions, target, id_column, boltz_top)
        if not dry_run:
            write_json(run_dir / "02c_boltz2" / "selection_policy.json", boltz_subset.attrs["boltz2_selection_policy"])
        print(f"[tier2] Boltz-2 정밀 재평가(1차 지표 상위 {boltz_top}): {len(boltz_subset)}종")
        boltz_predictions = screen.predict_complexes(
            cfg, run_dir / "02c_boltz2", target, boltz_subset, engine="boltz2", mock=mock, dry_run=dry_run,
            id_column=id_column, sequence_column=sequence_column,
        )
        predictions = _replace_predictions(predictions, boltz_subset, boltz_predictions, id_column)

    final_candidates = _link_predictions(subset, predictions, id_column)
    if not dry_run:
        state.set_phase("tier2", {"n": int(len(final_candidates)), "engine": engine, "dir": str(run_dir / "02b_tier2")})

    if dry_run:
        print("[dry-run] 스코어링/리포트를 건너뜁니다 (명령만 생성됨).")
        return {"selected": pd.DataFrame(), "scored": pd.DataFrame(), "report": None, "synthesis": None}

    return _finalize(cfg, run_dir, state, final_candidates, target, cdr_ranges, id_column, sequence_column)


def cmd_prepare(args) -> int:
    cfg = _load(args)
    if cfg_get(cfg, "specificity.enabled", False) or _is_specificity_resume(args):
        # Definition/mapping preview is deliberately side-effect free.
        args.dry_run = True
        return cmd_specificity(args)
    run_dir, state = _open_run(cfg, args)
    target = _target_phase(cfg, run_dir, state, _is_mock(cfg), _is_dry_run(cfg))
    print(f"[prepare] 타깃 구조: {target['structure']}")
    print(f"[prepare] 결합 부위: {', '.join(target['hotspot_labels'])}")
    for warning in state.warnings:
        print(f"  [경고] {warning}")
    return 0


def cmd_design(args) -> int:
    cfg = _load(args)
    if cfg_get(cfg, "specificity.enabled", False) or _is_specificity_resume(args):
        args.mode = "design"
        return cmd_specificity(args)
    run_dir, state = _open_run(cfg, args)
    mock, dry_run = _is_mock(cfg), _is_dry_run(cfg)
    _set_run_mode(cfg, state, "design", dry_run)
    target = _target_phase(cfg, run_dir, state, mock, dry_run)
    result = _run_design_backend(cfg, run_dir, target, mock, dry_run)
    if not dry_run:
        state.set_phase("design", {k: v for k, v in result["info"].items()})
    print(f"[design] 후보 {len(result['candidates'])}종 생성")
    if _is_dry_run(cfg):
        _write_dry_run_notice(run_dir, state)
        return 0
    if _design_refinement_flow(cfg, run_dir, state, target, result):
        return 0
    tier1 = _score_candidates(cfg, result["candidates"], target) if not result["candidates"].empty else pd.DataFrame()
    if not tier1.empty:
        write_csv(run_dir / "02_design" / "tier1_metrics.csv", tier1)
    _tier2_and_finalize(cfg, run_dir, state, result["candidates"], target, None, "design_id", "sequence", tier1)
    return 0


def _run_design_backend(cfg, run_dir, target, mock, dry_run):
    if dry_run and not Path(target.get("structure") or "").is_file():
        # Target preview restores the protected run before returning. Keep a
        # separate preview alive only while downstream commands are assembled.
        import tempfile
        with tempfile.TemporaryDirectory(prefix="nanocofold-design-preview-") as folder:
            preview = target_prep._prepare_target_impl(cfg, Path(folder), mock=mock, dry_run=True)
            return _run_design_backend(cfg, run_dir, preview, mock, dry_run)
    # Keep the established RF-only path and its return contract intact.
    if cfg_get(cfg, "design.engine", "rfantibody") == "rfantibody" and not cfg_get(cfg, "design.refinement.enabled", False):
        return design_rfantibody.run_design(cfg, run_dir, target, mock=mock, dry_run=dry_run)
    from .cascade import preflight_msa
    preflight_msa(cfg, run_dir, target)
    from .design_routing import run_design
    return run_design(cfg, run_dir, target, mock=mock, dry_run=dry_run)


def _design_refinement_flow(cfg, run_dir, state, target, result):
    from . import design_refinement
    if not design_refinement.enabled(cfg):
        return False
    design_refinement.run(cfg, run_dir, state, target, result,
                          predict=screen.predict_complexes, score=_score_candidates, finalize=_finalize)
    return True


def cmd_screen(args) -> int:
    cfg = _load(args)
    if cfg_get(cfg, "specificity.enabled", False) or _is_specificity_resume(args):
        args.mode = "screen"
        return cmd_specificity(args)
    cfg = _normalized_cli_config(cfg, args)
    _preflight_input_files(cfg, args)
    run_dir, state = _open_run(cfg, args)
    _preflight_input_files(cfg, args, required=True)
    mock, dry_run = _is_mock(cfg), _is_dry_run(cfg)
    _set_run_mode(cfg, state, "screen", dry_run)
    target = _target_phase(cfg, run_dir, state, mock, dry_run)

    vhh_fasta = args.vhh_fasta or cfg_get(cfg, "screen.vhh_fasta")
    if args.vhh_fasta:
        cfg["screen"]["vhh_fasta"] = args.vhh_fasta
        if not dry_run:
            dump_resolved(cfg, run_dir / "run_config.yaml")
    if mock and not vhh_fasta:
        candidates = _mock_vhh_library()
    else:
        fasta_path = resolve_path(cfg, vhh_fasta)
        if fasta_path is None or not fasta_path.exists():
            raise FileNotFoundError("screen 모드에는 --vhh-fasta (후보 나노바디 FASTA)가 필요합니다.")
        candidates = screen.fasta_to_candidates(fasta_path)
    print(f"[screen] 후보 {len(candidates)}종")
    (run_dir / "02_screen").mkdir(parents=True, exist_ok=True)
    if not dry_run:
        write_csv(run_dir / "02_screen" / "candidates.csv", candidates)
    return _screen_flow(cfg, run_dir, state, target, candidates)


def _screen_flow(cfg, run_dir, state, target, candidates):
    from . import engine_comparison
    if engine_comparison.enabled(cfg):
        engine_comparison.run(cfg, run_dir, state, target, candidates, predict=screen.predict_complexes, finalize=_finalize)
        return 0
    from . import cascade
    if cascade.enabled(cfg):
        cascade.run(cfg, run_dir, state, target, candidates, None,
                    predict=screen.predict_complexes, score=_score_candidates, finalize=_finalize)
        return 0
    mock = bool(cfg_get(cfg, "run.mock", False))
    dry_run = bool(cfg_get(cfg, "run.dry_run", False))
    engine = str(cfg_get(cfg, "screen.engine", "chai1"))
    if engine == "colabfold":
        cfg, candidates = cascade.prepare_msa(cfg, run_dir, state, target, candidates)
    predictions = screen.predict_complexes(
        cfg, run_dir / "02_screen", target, candidates, engine=engine, mock=mock, dry_run=dry_run
    )
    if not dry_run:
        check_response_ids(candidates, predictions, "design_id")
        state.set_phase("screen", {"engine": engine, "n": int(len(predictions))})
    if dry_run:
        print("[dry-run] 스코어링/리포트를 건너뜁니다.")
        return 0
    boltz_top = int(cfg_get(cfg, "screen.boltz2_rescore_top", 0))
    if boltz_top > 0 and engine != "boltz2":
        boltz_subset = _select_boltz_candidates(cfg, candidates, predictions, target, "design_id", boltz_top)
        write_json(run_dir / "02c_boltz2" / "selection_policy.json", boltz_subset.attrs["boltz2_selection_policy"])
        print(f"[screen] Boltz-2 정밀 재평가(1차 지표 상위 {boltz_top}): {len(boltz_subset)}종")
        boltz_predictions = screen.predict_complexes(
            cfg, run_dir / "02c_boltz2", target, boltz_subset, engine="boltz2", mock=mock, dry_run=dry_run
        )
        predictions = _replace_predictions(predictions, boltz_subset, boltz_predictions, "design_id")
    merged_candidates = _link_predictions(candidates, predictions, "design_id")
    _finalize(cfg, run_dir, state, merged_candidates, target, None)
    return 0


def cmd_mature(args) -> int:
    cfg = _load(args)
    if cfg_get(cfg, "specificity.enabled", False) or _is_specificity_resume(args):
        args.mode = "mature"
        return cmd_specificity(args)
    cfg = _normalized_cli_config(cfg, args)
    _preflight_input_files(cfg, args)
    run_dir, state = _open_run(cfg, args)
    _preflight_input_files(cfg, args, required=True)
    mock, dry_run = _is_mock(cfg), _is_dry_run(cfg)
    _set_run_mode(cfg, state, "mature", dry_run)
    target = _target_phase(cfg, run_dir, state, mock, dry_run)

    if args.wt_fasta:
        cfg["mature"]["wt_fasta"] = args.wt_fasta
        cfg["mature"]["wt_sequence"] = ""
        if not dry_run:
            dump_resolved(cfg, run_dir / "run_config.yaml")
    wt_sequence = mature.resolve_wt_sequence(cfg)
    cdr_ranges, warnings = mature.resolve_cdr_ranges(
        cfg, wt_sequence, mock=mock, dry_run=dry_run, log_path=run_dir / "02_mature" / "anarci.log"
    )
    if not dry_run:
        state.add_warnings(warnings)
    print(f"[mature] CDR 범위: {cdr_ranges}")

    with activity("성숙화 변이 라이브러리 준비 중"):
        library = mature.generate_library(wt_sequence, cdr_ranges, cfg)
    phase_dir = run_dir / "02_mature"
    from . import cascade
    with activity(f"성숙화 라이브러리 {len(library)}개에서 평가 후보 선별 중"):
        prefiltered, info = mature.run_prefilter(library, wt_sequence, cascade.mature_prefilter_config(cfg), phase_dir, mock=mock, dry_run=dry_run)
    print(f"[mature] 라이브러리 {len(library)}종 → 프리필터 {info.get('selected', 0)}종 (ΔLLR ≥ {info.get('threshold')})")
    if not dry_run:
        state.set_phase("mature", {
            "wt_sequence": wt_sequence,
            "cdr_ranges": {k: list(v) for k, v in cdr_ranges.items()},
            "library_size": int(len(library)),
            **info,
        })
    if dry_run:
        print("[dry-run] 종료.")
        return 0
    candidates = prefiltered.rename(columns={"variant_id": "design_id"}).copy()
    candidates["source"] = cfg_get(cfg, "mature.library.strategy", "dms")
    if not bool(cfg_get(cfg, "rank.include_wt_control", False)) and not cascade.enabled(cfg):
        candidates = candidates[candidates["design_id"] != "WT"].copy()
    return _mature_flow(cfg, run_dir, state, target, candidates, cdr_ranges)


def _mature_flow(cfg, run_dir, state, target, candidates, cdr_ranges):
    if _is_mock(cfg):
        print(f"[mature mock] 평가 예정 후보: {len(candidates)}개 · GPU를 쓰지 않는 합성 연습입니다.")
        print("[mature mock] 연구용 기본값과 지정한 설정은 자동 축소하지 않습니다. "
              "빠른 연습은 --set mature.library.max_variants=3 --set mature.prefilter.top_n=2를 직접 지정하세요.")
    from . import engine_comparison
    if engine_comparison.enabled(cfg):
        engine_comparison.run(cfg, run_dir, state, target, candidates, cdr_ranges,
                              predict=screen.predict_complexes, finalize=_finalize)
        return 0
    from . import cascade
    if cascade.enabled(cfg):
        cascade.run(cfg, run_dir, state, target, candidates, cdr_ranges,
                    predict=screen.predict_complexes, score=_score_candidates, finalize=_finalize)
        return 0
    mock = bool(cfg_get(cfg, "run.mock", False))
    engine = str(cfg_get(cfg, "screen.engine", "chai1"))
    if engine == "colabfold":
        cfg, candidates = cascade.prepare_msa(cfg, run_dir, state, target, candidates, cdr_ranges)
    predictions = screen.predict_complexes(
        cfg, run_dir / "02b_mature_complex", target, candidates, engine=engine, mock=mock, dry_run=False,
        id_column="design_id", sequence_column="sequence",
    )
    merged = _link_predictions(candidates, predictions, "design_id")
    _finalize(cfg, run_dir, state, merged, target, cdr_ranges)
    return 0


def cmd_score(args) -> int:
    if _is_specificity_resume(args):
        from . import campaign
        root = Path(args.run_dir)
        cfg = load_config(root / "run_config.yaml", args.set)
        if args.config:
            raise ValueError("특이성 재분석은 저장 설정과 --set 만 사용합니다. 타깃 변경은 새 캠페인에서 수행하세요.")
        if args.dry_run:
            print("[dry-run] 특이성 재분석 예정 (파일 변경 없음)")
            return 0
        result = campaign.reanalyze(cfg, root)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["status"] == "complete" else 2
    cfg = _load(args)
    run_dir, state = _open_run(cfg, args, new=False)
    if _is_dry_run(cfg):
        _write_dry_run_notice(run_dir, state)
        return 0
    prior = state.data.get("previous_execution", state.data.get("execution", {}))
    if prior.get("state") in {"failed", "partial_failure", "cancelled", "interrupted", "budget_exhausted"}:
        raise ValueError("마지막 예측 시도가 완료되지 않았습니다. 분석을 재개한 뒤 점수를 다시 계산하세요.")
    target = state.get_phase("target")
    if not target:
        raise RuntimeError("이 실행에 target 단계가 없습니다. 먼저 prepare/run 을 수행하세요.")
    recorded_stages = state.data.get("prediction_stages")
    if recorded_stages is not None:
        _load_prediction_manifests(run_dir, cfg)  # Validate shape and hashes before reading metadata.
    if recorded_stages is not None and any(
            recorded_stages.get(key) != value for key, value in {
                "mode": cfg_get(cfg, "run.mode"),
                "cascade": bool(cfg_get(cfg, "screen.cascade.enabled", False)),
                "comparison": bool(cfg_get(cfg, "screen.comparison.enabled", False)),
            }.items()):
        raise ValueError("예측 단계 구성이 기록과 다릅니다. score는 새 엔진을 실행하지 않습니다. 변경한 설정으로 분석을 먼저 실행하세요.")
    if recorded_stages is not None:
        if state.data.get("attempts"):
            state.data["attempts"][-1]["stages_used"] = recorded_stages["manifests"]
            state.save()
    from . import cascade
    if cfg_get(cfg, "screen.cascade.enabled", False) and (run_dir / "03_score" / "cascade_candidates.csv").exists():
        mature_state = state.get_phase("mature")
        cdr_ranges = {k: tuple(v) for k, v in mature_state.get("cdr_ranges", {}).items()} or None
        cascade.reanalyze(cfg, run_dir, state, target, cdr_ranges,
                          score=_score_candidates, finalize=_finalize)
        return 0
    comparison_table = run_dir / "02_comparison/comparison_candidates.csv"
    if cfg_get(cfg, "screen.comparison.enabled", False) and comparison_table.exists():
        candidates = read_candidates(comparison_table)
        mature_state = state.get_phase("mature")
        cdr_ranges = {k: tuple(v) for k, v in mature_state.get("cdr_ranges", {}).items()} or None
        _finalize(cfg, run_dir, state, candidates, target, cdr_ranges)
        return 0
    candidates = _load_candidates(cfg, run_dir, state)
    if candidates is None or candidates.empty:
        raise RuntimeError("스코어링할 후보 목록을 찾지 못했습니다.")
    cdr_ranges = None
    mature_state = state.get_phase("mature")
    if mature_state.get("cdr_ranges"):
        cdr_ranges = {k: tuple(v) for k, v in mature_state["cdr_ranges"].items()}
    _run_from_state(cfg, run_dir, state, target, candidates, cdr_ranges)
    return 0


def _load_candidates(cfg, run_dir: Path, state: RunState) -> pd.DataFrame | None:
    predictions = _load_prediction_manifests(run_dir, cfg)
    if state.data.get("attempts"):
        state.data["attempts"][-1]["stages_used"] = predictions.attrs.get("stages_used", [])
        state.save()
    mode = cfg_get(cfg, "run.mode")
    table = {"design": "02_design/design_candidates.csv",
             "mature": "02_mature/prefiltered_candidates.csv"}.get(mode, "02_screen/candidates.csv")
    path = run_dir / table
    if not path.exists():
        return None
    frame = read_candidates(path)
    if "design_id" not in frame and "variant_id" in frame:
        frame = frame.rename(columns={"variant_id": "design_id"})
    check_keys(frame, "design_id")
    if mode == "mature" and "source" not in frame:
        frame["source"] = cfg_get(cfg, "mature.library.strategy", "dms")
    if predictions.empty and not frame.empty and predictions.attrs.get("stages_used"):
        raise ValueError("예측 목록에 후보가 없습니다. 이전 단계의 경로를 재사용하지 않습니다.")
    if not predictions.empty:
        check_keys(predictions, "design_id")
        expected, observed = set(frame.design_id), set(predictions.design_id)
        # Design can deliberately evaluate a subset during tier 2.
        if mode == "mature" and not cfg_get(cfg, "rank.include_wt_control", False) and "WT" not in observed:
            expected.discard("WT")
        if observed - expected or (mode != "design" and expected != observed):
            raise ValueError("저장된 후보와 예측 목록의 ID가 일치하지 않습니다.")
        frame = _link_predictions(frame.loc[frame.design_id.isin(observed)], predictions, "design_id")
    return _resolve_prediction_paths(_normalize_prediction_columns(frame), run_dir)


def _normalize_prediction_columns(frame: pd.DataFrame) -> pd.DataFrame:
    """merge 로 생긴 pred_dir_x/_y, target_chain_x/_y 등을 authoritative 이름으로 정규화한다(N04)."""
    frame = frame.copy()
    for base in ("pred_dir", "engine", "target_chain", "binder_chain", "aux_chains"):
        if base not in frame.columns:
            for suffix in ("_y", "_x", "_boltz"):
                candidate = f"{base}{suffix}"
                if candidate in frame.columns:
                    frame[base] = frame[candidate]
                    break
        frame = frame.drop(columns=[base + suffix for suffix in ("_y", "_x", "_boltz")
                                   if base + suffix in frame.columns])
    return frame


def _resolve_prediction_paths(frame: pd.DataFrame, run_dir: Path) -> pd.DataFrame:
    frame = frame.copy()
    if "pred_dir" not in frame.columns:
        return frame

    def resolve(value):
        if value is None or (isinstance(value, float) and pd.isna(value)) or not str(value):
            return value
        path = resolve_run_artifact(run_dir, value)
        return str(path) if path is not None else value

    frame["pred_dir"] = frame["pred_dir"].map(resolve)
    return frame


def _load_prediction_manifests(run_dir: Path, cfg: dict | None = None) -> pd.DataFrame:
    """모든 predictions.csv 를 읽어 후보 ID별로 중복 제거한다 (boltz2 우선)."""
    frames: list[pd.DataFrame] = []
    stages_used = []
    from .utils.predictions import current_manifests, verified_receipts
    saved = RunState(run_dir).data if (run_dir / "run_state.json").is_file() else {}
    used = verified_receipts(run_dir, saved)
    for manifest in sorted(current_manifests(run_dir)):
        if used is not None:
            if manifest.resolve() not in used:
                continue
        elif cfg is not None and not cfg_get(cfg, "screen.cascade.enabled", False) and not cfg_get(cfg, "screen.comparison.enabled", False):
            mode = cfg_get(cfg, "run.mode")
            stage = {"design": "02b_tier2", "mature": "02b_mature_complex"}.get(mode, "02_screen")
            allowed = {run_dir / stage / "predictions.csv"}
            # A score-only option cannot establish that an old rescore stage
            # belonged to the current prediction. Legacy primary stages remain
            # readable; additional stages need an actual attempt receipt.
            if manifest not in allowed:
                continue
        try:
            frame = read_candidates(manifest)
        except (OSError, ValueError, pd.errors.ParserError) as exc:
            raise ValueError(f"예측 목록을 읽지 못했습니다: {manifest}") from exc
        check_keys(frame, "design_id")
        if "pred_dir" not in frame.columns:
            raise ValueError(f"예측 목록에 pred_dir 열이 없습니다: {manifest}")
        frame = prediction_outcomes(frame)
        failed = frame.get("prediction_status", pd.Series("", index=frame.index)).eq("failed").fillna(False)
        if (frame["pred_dir"].fillna("").astype(str).str.strip().eq("") & ~failed).any():
            raise ValueError(f"예측 목록에 pred_dir가 비어 있습니다: {manifest}")
        frames.append(frame)
        stages_used.append({"path": manifest.relative_to(run_dir).as_posix(), "sha256": hashlib.sha256(manifest.read_bytes()).hexdigest()})
    if not frames:
        return pd.DataFrame()
    combined = pd.concat(frames, ignore_index=True)
    priority = {"boltz2": 0, "chai1": 1, "rfantibody": 2, "mock": 3}
    combined["_priority"] = combined.get("engine", pd.Series(index=combined.index)).map(priority).fillna(9)
    best = combined.groupby("design_id")["_priority"].transform("min")
    combined = combined.loc[combined["_priority"].eq(best)].copy()
    check_keys(combined, "design_id")
    combined = combined.drop(columns=["_priority"])
    result = _resolve_prediction_paths(combined, run_dir)
    result.attrs["stages_used"] = stages_used
    return result


def _resolve_prediction_dir(candidate_dir: Path) -> Path:
    """후보 디렉터리에서 실제 예측 출력 위치를 찾는다 (chai_out/boltz_out 우선)."""
    chai_out = candidate_dir / "chai_out"
    if (chai_out / "pred.model_idx_0.cif").exists():
        return chai_out
    boltz_out = candidate_dir / "boltz_out"
    if boltz_out.exists():
        try:
            nested = target_prep.find_boltz_prediction_dir(boltz_out)
            if nested is not None:
                return nested
        except Exception:  # noqa: BLE001
            pass
    return candidate_dir


def _run_from_state(cfg, run_dir, state, target, candidates, cdr_ranges):
    if candidates is None or candidates.empty:
        raise RuntimeError("후보가 없습니다.")
    candidates = _normalize_prediction_columns(candidates)
    if "pred_dir" not in candidates.columns or candidates["pred_dir"].isna().all():
        raise RuntimeError(
            "예측 경로(pred_dir)를 후보에서 찾지 못했습니다. prediction manifest(predictions.csv)와 "
            "run_config를 확인하세요. 기존 예측 재사용이 불가능하면 run 을 다시 실행하세요 (N04)."
        )
    return _finalize(cfg, run_dir, state, candidates, target, cdr_ranges)


def cmd_report(args) -> int:
    if _is_specificity_resume(args):
        return cmd_score(args)
    cfg = _load(args)
    run_dir, state = _open_run(cfg, args, new=False)
    saved_config = run_dir / "run_config.yaml"
    if saved_config.is_file():
        saved_cfg = read_config_file(saved_config)
        if not isinstance(saved_cfg, dict) or not saved_cfg:
            raise ValueError("계산 당시 run_config.yaml이 손상되었습니다. 원본 설정을 복구하세요.")
        from .config import _deep_merge
        report_options = copy.deepcopy(saved_cfg.get("report", cfg.get("report", {})))
        if getattr(args, "config", None):
            requested_config = read_config_file(args.config) or {}
            report_options = _deep_merge(report_options, requested_config.get("report", {}))
        ignored = []
        for override in getattr(args, "set", []) or []:
            key = override.split("=", 1)[0]
            if key.strip().startswith("report."):
                options = {"report": report_options}
                apply_overrides(options, [override])
                report_options = options["report"]
            else:
                ignored.append(key.strip())
        if ignored:
            print("[안내] 보고서 재생성은 계산 당시 설정을 유지합니다. 적용하지 않은 --set 항목: " + ", ".join(ignored), file=sys.stderr)
        cfg.clear()
        cfg.update(saved_cfg)
        cfg["report"] = report_options
    execution = state.data.get("report_source_execution")
    if execution is None:
        current = state.data.get("execution", {})
        # The outer report command replaces execution with its own running
        # status. Direct report regeneration instead reads the completed
        # computation, even when a previous running checkpoint remains.
        execution = (state.data.get("previous_execution", {})
                     if current.get("command") == "report" and current.get("state") == "running"
                     else current)
    if execution.get("state") in {"cancelled", "interrupted", "budget_exhausted", "running", "failed", "partial_failure"}:
        raise ValueError("중단된 실행은 report로 완료 처리할 수 없습니다. 계산을 재개하거나 별도 읽기 전용 보고서를 내보내세요.")
    if cfg_get(cfg, "run.mode") == "complex" and (run_dir / "complex_results.json").is_file():
        prediction = state.get_phase("prediction")
        if ("final" not in state.data.get("phases", {}) or not prediction
                or prediction.get("completed_models") != prediction.get("total_models")):
            raise ValueError("완료되지 않은 복합체 실행입니다. report는 부분 예측을 완료로 바꾸지 않습니다.")
        # The common command finalizer publishes the report-only archive after
        # saving execution state. Complex models do not use VHH score CSVs.
        print("[report] 일반 복합체 전달용 보고서를 준비합니다.")
        return 0
    target = state.get_phase("target")
    selected_path = run_dir / "05_final" / "selected_candidates.csv"
    scored_path = run_dir / "03_score" / "scored_candidates.csv"
    if not selected_path.exists() and not scored_path.exists():
        raise RuntimeError("리포트에 사용할 스코어 결과가 없습니다. 먼저 score/run 을 수행하세요.")
    selected = read_candidates(selected_path) if selected_path.exists() else pd.DataFrame()
    scored = read_candidates(scored_path) if scored_path.exists() else pd.DataFrame()
    final = state.get_phase("final")
    from .publication import tables_available
    if ("tables_committed" in final or "table_sha256" in final) and not tables_available(run_dir, final):
        raise ValueError("최신 계산 표가 확정되지 않았거나 해시가 다릅니다. 이전 표로 보고서를 재발행하지 않았습니다.")
    if final.get("exports_status") in {"pending", "failed"}:
        saved_path = run_dir / "run_config.yaml"
        if not saved_path.is_file():
            raise ValueError("내보내기 복구에는 계산 당시 run_config.yaml이 필요합니다. 보고서 설정으로 게이트 기준을 추정하지 않습니다.")
        export_cfg = read_config_file(saved_path)
        if not isinstance(export_cfg, dict) or not export_cfg:
            raise ValueError("계산 당시 run_config.yaml이 손상되었습니다. 원본 설정을 복구한 뒤 내보내기를 다시 생성하세요.")
        # Renderer/PyMOL options may be changed to recover an export, while all
        # scientific, ranking, synthesis and handoff settings stay recorded.
        export_cfg["report"] = cfg.get("report", {})
        exports = _final_exports(export_cfg, run_dir, state, scored, selected)
        final.update(exports_status="complete", synthesis=exports["synthesis"], handoff_gate=exports["handoff_gate"])
        final.pop("exports_error", None)
        state.set_phase("final", final)
    gate_path = run_dir / "05_final/handoff_gate.json"
    gate = (None if final.get("empty_final_pool") else
            json.loads(gate_path.read_text()) if gate_path.is_file() else final.get("handoff_gate"))
    context = {
        "run_id": run_dir.name,
        "mode": cfg_get(cfg, "run.mode"),
        "num_candidates": int(len(scored)),
        "num_clusters": int(selected["cluster_id"].nunique()) if "cluster_id" in selected.columns and not selected.empty else 0,
        "hotspots": target.get("hotspot_labels", []),
        "target_qc": target.get("qc", {}),
        "warnings": state.warnings,
        "handoff_gate": gate,
        "synthesis": final.get("synthesis"),
    }
    policy_path = run_dir / "03_score" / "ranking_policy.json"
    failed_policy = final.get("ranking_policy_status") in {"pending", "failed"}
    if not policy_path.exists() or failed_policy:
        # A report command does not rerank. Current defaults cannot recover a
        # missing historical normalization/selection policy from old CSVs.
        policy_path.parent.mkdir(parents=True, exist_ok=True)
        if failed_policy and policy_path.exists():
            provenance.archive_existing([policy_path], policy_path.parent)
        write_json(policy_path, {
            "schema_version": 1, "method": "historical_policy_not_recorded",
            "recorded_by": "report_regeneration_without_reranking",
            "scored_values_and_selected_rows_preserved": True,
            "cross_engine_scores_combined": None,
            "historical_normalization_scope": "unknown",
            "calibrated_binding_probability": False,
        }, root=run_dir)
        state.add_warnings("적용 순위 정책은 미기록입니다. 현재 기본값으로 과거 정책을 추정하거나 "
                           "점수·선별을 다시 계산하지 않았습니다. 이전 정책 파일이 있으면 history에 보존합니다.")
        final["ranking_policy_status"] = "not_recorded"
        state.set_phase("final", final)
        context["warnings"] = state.warnings
    final_record = dict(state.get_phase("final"))
    final_record.update(report_status="pending", report=None)
    final_record.pop("report_error", None)
    state.set_phase("final", final_record)
    try:
        path = report.generate_report(run_dir, cfg, context, scored=scored, selected=selected)
    except Exception as exc:
        final_record.update(report_status="failed", report_error=f"{type(exc).__name__}: {exc}")
        state.set_phase("final", final_record)
        raise
    final_record.update(report_status="complete", report=str(path))
    state.set_phase("final", final_record)
    print(f"[report] {path}")
    from .publication import gate_summary
    normalized_gate = gate_summary(gate)
    if (cfg_get(cfg, "handoff.require_gate", False) and not _is_mock(cfg)
            and (not normalized_gate or normalized_gate["ok"] is not True)):
        return 3
    return 0


def cmd_complex(args):
    args.mode = "complex"
    return cmd_run(args)


def cmd_run(args) -> int:
    start = __import__("time").time()
    cfg = _load(args)
    if cfg_get(cfg, "specificity.enabled", False) or _is_specificity_resume(args):
        return cmd_specificity(args)
    cfg = _normalized_cli_config(cfg, args)
    _preflight_input_files(cfg, args)
    run_dir, state = _open_run(cfg, args)
    _preflight_input_files(cfg, args, required=True)
    mode = cfg_get(cfg, "run.mode")
    mock, dry_run = _is_mock(cfg), _is_dry_run(cfg)
    _set_run_mode(cfg, state, mode, dry_run)
    print(f"=== NanoCoFold 실행: {run_dir.name} (mode={mode}, mock={mock}, dry_run={dry_run}) ===")

    if mode == "complex":
        from .complex import run
        return run(cfg, run_dir, state)

    target = _target_phase(cfg, run_dir, state, mock, dry_run)

    if mode == "design":
        result = _run_design_backend(cfg, run_dir, target, mock, dry_run)
        if not dry_run:
            state.set_phase("design", result["info"])
        candidates = result["candidates"]
        print(f"[design] 후보 {len(candidates)}종")
        if dry_run:
            _write_dry_run_notice(run_dir, state)
            return 0
        if not _design_refinement_flow(cfg, run_dir, state, target, result):
            tier1 = _score_candidates(cfg, candidates, target) if not candidates.empty else pd.DataFrame()
            if not tier1.empty:
                write_csv(run_dir / "02_design" / "tier1_metrics.csv", tier1)
            _tier2_and_finalize(cfg, run_dir, state, candidates, target, None, "design_id", "sequence", tier1)

    elif mode == "screen":
        vhh_fasta = getattr(args, "vhh_fasta", None) or cfg_get(cfg, "screen.vhh_fasta")
        if mock and not vhh_fasta:
            candidates = _mock_vhh_library()
            (run_dir / "02_screen").mkdir(parents=True, exist_ok=True)
            if not dry_run:
                write_csv(run_dir / "02_screen" / "candidates.csv", candidates)
        else:
            fasta_path = resolve_path(cfg, vhh_fasta)
            if fasta_path is None or not fasta_path.exists():
                raise FileNotFoundError("screen 모드에는 --vhh-fasta 가 필요합니다.")
            cfg["screen"]["vhh_fasta"] = str(vhh_fasta)
            if not dry_run:
                dump_resolved(cfg, run_dir / "run_config.yaml")
            candidates = screen.fasta_to_candidates(fasta_path)
            (run_dir / "02_screen").mkdir(parents=True, exist_ok=True)
            if not dry_run:
                write_csv(run_dir / "02_screen" / "candidates.csv", candidates)
        _screen_flow(cfg, run_dir, state, target, candidates)

    elif mode == "mature":
        wt_fasta = getattr(args, "wt_fasta", None)
        if wt_fasta:
            cfg["mature"]["wt_fasta"] = wt_fasta
            cfg["mature"]["wt_sequence"] = ""
            if not dry_run:
                dump_resolved(cfg, run_dir / "run_config.yaml")
        wt_sequence = mature.resolve_wt_sequence(cfg)
        cdr_ranges, warnings = mature.resolve_cdr_ranges(
            cfg, wt_sequence, mock=mock, dry_run=dry_run, log_path=run_dir / "02_mature" / "anarci.log"
        )
        if not dry_run:
            state.add_warnings(warnings)
        with activity("성숙화 변이 라이브러리 준비 중"):
            library = mature.generate_library(wt_sequence, cdr_ranges, cfg)
        from . import cascade
        with activity(f"성숙화 라이브러리 {len(library)}개에서 평가 후보 선별 중"):
            prefiltered, info = mature.run_prefilter(library, wt_sequence, cascade.mature_prefilter_config(cfg), run_dir / "02_mature", mock=mock, dry_run=dry_run)
        if not dry_run:
            state.set_phase("mature", {
                "wt_sequence": wt_sequence,
                "cdr_ranges": {k: list(v) for k, v in cdr_ranges.items()},
                "library_size": int(len(library)),
                **info,
            })
        print(f"[mature] 라이브러리 {len(library)} → 후보 {len(prefiltered)}")
        if dry_run:
            _write_dry_run_notice(run_dir, state)
            return 0
        candidates = prefiltered.rename(columns={"variant_id": "design_id"}).copy()
        candidates["source"] = cfg_get(cfg, "mature.library.strategy", "dms")
        if not bool(cfg_get(cfg, "rank.include_wt_control", False)) and not cascade.enabled(cfg):
            candidates = candidates[candidates["design_id"] != "WT"].copy()
        _mature_flow(cfg, run_dir, state, target, candidates, cdr_ranges)

    elapsed = format_seconds(__import__("time").time() - start)
    print(f"=== 완료 ({elapsed}) · 리포트: {run_dir / 'report.html'} ===")
    for warning in state.warnings:
        print(f"  [경고] {warning}")
    return 0


def _mock_vhh_library(n: int = 8) -> pd.DataFrame:
    import numpy as np

    rng = np.random.default_rng(11)
    rows = []
    for index in range(n):
        sequence = design_rfantibody.mock_mutate_sequence(
            design_rfantibody.FALLBACK_FRAMEWORK_SEQ, rng, 2 + index % 5
        )
        rows.append({"design_id": f"lib_{index:03d}", "sequence": sequence, "source": "mock"})
    return pd.DataFrame(rows)


def _write_dry_run_notice(run_dir: Path, state: RunState) -> None:
    print(f"[dry-run] 생성된 명령/로그를 확인하세요: {run_dir}")


def _is_specificity_resume(args) -> bool:
    directory = getattr(args, "run_dir", None)
    if not directory:
        return False
    saved = Path(directory) / "run_config.yaml"
    return saved.exists() and bool(cfg_get(read_config_file(saved), "specificity.enabled", False))


def cmd_specificity(args) -> int:
    from . import campaign
    from .config import _deep_merge, _validate

    cfg = _load(args)
    directory = getattr(args, "run_dir", None)
    if directory:
        saved = Path(directory) / "run_config.yaml"
        if not saved.is_file():
            raise FileNotFoundError(f"재개할 run_config.yaml 이 없습니다: {saved}")
        cfg = load_config(saved)
        if getattr(args, "config", None):
            cfg = _deep_merge(cfg, read_config_file(args.config) or {})
        apply_overrides(cfg, getattr(args, "set", []))
    cfg.setdefault("specificity", {})["enabled"] = True
    for flag in ("mock", "dry_run"):
        if getattr(args, flag, False):
            cfg["run"][flag] = True
    if getattr(args, "mode", None):
        cfg["run"]["mode"] = args.mode
    for argument, section, key in (("vhh_fasta", "screen", "vhh_fasta"), ("wt_fasta", "mature", "wt_fasta")):
        if getattr(args, argument, None):
            cfg[section][key] = getattr(args, argument)
            if section == "mature":
                cfg[section]["wt_sequence"] = ""
    _validate(cfg)
    root = Path(directory).resolve() if directory else resolve_run_dir(cfg, run_id=getattr(args, "run_id", None))
    result = campaign.run_campaign(cfg, root, dry_run=_is_dry_run(cfg))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if result["status"] not in {"complete", "dry_run"}:
        return 2
    if (
        bool(cfg_get(cfg, "handoff.require_gate", False))
        and not result.get("handoff_ready", True)
        and not _is_mock(cfg)
    ):
        # mock 결과는 어차피 발주할 수 없으므로 run/design/screen/mature 경로와 동일하게 제외한다.
        return 3
    return 0


def cmd_doctor(args=None) -> int:
    if args is not None and (args.config or args.json or args.smoke or args.set):
        from . import diagnostics
        result = diagnostics.doctor(load_config(args.config, args.set), smoke=args.smoke)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["ok"] else 1
    print("=== NanoCoFold 환경 점검 ===")
    print(f"프로젝트 루트: {PROJECT_ROOT}")
    gpu_ok = shell.has_executable("nvidia-smi")
    print(f"GPU: {'있음' if gpu_ok else '없음 (CPU 전용: mock/스코어링만 가능)'}")
    tools = [
        ("RFantibody", PROJECT_ROOT / "envs" / "rfantibody" / "bin" / "rfdiffusion"),
        ("Boltz-2", PROJECT_ROOT / "envs" / "boltz2" / "bin" / "boltz"),
        ("Chai-1", PROJECT_ROOT / "envs" / "chai1" / "bin" / "chai-lab"),
        ("ESM/AntiFold", PROJECT_ROOT / "envs" / "esm" / "bin" / "antifold"),
        ("ANARCI(NanoBodyBuilder)", PROJECT_ROOT / "envs" / "antibody" / "bin" / "python"),
    ]
    for name, path in tools:
        print(f"  {name}: {'OK' if Path(path).exists() else '미설치 (envs/setup_*.sh)'}")
    framework = PROJECT_ROOT / "data" / "frameworks" / "h-NbBCII10.pdb"
    print(f"  VHH 프레임워크: {'OK' if framework.exists() else '없음'}")
    manifest = PROJECT_ROOT / "LICENSE_MANIFEST.md"
    print(f"  라이선스 매니페스트: {'OK' if manifest.exists() else '없음'}")
    if gpu_ok:
        result = shell.run(["nvidia-smi", "--query-gpu=name,memory.total,compute_cap", "--format=csv,noheader"], quiet=True)
        if result.log_path:
            print("  " + result.log_path.read_text(encoding="utf-8").strip().splitlines()[-1])
    return 0


def cmd_license(args=None) -> int:
    from .config import ASSET_ROOT

    manifest = ASSET_ROOT / "LICENSE_MANIFEST.md"
    if not manifest.exists():
        manifest = PROJECT_ROOT / "LICENSE_MANIFEST.md"
    if not manifest.exists():
        print("LICENSE_MANIFEST.md 가 없습니다.")
        return 1
    print(manifest.read_text(encoding="utf-8"))
    if args is not None and getattr(args, "audit", False):
        return _audit_licenses()
    return 0


def _audit_licenses() -> int:
    """각 env의 설치 패키지 라이선스를 pip-licenses(MIT)로 수집해 CSV로 저장."""
    import csv
    import io

    envs = sorted(path for path in (PROJECT_ROOT / "envs").glob("*/bin/python") if path.exists())
    if not envs:
        print("[audit] 설치된 env가 없습니다. envs/setup_*.sh 를 먼저 실행하세요.")
        return 0
    rows: list[dict] = []
    missing: list[str] = []
    import tempfile

    for python in envs:
        env_name = python.parent.parent.name
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / f"{env_name}_licenses.log"
            result = shell.run(
                [str(python), "-m", "piplicenses", "--format=csv", "--with-urls"],
                check=False, quiet=True, log_path=log_path,
            )
            if result.returncode != 0 or not log_path.exists():
                missing.append(env_name)
                continue
            body = "\n".join(log_path.read_text(encoding="utf-8", errors="ignore").splitlines()[2:])
        if not body.strip():
            missing.append(env_name)
            continue
        for row in csv.DictReader(io.StringIO(body)):
            row["env"] = env_name
            rows.append(row)
    if not rows:
        print("[audit] 수집된 라이선스 정보가 없습니다. 설치 방법:")
        print("  uv pip install --python envs/<env>/bin/python pip-licenses")
        return 0
    out_path = PROJECT_ROOT / "license_audit.csv"
    fieldnames = ["env"] + [key for key in rows[0] if key != "env"]
    with out_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow({key: csv_cell(row.get(key, "")) for key in fieldnames})
    counts: dict[str, int] = {}
    for row in rows:
        counts[row.get("License", "UNKNOWN")] = counts.get(row.get("License", "UNKNOWN"), 0) + 1
    print(f"[audit] {len(rows)}개 패키지 → {out_path}")
    for license_name, count in sorted(counts.items(), key=lambda item: -item[1]):
        print(f"  {license_name}: {count}")
    if missing:
        print(f"  [건너뜀] piplicenses 미설치 env: {', '.join(missing)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
