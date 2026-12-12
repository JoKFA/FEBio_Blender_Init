"""Create a pinned simulation session and advance one segment in a private work directory."""

import os
import shutil
import struct
import sys
import tempfile
import time
from pathlib import Path
from uuid import uuid4

import numpy as np

from asrp_core import (
    build,
    febio,
    results,
    run,
    segment,
    session_checks,
    session_records,
    session_store,
    session_tree,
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
# What `session create` seals in session.json#/seal and `advance` and `clear-archive` check before they act (3.2).
SEALED = ("build_id", "output_plan", "policy", "solver_settings")
# The restart archive's structural check (pit 24): a FEBio 4.13 dump holds the state of every node of the model, so it
# is never shorter than one float64 3-vector per node the output plan observes. Measured: 1,827 bytes a node on the
# 404-node T-46 cube, 2,290 on the 197-node T-47 scene; a 64-byte file is refused.
ARCHIVE_BYTES_PER_NODE = 24
# Every FEBio 4.13 dump measured starts with int32 6, int32 5, "solid", then the float64 time it was dumped at, which
# for the final dump equals end_frame / fps exactly (six dumps of three root/child chains, difference 0.0).
DUMP_HEAD = struct.pack("<ii", 6, 5) + b"solid"
DUMP_TIME_TOLERANCE_S = 1e-9


def _seal(meta):
    return sr.digest({key: meta[key] for key in SEALED})


def _check_seal(meta):
    """The locked members of session.json as `session create` sealed them: an edit after create would make every
    later state run with other settings than the ones its identity records. A member that is gone is as much a change
    as an edited one (G-41)."""
    if any(key not in meta for key in SEALED) or meta.get("seal") != _seal(meta):
        raise RevisionError("digest_mismatch", "session.json differs from what session create sealed",
                            "session.json#/solver_settings")


def _check_policy(meta, allowed):
    """Never judged by this program's own rules in place of the pinned ones; a missing policy is the seal's refusal
    (G-41). Both writers check it after the format and before the build is read (3.2, G-49): `advance` takes only
    `sr.ADVANCEABLE_POLICIES`, `clear-archive` and the deep audit every one this program reads."""
    if "policy" not in meta or meta["policy"] in allowed:
        return
    if meta["policy"] in sr.READABLE_POLICIES:
        raise RevisionError("unsupported", f"The session is pinned to the check rules {meta['policy']}, which this "
                            "program reads but no longer advances: re-create the session (session create) to go on",
                            "session.json#/policy", list(allowed), meta["policy"])
    raise RevisionError("unsupported", "The session is pinned to submission rules this program does not have",
                        "session.json#/policy", list(allowed), meta["policy"])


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
    given, declared = None, {}
    if args.settings is not None:
        given, declared = solver_settings.read_file(args.settings.resolve(), interpolation=False)
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent, prefix=".session-") as temp:
        stage = Path(temp) / "session"
        created = build.create(root, args.revision, args.profile, stage / "build", args.expect_store_id)
        settings = solver_settings.resolve(store.read_manifest(root, args.revision), declared,
                                           **_env(exe, args.threads))
        if given is not None:
            (stage / solver_settings.FILE_NAME).write_bytes(given)
        sid = str(uuid4())
        source = dict(revision=args.revision, store_id=created["store_id"], format=v2.FORMAT)
        meta = dict(format="asrp-session/1", session_id=sid, scene=source, build="build/build.json",
                    build_id=created["build_id"], solver_settings=settings, policy=sr.POLICY,
                    output_plan="comparison" if args.comparison else "ordinary")
        sr.put(stage, "session.json", dict(meta, seal=_seal(meta)))
        sr.put(stage, session_store.CURRENT, dict(format=session_store.CURRENT_FORMAT, session_id=sid, state_id=None))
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


def _parent(root, parent_id, snapshot):
    """The parent state, read whole by the reader of a live state with the build `advance` already verified, and
    the effective input it sealed."""
    if parent_id == "root":
        return None, None
    v2.require(v2.digest(parent_id), "--parent", "Expected root or a published state ID")
    folder = store.resolved_under(root, "states/" + parent_id)
    if not folder.is_dir():
        raise RevisionError("missing", "Parent state is absent", "--parent")
    _, effective = sr.read_live(folder, snapshot)
    return folder, effective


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


