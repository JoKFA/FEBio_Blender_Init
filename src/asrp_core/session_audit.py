"""Rebuild a verified live state's inputs and arrays without running the solver."""

import io
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

from asrp_core import (
    build,
    results,
    segment,
    session_checks,
    session_records,
    sessions,
    solver_settings,
)
from asrp_core import revision_store as store
from asrp_core import scene_v2 as v2
from asrp_core import session_results as sr
from asrp_core.backends import session_febio as backend
from asrp_core.revision_store import RevisionError


def _same(expected, actual, at, message):
    if store.canonical(expected) != store.canonical(actual):
        raise RevisionError("invalid", message, sr._first_difference(expected, actual, at))


def _parent_input(folder, child):
    parent_id = child["parent_state_id"]
    if parent_id is None:
        return None
    v2.require(v2.digest(parent_id) and parent_id != folder.name, "state.json#/identity/parent_state_id")
    base = f"states/{parent_id}"
    parent_folder = store.resolved_under(folder.parent.parent, base)
    try:
        parent = sr.read_identity(parent_folder)
        if sr.digest(parent) != parent_id:
            raise RevisionError("digest_mismatch", "Parent identity differs from its published ID", "state.json")
        for field in ("session_id", "build_id", "scene", "output_plan_sha256", "policy"):
            v2.require(parent[field] == child[field], f"state.json#/identity/{field}", "Parent belongs to another lineage")
        raw = results.read_member(parent_folder, "input.json")
        store.verify_digest(raw, parent["input_sha256"], "input.json")
        return store.strict_json(raw, "input.json")
    except RevisionError as exc:
        details = exc.details
        raise RevisionError(details["code"], details["message"], f"{base}/{details['at']}",
                            details["expected"], details["actual"]) from exc


def _replay(folder, snapshot, meta, identity, attempt):
    prior = _parent_input(folder, identity)
    effective, ignored = segment.resolve(results.read_member(folder, "segment.json"), "segment.json", snapshot, prior)
    settings = dict(solver_settings=meta["solver_settings"], segment_settings=dict(
        interpolation=effective["interpolation"], smooth_samples_per_substep=solver_settings.SMOOTH_SAMPLES_PER_SUBSTEP))
    _same(settings, attempt["settings"], "attempt.json#/settings", "Settings differ from the session and segment")
    _same(ignored, attempt["ignored_channels"], "attempt.json#/ignored_channels", "Ignored channels differ from the segment")
    plan = backend.output_plan(snapshot, meta["output_plan"])
    _same(plan, results.read_json_member(folder, "output_plan.json"), "output_plan.json#", "Output plan differs from the build")
    files = session_records.solver_files(plan)
    _same(sorted(files.items()), sorted((ref["path"], ref["format"]) for ref in attempt["solver_files"]),
          "attempt.json#/solver_files", "Solver evidence differs from the output plan")
    tracks, rigid, controllers, samples = backend.plan_segment(snapshot, effective, settings, prior)
    effective.update(curves=samples["curves"], must_points=samples["must_points"])
    _same(effective, results.read_json_member(folder, "input.json"), "input.json#", "Effective input differs from the segment")
    _same(samples, results.read_json_member(folder, "samples.json"), "samples.json#", "Samples differ from the rebuilt curves")
    return effective, plan, tracks, rigid, controllers


def _solver_observations(folder, snapshot, effective, plan, attempt):
    first, last = effective["start_frame"], effective["end_frame"]
    fps = snapshot.record["physical"]["values"]["fps"]
    converged, archive_steps = session_records.solve_log(folder / "model.log", attempt["exit_code"], last, fps, backend.ARCHIVE)
    if archive_steps != attempt["archive_steps"]:
        raise RevisionError("solver_failed", "Log restart writes differ from those recorded at publication",
                            "model.log#/archive_steps", attempt["archive_steps"], archive_steps)
    _same(attempt["converged_times"], converged, "model.log#/converged_times", "Log convergence differs from the attempt")
    measured, facts = session_records.observations(folder, plan, first, last, fps)
    _same(attempt["records"], facts, "attempt.json#/records", "Observation timelines differ from the raw solver records")
    return measured


def _compare_layers(folder, manifest, frames, tracks, layers):
    for i, track in enumerate(manifest["rigid_tracks"]):
        _same(tracks[track["object_id"]], track["transforms"], f"results.json#/rigid_tracks/{i}/transforms",
              "Rigid transforms differ from the replayed motion")
    for stream in manifest["streams"]:
        if not stream["available"]:
            continue
        path = stream["array"]["path"]
        actual = np.load(io.BytesIO(results.read_member(folder, path)), allow_pickle=False)
        expected = layers[stream["object_id"], stream["surface_id"]][stream["layer"]]
        v2.require(actual.dtype == np.float64 and expected.shape == actual.shape, path, "Recomputed array format differs")
        equal = expected.view(np.uint64) == actual.view(np.uint64)
        if not equal.all():
            row, vertex, axis = np.unravel_index(equal.argmin(), expected.shape)
            raise RevisionError("invalid", "Array differs from results recomputed from positions.txt and the sealed input",
                                f"{path}#/frames/{frames[row]}/{vertex}/{axis}",
                                float(expected[row, vertex, axis]), float(actual[row, vertex, axis]))


