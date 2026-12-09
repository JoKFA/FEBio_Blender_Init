"""Create a pinned simulation session and advance one segment in a private work directory."""

import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
from uuid import uuid4

from asrp_core import (
    build,
    febio,
    results,
    run,
    segment,
    session_checks,
    session_records,
    solver_settings,
)
from asrp_core import revision_store as store
from asrp_core import scene_v2 as v2
from asrp_core import session_results as sr
from asrp_core.backends import session_febio as backend
from asrp_core.cli_common import error_exit, write_json
from asrp_core.doctor import febio_exe
from asrp_core.revision_store import RevisionError

# The deepest file of a session must stay within Windows' 259 characters.
MAX_OUT_PATH = 100


def _env(exe, threads):
    return dict(executable_name=exe.name, executable_sha256=sr.file_ref(exe.parent, exe.name, "executable")["sha256"],
                threads_requested=threads, threads_effective=febio.threads_used(threads),
                thread_env=febio.thread_env(threads))


def _exe():
    try:
        exe = febio_exe().resolve()
    except FileNotFoundError as exc:
        raise RevisionError("missing", str(exc), "FEBio executable") from exc
    v2.require(str(exe).isascii(), "FEBio executable", "FEBio needs an ASCII executable path")
    return exe


def _replace_json(path, value):
    temp = path.with_name("." + str(uuid4()) + ".tmp")
    try:
        temp.write_bytes(store.canonical(value))
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def create(args):
    root = args.store.resolve()
    out = args.out.resolve()
    v2.require(not out.is_relative_to(root) and str(out).isascii(), "--out",
               "The session needs an ASCII path outside its scene store")
    v2.require(len(str(out)) <= MAX_OUT_PATH, "--out",
               f"The session's full path is longer than {MAX_OUT_PATH} characters", actual=len(str(out)))
    text = str(args.threads)
    v2.require(text.isascii() and text.isdigit() and int(text) > 0, "--threads", "Expected a positive integer")
    args.threads = int(text)
    if os.path.lexists(out):
        raise RevisionError("conflict", "Session output exists", "--out")
    exe = _exe()
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent, prefix=".session-") as temp:
        stage = Path(temp) / "session"
        created = build.create(root, args.revision, args.profile, stage / "build", args.expect_store_id)
        solver = store.read_manifest(root, args.revision)["solver"]
        settings = solver_settings.resolve(solver, **_env(exe, args.threads))
        sid = str(uuid4())
        source = dict(revision=args.revision, store_id=created["store_id"], format=v2.FORMAT)
        sr.put(stage, "session.json", dict(format="asrp-session/1", session_id=sid, scene=source,
               build="build/build.json", build_id=created["build_id"], solver_settings=settings,
               policy=sr.POLICY, output_plan="comparison" if args.comparison else "ordinary"))
        sr.put(stage, "current.json", dict(format="asrp-session-current/1", session_id=sid, state_id=None))
        (stage / "states").mkdir()
        (stage / "work").mkdir()
        if not store.install_new(stage, out):
            raise RevisionError("conflict", "Session already exists", "--out")
    return dict(created, session_id=sid, manifest="session.json")


def _check_env(locked, exe):
    machine = _env(exe, locked["threads_requested"])
    actual = dict(executable=dict(name=machine["executable_name"], sha256=machine["executable_sha256"]),
                  threads_effective=machine["threads_effective"], thread_env=machine["thread_env"])
    for key, value in actual.items():
        if locked[key] != value:
            raise RevisionError("environment_mismatch", "Current solver environment differs from session",
                                "session.json#/solver_settings/environment/" + key, locked[key], value)


def _parent(root, parent_id):
    if parent_id == "root":
        return None, None
    v2.require(v2.digest(parent_id), "--parent", "Expected root or a published state ID")
    folder = store.resolved_under(root, "states/" + parent_id)
    if not folder.is_dir():
        raise RevisionError("missing", "Parent state is absent", "--parent")
    results.read_results_file(folder)
    return folder, results.read_json_member(folder, "input.json")