def _run(attempt, exe, source, root, threads, timeout, first, last, fps):
    folder = attempt.folder
    args = febio.command(source.name, "model.log", backend.PLOT, exe)
    args += ["-dump=2", backend.ARCHIVE] if root else ["-dump=2"]
    if not root:
        args[1] = "-r"
    start = time.monotonic()
    # Keep console output outside FEBio's working directory: on entry, a restart sees exactly three files.
    with attempt.console.open("wb") as console, febio.launch(args, folder, console, threads) as proc:
        try:
            attempt.solver_started(proc.pid)
            last_seen = None
            while proc.poll() is None:
                if time.monotonic() - start >= timeout:
                    raise RevisionError("solver_failed", "Solver timed out", "--timeout")
                reached = febio.time_reached(folder / "model.log")
                if reached is not None:
                    frame = min(last, int(reached * fps + 0.0001))
                    if frame > first and frame != last_seen:
                        attempt.phase("solving", frame)
                        last_seen = frame
                time.sleep(run.POLL_SECONDS)
        except (Exception, KeyboardInterrupt):
            if proc.poll() is None:
                try:
                    febio.kill_tree(proc)
                except (OSError, RuntimeError) as exc:
                    attempt.solver_stop_failed(exc)
            raise
        finally:
            if proc.poll() is not None:
                attempt.solver_stopped()
    times, archive_steps = session_records.solve_log(folder / "model.log", proc.returncode, last, fps, backend.ARCHIVE)
    return dict(febio_args=args[1:], exit_code=proc.returncode, converged_times=times, archive_steps=archive_steps,
                wall_seconds=time.monotonic() - start, febio_version=febio.version(folder / "model.log"))


def _seal_cache(folder, parent, output, end_s):
    cache = {}
    for name in (backend.ARCHIVE, backend.PLOT):
        if not (folder / name).is_file() or not (folder / name).stat().st_size:
            raise RevisionError("solver_failed", "Missing restart output " + name, "model.log")
    least, size = ARCHIVE_BYTES_PER_NODE * len(output["positions"]), (folder / backend.ARCHIVE).stat().st_size
    if size < least:
        raise RevisionError("solver_failed", "The restart archive is too short to be a FEBio dump of this model",
                            "model.log", least, size)
    with open(folder / backend.ARCHIVE, "rb") as archive:
        head = archive.read(len(DUMP_HEAD) + 8)
    if not head.startswith(DUMP_HEAD) or len(head) < len(DUMP_HEAD) + 8:
        raise RevisionError("solver_failed", "The restart archive does not start like a FEBio dump", "model.log")
    (dumped,) = struct.unpack("<d", head[len(DUMP_HEAD):])
    if not abs(dumped - end_s) <= DUMP_TIME_TOLERANCE_S:
        raise RevisionError("solver_failed", "The restart archive was not dumped at the segment's end time",
                            "model.log", end_s, dumped)
    for key, name in (("archive", backend.ARCHIVE), ("plot", backend.PLOT)):
        (folder / "cache").mkdir(exist_ok=True)
        (folder / name).rename(folder / "cache" / name)
        ref = sr.file_ref(folder, "cache/" + name, key)
        cache[key] = {k: ref[k] for k in ("path", "bytes", "sha256")}
    if parent:
        if cache["plot"] != results.read_json_member(parent, "state.json")["cache"]["plot"]:
            raise RevisionError("solver_failed", "The restart changed its inherited plot", "model.log")
        (folder / backend.PARENT).unlink()
    return cache


def _session(args):
    session = args.session.resolve()
    meta = results.read_json_member(session, "session.json")
    if meta["format"] != "asrp-session/1":
        raise RevisionError("unsupported_format", "Unsupported session", "session.json#/format")
    return session, meta


def advance(args):
    # the rule `session create` applies to --out, before anything is read: a moved session may break it (2.9)
    where = str(args.session.resolve())
    v2.require(where.isascii(), "SESSION", "The session needs an ASCII path")
    v2.require(len(where) <= MAX_OUT_PATH, "SESSION",
               f"The session's full path is longer than {MAX_OUT_PATH} characters", actual=len(where))
    session, meta = _session(args)
    with session_store.writer(session):
        return _advance(session, meta, args)


