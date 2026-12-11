"""T-47 judge tests for the cross-family outside review (E:/audit/asrp_t47/tmp_sol/OUTSIDE_REVIEW.md) and the main
session's rulings on it (GAP_RULINGS G-22 to G-30), and for the owner's two later reviews of 9747820 (two added reviews; G-31 to
G-34 and G-36 to G-38; E:/audit/asrp_t47/in/AGY_REVIEW.md). Heavy tier as a whole file (stand-in sessions, a few seconds
each).

Written before the fix by someone who does not write it. Each test fails on 8d19e3a for the reviewer's reason. Sources
of every expected value: docs/architecture/store-and-results-interface.md 2.9, 2.10, 3.1 ("刚体转动", the root rules,
"未知通道"), 3.2 (state identity, progress file); sessions-and-results.md; the rulings; and hand arithmetic, never the
code's output:
- G-22: a row whose only difference from the identity is in its last row has the identity as its effective pose;
- G-23: known axes and hand angles: a turn about x by atan2(s, c) for the six-decimal pair (c, s) = (-0.999998,
  0.001745) (the nearest rotation of a scaled planar rotation keeps its angle), pi/2 and pi for the exact integer
  matrices of a quarter and a half turn about x, and the page's step rule (|w_f - w_(f-1)| < pi) for 170 -> 190 degrees;
- G-24: hand-built manifests (a stream removed, a stream's `base` changed, two rest descriptors swapped, a warning
  added);
- G-26: the token rule from string formatting: format(t, ".9g") and half a unit of its last digit;
- G-30: -0.0 is 0.0;
- G-31: the stand-in sags the free tissue by exactly what its spec says, so a sag far from the page's estimate
  (`ts.expected_sag_mm`) is built by the spec and "no gravity effect" by a sag of 0;
- G-33: the reason is the text of a hand-written FEBio error box; the 6-digit end time is judged against
  `format(t, ".6g")` with half a unit of its last digit;
- G-36: hand-edited manifests; G-37: a hand-edited session.json; G-38: a log whose converged times swap or repeat, and
  64 pseudo-random bytes where the restart archive should be.

The solver is tests/t47_standin.py. It ignores a rigid BC's multiplier (FEBio would scale the curve), which does not
matter here: the G-27 tests require the refusal before any solver starts.
"""

import copy
import dataclasses
import json
import math
import os
import re
import subprocess
import sys
from pathlib import Path

import c02_support as c
import numpy as np
import pytest
import t46_scene as t46
import t47_session as ts
import test_t47_session as s2

from asrp_core import segment, session_records, trajectory
from asrp_core.revision_store import RevisionError

PI = math.pi
CO, SI = -0.999998, 0.001745  # cos and sin of 179.9 degrees, rounded to six decimals (the review's pose)
TURN = math.atan2(SI, CO)  # the angle of that pose: about 179.9000188 degrees
GUARD = "retired reader requested by the test"


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    return ts.shared_world(tmp_path_factory)


@pytest.fixture(scope="module")
def plain(tmp_path_factory):
    """The same hanging cube without the derived `corner` (no blend: a blend cannot scale a half turn)."""
    return ts.make_world(tmp_path_factory.mktemp("t47rvp"), corner=False)


# --- helpers ------------------------------------------------------------------------------------------------------------


def fresh(w, tag: str) -> ts.Session:
    return ts.session(w, tag, chain=())


def rooted(w, tag: str) -> ts.Session:
    return ts.session(w, tag, chain=("root",))


def go(w, s, parent: str, doc, tag: str, **spec):
    """(process, segment file name, solver journal folder)."""
    path = ts.seg(w, tag, doc)
    proc, journal = ts.advance_in(w, s, parent, path, tag, **spec)
    return proc, path.name, journal


def moving_root(n: int = 4, **extra) -> dict:
    """A `non_neutral` root that slides the plate along x (0.05 mm a frame): a real motion with exact rotations."""
    return ts.segment(0, n, initialization={"kind": "non_neutral"},
                      drivers={"plate_drive": [ts.translation(0.05 * i, 0.0, 0.0) for i in range(n + 1)]}, **extra)


def about_pivot(r: np.ndarray, pivot=ts.PLATE_PIVOT) -> list[float]:
    """The 16 numbers of p' = R (p - pivot) + pivot (row-major), the translation computed from the given R."""
    p = np.asarray(pivot, dtype=float)
    m = np.eye(4)
    m[:3, :3] = r
    m[:3, 3] = p - r @ p
    return [float(x) for x in m.ravel()]


def rx(co: float, si: float) -> np.ndarray:
    return np.array([[1.0, 0.0, 0.0], [0.0, co, -si], [0.0, si, co]])


def sent_input(s) -> ts.Input:
    """The solver input of the newest attempt: the published state's, or the failed attempt's kept in work/."""
    found = sorted(Path(s.path).rglob("model.feb"), key=lambda p: p.stat().st_mtime)
    assert found, "no solver input was written"
    return ts.Input(found[-1])


def rotation_at(doc: ts.Input, body: str, frame: int, bcs=None) -> np.ndarray:
    """The rotation vector `doc` sends for `body` at an absolute frame. A restart input holds only its curves; the
    rigid BCs that name them come from the root input (`bcs`)."""
    bcs = bcs or doc.rigid_bcs()
    return np.array([ts.evaluate(doc.curves[bcs[("rb_" + body, dof)]], ts.frame_time(frame))
                     for dof in ("Ru", "Rv", "Rw")])


def rz(co: float, si: float) -> np.ndarray:
    return np.array([[co, -si, 0.0], [si, co, 0.0], [0.0, 0.0, 1.0]])


def hooked(code: str, *args, env: dict):
    """The real CLI in a child process, with `code` run first (a test-side hook; nothing in src is changed)."""
    program = "import sys\n" + code + "\nfrom asrp_core import cli\nsys.exit(cli.main(sys.argv[1:]))\n"
    return subprocess.run([sys.executable, "-B", "-c", program, *map(str, args)], cwd=c.REPO, env=c.env(env),
                          capture_output=True, text=True, encoding="utf-8", timeout=600)


def refused(proc, code: str, at: str | None = None) -> dict:
    err = c.error(proc)
    assert err["code"] == code, err
    if at is not None:
        assert err["at"] == at, err
    return err


def rewrite(path: Path, change) -> bytes:
    """Apply `change` to the JSON at `path`; returns the original bytes (to put back)."""
    original = path.read_bytes()
    doc = json.loads(original)
    change(doc)
    path.write_bytes(c.canonical(doc))
    return original


# --- G-22: one effective pose ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("label, index, value", [("last coefficient", 15, 1.0000005), ("last row x", 12, 5e-7)])
def test_g22_a_non_neutral_root_whose_effective_pose_never_moves_is_refused(world, label, index, value):
    """Review finding 1: a `non_neutral` root whose rows differ from the identity only in the last row (within the
    matrix rule's rounding) does not move; 3.1: refused `invalid` at `<segment>#/initialization` before any solver."""
    s = fresh(world, "g22a")
    r = list(ts.EYE)
    r[index] = value
    proc, name, journal = go(world, s, "root", ts.segment(0, 6, drivers={"plate_drive": [ts.EYE] + [r] * 6},
                                                           initialization={"kind": "non_neutral"}), f"g22a_{index}")
    err = refused(proc, "invalid", f"{name}#/initialization")
    assert "gravity" in err["message"], err
    assert ts.names(s) == [] and ts.calls(journal) == []