def _copy_cache(parent, work):
    cache = results.read_json_member(parent, "state.json")["cache"]
    for key, name, dest in (("archive", backend.ARCHIVE, backend.PARENT), ("plot", backend.PLOT, backend.PLOT)):
        relative = "cache/" + name
        at = "state.json#/cache/" + key
        ref = cache[key]
        v2.require(ref["path"] == relative, at)
        source = store.resolved_under(parent, relative)
        try:
            with os.fdopen(store._open_under(parent, source), "rb") as inp, (work / dest).open("xb") as out:
                shutil.copyfileobj(inp, out)
        except FileNotFoundError as exc:
            raise RevisionError("recompute_required", "Parent restart cache is missing; recomputation required",
                                at) from exc
        actual = sr.file_ref(work, dest, key)
        if any(actual[k] != ref[k] for k in ("bytes", "sha256")):
            raise RevisionError("digest_mismatch", "Private cache copy differs from parent record", at)


def _run(folder, exe, source, root, threads, timeout, first, last, fps, progress):
    args = febio.command(source.name, "model.log", backend.PLOT, exe)
    args += ["-dump=2", backend.ARCHIVE] if root else ["-dump=2"]
    if not root:
        args[1] = "-r"
    start = time.monotonic()
    # Keep console output outside FEBio's working directory: on entry, a restart sees exactly three files.
    with (folder.parent / "solver-console.txt").open("wb") as console:
        proc = febio.launch(args, folder, console, threads)
        try:
            last_seen = None
            while proc.poll() is None:
                if time.monotonic() - start >= timeout:
                    raise RevisionError("solver_failed", "Solver timed out", "--timeout")
                reached = febio.time_reached(folder / "model.log")
                if reached is not None:
                    frame = min(last, int(reached * fps + 0.0001))
                    if frame > first and frame != last_seen:
                        progress("solving", frame)
                        last_seen = frame
                time.sleep(run.POLL_SECONDS)
        finally:
            if proc.poll() is None:
                febio.kill_tree(proc)
    times = session_records.solve_log(folder / "model.log", proc.returncode, last, fps, backend.ARCHIVE)
    return dict(febio_args=args[1:], exit_code=proc.returncode, converged_times=times,
                wall_seconds=time.monotonic() - start, febio_version=febio.version(folder / "model.log"))


def _seal_cache(folder, parent):
    cache = {}
    for key, name in (("archive", backend.ARCHIVE), ("plot", backend.PLOT)):
        if not (folder / name).is_file() or not (folder / name).stat().st_size:
            raise RevisionError("solver_failed", "Missing restart output " + name, "model.log")
        (folder / "cache").mkdir(exist_ok=True)
        (folder / name).rename(folder / "cache" / name)
        ref = sr.file_ref(folder, "cache/" + name, key)
        cache[key] = {k: ref[k] for k in ("path", "bytes", "sha256")}
    if parent:
        if cache["plot"] != results.read_json_member(parent, "state.json")["cache"]["plot"]:
            raise RevisionError("solver_failed", "The restart changed its inherited plot", "model.log")
        (folder / backend.PARENT).unlink()
    return cache