def _reuse(session, meta, ident, state_id, snapshot):
    """An identical request that was already published: verify the whole state, make it current, start no solver. A
    state that no longer matches its own digests is refused and left as it is, never computed over."""
    read, _ = sr.read_live(session_store.state_folder(session, state_id), snapshot)
    session_store.set_current(session, meta["session_id"], state_id)
    # A writer killed between its two publication steps left its progress file saying `publishing`; this request
    # finished its work, and the lock says no writer is alive.
    (session / "work" / "active.json").unlink(missing_ok=True)
    return dict(state_id=state_id, session_id=meta["session_id"], parent_state_id=ident["parent_state_id"],
                results=f"states/{state_id}/results.json", results_sha256=read.sha256, reused=True,
                warnings=sorted({w["code"] for w in read.manifest["status"]["warnings"]}))


def _advance(session, meta, args):
    v2.require(v2.number(args.timeout) and args.timeout > 0, "--timeout")
    _check_policy(meta, sr.ADVANCEABLE_POLICIES)
    snapshot = build.load(session / "build")  # reads and verifies only: the build's own refusal comes first
    _check_seal(meta)  # before the solver, a reuse or the parent's cache is touched
    if snapshot.record["build_id"] != meta["build_id"]:
        raise RevisionError("digest_mismatch", "Session build differs", "build.json#/build_id")
    exe = _exe()
    locked = meta["solver_settings"]
    _check_env(locked["environment"], exe)
    parent, prior = _parent(session, args.parent, snapshot)
    target = args.segment.resolve()  # a link is read where it points; errors keep the name the caller gave
    try:
        raw = results.read_member(target.parent, target.name)
    except RevisionError as exc:
        exc.details["at"] = args.segment.name
        raise
    effective, ignored = segment.resolve(raw, args.segment.name, snapshot, prior)
    root = parent is None
    mode = meta["output_plan"]
    v2.require(mode in ("ordinary", "comparison"), "session.json#/output_plan")
    output = backend.output_plan(snapshot, mode)
    if parent and output != results.read_json_member(parent, "output_plan.json"):
        raise RevisionError("digest_mismatch", "Parent output plan differs", "output_plan.json")
    settings = dict(solver_settings=locked, segment_settings=dict(interpolation=effective["interpolation"],
                    smooth_samples_per_substep=solver_settings.SMOOTH_SAMPLES_PER_SUBSTEP))
    tracks, rigid, controllers, samples = backend.plan_segment(snapshot, effective, settings, prior)
    effective.update(curves=samples["curves"], must_points=samples["must_points"])
    ident = dict(version=1, session_id=meta["session_id"], parent_state_id=None if root else args.parent,
                 build_id=meta["build_id"], scene=sr.scene_of(snapshot.record), input_sha256=sr.digest(effective),
                 settings_sha256=sr.digest(settings), output_plan_sha256=sr.digest(output), policy=meta["policy"])
    state_id = sr.digest(ident)
    # work/ is touched only after every pre-flight check above (environment, parent, segment) has passed
    order = session_store.prune_attempts(session, meta["session_id"])
    if os.path.lexists(session_store.state_folder(session, state_id)):
        # before the parent's cache is looked at: reuse needs none
        return _reuse(session, meta, ident, state_id, snapshot)
    first, last = effective["start_frame"], effective["end_frame"]
    fps = snapshot.record["physical"]["values"]["fps"]
    attempt = session_store.Attempt(session, meta["session_id"], last, order, getattr(args, "report", None))
    folder, progress = attempt.folder, attempt.phase
    try:
        progress("preparing")
        if parent:
            _copy_cache(parent, folder)
        source = folder / ("model.feb" if root else "continue.rst")
        backend.write(source, snapshot, effective, locked["values"], output, rigid, controllers, root=root)
        progress("solving")
        solved = _run(attempt, exe, source, root, locked["environment"]["threads_requested"], args.timeout, first, last, fps)
        progress("checking", last)
        cache = _seal_cache(folder, parent, output, last / fps)
        measured, facts = session_records.observations(folder, output, first, last, fps)
        frames, bodies, columns, positions, nodes, layers = sr.project(snapshot, effective, tracks, output, measured)
        report = session_checks.evaluate(snapshot, effective, frames, columns, positions, nodes, bodies, layers,
                                         policy=meta["policy"])
        if not root:
            source.rename(folder / "model.feb")
        (folder / "segment.json").write_bytes(raw)
        # The solver's own files stay in the live state and are no part of an exported one; their digests are kept
        # here, in an evidence file, so a live state is still verified whole.
        kept = session_records.solver_files(output)
        solved.update(attempt_id=attempt.id, settings=settings, records=facts, ignored_channels=ignored,
                      numpy_version=np.__version__,
                      solver_files=[sr.file_ref(folder, name, fmt) for name, fmt in sorted(kept.items())])
        for name, doc in (("input", effective), ("samples", samples), ("checks", report), ("output_plan", output),
                          ("attempt", solved), ("state", dict(format=sr.STATE_FORMAT, identity=ident, cache=cache))):
            sr.put(folder, name + ".json", doc)
        sha = sr.publish_manifest(folder, snapshot, ident, frames, bodies, layers, report["warnings"],
                                  sr.evidence_formats(meta["policy"]))
        progress("publishing", last)
        attempt.publish(session, state_id)
        session_store.set_current(session, meta["session_id"], state_id)
        attempt.finish()
    except KeyboardInterrupt as exc:
        attempt.fail("cancelled", exc)
        raise
    except Exception as exc:
        attempt.fail("failed", exc)
        raise
    return dict(state_id=state_id, session_id=meta["session_id"], parent_state_id=ident["parent_state_id"],
                results=f"states/{state_id}/results.json", results_sha256=sha, reused=False,
                warnings=sorted({w["code"] for w in report["warnings"]}))