def test_g22_rows_that_differ_only_in_their_last_row_are_one_state(world):
    """3.1: every admitted row becomes its effective pose once, and the identity hashes the effective input, so a
    request whose rows 1..n carry a last row of 1e-7 rounding is the same state (reused, no solver)."""
    s = fresh(world, "g22b")
    exact = moving_root()
    out, _ = ts.advance_ok(world, s, "root", ts.seg(world, "g22b_exact", exact), "g22b_exact")
    rounded = json.loads(json.dumps(exact))
    for row in rounded["drivers"]["plate_drive"][1:]:
        row[12], row[15] = 3e-7, 1.0000004
    proc, _, journal = go(world, s, "root", rounded, "g22b_rounded")
    assert proc.returncode == 0, proc.stderr
    again = json.loads(proc.stdout)
    assert again["state_id"] == out["state_id"] and again["reused"] is True, again
    assert ts.calls(journal) == []


# --- G-23: the rotation FEBio receives ------------------------------------------------------------------------------------


def test_g23_a_rounded_179_9_degree_turn_is_sent_as_179_9_degrees_about_its_axis(world):
    """Review finding 2: the plate turns about x by the six-decimal rounded 179.9-degree pose. The rotation vector
    FEBio receives is (atan2(s, c), 0, 0) at every frame after 0 (hand: about 179.9000188 degrees; 8d19e3a sends
    156.95), and the state publishes: the hard-held tissue then follows the same turn the sealed pose describes."""
    s = fresh(world, "g23a")
    m = about_pivot(rx(CO, SI))
    proc, _, _ = go(world, s, "root", ts.segment(0, 3, initialization={"kind": "non_neutral"},
                                                  drivers={"plate_drive": [ts.EYE] + [m] * 3}), "g23a")
    doc = sent_input(s)
    for f in (1, 2, 3):
        w = rotation_at(doc, "plate", f)
        assert abs(w[0] - TURN) <= 1e-9 and abs(w[1]) <= 1e-9 and abs(w[2]) <= 1e-9, \
            (f, np.degrees(w).tolist(), math.degrees(TURN))
    assert proc.returncode == 0, proc.stderr


def test_g23_an_exact_half_turn_reached_in_two_quarter_steps_is_sent_as_pi_about_x(plain):
    """3.1 "刚体转动": a half turn is reached in steps smaller than pi; the exact quarter and half turns about x
    (integer matrices) are sent as (pi/2, 0, 0) and (pi, 0, 0), the half turn's sign taken from the frame before."""
    s = fresh(plain, "g23b")
    quarter = about_pivot(np.array([[1.0, 0.0, 0.0], [0.0, 0.0, -1.0], [0.0, 1.0, 0.0]]))
    half = about_pivot(np.diag([1.0, -1.0, -1.0]))
    proc, _, _ = go(plain, s, "root", ts.segment(0, 3, initialization={"kind": "non_neutral"},
                                                  drivers={"plate_drive": [ts.EYE, quarter, half, half]}), "g23b")
    assert proc.returncode == 0, proc.stderr
    doc = sent_input(s)
    for f, angle in ((1, PI / 2), (2, PI), (3, PI)):
        w = rotation_at(doc, "plate", f)
        assert abs(w[0] - angle) <= 1e-9 and abs(w[1]) <= 1e-9 and abs(w[2]) <= 1e-9, (f, w.tolist())


def test_g23_a_frame_step_across_the_half_turn_is_refused_at_its_row(plain):
    """3.1 "刚体转动": 170 degrees about x, then 190 (whose principal rotation vector is 170 degrees about -x): the
    step between the two vectors is 340 degrees, not below pi, so the row of frame 2 is refused before solving
    (8d19e3a accepts it: both angles are below its 179.94-degree limit)."""
    s = fresh(plain, "g23c")
    a, b = math.radians(170.0), math.radians(190.0)
    rows = [ts.EYE, about_pivot(rx(math.cos(a), math.sin(a))), about_pivot(rx(math.cos(b), math.sin(b)))]
    proc, name, journal = go(plain, s, "root", ts.segment(0, 2, initialization={"kind": "non_neutral"},
                                                          drivers={"plate_drive": rows}), "g23c")
    refused(proc, "invalid", f"{name}#/drivers/plate_drive/2")
    assert ts.names(s) == [] and ts.calls(journal) == []


def test_g23_a_half_turn_in_one_frame_from_rest_is_refused_at_its_row(plain):
    """3.1 "刚体转动": from rest straight to the half turn the two directions are equally near; the row is refused.
    (Guard: 8d19e3a refuses this row too, for its old near-180 limit; this pins that the page's rule keeps it.)"""
    s = fresh(plain, "g23d")
    half = about_pivot(np.diag([1.0, -1.0, -1.0]))
    proc, name, _ = go(plain, s, "root", ts.segment(0, 2, initialization={"kind": "non_neutral"},
                                                     drivers={"plate_drive": [ts.EYE, half, half]}), "g23d")
    refused(proc, "invalid", f"{name}#/drivers/plate_drive/1")


def test_g23_the_candidate_cold_start_sends_the_rounded_turn_as_179_9_degrees(tmp_path):
    """G-23: the candidate path shares the conversion. The T-46 cube's plate turns by the rounded 179.9-degree pose
    about x from frame 1 on; the written model.feb carries (atan2(s, c), 0, 0) for the plate."""
    v1 = t46.make_v1(tmp_path / "v1")
    store = tmp_path / "store"
    revision = t46.migrate(v1["folder"], store)["revision"]
    build = tmp_path / "build"
    t46.build(revision, store, build)
    motion = t46.make_motion(tmp_path)
    doc = trajectory.read(motion)
    m = about_pivot(rx(CO, SI), (0.0, 0.0, 0.0))
    doc = dataclasses.replace(doc, drivers={**doc.drivers, "plate_drive": [ts.EYE] + [m] * (t46.FRAMES - 1)})
    trajectory.write(motion, doc)
    proc = t46.candidate_run(build, motion, tmp_path / "runs", t46.standin(tmp_path), store=store)
    feb = sorted((tmp_path / "runs").rglob("*.feb"))
    assert feb, (proc.returncode, proc.stdout[-400:], proc.stderr[-400:])
    sent = ts.Input(feb[0])
    rb = [k for k in sent.rigid_bcs() if k[1] == "Ru" and "plate" in k[0]]
    assert len(rb) == 1, sent.rigid_bcs()
    curve = sent.curves[sent.rigid_bcs()[rb[0]]]
    for f in range(1, t46.FRAMES):
        got = ts.evaluate(curve, f / t46.FPS)
        assert abs(got - TURN) <= 1e-9, (f, math.degrees(got), math.degrees(TURN))


R2 = math.sqrt(0.5)  # cos and sin of 45 degrees
QUARTER_X = np.array([[1.0, 0.0, 0.0], [0.0, 0.0, -1.0], [0.0, 1.0, 0.0]])  # +90 degrees about x
MINUS_QUARTER_X = np.array([[1.0, 0.0, 0.0], [0.0, 0.0, 1.0], [0.0, -1.0, 0.0]])  # -90 degrees about x
HALF_X = np.diag([1.0, -1.0, -1.0])
HALF_Z = np.diag([-1.0, -1.0, 1.0])