def _compare_model(folder, snapshot, effective, plan, rigid, controllers, settings):
    with tempfile.TemporaryDirectory(prefix="asrp-audit-") as scratch:
        source = Path(scratch) / "model.feb"
        backend.write(source, snapshot, effective, settings["values"], plan, rigid, controllers,
                      root=effective["initialization"] is not None)
        expected, actual = source.read_bytes(), results.read_member(folder, "model.feb")
    if expected != actual:
        first = next((i for i, pair in enumerate(zip(expected, actual)) if pair[0] != pair[1]),
                     min(len(expected), len(actual)))
        raise RevisionError("invalid", "Rewritten FEBio input differs at byte " + str(first), "model.feb")


def _verified_context(folder):
    session = folder.parent.parent
    meta = results.read_json_member(session, "session.json")
    if meta.get("format") != sr.WRITER:
        raise RevisionError("unsupported_format", "Unsupported session", "session.json#/format", sr.WRITER,
                            meta.get("format"))
    sessions._check_policy(meta, sr.READABLE_POLICIES)  # an old policy this program reads is audited by its own rules
    sessions._check_seal(meta)
    identity = sr.read_identity(folder)
    _same(meta["scene"], identity["scene"], "session.json#/scene", "Session and state name different scenes")
    v2.require(identity["policy"] == meta["policy"], "state.json#/identity/policy")

    record = results.read_json_member(session / "build", build.NAME)
    if record.get("format") != build.FORMAT:  # R-2: another build format cannot be rewritten here, which is no tamper
        raise RevisionError("unsupported", "Deep audit reads only the build format of this program",
                            "build.json#/format", build.FORMAT, record.get("format"))
    writer = record["backend"].get("writer_version")
    if writer != build.WRITER:
        raise RevisionError("unsupported", "FEBio writer_version differs from the one used to publish the state",
                            "build.json#/backend/writer_version", build.WRITER, writer)
    attempt = results.read_json_member(folder, "attempt.json")
    if attempt.get("numpy_version") != np.__version__:
        raise RevisionError("unsupported", "Deep audit requires the recorded numpy version",
                            "attempt.json#/numpy_version", np.__version__, attempt.get("numpy_version"))
    return session, meta, identity, attempt


def verify(target, manifest, *, started=None):
    if manifest["subject"]["kind"] != sr.LIVE:
        raise RevisionError("unsupported", "Deep audit needs the live session state with its build and solver inputs",
                            "results.json#/subject/kind")
    start = time.monotonic() if started is None else started

    def progress(stage):
        if time.monotonic() - start >= 10:
            print(f"Deep audit: {stage}", file=sys.stderr, flush=True)

    named = target.name.casefold() == results.RESULTS_NAME  # a folder called results.json is a folder (results.py)
    file = named and (target.is_symlink() or target.is_junction() or not target.is_dir())
    folder = (target.parent if file else target).resolve()
    session, meta, identity, attempt = _verified_context(folder)
    progress("verifying the build")
    snapshot = build.load(session / "build")
    v2.require(snapshot.record["build_id"] == identity["build_id"], "build.json#/build_id", "Build changed during audit")
    progress("replaying the segment and reading solver records")
    effective, plan, tracks, rigid, controllers = _replay(folder, snapshot, meta, identity, attempt)
    measured = _solver_observations(folder, snapshot, effective, plan, attempt)
    progress("recomputing result layers and checks")
    frames, bodies, columns, positions, nodes, layers = sr.project(snapshot, effective, tracks, plan, measured)
    _compare_layers(folder, manifest, frames, bodies, layers)
    try:  # the rules the session pinned (and its states were judged by), not this program's current ones
        report = session_checks.evaluate(snapshot, effective, frames, columns, positions, nodes, bodies, layers,
                                         policy=meta["policy"])
    except RevisionError as exc:
        raise RevisionError("invalid", "Checks recomputed from positions.txt failed: " + exc.details["message"],
                            exc.details["at"]) from exc
    _same(report, results.read_json_member(folder, "checks.json"), "checks.json#", "Checks differ from positions.txt")
    progress("rewriting the FEBio input")
    _compare_model(folder, snapshot, effective, plan, rigid, controllers, meta["solver_settings"])
