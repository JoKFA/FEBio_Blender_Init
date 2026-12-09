"""Cold-start a motion against a verified build and publish one immutable results manifest."""

import math
import os
import sys
import tempfile
import time
from contextlib import suppress
from pathlib import Path
from uuid import uuid4

import numpy as np

from asrp_core import (
    build,
    checks,
    febio,
    provenance,
    results,
    results_candidate,
    run,
    skinning,
    solver_settings,
)
from asrp_core import revision_store as store
from asrp_core.backends import febio as writer
from asrp_core.cli_common import error_exit, write_json
from asrp_core.doctor import febio_exe
from asrp_core.revision_store import RevisionError


def _json(folder, name, value):
    store.write_new(folder / name, store.canonical(value))


def _progress(item):
    print(f"progress   frame {min(item.done, item.total)} / {item.total}", flush=True)


def _required_marker(folder):
    _json(folder, results.REQUIRED_NAME, {"format": results.REQUIRED_FORMAT})


def _fail(folder, report, exc):
    exception_type = type(exc).__name__
    if isinstance(exc, KeyboardInterrupt):
        error = RevisionError("cancelled", "Cancelled by the user")
    elif isinstance(exc, RevisionError):
        error = exc
    elif isinstance(exc, OSError):
        error = RevisionError("io", f"{exception_type}: {exc}", exc.filename)
    else:
        error = RevisionError("invalid", f"{exception_type}: {exc}", checks.CHECKS)

    with suppress(OSError):
        run.unlink_with_retry(folder / run.PLOT_NAME)
    with suppress(OSError):
        (folder / run.CANCEL_FILE).unlink(missing_ok=True)

    failure_path = folder / checks.CHECKS
    try:
        if not (folder / results.REQUIRED_NAME).exists():
            _required_marker(folder)
        details = {key: str(value) if isinstance(value, Path) else value for key, value in error.details.items()}
        details["exception_type"] = exception_type
        failure = dict(report, publish=False, failure=details)
        try:
            raw = store.canonical(failure)
        except (ValueError, TypeError):
            raw = store.canonical({key: failure[key] for key in
                                   ("format", "build_id", "attempt_uuid", "publish", "failure")})
        with tempfile.TemporaryDirectory(prefix=".diagnostic-", dir=folder, ignore_cleanup_errors=True) as pending:
            diagnostic = Path(pending) / checks.CHECKS
            diagnostic.write_bytes(raw)
            os.replace(diagnostic, failure_path)
    except Exception as diagnostic_error:
        error.details["message"] += f" (Could not save diagnostics: {type(diagnostic_error).__name__}: {diagnostic_error})"
    else:
        print(f"report     {failure_path}", flush=True)
    error_exit(error)
    cancelled = error.details["code"] == "cancelled"
    print(f"run {'CANCELLED' if cancelled else 'FAILED'}: no results written", flush=True)
    return 2 if cancelled else 1


def _run_solver(folder, fps, frames, exe, timeout, threads, *, start_time):
    feb = folder / run.FEB_NAME
    started = time.perf_counter()
    proc = None
    with (folder / "solver-console.txt").open("wb") as output:
        try:
            if (folder / run.CANCEL_FILE).exists():
                raise RevisionError("cancelled", "Cancelled by the user")
            proc = febio.start(feb, run.LOG_NAME, run.PLOT_NAME, exe, output, threads)
            cancelled, failure = run._wait(proc, folder, frames - 1, _progress, None, timeout)
            proc.wait()
            if cancelled or (folder / run.CANCEL_FILE).exists():
                raise RevisionError("cancelled", "Cancelled by the user")
            if failure:
                raise RevisionError("solver_failed", failure.message, "--timeout")
        except BaseException:
            if proc is not None:
                febio.kill_tree(proc)  # also waits for the process before plot cleanup
            raise
    end = checks.solve_log(folder, proc.returncode, fps, frames, start_time=start_time)
    return dict(final_converged_seconds=end, wall_seconds=time.perf_counter() - started,
                exit_code=proc.returncode, normal_termination=True)


def _scene_manifest(record, store_root, expected_store_id):
    """The manifest of the scene revision the build names, read (only read) from the store it was built from."""
    try:
        identity = store.open_store(store_root, expected_store_id)
    except RevisionError as exc:
        if exc.details["code"] == "store_mismatch":
            exc.details["at"] = "store.json#/store_id"
        raise
    scene = record["scene"]
    if identity != scene["store_id"]:
        raise RevisionError("store_mismatch", "The store is not the one the build was made from",
                            "store.json#/store_id", scene["store_id"], identity)
    return store.read_manifest(store_root, scene["revision"])