def test_g23_a_blend_whose_reference_reaches_a_half_turn_in_a_root_is_refused_at_the_reference_row(world):
    """3.1 "刚体转动": `corner_drive` is half of `plate_drive` relative to `head`. With the head at rest the plate's own
    turn is the one scaled; the plate reaches the exact half turn about x at frame 2 (from the quarter, a legal step
    for the plate itself), which has no direction to halve: refused `invalid` at the reference driver's row in the
    segment file, `plate_drive/2`, before any solver."""
    s = fresh(world, "g23e")
    rows = [ts.EYE, about_pivot(QUARTER_X), about_pivot(HALF_X)]
    proc, name, journal = go(world, s, "root", ts.segment(0, 2, initialization={"kind": "non_neutral"},
                                                          drivers={"plate_drive": rows}), "g23e")
    refused(proc, "invalid", f"{name}#/drivers/plate_drive/2")
    assert ts.names(s) == [] and ts.calls(journal) == []


def test_g23_a_blend_whose_base_reaches_a_half_turn_in_a_child_points_at_the_row_the_child_wrote(world):
    """The child leaves the reference (`plate_drive`) out, so the plate holds its parent's end (rest), and turns the
    base `head` about z: 90 (the parent's end), 135, 180 degrees. The scaled turn head^-1 plate is then -180 degrees
    about z at row 2: no direction to halve, refused `invalid`. The page points a refusal at a row of the segment
    file (the derived channel cannot be written there); the one row this file has that makes the half turn is the
    head's row 2. Nothing is published, no solver."""
    s = fresh(world, "g23f")
    parent = ts.segment(0, 2, initialization={"kind": "non_neutral"},
                        drivers={"head": [ts.EYE, about_pivot(rz(R2, R2), ts.HEAD_PIVOT),
                                          about_pivot(rz(0.0, 1.0), ts.HEAD_PIVOT)]})
    out, _ = ts.advance_ok(world, s, "root", ts.seg(world, "g23f_root", parent), "g23f_root")
    before = ts.names(s)
    child = ts.segment(2, 4, drivers={"head": [about_pivot(rz(0.0, 1.0), ts.HEAD_PIVOT),
                                               about_pivot(rz(-R2, R2), ts.HEAD_PIVOT),
                                               about_pivot(HALF_Z, ts.HEAD_PIVOT)]})
    proc, name, journal = go(world, s, out["state_id"], child, "g23f_child")
    err = refused(proc, "invalid")
    assert err["at"] == f"{name}#/drivers/head/2", err
    assert ts.names(s) == before and ts.calls(journal) == []


@pytest.fixture(scope="module")
def minus_half(plain):
    """A root that turns the plate about x to -90 degrees, then to the exact half turn (frames 0..2). By the page's
    rule the half turn takes the side nearer the frame before (-pi/2, 0, 0): it is sent as (-pi, 0, 0), not the +x
    side a half turn gets with nothing to go by."""
    s = fresh(plain, "g23g")
    rows = [ts.EYE, about_pivot(MINUS_QUARTER_X), about_pivot(HALF_X)]
    out, _ = ts.advance_ok(plain, s, "root", ts.seg(plain, "g23g_root", ts.segment(
        0, 2, initialization={"kind": "non_neutral"}, drivers={"plate_drive": rows})), "g23g_root")
    root = ts.Input(ts.state_dir(s.path, out["state_id"]) / "model.feb")
    return s, out["state_id"], root


def test_g23_a_root_ending_on_a_half_turn_sends_the_side_of_the_frame_before(minus_half):
    _, _, root = minus_half
    for f, want in ((1, -PI / 2), (2, -PI)):
        w = rotation_at(root, "plate", f)
        assert abs(w[0] - want) <= 1e-9 and abs(w[1]) <= 1e-9 and abs(w[2]) <= 1e-9, (f, w.tolist())


@pytest.mark.parametrize("label, second, want", [
    ("held on the half turn", HALF_X, -PI),
    ("on to -135 degrees", rx(-R2, -R2), -3 * PI / 4),
])
def test_g23_a_child_of_a_half_turn_continues_from_the_sign_its_parent_sent(plain, minus_half, label, second, want):
    """3.1: at a child's row 0 the frame before is the parent's end as sent, (-pi, 0, 0). Held there, the child's next
    frame is the half turn on the same side, -pi (hand: a sign taken from anything else gives +pi). On to -135 degrees
    about x, whose principal vector is (-3pi/4, 0, 0): the step from -pi is pi/4 < pi, accepted, sent as -3pi/4."""
    s, root_id, root = minus_half
    child = ts.segment(2, 3, drivers={"plate_drive": [about_pivot(HALF_X), about_pivot(second)]})
    out, _ = ts.advance_ok(plain, s, root_id, ts.seg(plain, "g23g_" + label[:6], child), "g23g_child")
    sent = ts.Input(ts.state_dir(s.path, out["state_id"]) / "model.feb")
    for f, angle in ((2, -PI), (3, want)):
        w = rotation_at(sent, "plate", f, root.rigid_bcs())
        assert abs(w[0] - angle) <= 1e-9 and abs(w[1]) <= 1e-9 and abs(w[2]) <= 1e-9, (label, f, w.tolist())
    result = s.path / out["results"]
    assert c.ok(c.cli("results", "inspect", result, "--deep")) == c.ok(c.cli("results", "inspect", result))


def test_g23_a_child_that_turns_to_the_other_side_of_its_parents_half_turn_is_refused(plain, minus_half):
    """+135 degrees about x has the principal vector (3pi/4, 0, 0); from the parent's sent (-pi, 0, 0) the step is
    7pi/4, not below pi: refused `invalid` at the child's row 1, before any solver."""
    s, root_id, _ = minus_half
    before = ts.names(s)
    child = ts.segment(2, 3, drivers={"plate_drive": [about_pivot(HALF_X), about_pivot(rx(-R2, R2))]})
    proc, name, journal = go(plain, s, root_id, child, "g23g_other")
    refused(proc, "invalid", f"{name}#/drivers/plate_drive/1")
    assert ts.names(s) == before and ts.calls(journal) == []


# --- G-24: complete integrity reads ---------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def kept(world, tmp_path_factory):
    """One rooted session and an export of its root, for the manifest edits below (each test puts the bytes back)."""
    s = rooted(world, "g24")
    live = ts.sd(s, "root")
    package = tmp_path_factory.mktemp("g24pkg") / "pkg"
    c.ok(c.cli("results", "export-state", live, "--out", package))
    return s, live, package


def _tissue_final(m: dict, world) -> dict:
    (row,) = [r for r in m["streams"] if r["available"] and r["layer"] == "final"
              and r["object_id"] == world.ids[ts.TISSUE]]
    return row


def _same_size_bones(m: dict) -> tuple[dict, dict]:
    return next((a, b) for a in m["surfaces"] for b in m["surfaces"]
                if a["vertex_count"] == b["vertex_count"] and a["reference_sha256"] != b["reference_sha256"])


def _readers(folder: Path, world, out: Path) -> list[tuple[str, subprocess.CompletedProcess]]:
    m = json.loads((folder / "results.json").read_bytes())
    tissue = world.ids[ts.TISSUE]
    surface = next(r["surface_id"] for r in m["surfaces"] if r["object_id"] == tissue)
    return [("inspect", c.cli("results", "inspect", folder)),
            ("export-playback", c.cli("results", "export-playback", folder, "--object", tissue, "--surface", surface,
                                      "--layer", "physics", "--out", out / "pb")),
            ("export-state", c.cli("results", "export-state", folder, "--out", out / "again"))]