def advance(args):
    session = args.session.resolve()
    v2.require(v2.number(args.timeout) and args.timeout > 0, "--timeout")
    meta = results.read_json_member(session, "session.json")
    if meta["format"] != "asrp-session/1":
        raise RevisionError("unsupported_format", "Unsupported session", "session.json#/format")
    snapshot = build.load(session / "build")
    if snapshot.record["build_id"] != meta["build_id"]:
        raise RevisionError("digest_mismatch", "Session build differs", "build.json#/build_id")
    exe = _exe()
    locked = meta["solver_settings"]
    _check_env(locked["environment"], exe)
    parent, prior = _parent(session, args.parent)
    raw = results.read_member(args.segment.resolve().parent, args.segment.name)
    effective, ignored = segment.resolve(raw, args.segment.name, snapshot, prior)
    root = parent is None
    mode = meta["output_plan"]
    v2.require(mode in ("ordinary", "comparison"), "session.json#/output_plan")
    output = backend.output_plan(snapshot, mode)
    if parent and output != results.read_json_member(parent, "output_plan.json"):
        raise RevisionError("digest_mismatch", "Parent output plan differs", "output_plan.json")
    settings = dict(solver_settings=locked, segment_settings=dict(interpolation=effective["interpolation"],
                    smooth_samples_per_substep=solver_settings.SMOOTH_SAMPLES_PER_SUBSTEP))
    tracks, rigid, controllers, samples = backend.plan_segment(snapshot, effective, settings)
    effective.update(curves=samples["curves"], must_points=samples["must_points"])
    ident = dict(version=1, session_id=meta["session_id"], parent_state_id=None if root else args.parent,
                 build_id=meta["build_id"], input_sha256=sr.digest(effective), settings_sha256=sr.digest(settings),
                 output_plan_sha256=sr.digest(output), policy=sr.POLICY)
    state_id = sr.digest(ident)
    attempt_id = str(uuid4())
    work = session / "work" / attempt_id
    folder = work / "solve"
    folder.mkdir(parents=True)
    first, last = effective["start_frame"], effective["end_frame"]
    active = session / "work" / "active.json"
    fps = snapshot.record["physical"]["values"]["fps"]

    def progress(phase, done=None):
        _replace_json(active, dict(attempt_id=attempt_id, phase=phase, last_frame=done, end_frame=last))

    try:
        progress("preparing")
        if parent:
            _copy_cache(parent, folder)
        source = folder / ("model.feb" if root else "continue.rst")
        backend.write(source, snapshot, effective, locked["values"], output, rigid, controllers, root=root)
        progress("solving")
        attempt = _run(folder, exe, source, root, locked["environment"]["threads_requested"],
                       args.timeout, first, last, fps, progress)
        progress("checking", last)
        cache = _seal_cache(folder, parent)
        measured, facts = session_records.observations(folder, output, first, last, fps)
        frames, bodies, columns, positions, nodes, layers = sr.project(snapshot, effective, tracks, output, measured)
        report = session_checks.evaluate(snapshot, effective, frames, columns, positions, nodes, bodies, layers)
        if not root:
            source.rename(folder / "model.feb")
        (folder / "segment.json").write_bytes(raw)
        attempt.update(attempt_id=attempt_id, settings=settings, records=facts, ignored_channels=ignored)
        for name, doc in (("input", effective), ("samples", samples), ("checks", report), ("output_plan", output),
                          ("attempt", attempt), ("state", dict(format="asrp-session-state/1", identity=ident,
                                                              cache=cache))):
            sr.put(folder, name + ".json", doc)
        evidence = {"segment.json": "asrp-segment/1", "samples.json": samples["format"], "state.json":
                    "asrp-session-state/1", "input.json": "json", "output_plan.json": "json", "attempt.json": "json",
                    "checks.json": sr.POLICY, "model.feb": "febio/4.0", "model.log": "text", "positions.txt": "text"}
        if mode == "comparison":
            evidence.update({"velocities.txt": "text", "stresses.txt": "text"})
        sha = sr.publish_manifest(folder, snapshot, ident, frames, bodies, layers, report["warnings"], evidence)
        progress("publishing", last)
        if not store.install_new(folder, session / "states" / state_id):
            raise RevisionError("conflict", "State already published", state_id)
        _replace_json(session / "current.json", dict(format="asrp-session-current/1", session_id=meta["session_id"],
                                                     state_id=state_id))
        active.unlink()
        (work / "solver-console.txt").unlink()
        work.rmdir()
    except KeyboardInterrupt:
        progress("cancelled")
        raise
    except Exception:
        progress("failed")
        raise
    return dict(state_id=state_id, session_id=meta["session_id"], parent_state_id=ident["parent_state_id"],
                results=f"states/{state_id}/results.json", results_sha256=sha, reused=False,
                warnings=sorted({w["code"] for w in report["warnings"]}))


def command(args):
    try:
        value = args.operation(args)
    except RevisionError as exc:
        return error_exit(exc)
    except KeyboardInterrupt:
        error_exit(RevisionError("cancelled", "Cancelled by the user"))
        return 2
    except OSError as exc:
        return error_exit(RevisionError("io", str(exc), exc.filename))
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        return error_exit(RevisionError("invalid", str(exc)))
    write_json(sys.stdout, value)
    return 0


def add_commands(sub):
    parser = sub.add_parser("session", help="create and advance an immutable simulation session")
    ops = parser.add_subparsers(required=True)
    start = ops.add_parser("create", allow_abbrev=False)
    start.add_argument("revision")
    start.add_argument("--store", type=Path, required=True)
    start.add_argument("--profile", required=True)
    start.add_argument("--out", type=Path, required=True)
    start.add_argument("--expect-store-id")
    start.add_argument("--threads", default=febio.DEFAULT_THREADS)  # judged in create: a bad value is `invalid`
    start.add_argument("--comparison", action="store_true")
    start.set_defaults(operation=create, func=command)
    step = ops.add_parser("advance", allow_abbrev=False)
    step.add_argument("session", type=Path)
    step.add_argument("--segment", required=True, type=Path)
    step.add_argument("--parent", required=True)
    step.add_argument("--timeout", type=float, default=3600)
    step.set_defaults(operation=advance, func=command)
