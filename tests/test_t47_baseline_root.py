"""T-47 slice 2, heavy tier: the sealed lips-ours baseline computed as ONE session root (real asset, real FEBio 4.13).

Like tests/test_t46_real.py, everything is read where it lives (local_paths.baselines()); nothing is copied into the
repo, and without the sealed baseline or FEBio the test prints `NOT VERIFIED: <what>` and skips (the main session runs
it). The sealed `inputs/` scene -> `scene migrate-v1` -> `session create --profile legacy-v1 --threads 1` -> one root
segment made from the sealed `trajectory.json` (start 0, end frames - 1, its settle window as a gravity initialization,
or non_neutral when it has none; its direct driver channels; its landmarks per name) -> `session advance --parent root`.

Judged against the sealed arrays, not against any output of the new code: the tissue's `physics` and `final` layers,
every frame, within 1e-9 mm (tools/baseline.py read_display / worst_difference, as T-46 does).
"""

import json
from pathlib import Path

import baseline as sealed_tool
import c02_support as c
import local_paths
import numpy as np
import pytest
import t46_scene as t
import t47_session as ts

from asrp_core import doctor
from asrp_core import scene as sc

CASE = "lips-ours"
TOL = 1e-9


def not_verified(what: str):
    print(f"NOT VERIFIED: {what}")
    pytest.skip(f"NOT VERIFIED: {what}; " + local_paths.HOW_TO_SET)


def segment_from_trajectory(trajectory: dict, derived: set[str]) -> dict:
    frames = trajectory["frames"]
    settle = int(trajectory.get("settle_until_frame") or 0)
    init = {"kind": "gravity", "settle_until_frame": settle} if settle >= 1 else {"kind": "non_neutral"}
    drivers = {name: rows for name, rows in trajectory["drivers"].items() if name not in derived}
    landmarks = {}
    if trajectory.get("landmarks"):
        names = trajectory["landmarks"]["names"]
        per_frame = trajectory["landmarks"]["translations_mm"]
        landmarks = {name: [per_frame[f][i] for f in range(frames)] for i, name in enumerate(names)}
    return ts.segment(0, frames - 1, fps=trajectory["fps"], initialization=init, drivers=drivers, landmarks=landmarks)


def test_lips_ours_as_one_session_root_matches_the_sealed_arrays(tmp_path):
    root = local_paths.baselines()
    if root is None or not (root / CASE / "baseline.json").is_file():
        not_verified(f"the sealed baseline {CASE}")
    try:
        doctor.febio_exe()
    except FileNotFoundError:
        not_verified("FEBio 4.13 (febio4.exe)")
    sealed = root / CASE
    inputs = sealed / "inputs"
    trajectory = json.loads((inputs / "trajectory.json").read_text(encoding="utf-8"))
    scene = sc.load(inputs / "scene.json")
    derived = {d.name for d in scene.drivers if d.blend is not None}
    dropped = sorted(set(trajectory["drivers"]) & derived)
    print(f"[{CASE}] {trajectory['frames']} frames at {trajectory['fps']} fps; derived channels left to the session: "
          f"{dropped}")
    segment = ts.write_segment(tmp_path, "lips_root.json", segment_from_trajectory(trajectory, derived))

    store = tmp_path / "store"
    revision = c.imported(c.cli("scene", "migrate-v1", inputs, "--store", store, timeout=3600))["revision"]
    session = tmp_path / "session"
    # slice 3 (card change (7), G-17): the migration puts the substeps (and rhoi, interpolation when declared) into
    # scene.json#/session_defaults, never into scene.json#/solver; the session takes them from there, no --settings
    migrated = json.loads((store / "scenes" / revision / "scene.json").read_bytes())
    moved = ("substeps_per_frame", "numerical_damping_rhoi", "motion_between_frames")
    assert not set(moved) & set(migrated["solver"]), sorted(migrated["solver"])
    declared = {k: getattr(scene.solver, k).value for k in moved if getattr(scene.solver, k, None) is not None}
    assert "substeps_per_frame" in declared, "the lips scene declares its substeps (the baseline was run with them)"
    assert {k: v["value"] for k, v in migrated["session_defaults"].items()} == declared
    c.ok(c.cli("session", "create", revision, "--store", store, "--profile", "legacy-v1", "--out", session,
               "--threads", "1", timeout=3600))
    locked = json.loads((session / "session.json").read_bytes())["solver_settings"]
    assert locked["values"]["substeps_per_frame"] == declared["substeps_per_frame"]
    assert locked["sources"]["substeps_per_frame"] == {"from": "scene",
                                                       "pointer": "scene.json#/session_defaults/substeps_per_frame"}
    proc = c.cli("session", "advance", session, "--parent", "root", "--segment", segment, timeout=7200)
    out = c.ok(proc)
    state = Path(session) / out["results"]
    manifest = json.loads(state.read_bytes())
    tissue = t.tissue_id(revision, store)
    for layer in ("physics", "final"):
        found = [s for s in manifest["streams"] if s["object_id"] == tissue and s["layer"] == layer and s["available"]]
        assert len(found) == 1, layer
        new = sealed_tool.read_display(state.parent / found[0]["array"]["path"])
        old = sealed_tool.read_display(sealed / sealed_tool.display_path(layer))
        assert new.shape == old.shape, (layer, new.shape, old.shape)
        maximum, worst = sealed_tool.worst_difference(old, new)
        print(f"[{CASE}] session root {layer}: max |new - sealed| = {maximum:.3e} mm  worst {worst}")
        assert np.isfinite(maximum) and maximum <= TOL, (layer, maximum, worst)