def _drop_streams(m):
    m["streams"] = []


def _drop_final(m):
    m["streams"] = [r for r in m["streams"] if r["layer"] != "final"]


def _base_rest(m):
    for r in m["streams"]:
        if r["layer"] == "final" and r["available"]:
            r["base"] = "rest"


def _swap_rest(m):
    a, b = _same_size_bones(m)
    a["rest"], b["rest"] = b["rest"], a["rest"]


def _add_warning(m):
    m["status"]["warnings"] = [{"code": "volume_ratio_out_of_range", "count": 1, "object_id": "x", "element": 0,
                                "frame": 1, "actual": 2.5, "expected": [0.5, 2.0], "worst": {}, "examples": []}]


def _execution_failed(m):
    m["status"]["execution"] = "failed"  # G-36: a published state reads as `complete`


def _rigid_track_moved(m):
    """G-36: one number of a rigid track, a thousandth of a millimetre off the sealed input and the rigid array."""
    row = m["rigid_tracks"][0]["transforms"][1]
    (row[0] if isinstance(row[0], list) else row)[3] += 1e-3


def _last_frame_is_first(m):
    t = m["rigid_tracks"][0]["transforms"]
    t[-1] = t[0]


def _second_review_case(m):
    """The second review's edit: a rigid track's last frame replaced by its first, and the state said not to have completed."""
    _last_frame_is_first(m)
    _execution_failed(m)


def _at(path, value):
    """An edit that sets one manifest member, `path` a tuple of keys and indexes."""
    def edit(m):
        node = m
        for key in path[:-1]:
            node = node[key]
        node[path[-1]] = value(node[path[-1]]) if callable(value) else value
    return edit


def _shifted_timeline(m):  # frames and seconds shifted together: only the sealed evidence says they are wrong
    m["timeline"]["absolute_frames"] = [f + 1 for f in m["timeline"]["absolute_frames"]]
    m["timeline"]["seconds"] = [f / m["timeline"]["fps"] for f in m["timeline"]["absolute_frames"]]


def _final_stream(m):
    return next(i for i, r in enumerate(m["streams"]) if r["available"] and r["layer"] == "final")


def _physics_stream(m):
    return next(i for i, r in enumerate(m["streams"]) if r["available"] and r["layer"] == "physics")


def _stream_member(layer_of, key, value):
    return lambda m: m["streams"][layer_of(m)].__setitem__(key, value)


# G-36 widened: every value of a session state's results.json other than the file references must equal what the sealed
# evidence implies. One edit of one member each, every referenced byte left intact.
EDITS = {"every stream removed": _drop_streams, "the final streams removed": _drop_final,
         "a final stream's base said rest": _base_rest, "two same-size rest descriptors swapped": _swap_rest,
         "a warning checks.json does not have": _add_warning, "execution says failed": _execution_failed,
         "a rigid track off the sealed input": _rigid_track_moved, "a rigid track's last frame is its first":
         _last_frame_is_first, "Second review's case: last frame replaced and execution failed": _second_review_case,
         "subject.build_id": _at(("subject", "build_id"), "0" * 64),
         "subject.session_id": _at(("subject", "session_id"), "00000000-0000-4000-8000-000000000000"),
         "subject.continuable": _at(("subject", "continuable"), lambda v: not v),
         "subject.recorded_run_id": _at(("subject", "recorded_run_id"), "run"),
         "scene.verification": _at(("scene", "verification"), "none"),
         "scene.revision": _at(("scene", "revision"), "0" * 64),
         "scene.store_id": _at(("scene", "store_id"), "00000000-0000-4000-8000-000000000001"),
         "coordinates.length_unit": _at(("coordinates", "length_unit"), "cm"),
         "producer.writer": _at(("producer", "writer"), "someone-else"),
         "status.verification_scope": _at(("status", "verification_scope"), "none"),
         "timeline.fps": lambda m: m["timeline"].update(fps=60.0, seconds=[f / 60.0 for f in m["timeline"]["absolute_frames"]]),
         "timeline shifted by a frame": _shifted_timeline,
         "timeline.seconds off by a millisecond": _at(("timeline", "seconds", 0), lambda v: v + 1e-3),
         "rigid track producer": _at(("rigid_tracks", 0, "producer"), "tet_embedding"),
         "rigid tracks in the other order": lambda m: m["rigid_tracks"].reverse(),
         "surface order_scope": _at(("surfaces", 0, "order_scope"), "elsewhere"),
         "surface vertex_count": _at(("surfaces", 0, "vertex_count"), lambda v: v + 1),
         "stream producer": lambda m: _stream_member(_physics_stream, "producer", "landmark_skinning")(m),
         "stream dtype": lambda m: _stream_member(_physics_stream, "dtype", "float32")(m),
         "stream first_row": lambda m: _stream_member(_physics_stream, "first_row", 1)(m),
         "stream shape": lambda m: _stream_member(_physics_stream, "shape", [1, 1, 3])(m),
         "an unavailable stream's reason": lambda m: next(r for r in m["streams"] if not r["available"]).update(
             reason="object_not_solved" if r_reason(m) != "object_not_solved" else "no_display_processing")}


def r_reason(m):
    return next(r for r in m["streams"] if not r["available"])["reason"]


def _rest_vertices(folder: Path, m: dict, surface_id: str) -> np.ndarray:
    surface = next(s for s in m["surfaces"] if s["surface_id"] == surface_id)
    path = Path(folder) / surface["rest"]["path"]
    if not path.is_file():  # a live state: its rest surface is the session's build/ member
        path = Path(folder).parent.parent / "build" / surface["rest"]["path"]
    return np.asarray(json.loads(path.read_bytes())["vertices_mm"], dtype=float)


def _non_rigid_track(folder: Path):
    """G-39: the first rigid track's transforms replaced by matrices that are NOT rigid yet act on the rest vertices
    exactly as the sealed ones do. The fixture's rigid surface has three vertices, so its design matrix (rows
    [x y z 1], 3 x 4) has a null space: adding any multiple of a null vector to a row of the affine part changes no
    transformed vertex (hand: every v_h . n = 0) but makes the rotation block non-orthonormal. The independent array
    comparison cannot see it; only a rigid-matrix check or the evidence can."""
    def edit(m):
        track = m["rigid_tracks"][0]
        vertices = _rest_vertices(folder, m, track["surface_id"])
        design = np.hstack([vertices, np.ones((len(vertices), 1))])
        assert np.linalg.matrix_rank(design) < 4, "the fixture surface fixes all of a rigid matrix: no null space"
        null = np.linalg.svd(design)[2][-1]
        assert np.abs(design @ null).max() < 1e-12
        for i, row in enumerate(track["transforms"]):
            matrix = np.asarray(row, dtype=float).reshape(4, 4)
            matrix[0] += 0.5 * null
            assert not np.allclose(matrix[:3, :3] @ matrix[:3, :3].T, np.eye(3), atol=1e-3)
            track["transforms"][i] = [float(x) for x in matrix.ravel()]
    return edit


def _rest_format_said_otherwise(m):
    """G-45: a package surface's rest reference has format `asrp-rest-mesh/1`; the reader derives it."""
    m["surfaces"][0]["rest"]["format"] = "asrp-rest-mesh/2"