def _start(build_dir, motion_path, store_root, runs, proposed_name, exe, args):
    snapshot = build.load(build_dir)
    manifest = _scene_manifest(snapshot.record, store_root, args.expect_store_id)
    given, declared = None, {}
    if args.settings is not None:
        given, declared = solver_settings.read_file(Path(args.settings).resolve(), interpolation=True)
    executable_hash = store.sha256(exe.read_bytes())
    settings = solver_settings.resolve(
        manifest, declared, executable_name=exe.name, executable_sha256=executable_hash,
        threads_requested=args.threads, threads_effective=febio.threads_used(args.threads),
        thread_env=febio.thread_env(args.threads))
    segment = solver_settings.segment_settings(manifest, declared)
    tissues = snapshot.record["numbering"]["tissues"]
    if len(tissues) != 1:
        build.unsupported("build.json#/numbering/tissues/1", "legacy-v1 requires one migrated tissue",
                          tissues[1]["object_id"])
    (tissue,) = tissues
    oid = tissue["object_id"]
    extra = [sid for sid in snapshot.bases if sid not in snapshot.embeddings[oid]]
    if len(snapshot.bases) > 1 or extra:
        # this entry shows one binding, on the solved tissue; a session shows the rest
        raise RevisionError("unsupported", "The candidate run takes at most one display binding, on the solved "
                            "tissue; use a session for this build", "build.json#/surfaces",
                            actual=sorted(snapshot.bases))
    (surface,) = (row for row in snapshot.record["result_seed"]["surfaces"] if row["object_id"] == oid and row["tissue"])
    skin = snapshot.skins.get(oid, {}).get(surface["surface_id"])
    raw = results.read_member(motion_path.parent, motion_path.name)
    motion, landmarks = writer.decode_motion(raw, motion_path, snapshot.record, skin)
    start_time = 0.0
    node_ids = snapshot.record["numbering"]["display_node_ids"]
    try:
        feb_text, tracks, samples = writer.write_cold_start(
            snapshot.record, settings["values"], segment, snapshot.meshes, snapshot.stiffness_by_edge,
            snapshot.anchor_positions_febio, motion, node_ids=node_ids, start_time=start_time)
    except (ValueError, OverflowError, FloatingPointError) as exc:
        raise RevisionError("invalid", str(exc), str(motion_path) + "#/drivers") from exc
    identity = str(uuid4())
    build_id = snapshot.record["build_id"]
    report = dict(format="asrp-cold-start-checks/1", build_id=build_id, attempt_uuid=identity, publish=False)
    folder = run.new_run_dir(runs, proposed_name)
    try:
        _required_marker(folder)
        print(f"run folder {folder}", flush=True)
        payloads = {results_candidate.BUILD_DIR + name: data for name, data in snapshot.files.items()}
        formats = {results_candidate.BUILD_DIR + ref["path"]: ref["format"] for ref in snapshot.record["files"]}
        formats[results_candidate.BUILD_DIR + build.NAME] = build.FORMAT
        formats.update(results_candidate.RESERVED)
        payloads.update({
            results_candidate.MOTION: raw,
            results_candidate.SAMPLES: store.canonical(samples),
            run.FEB_NAME: feb_text.encode("ascii"),
        })
        if given is not None:
            payloads[solver_settings.FILE_NAME] = given
            formats[solver_settings.FILE_NAME] = solver_settings.FILE_FORMAT
        for name, data in payloads.items():
            target = folder / name
            target.parent.mkdir(parents=True, exist_ok=True)
            store.write_new(target, data)

        fps, frames = samples["fps"], samples["frames"]
        report["solver"] = _run_solver(folder, fps, frames, exe, args.timeout, args.threads, start_time=start_time)
        positions, report["records"] = checks.positions(folder / checks.POSITIONS,
                                                        node_ids, fps, frames, start_time=start_time)
        physics, warnings, faces = checks.evaluate(snapshot, tissue, surface["surface_id"],
                                                   motion, tracks, positions, report)
        final = None if landmarks is None else skinning.deform(physics, skin.weights, landmarks)
        report.update(plausibility_passed=not warnings, warnings=warnings,
                      surface_health=checks.surface_health(faces, physics, final), publish=True)
        execution = dict(format=results_candidate.WRITER, attempt_uuid=identity, build_id=build_id,
                         recorded_run_id=folder.name, status="complete", keep_xplt=args.keep_xplt,
                         frames=frames, fps=fps, rigid_tracks=tracks,
                         landmarks_applied=landmarks is not None,
                         software=dict(**provenance.software(febio.version(folder / run.LOG_NAME)), numpy=np.__version__),
                         solver_settings=settings, segment_settings=segment, timeout_seconds=args.timeout,
                         febio_args=febio.command(run.FEB_NAME, run.LOG_NAME, run.PLOT_NAME, exe)[1:])
        _publish(folder, snapshot, physics, final, execution, report, payloads, formats)
    except (Exception, KeyboardInterrupt) as exc:
        return _fail(folder, report, exc)

    with suppress(OSError):
        (folder / run.CANCEL_FILE).unlink(missing_ok=True)
    if report["warnings"]:
        print("WARNING  deformed volume ratio is outside [0.5, 2.0]", flush=True)
    print(f"report     {folder / checks.CHECKS}", flush=True)
    print(f"run COMPLETE: {frames} frames", flush=True)
    return 0