def clear_archive(args):
    """Delete the restart cache of one published state. The results, the identity and the pointer stay; the state can
    no longer be continued from. Its digests are not checked: clearing is the remedy for a damaged cache."""
    session, meta = _session(args)
    with session_store.writer(session):
        # Before anything is removed, in `advance`'s order (format, policy, build, seal, build id): the session's
        # build and the state are what this program reads. The cache bytes are not looked at. A session pinned to
        # any policy this program reads is cleared (an old one cannot be advanced, but its cache can still go).
        _check_policy(meta, sr.READABLE_POLICIES)
        record = results.read_json_member(session / "build", build.NAME)
        if record.get("format") != build.FORMAT:
            raise RevisionError("unsupported_format", "Unsupported build", "build.json#/format", build.FORMAT,
                                record.get("format"))
        _check_seal(meta)
        if (record.get("build_id") != meta["build_id"]
                or sr.digest({k: v for k, v in record.items() if k != "build_id"}) != meta["build_id"]):
            raise RevisionError("digest_mismatch", "Session build differs", "build.json#/build_id")
        v2.require(v2.digest(args.state), "--state", "Expected a published state ID")
        folder = session_store.state_folder(session, args.state)
        if not folder.is_dir():
            raise RevisionError("missing", "No such published state in this session", "--state")
        identity = sr.read_identity(folder)
        if (sr.digest(identity) != args.state or identity["session_id"] != meta["session_id"]
                or identity["build_id"] != meta["build_id"]):
            raise RevisionError("digest_mismatch", "State identity differs from the session or its published name",
                                "state.json#/identity")
        if os.path.lexists(session / "work"):  # a removed work/ holds no attempt to prune; clear_cache remakes it
            session_store.prune_attempts(session, meta["session_id"])
        removed = session_store.clear_cache(session, folder)
    return dict(removed=removed, session_id=meta["session_id"], state_id=args.state)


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
    start.add_argument("--settings", type=Path)
    start.set_defaults(operation=create, func=command)
    step = ops.add_parser("advance", allow_abbrev=False)
    step.add_argument("session", type=Path)
    step.add_argument("--segment", required=True, type=Path)
    step.add_argument("--parent", required=True)
    step.add_argument("--timeout", type=float, default=3600)
    step.set_defaults(operation=advance, func=command)
    clear = ops.add_parser("clear-archive", allow_abbrev=False)
    clear.add_argument("session", type=Path)
    clear.add_argument("--state", required=True)
    clear.set_defaults(operation=clear_archive, func=command)
    listing = ops.add_parser("list-states", allow_abbrev=False)
    listing.add_argument("session", type=Path)
    listing.set_defaults(operation=session_tree.list_states, func=command)