def _rest_path_in_another_surfaces_folder(folder: Path):
    """G-45: surface a's own, unchanged rest bytes also stored under `surfaces/<b>/rest_copy.json` (another surface's
    folder) and a's rest reference pointing there, digest and size true. Every digest, the fingerprint and the stream
    headers agree; only the rule that the path is `surfaces/<surface_id>/rest.json` refuses it. `edit.undo` removes
    the copy."""
    def edit(m):
        a, b = _same_size_bones(m)
        source = Path(folder) / a["rest"]["path"]
        if not source.is_file():  # a live state: the rest surface is the session's build/ member
            source = Path(folder).parent.parent / "build" / a["rest"]["path"]
        target = Path(folder) / "surfaces" / b["surface_id"] / "rest_copy.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(source.read_bytes())

        def undo():
            target.unlink()
            for folder_ in (target.parent, target.parent.parent):  # only the folders this edit made (live state)
                if not any(folder_.iterdir()):
                    folder_.rmdir()
        edit.undo = undo
        a["rest"]["path"] = f"surfaces/{b['surface_id']}/rest_copy.json"
    return edit


def _duplicated_surface(m):
    """G-46: the first rigid surface listed twice, with its streams and its rigid track, appended in the order the
    derivation would give a duplicated name (so only the duplication itself differs)."""
    track = m["rigid_tracks"][0]
    sid = track["surface_id"]
    m["surfaces"].append(copy.deepcopy(next(s for s in m["surfaces"] if s["surface_id"] == sid)))
    m["streams"] += [copy.deepcopy(r) for r in m["streams"] if r["surface_id"] == sid]
    m["rigid_tracks"].append(copy.deepcopy(track))


def _final_header_deleted(folder: Path):
    """G-47: the header of one `final` stream deleted from the folder and the manifest saying that stream is
    unavailable (no display processing), as a reader that took a missing header for "no final layer" would. The
    test puts the header back through `edit.undo`."""
    def edit(m):
        row = m["streams"][_final_stream(m)]
        header = Path(folder) / row["header"]["path"]
        saved = header.read_bytes()
        header.unlink()
        edit.undo = lambda: header.write_bytes(saved)
        row.update(available=False, reason="no_display_processing", producer=None, header=None, array=None,
                   dtype=None, first_row=None, shape=None)
        row.pop("base", None)
    return edit


EDITS["a package surface's rest format said otherwise (G-45)"] = _rest_format_said_otherwise
EDITS["a surface listed twice with its streams and track (G-46)"] = _duplicated_surface
FOLDER_EDITS = {"a rigid track that is not rigid but moves the rest vertices like the sealed one": _non_rigid_track,
                "a final header deleted and its stream said unavailable (G-47)": _final_header_deleted,
                "a rest path in another surface's folder (G-45)": _rest_path_in_another_surfaces_folder}
ALL_EDITS = [*EDITS, *FOLDER_EDITS]


def edit_of(label: str, folder: Path):
    return EDITS[label] if label in EDITS else FOLDER_EDITS[label](folder)


@pytest.mark.parametrize("where", ["live", "package"])
@pytest.mark.parametrize("label", ALL_EDITS)
def test_g24_a_manifest_that_says_less_or_other_than_its_evidence_is_refused_by_every_reader(world, kept, tmp_path,
                                                                                            where, label):
    """Review finding 3, G-24: the full set of surfaces and streams the sealed build (live) or the carried evidence
    (package) implies, `base` in the stream/header comparison, the package's rest file against the declared surface's
    fingerprint, the warnings against checks.json. G-36: a state reads as `complete`, and its rigid tracks match the
    sealed input and the arrays. G-39: the scene (store and revision) is named by the state identity, so a package
    proves it and an edited one is refused; a package's rigid tracks come from its own evidence, so a matrix that is
    not rigid but acts the same on the rest vertices is refused too. Inspect and both exports refuse the edited
    manifest."""
    s, live, package = kept
    folder = live if where == "live" else package
    edit = edit_of(label, folder)
    original = rewrite(folder / "results.json", edit)
    try:
        outcomes = _readers(folder, world, tmp_path)
    finally:
        (folder / "results.json").write_bytes(original)
        getattr(edit, "undo", lambda: None)()
    accepted = [name for name, proc in outcomes if proc.returncode == 0]
    assert accepted == [], (where, label, accepted)


@pytest.mark.parametrize("label", ALL_EDITS)
def test_g24_reuse_verifies_the_state_with_the_same_complete_reader(world, kept, label):
    """G-24, G-36: `session advance` reusing a published state runs the same verifier: a live root whose manifest lost
    its streams, says it did not complete or carries another rigid track is not reused (2.9: a damaged state with the
    same identity is refused, never computed over)."""
    s, live, _ = kept
    before = ts.pointer(s)
    edit = edit_of(label, live)
    original = rewrite(live / "results.json", edit)
    try:
        proc, _ = ts.advance_in(world, s, "root", world.seg["root"], "g24_reuse")
    finally:
        (live / "results.json").write_bytes(original)
        getattr(edit, "undo", lambda: None)()
    assert proc.returncode != 0, proc.stdout
    assert ts.pointer(s) == before


# --- G-25: stored policy and formats before action -----------------------------------------------------------------------


def test_g25_advance_refuses_a_session_pinned_to_a_policy_it_does_not_know(world):
    """Review finding 4: 2.9 `unsupported` at `session.json#/policy`, before any solver, nothing published."""
    s = fresh(world, "g25a")
    rewrite(s.path / "session.json", lambda m: m.update(policy="asrp-session-checks/999"))
    proc, _, journal = go(world, s, "root", moving_root(), "g25a")
    refused(proc, "unsupported", "session.json#/policy")
    assert ts.names(s) == [] and ts.calls(journal) == []


def test_g49_clear_archive_refuses_a_policy_it_does_not_know_like_advance_and_removes_nothing(world):
    """Final added review, G-49 (2.9 `clear-archive`, 3.2 "会话封存"): the policy is checked like `advance` does, before the
    seal: another value is `unsupported` at session.json#/policy (not the seal's digest_mismatch), the cache stays."""
    s = rooted(world, "g49")
    state = ts.sd(s, "root")
    before = ts.tree(state)
    rewrite(s.path / "session.json", lambda m: m.update(policy="asrp-session-checks/999"))
    refused(ts.clear(s, "root"), "unsupported", "session.json#/policy")
    assert ts.names(s) == [s.states["root"]] and ts.tree(state) == before


@pytest.mark.parametrize("member, folder_of", [("state.json", "state"), ("build.json", "build")])
def test_g25_clear_archive_checks_the_formats_before_it_removes_anything(world, member, folder_of):
    """Review finding 4: clear-archive checks the session, build and state formats before it removes anything
    (2.9 `clear-archive`); the cache stays."""
    s = rooted(world, f"g25_{folder_of}")
    state = ts.sd(s, "root")
    folder = state if folder_of == "state" else s.path / "build"
    fmt = json.loads((folder / member).read_bytes())["format"]
    rewrite(folder / member, lambda m: m.update(format=re.sub(r"/\d+$", "/999", fmt)))
    proc = ts.clear(s, "root")
    err = c.error(proc)
    assert err["code"] in ("unsupported_format", "digest_mismatch"), err
    if member == "state.json":
        assert err["code"] == "unsupported_format" and err["at"] == "state.json#/format", err
    assert (state / "cache" / "state.dmp").is_file() and (state / "cache" / "state.xplt").is_file()