NEUTRAL_FRAMES = 15  # card acceptance 6: frames 0 to 14


def test_lips_ours_session_root_equals_a_cold_start_for_frames_0_to_14(tmp_path):
    """Card acceptance 6, the real-lips leg (the main session runs it; NOT VERIFIED without the sealed inputs or
    FEBio): the first 15 frames of the sealed trajectory (its settle window cut to at most frame 14) as a session root
    and as `asrp run --candidate-build`, same scene, same environment; every stream both publish, frames 0..14,
    within 1e-9 mm."""
    root = local_paths.baselines()
    if root is None or not (root / CASE / "baseline.json").is_file():
        not_verified(f"the sealed baseline {CASE}")
    try:
        doctor.febio_exe()
    except FileNotFoundError:
        not_verified("FEBio 4.13 (febio4.exe)")
    inputs = root / CASE / "inputs"
    full = json.loads((inputs / "trajectory.json").read_text(encoding="utf-8"))
    cut = dict(full, frames=NEUTRAL_FRAMES, drivers={k: v[:NEUTRAL_FRAMES] for k, v in full["drivers"].items()})
    if full.get("landmarks"):
        cut["landmarks"] = dict(full["landmarks"], translations_mm=full["landmarks"]["translations_mm"][:NEUTRAL_FRAMES])
    if full.get("settle_until_frame"):
        cut["settle_until_frame"] = min(int(full["settle_until_frame"]), NEUTRAL_FRAMES - 1)
    scene = sc.load(inputs / "scene.json")
    derived = {d.name for d in scene.drivers if d.blend is not None}
    doc = segment_from_trajectory(cut, derived)
    if doc["initialization"]["kind"] != "gravity":
        not_verified("a lips trajectory with a settle window (the cold reference needs one for the same input)")
    store = tmp_path / "store"
    revision = c.imported(c.cli("scene", "migrate-v1", inputs, "--store", store, timeout=3600))["revision"]
    session = tmp_path / "session"
    c.ok(c.cli("session", "create", revision, "--store", store, "--profile", "legacy-v1", "--out", session,
               "--threads", "1", timeout=3600))
    out = c.ok(c.cli("session", "advance", session, "--parent", "root", "--segment",
                     ts.write_segment(tmp_path, "root.json", doc), timeout=7200))
    names = cut["landmarks"]["names"] if cut.get("landmarks") else []
    traj = dict(ts.trajectory_of_root(doc, names), drivers=cut["drivers"])  # the derived channels as sealed
    cold = ts.cold_start(revision, store, "legacy-v1", traj, tmp_path / "cold", {}, timeout=7200)
    worst, where = ts.worst_against_cold(Path(session) / out["results"], cold, NEUTRAL_FRAMES)
    print(f"[{CASE}] session root vs cold start, frames 0..{NEUTRAL_FRAMES - 1}: worst {worst:.3e} mm at {where}")
    assert worst <= TOL