def _publish(folder, snapshot, physics, final, execution, report, payloads, formats):
    old_members = set(payloads)
    results_candidate.store_layers(snapshot, physics, final, execution, payloads)
    for name in set(payloads) - old_members:
        formats[name] = {".json": results_candidate.STREAM, ".npy": "npy", ".pc2": "pc2/1"}[Path(name).suffix]
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        store.write_new(path, payloads[name])
    for name in (run.LOG_NAME, checks.POSITIONS):
        payloads[name] = results.read_member(folder, name)
    if execution["keep_xplt"]:
        payloads[run.PLOT_NAME] = results.read_member(folder, run.PLOT_NAME)
        if not payloads[run.PLOT_NAME]:
            raise RevisionError("io", "FEBio wrote an empty plot file", run.PLOT_NAME)
        formats[run.PLOT_NAME] = "febio-xplt"
    else:
        run.unlink_with_retry(folder / run.PLOT_NAME)
    payloads[results_candidate.RUN] = store.canonical(execution)
    payloads[checks.CHECKS] = store.canonical(report)
    manifest = results_candidate.derive(folder, payloads, formats, snapshot)
    if (folder / run.CANCEL_FILE).exists():
        raise RevisionError("cancelled", "Cancelled by the user")
    _json(folder, results_candidate.RUN, execution)
    _json(folder, checks.CHECKS, report)
    results._check_file_references(folder, manifest, results.RESULTS_NAME, legacy=False)
    if (folder / run.CANCEL_FILE).exists():
        raise RevisionError("cancelled", "Cancelled by the user")
    with tempfile.TemporaryDirectory(prefix=".publish-", dir=folder, ignore_cleanup_errors=True) as pending:
        path = Path(pending) / results.RESULTS_NAME
        store.write_new(path, store.canonical(manifest))
        if not store.install_new(path, folder / results.RESULTS_NAME):
            raise RevisionError("conflict", "Results already exist", results.RESULTS_NAME)


def command(args):
    for name in ("feb", "job"):
        if getattr(args, name) is not None:
            option = "--" + name.replace("_", "-")
            write_json(sys.stderr, RevisionError("invalid", "Option conflicts with --candidate-build", option).details)
            return 2
    if not args.scene or not args.trajectory:
        return error_exit(RevisionError("usage", "Give BUILD and MOTION with --candidate-build"))
    if args.store is None:
        return error_exit(RevisionError("usage", "--candidate-build needs --store, the scene store of the build",
                                        "--store"))
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        return error_exit(RevisionError("invalid", "--timeout must be finite and positive", "--timeout"))
    folder, path, runs, store_root = (Path(p).resolve() for p in (args.scene, args.trajectory, args.runs_dir,
                                                                    args.store))
    try:
        if runs.is_relative_to(folder) or not str(runs).isascii():
            raise RevisionError("invalid", "Run directory must be ASCII and outside the build", "--runs-dir")
        if store.same_path(runs, store_root) or runs.is_relative_to(store_root):
            raise RevisionError("invalid", "Run directory must be outside the scene store", "--runs-dir")
        if not (folder / build.NAME).is_file():
            raise RevisionError("missing", "Build manifest is missing", folder / build.NAME)
        if not path.is_file():
            raise RevisionError("missing", "Motion file is missing", path)
        try:
            exe = febio_exe().resolve()
        except FileNotFoundError as exc:
            raise RevisionError("missing", str(exc), "FEBio executable") from exc
        if not str(exe).isascii():
            raise RevisionError("invalid", "FEBio executable path must be ASCII", exe)
        return _start(folder, path, store_root, runs, args.name or path.stem, exe, args)
    except RevisionError as exc:
        return error_exit(exc)
    except (OSError, run.RunError) as exc:
        return error_exit(RevisionError("io", str(exc), getattr(exc, "filename", None)))