# --- G-26: the printed-time rule ------------------------------------------------------------------------------------------


def test_g26_the_expected_renderings_are_what_string_formatting_says():
    """The hand side of the tokens below (no product code): 1/30 and 3000001/30 at 9 significant digits."""
    assert format(1 / 30, ".9g") == "0.0333333333"
    assert format(3000001 / 30, ".9g") == "100000.033"


@pytest.mark.parametrize("token, ok", [
    ("0.03334", False),        # 6.7e-6 from 1/30: inside 8d19e3a's tolerance, far outside half a unit (5e-11)
    ("0.0333333334", False),   # 1e-10 from the rendering 0.0333333333: twice half a unit
    ("0.03333333334", True),   # 4e-11 from the rendering: within half a unit of its last digit
])
def test_g26_a_record_time_is_accepted_only_at_its_printed_value(world, token, ok):
    """Review finding 5, G-26, through the real advance: the stand-in writes `token` as the first record's time."""
    s = fresh(world, "g26")
    proc, _, _ = go(world, s, "root", moving_root(), f"g26_{token}", time_tokens={"1": token})
    if ok:
        assert proc.returncode == 0, proc.stderr
    else:
        refused(proc, "invalid", "positions.txt#/records/0/time")
        assert ts.names(s) == []


@pytest.mark.parametrize("token, ok", [("100000.033", True), ("100000.0334", True), ("100000.034", False)])
def test_g26_a_late_frame_is_judged_against_its_printed_value_too(tmp_path, token, ok):
    """Frame 3,000,001 at 30 fps cannot be reached through a session (a root starts at 0 with dense rows), so the
    record reader is called directly, as the review's probe did. The rendering is 100000.033 (half a unit: 0.0005):
    100000.0334 is 0.0004 off, 100000.034 is 0.001 off. 8d19e3a refuses the exact rendering itself."""
    p = tmp_path / "positions.txt"
    p.write_text(f"*Step = 1\n*Time = {token}\n*Data = positions\n1,0,0,0\n", encoding="ascii")
    if ok:
        session_records._channel(p, range(3000001, 3000002), 30, [1], 3)
    else:
        with pytest.raises(RevisionError) as info:
            session_records._channel(p, range(3000001, 3000002), 30, [1], 3)
        assert info.value.details["code"] == "invalid"


def test_g26_hand_renderings_of_frames_300000000_and_300000001_coincide():
    """The hand fact the next test rests on: at 30 fps frame 300,000,001 is at 10,000,000.0333 s, which 9 significant
    digits write as 10000000, the rendering of frame 300,000,000 (exactly 10,000,000 s)."""
    assert format(300000001 / 30, ".9g") == format(300000000 / 30, ".9g") == "10000000"
    assert format(299999999 / 30, ".9g") != "10000000"


def test_g26_a_segment_whose_neighbouring_frames_print_one_time_is_refused_before_anything_is_built(world):
    """G-26 and the advance table: a gravity root of frames 0..300,000,001 with no channels has two neighbours that
    print the same time; refused `unsupported` at `<segment>#/end_frame` from the frame numbers alone. A program that
    built the 300-million-row tracks first would run out of time or memory: the child is killed after 60 s and the
    test fails on the timeout. Nothing is published, no solver."""
    s = fresh(world, "g26far")
    doc = ts.segment(0, 300000001, initialization={"kind": "gravity", "settle_until_frame": 1})
    proc, name, journal = go(world, s, "root", doc, "g26far", timeout=60)
    refused(proc, "unsupported", f"{name}#/end_frame")
    assert ts.names(s) == [] and ts.calls(journal) == []


# --- G-27: the full rigid BC operation in the read-back check -------------------------------------------------------------


PLATE_X = (r'(<rigid_bc name="[^"]*" type=")rigid_displacement(">\s*<rb>rb_plate</rb>\s*<dof>x</dof>\s*'
           r'<value lc="\d+">)1\.0(</value>\s*</rigid_bc>)')
MUTATIONS = {
    "zero multiplier": (PLATE_X, r"\1rigid_displacement\g<2>0\3"),
    "doubled multiplier": (PLATE_X, r"\1rigid_displacement\g<2>2.0\3"),
    "rotation type on a translation dof": (PLATE_X, r"\1rigid_rotation\g<2>1.0\3"),
    "the same BC twice": (PLATE_X, r"\g<0>\n    \g<0>"),
}


@pytest.mark.parametrize("label", list(MUTATIONS))
def test_g27_a_written_input_whose_rigid_bc_operation_differs_is_refused_before_the_solver(world, label):
    """Review finding 6, G-27: the solver input is read back before FEBio starts and compared per body and dof on
    type, controller, multiplier and multiplicity (2.9 `invalid` at `model.feb`). The hook edits the plate's moving
    x BC as the file is written; nothing else changes."""
    pattern, replacement = MUTATIONS[label]
    hook = ("import pathlib, re\n"
            "_write = pathlib.Path.write_bytes\n"
            "def write_bytes(self, data):\n"
            "    if self.name == 'model.feb':\n"
            f"        text, n = re.subn({pattern!r}, {replacement!r}, data.decode('ascii'))\n"
            "        assert n == 1, n\n"
            "        data = text.encode('ascii')\n"
            "    return _write(self, data)\n"
            "pathlib.Path.write_bytes = write_bytes\n")
    s = fresh(world, "g27")
    path = ts.seg(world, "g27", moving_root())
    env, journal = ts.journal_env(world, "g27")
    proc = hooked(hook, "session", "advance", s.path, "--parent", "root", "--segment", path, env=env)
    refused(proc, "invalid", "model.feb")
    assert ts.names(s) == [] and ts.calls(journal) == []


# --- G-28: a portable state is recognised before kind dispatch ------------------------------------------------------------


def test_g28_an_export_whose_kind_says_legacy_run_is_invalid_and_never_imports_the_retired_reader(world, kept):
    """Review finding 7: a session-state package is recognised by its evidence; `subject.kind` = legacy_run there is
    `invalid` and asrp_core.legacy_results is never imported (a meta-path guard in the child process)."""
    _, _, package = kept
    hook = ("class Guard:\n"
            "    def find_spec(self, fullname, *args):\n"
            "        if fullname == 'asrp_core.legacy_results':\n"
            f"            raise RuntimeError({GUARD!r})\n"
            "sys.meta_path.insert(0, Guard())\n")
    original = rewrite(package / "results.json", lambda m: m["subject"].update(kind="legacy_run"))
    try:
        proc = hooked(hook, "results", "inspect", package, env={})
    finally:
        (package / "results.json").write_bytes(original)
    assert GUARD not in proc.stderr, proc.stderr[-600:]
    refused(proc, "invalid")


# --- G-29: stale progress -------------------------------------------------------------------------------------------------


def test_g29_recovering_a_state_published_by_a_killed_writer_clears_its_progress_file(world):
    """Review finding 8: the end state of a writer killed between the two publication steps is the published state,
    the old pointer and the dead writer's work/active.json (phase publishing). The same request reuses the state,
    moves the pointer, and removes the progress file under the lock (3.2 "进度文件")."""
    s = rooted(world, "g29")
    old = ts.pointer(s)
    doc = ts.segment(s2.ROOT_END, s2.ROOT_END + 3)
    out, _ = ts.advance_ok(world, s, s.states["root"], ts.seg(world, "g29_child", doc), "g29_child")
    (s.path / "current.json").write_bytes(old)
    active = s.path / "work" / "active.json"
    active.parent.mkdir(exist_ok=True)
    active.write_bytes(c.canonical({"attempt_id": "00000000-0000-4000-8000-000000000000", "phase": "publishing",
                                    "last_frame": s2.ROOT_END + 3, "end_frame": s2.ROOT_END + 3}))
    proc, _, journal = go(world, s, s.states["root"], doc, "g29_again")
    assert proc.returncode == 0, proc.stderr
    again = json.loads(proc.stdout)
    assert again["reused"] is True and again["state_id"] == out["state_id"] and ts.calls(journal) == []
    assert json.loads(ts.pointer(s))["state_id"] == out["state_id"]
    assert not active.exists(), active.read_text(encoding="utf-8")


# --- G-30: signed zero ----------------------------------------------------------------------------------------------------


def _lm_b_written_as_minus_zero(doc):
    doc["landmarks"]["lm_b"] = [[-0.0, 0.0, -0.0]] * (s2.ROOT_END + 1)


def _lm_a_zeros_as_minus_zero(doc):
    doc["landmarks"]["lm_a"] = [[-0.0 if v == 0 else v for v in row] for row in doc["landmarks"]["lm_a"]]


@pytest.mark.parametrize("label, change", [("an omitted channel written as -0.0", _lm_b_written_as_minus_zero),
                                           ("given zeros written as -0.0", _lm_a_zeros_as_minus_zero)])
def test_g30_minus_zero_is_zero_in_the_state_identity(world, label, change):
    """Review finding 9, 3.2: -0.0 is 0.0 before hashing and sampling, so the root again with -0.0 where it had 0.0
    (or nothing) is the same state, reused without the solver."""
    s = rooted(world, "g30")
    doc = s2.root_doc()
    change(doc)
    raw = json.dumps(doc).encode("utf-8")
    assert b"-0.0" in raw
    proc, _, journal = go(world, s, "root", raw, "g30")
    assert proc.returncode == 0, proc.stderr
    again = json.loads(proc.stdout)
    assert again["state_id"] == s.states["root"] and again["reused"] is True, (label, again)
    assert ts.calls(journal) == []


# --- G-31: gravity check c is no per-tissue cantilever gate ---------------------------------------------------------------


@pytest.mark.parametrize("scale", [0.02, 100.0, 0.0])
def test_g31_a_sag_far_from_the_cantilever_estimate_publishes_with_a_warning_and_no_sag_at_all_is_refused(world, scale):
    """Agy review 1, G-31 (3.1): the estimate assumes one fixed end, real FEBio sags a supported tissue 0.02 x of it, so
    outside [0.1, 10] x the estimate is the warning `sag_outside_estimate` and the state publishes; only a sag of at most
    1e-6 x the estimate (here none: the stand-in is told to sag by 0) is refused `invalid` at checks.json c. The
    stand-in sags the free tissue by `world.sag x scale`; the estimate is the page's formula (`ts.expected_sag_mm`)."""
    s = fresh(world, "g31")
    proc, _, journal = go(world, s, "root", s2.root_doc(), f"g31_{scale}", sag=world.sag * scale)
    tissue = world.ids[ts.TISSUE]
    if scale == 0.0:
        refused(proc, "invalid", f"checks.json#/objects/{tissue}/checks/c")
        assert len(ts.calls(journal)) == 1 and ts.names(s) == []
        return
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    assert out["warnings"] == ["sag_outside_estimate"], out
    state = ts.sd(s, out["state_id"])
    report = json.loads((state / "checks.json").read_bytes())
    (warning,) = [w for w in report["warnings"] if w["code"] == "sag_outside_estimate"]
    assert warning["object_id"] == tissue
    assert (warning["ratio"] < 0.1) if scale < 1 else (warning["ratio"] > 10), warning
    assert [w["code"] for w in json.loads((state / "results.json").read_bytes())["status"]["warnings"]] == [
        "sag_outside_estimate"]
    c.ok(c.cli("results", "inspect", state))


# --- G-33: a solver failure says why; the 6-digit end time has half a unit of tolerance --------------------------------


def test_g33_a_failed_solve_carries_the_reason_febio_wrote_in_its_log(world):
    """Agy review 2a, G-33 (2.9 `solver_failed`): the message is the plain reason from the log's error box, as T-46's
    candidate run gives it, not "did not finish normally". The box text is written by hand into the stand-in's log."""
    reason = "Negative jacobian detected at element 7"
    s = fresh(world, "g33a")
    proc, _, journal = go(world, s, "root", moving_root(), "g33a", defect="error_termination", error_box=[reason])
    err = refused(proc, "solver_failed", "model.log")
    assert reason in err["message"], err
    assert len(ts.calls(journal)) == 1 and ts.names(s) == []


def test_g43_a_log_that_says_no_contact_pairs_found_keeps_that_reason_in_the_failure(world):
    """External re-check, G-43: FEBio ends normally (exit 0, NORMAL TERMINATION) but its log says `No contact pairs found`,
    which the session already refuses as `solver_failed`; the message is that plain reason, not the generic
    "did not finish normally or reported a solver error"."""
    s = fresh(world, "g43")
    proc, _, journal = go(world, s, "root", moving_root(), "g43", no_contact_pairs=True)
    err = refused(proc, "solver_failed", "model.log")
    assert "no contact pairs found" in err["message"].lower(), err
    assert len(ts.calls(journal)) == 1 and ts.names(s) == []


@pytest.mark.parametrize("token, ok", [("0.1333334", True), ("0.133334", False)])
def test_g33_the_last_converged_time_is_judged_at_six_digits_within_half_a_unit(world, token, ok):
    """Agy review 2b, G-33: frame 4 of 30 fps is 0.1333333... s, which `.6g` writes 0.133333 (hand fact below). A log
    token 0.1333334 is 4e-7 from it, inside half a unit (5e-7) of the sixth digit; 0.133334 is a whole unit off."""
    assert format(4 / 30, ".6g") == "0.133333"
    s = fresh(world, "g33b")
    proc, _, _ = go(world, s, "root", moving_root(4), f"g33b_{token}", last_converged_token=token)
    if ok:
        assert proc.returncode == 0, proc.stderr
    else:
        refused(proc, "solver_failed", "model.log")
        assert ts.names(s) == []


# --- G-37: the locked settings are sealed at create ------------------------------------------------------------------------


def _substeps_changed(m):
    m["solver_settings"]["values"].update(substeps_per_frame=3)


def _plan_missing(m):
    del m["output_plan"]  # G-41: a missing sealed member is as much a change as an edited one


def _policy_missing(m):
    del m["policy"]  # G-41, G-49: a missing policy is the seal's mismatch, from both commands


@pytest.mark.parametrize("command, edit", [
    ("advance", _substeps_changed), ("clear-archive", _substeps_changed),
    ("advance", _plan_missing), ("clear-archive", _plan_missing),
    ("advance", _policy_missing), ("clear-archive", _policy_missing)],
    ids=["advance-settings", "clear-settings", "advance-plan-missing", "clear-plan-missing",
         "advance-policy-missing", "clear-policy-missing"])
def test_g37_a_session_edited_after_create_is_refused_by_digest_before_it_runs_or_removes_anything(world, command, edit):
    """Second review, added-review note, G-37 (3.2 "会话封存"): editing a locked member of session.json (the substeps)
    changes what the next state is computed with while its identity records the old values. `advance` and `clear-archive`
    check the seal first: `digest_mismatch` at session.json#/solver_settings, no solver, nothing published or removed.
    G-41: a session.json missing a sealed member (here `output_plan`) is refused the same way, not as `invalid` with no
    location."""
    s = rooted(world, f"g37_{command}")
    state = ts.sd(s, "root")
    before = ts.tree(state)
    rewrite(s.path / "session.json", edit)
    if command == "advance":
        proc, _, journal = go(world, s, s.states["root"], s2.child_a_doc(), "g37")
        assert ts.calls(journal) == []
    else:
        proc = ts.clear(s, "root")
    refused(proc, "digest_mismatch", "session.json#/solver_settings")
    assert ts.names(s) == [s.states["root"]] and ts.tree(state) == before


# --- G-38: the restart cache is checked before it is sealed -----------------------------------------------------------------


@pytest.mark.parametrize("order, ok", [("swap", False), ("repeat", True), ("ties", True), ("nan", False)])
def test_g40_converged_times_may_tie_but_never_go_back(world, order, ok):
    """Second review G-38, narrowed by G-40: FEBio prints converged times with 6 significant digits, so healthy steps at a
    large absolute time print equal tokens (the external re-check measured `10000, 10000, 10000`). The stand-in swaps the first two
    times (a time goes back, like the second review's 0.2 -> 0.1 -> 0.3: refused), repeats the first (a tie: accepted), or prints
    the last three times as the planned end's text (a tie at the end: accepted). The last time is the planned end in
    all three. G-50: a non-final time printed as `nan` is refused like an unreadable one (every comparison with nan
    is false, so an order check alone lets it through)."""
    s = fresh(world, "g40o")
    proc, _, journal = go(world, s, "root", moving_root(), f"g40_{order}", converged_order=order)
    assert len(ts.calls(journal)) == 1
    if ok:
        assert proc.returncode == 0, proc.stderr
        assert ts.names(s) == [json.loads(proc.stdout)["state_id"]]
    else:
        refused(proc, "solver_failed", "model.log")
        assert ts.names(s) == []


def test_g40_two_frames_that_print_distinct_nine_digit_times_are_distinct():
    """G-40 second half: at 1 fps frames 100,000,000 and 100,000,001 are at 100000000 s and 100000001 s, which 9
    significant digits write as `100000000` and `100000001` (hand fact below), so a segment across them is not
    refused for coinciding times. The external re-check's `observe.py` saw the preflight refuse the pair. (If the implementer finds it
    is no formatting fault and records it instead, this test goes.)"""
    assert format(100000000 / 1, ".9g") == "100000000" and format(100000001 / 1, ".9g") == "100000001"
    assert segment.frame_times_are_distinct(100000000, 100000001, 1) is True
    assert segment.frame_times_are_distinct(300000000, 300000001, 30) is False  # the hand fact of G-26 above


@pytest.mark.parametrize("kind, says", [("random64", "short"), ("bad_head", "start"), ("start_time", "end time")])
def test_g38_a_non_empty_file_that_is_not_a_febio_dump_is_refused_before_publishing(world, kind, says):
    """Second review, G-38 (3.2 "续算缓存"): any non-empty file was sealed as the restart archive. The run leaves 64
    pseudo-random bytes, a full archive whose FEBio head (int32 6, int32 5, "solid", measured on real 4.13 dumps) is
    broken, or a full archive stamped with the segment's start time; the advance refuses each for its own reason,
    publishes nothing and leaves the pointer alone."""
    s = fresh(world, "g38" + kind[:2])
    before = ts.pointer(s)
    proc, _, journal = go(world, s, "root", moving_root(), "g38" + kind[:2], archive_bytes=kind)
    err = refused(proc, "solver_failed")
    assert says in json.dumps(err).lower(), err
    assert len(ts.calls(journal)) == 1 and ts.names(s) == [] and ts.pointer(s) == before


# --- `session advance --segment` given a symbolic link --------------------------------------------------------------------


def linked_segment(tmp_path: Path, doc) -> tuple[Path, Path]:
    """`<tmp>/shared/seg_03.json` and a link `<tmp>/links/latest.json` to it (other folder, other name)."""
    target = ts.write_segment(tmp_path / "shared", "seg_03.json", doc)
    link = tmp_path / "links" / "latest.json"
    link.parent.mkdir()
    try:
        os.symlink(target, link)
    except OSError as exc:
        pytest.skip(f"cannot create a symbolic link here: {exc}")
    return target, link


def test_advance_given_a_symbolic_link_reads_the_file_it_points_to_exactly_as_the_target_path_would(world, tmp_path):
    """store-and-results-interface.md 2.9 `session advance --segment`: a link to a valid child segment in another folder
    under another name gives the same effective input, so the same state: the second call, by the target path, is a
    reuse of the state the first call published, with no second solver run."""
    s = rooted(world, "lnk")
    parent = s.states["root"]
    target, link = linked_segment(tmp_path, ts.child_a_doc())
    env, journal = ts.journal_env(world, "lnk")
    out = c.ok(ts.advance(s.path, parent, link, env))
    assert len(ts.calls(journal)) == 1 and out["state_id"] in ts.names(s)
    again = c.ok(ts.advance(s.path, parent, target, env))
    assert again["state_id"] == out["state_id"] and again["reused"] is True, again
    assert len(ts.calls(journal)) == 1 and ts.names(s) == sorted([parent, out["state_id"]])


def test_advance_given_a_link_to_a_segment_with_a_bad_row_names_the_link_not_the_target_and_runs_no_solver(
        world, tmp_path):
    """store-and-results-interface.md 3.1 table: a row that is not a three-vector is `invalid` at
    `<segment>#/landmarks/<channel>/<i>`, `<segment>` being the file as the user gave it (the link's name, no folder);
    refused before any solver, nothing published."""
    s = rooted(world, "lnkbad")
    parent = s.states["root"]
    doc = ts.child_a_doc()
    doc["landmarks"]["lm_a"][1] = [0.0, 0.2]  # two numbers, not a 3-vector
    _, link = linked_segment(tmp_path, doc)
    env, journal = ts.journal_env(world, "lnkbad")
    before = ts.names(s)
    err = refused(ts.advance(s.path, parent, link, env), "invalid", "latest.json#/landmarks/lm_a/1")
    assert "shared" not in json.dumps(err) and str(tmp_path) not in json.dumps(err), err
    assert ts.calls(journal) == [] and ts.names(s) == before


def test_advance_given_a_link_whose_target_is_gone_names_the_link_and_runs_no_solver(world, tmp_path):
    """store-and-results-interface.md 2.9 `session advance --segment`: a link that points nowhere is refused under the
    name the user gave (the link's), not the target's; nothing runs, nothing is published."""
    s = rooted(world, "lnkgone")
    parent = s.states["root"]
    target, link = linked_segment(tmp_path, ts.child_a_doc())
    target.unlink()
    env, journal = ts.journal_env(world, "lnkgone")
    before = ts.names(s)
    err = c.error(ts.advance(s.path, parent, link, env))
    assert err["at"] == "latest.json" and "seg_03" not in json.dumps(err), err
    assert ts.calls(journal) == [] and ts.names(s) == before
