"""T-55 tests for the outside review's fixes (E:/audit/asrp_t55/out_sol/BRIEF_fixtests.md). Every expected value comes
from the interface page (store-and-results-interface.md 2.1, 2.5, 2.7, 2.9, 3.1, R-2, R-9), hand arithmetic or the input
a test builds, never from what the code printed. Scene, solver and sessions: tests/t47_session.py (stand-in solver)."""

import hashlib
import json
import math
import struct
import subprocess
import sys
import time
from pathlib import Path

import c02_support as c
import numpy as np
import pytest
import t47_session as ts
import test_lab_motion as lm
import test_t55_support as sup
from test_t55_audit import reseal

from asrp_core import cli, segment

REPO = c.REPO
STREAM = "tissue_physics"
TURN = np.array([[1.0, 0.0, 0.0], [0.0, 0.0, -1.0], [0.0, 1.0, 0.0]])  # scene axes -> mm, Z up (1 mm per scene unit)
ROOT_FRAMES = 5  # the root segment: frames 0..4, a still gravity settle ending at frame 4
KID = (4, 8)  # the child segment: starts at the parent's end, publishes frames 5..8


@pytest.fixture(scope="module")
def w(tmp_path_factory):
    return sup.world(tmp_path_factory)


@pytest.fixture(scope="module")
def base(w):
    """One session: a still root (frames 0-4) and a child of it that holds everything (frames 5-8)."""
    s = ts.session(w, "t55rf", chain=())
    root = ts.segment(0, ROOT_FRAMES - 1, initialization={"kind": "gravity", "settle_until_frame": ROOT_FRAMES - 1})
    out, _ = ts.advance_ok(w, s, "root", ts.seg(w, "rf_root", root), "rf_root")
    s.states["root"] = out["state_id"]
    out, _ = ts.advance_ok(w, s, s.states["root"], ts.seg(w, "rf_kid", ts.segment(*KID)), "rf_kid")
    s.states["kid"] = out["state_id"]
    return s


# --- a Ziva export in the machine's format, with the frame numbers and the joint the test chooses ------------------


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def maya_rows(mats) -> list[list[float]]:
    """Our 4x4 column-vector transforms (mm, Z up) as motion.json writes Maya's: scene axes, then transposed."""
    rows = []
    for m in mats:
        m = np.asarray(m, dtype=np.float64).reshape(4, 4)
        out = np.eye(4)
        out[:3, :3] = np.linalg.inv(TURN) @ m[:3, :3] @ TURN
        out[:3, 3] = np.linalg.inv(TURN) @ m[:3, 3]
        rows.append(out.T.ravel().tolist())
    return rows


def zexport(folder: Path, points_mm, rest_mm, listed, *, motion_ids=None, mats=None, joint="|root|head") -> Path:
    """Ziva's export: `points_mm` (frames, vertices, 3) listed as the frame numbers `listed`; the rest OBJ is
    `rest_mm`; motion.json covers `motion_ids` (default: first..last of `listed`) with `mats` (default: identity)."""
    folder.mkdir(parents=True)

    def scene(a):
        a = np.asarray(a, dtype=np.float64)
        return np.stack([a[..., 0], a[..., 2], -a[..., 1]], axis=-1).astype("<f4")

    pts, rest = scene(points_mm), scene(rest_mm)
    verts = pts.shape[1]
    (folder / f"{STREAM}.points.f32").write_bytes(pts.tobytes())
    (folder / f"{STREAM}.obj").write_text("".join(f"v {x!r} {y!r} {z!r}\n" for x, y, z in rest.tolist())
                                          + "".join(f"f {i} {i + 1} {i + 2}\n" for i in range(1, verts - 1)),
                                          encoding="utf-8", newline="\n")
    ids = list(range(listed[0], listed[-1] + 1)) if motion_ids is None else list(motion_ids)
    mats = [np.eye(4)] * len(ids) if mats is None else mats
    (folder / "motion.json").write_text(json.dumps({"frame_ids": ids, "frames": [{joint: r} for r in maya_rows(mats)]}),
                                        encoding="utf-8", newline="\n")
    files = {n: {"bytes": (folder / n).stat().st_size, "sha256": sha((folder / n).read_bytes())}
             for n in (f"{STREAM}.points.f32", "motion.json")}
    (folder / "seal.json").write_text(json.dumps({"files": files}), encoding="utf-8", newline="\n")
    (folder / "session_report.json").write_text(json.dumps({
        "streams": [{"id": STREAM, "role": "physics", "vertices": verts, "topology": "abc", "frames": listed,
                     "rest_obj": f"{STREAM}.obj", "samples": f"{STREAM}.points.f32", "topology_varies": True}],
        "requested_frames": [listed[0], listed[-1]], "fps": 30.0, "linear_unit": "mm"}), encoding="utf-8", newline="\n")
    return folder


def state_of(w, s, name):
    arr, surface = sup.array_of(s, name, w.ids[ts.TISSUE], "physics")
    return arr, surface


def run_compare(w, s, name, surface, zdir, out, *more, driver="head"):
    return c.cli("compare", sup.results_path(s, name), zdir, "--object", w.ids[ts.TISSUE], "--surface", surface,
                 "--ziva-physics", STREAM, "--ziva-driver", driver, "--out", out, *more)


def nothing_left(out: Path):
    """A refused compare leaves no output folder and no half-built sibling of it."""
    assert not out.exists()
    assert [p.name for p in out.parent.iterdir()] == [], "a refused compare left something in its output's parent"


def find(doc, key):
    if isinstance(doc, dict):
        if key in doc:
            return doc[key]
        for v in doc.values():
            hit = find(v, key)
            if hit is not None:
                return hit
    elif isinstance(doc, list):
        for v in doc:
            hit = find(v, key)
            if hit is not None:
                return hit
    return None


def lab_target(path: Path, rest_mm) -> Path:
    """The lab's target file shape: `x_middleres_OrbicularisOris1 = [[x, y, z], ...]` in scene units (1 mm each)."""
    scene = np.stack([rest_mm[:, 0], rest_mm[:, 2], -rest_mm[:, 1]], axis=-1)
    path.write_text(f"x_middleres_OrbicularisOris1 = {scene.tolist()!r}\n", encoding="utf-8")
    return path


# --- 1. compare on a child state: the parent is read from the identity -------------------------------------------------


def test_a_child_states_compare_knows_it_is_a_child_so_the_training_shape_needs_the_held_landmarks(w, base, tmp_path):
    """The page (3.1): a child's missing landmark channel is held at its parent's end, so the training shape (rest plus
    the landmark displacement of the state's own segment) cannot be made from this child's file alone. A reader that
    looks for `parent_state_id` at the wrong JSON path takes the child for a root, where a missing channel is at rest,
    and reports a training shape. The same command on the root is the control: there it is available."""
    root_arr, surface = state_of(w, base, "root")
    kid_arr, _ = state_of(w, base, "kid")
    rest = root_arr[0]
    target = lab_target(tmp_path / "target.py", rest)
    reports = {}
    for name, arr, ids in (("root", root_arr, list(range(ROOT_FRAMES))), ("kid", kid_arr, list(range(KID[0] + 1, KID[1] + 1)))):
        points = arr + 0.1  # Ziva's frame 0 must be our rest (the gate), the other frames are anything
        points[0] = rest
        z = zexport(tmp_path / f"z_{name}", points, rest, ids)
        out = tmp_path / f"out_{name}"
        res = run_compare(w, base, name, surface, z, out, "--target", target)
        assert res.returncode == 0, res.stdout + res.stderr
        reports[name] = json.loads((out / "compare_report.json").read_bytes())
    training_root = find(reports["root"], "training_shape")
    training_kid = find(reports["kid"], "training_shape")
    assert training_root and training_root.get("available") is not False, training_root
    assert training_kid and training_kid["available"] is False, training_kid
    assert "child" in training_kid["reason"], training_kid


# --- 2. compare on a live state: a driver that names no channel --------------------------------------------------------


def test_a_ziva_driver_naming_no_channel_of_a_live_state_is_invalid_and_writes_nothing(w, base, tmp_path):
    root_arr, surface = state_of(w, base, "root")
    z = zexport(tmp_path / "z", root_arr, root_arr[0], list(range(ROOT_FRAMES)))
    good = run_compare(w, base, "root", surface, z, tmp_path / "ok")
    assert good.returncode == 0, good.stdout + good.stderr  # the control: the channel `head` exists
    (tmp_path / "res").mkdir()
    out = tmp_path / "res" / "out"
    err = sup.refusal(run_compare(w, base, "root", surface, z, out, driver="jaw99"), "invalid")
    assert err["at"] == "--ziva-driver", err
    assert "head" in json.dumps(err["expected"]), err  # it lists the build's channels
    nothing_left(out)


# --- 3. Ziva's recorded real frames must run one after another -------------------------------------------------------


def test_ziva_frames_that_skip_a_number_are_invalid_not_renumbered(w, base, tmp_path):
    root_arr, surface = state_of(w, base, "root")
    listed = [0, 1, 2, 3, 5]  # five samples, but frame 4 was never recorded: last 5 != first 0 + count 5 - 1
    z = zexport(tmp_path / "z", root_arr, root_arr[0], listed, motion_ids=list(range(6)))
    (tmp_path / "res").mkdir()
    out = tmp_path / "res" / "out"
    err = sup.refusal(run_compare(w, base, "root", surface, z, out), "invalid")
    assert "one after another" in err["message"], err
    nothing_left(out)


# --- 4. convert-motion: columns by the number in each name ------------------------------------------------------------


def convert(capsys, scene, motion, table, out):
    root, revision = scene
    code = cli.main(["convert-motion", str(motion), revision, str(out), "--store", str(root), "--starts-at-rest",
                     "--transitions", str(table)])
    captured = capsys.readouterr()
    assert code == 0, captured.err
    return json.loads(Path(out).read_bytes())


def orders():
    rng = np.random.default_rng(7)
    shuffled = [lm.NAMES[i] for i in rng.permutation(300)]
    return {"reversed": lm.NAMES[::-1], "shuffled": shuffled}


@pytest.mark.parametrize("order", ["reversed", "shuffled"])
def test_convert_motion_puts_each_names_own_column_on_it_whatever_the_bindings_order(tmp_path, capsys, order):
    """lm._steps: the lab's landmark number k (0-based, column 3k..3k+2) moves by (k, 2k, 3k) * (step + 1) / 1000 scene
    units, so after the axes change every coordinate of `oor_NN` is (NN - 1) / 299 times the one of `oor_300`."""
    names = orders()[order]
    assert names != lm.NAMES
    scene = lm.lab_store(tmp_path / "s", names=names)
    motion, table = lm._lab_file(tmp_path / "lab", [row for row in lm._steps()])
    doc = convert(capsys, scene, motion, table, tmp_path / "m.json")
    last = {n: np.asarray(rows[-1], dtype=np.float64) for n, rows in doc["landmarks"].items()}
    assert set(last) == set(lm.NAMES) and np.abs(last["oor_300"]).min() > 0.1  # a real movement, so the ratios mean something
    for number in (1, 2, 150, 299):
        k = number - 1
        assert np.abs(last[f"oor_{number:02d}"] - last["oor_300"] * k / 299).max() < 1e-9, number


def test_convert_motion_refuses_a_gap_or_a_repeat_in_the_numbers(tmp_path, capsys):
    motion, table = lm._lab_file(tmp_path / "lab", [row for row in lm._steps()])
    gap = lm.lab_store(tmp_path / "gap", names=[n for n in lm.NAMES if n != "oor_150"] + ["oor_301"])
    err = lm._refusal(capsys, motion, table, gap, tmp_path / "gap.json")
    assert err["code"] == "invalid" and "gap or a repeat" in err["message"], err
    repeat = lm.lab_store(tmp_path / "rep", names=lm.NAMES[:-1] + ["oor_1"])  # 300 names, the number 1 twice
    err = lm._refusal(capsys, motion, table, repeat, tmp_path / "rep.json")
    assert err["code"] == "invalid", err


def test_convert_motion_reports_a_missing_motion_file_as_missing_before_it_looks_in_the_table(tmp_path, capsys):
    scene = lm.lab_store(tmp_path / "s")
    table = tmp_path / "empty_table.json"  # lists no run at all: a lookup of the motion's run in it would fail first
    table.write_text(json.dumps({"deformation_paths": {}, "state_map": {}}), encoding="utf-8")
    gone = tmp_path / "lab" / "job" / "run" / "not_there.pkl"
    assert not gone.exists()
    err = lm._refusal(capsys, gone, table, scene, tmp_path / "no.json")
    assert err["code"] == "missing", err


# --- 5. session list-states ------------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def pair_session(w):
    return ts.session(w, "t55rl", chain=("root", "a"))


SPANS = {"root": (0, ts.ROOT_END), "a": (ts.ROOT_END + 1, ts.A_END)}


def test_list_states_reads_its_frame_range_from_what_the_identity_binds_not_from_segment_json(w, pair_session):
    copy = sup.copy_session(w, pair_session)
    for name in SPANS:  # a segment.json that no hash of the state covers: lie about both ends
        path = ts.sd(copy, name) / "segment.json"
        doc = json.loads(path.read_bytes())
        doc["start_frame"], doc["end_frame"] = 2, 99
        path.write_text(json.dumps(doc), encoding="utf-8")
    listed = c.ok(c.cli("session", "list-states", copy.path))
    got = {e["state_id"]: (e["start_frame"], e["end_frame"]) for e in listed["states"]}
    assert got == {pair_session.states[n]: span for n, span in SPANS.items()}


def test_a_stray_file_in_states_is_a_refusal_not_a_crash(w, pair_session):
    copy = sup.copy_session(w, pair_session)
    (copy.path / "states" / "notes.txt").write_text("stray", encoding="utf-8")
    sup.refusal(c.cli("session", "list-states", copy.path), "invalid")  # sup.refusal fails on a traceback


# --- 6. segment metadata ---------------------------------------------------------------------------------------------


def motion_doc(unused, bound=((900, 901, 902),), **extra):
    source = {"motion_sha256": "a" * 64, "table_sha256": "b" * 64, "motion_hint": "job/run/x.pkl", "transitions": ["t"],
              "source_unit": {"mm_per_scene_unit": 0.962, "axes_from_source": "x"},
              "bound_columns": [{"channel": f"jaw{i}", "columns": list(cols)} for i, cols in enumerate(bound)],
              "unused_columns": [{"group": f"g{i}", "columns": list(cols)} for i, cols in enumerate(unused)]}
    return json.dumps({**ts.segment(0, 4), "source": source, **extra}).encode("utf-8")


def outline_seconds(raw):
    start = time.perf_counter()
    try:
        segment.outline(raw, "m.json")
        error = None
    except Exception as exc:  # the documented RevisionError, or whatever a broken reader raises
        error = exc
    return error, time.perf_counter() - start


def test_a_huge_unused_column_range_is_judged_by_its_ends_and_never_expanded():
    error, seconds = outline_seconds(motion_doc([(0, 10 ** 10)], bound=((10 ** 10 + 5,),)))
    assert error is None and seconds < 1.0, (error, seconds)  # disjoint: valid, and fast
    error, seconds = outline_seconds(motion_doc([(0, 10 ** 10)]))  # the bound column 900 lies inside 0..1e10
    assert seconds < 1.0
    assert error is not None and error.details["code"] == "invalid" and error.details["actual"] == 900, error  # the first shared column


def test_unused_ranges_that_share_one_column_clash_and_touching_ones_do_not():
    error, _ = outline_seconds(motion_doc([(0, 10), (10, 20)]))
    assert error is not None and error.details["code"] == "invalid" and error.details["actual"] == 10, error
    error, _ = outline_seconds(motion_doc([(0, 10), (11, 20)]))
    assert error is None, error


@pytest.mark.parametrize("title", ["   ", "\u3000"])
def test_a_blank_motion_title_is_refused_in_a_file_and_by_set_motion_title(tmp_path, title):
    error, _ = outline_seconds(motion_doc([(0, 10)], title=title))
    assert error is not None and error.details["code"] == "invalid", error
    path = ts.write_segment(tmp_path, "m.json", ts.segment(0, 4))
    before = path.read_bytes()
    sup.refusal(c.cli("set-motion-title", path, title), "invalid")
    assert path.read_bytes() == before


# --- 7. session advance with a bad segment leaves work/ alone ------------------------------------------------------------


def test_an_advance_refused_before_it_starts_leaves_work_byte_for_byte_as_it_was(w):
    s = ts.session(w, "t55rw", chain=("root",))
    first = ts.seg(w, "rw_a", ts.segment(ts.ROOT_END, ts.ROOT_END + 2))
    proc, _ = ts.advance_in(w, s, s.states["root"], first, "rw_a", defect="error_termination")
    assert proc.returncode == 1, proc.stderr  # a failed attempt stays in work/
    records = list((s.path / "work").glob("*/attempt.json"))
    assert len(records) == 1, records
    record = json.loads(records[0].read_bytes())
    record["phase"], record["solver_pid"] = "solving", None  # a writer that died while solving
    records[0].write_bytes(c.canonical(record))
    before = ts.tree(s.path / "work")
    wrong_start = ts.seg(w, "rw_bad", ts.segment(3, 6))  # a child must start at its parent's end
    proc, _ = ts.advance_in(w, s, s.states["root"], wrong_start, "rw_bad")
    assert proc.returncode == 1 and proc.stdout == ""
    assert ts.tree(s.path / "work") == before
    ok, _ = ts.advance_ok(w, s, s.states["root"], ts.seg(w, "rw_good", ts.segment(ts.ROOT_END, ts.ROOT_END + 3)), "rw_good")
    assert ok["state_id"] and ts.tree(s.path / "work") != before  # the control: a real advance does clean up the dead attempt


# --- 8. an unknown session format ------------------------------------------------------------------------------------


@pytest.mark.parametrize("flags", [(), ("--deep",)])
def test_an_unknown_session_format_is_unsupported_format_on_ordinary_and_deep_inspect(w, pair_session, flags):
    copy = sup.copy_session(w, pair_session)
    meta_path = copy.path / "session.json"
    meta = json.loads(meta_path.read_bytes())
    assert meta["format"] == "asrp-session/1"
    meta["format"] = "asrp-session/9"
    meta_path.write_bytes(c.canonical(meta))
    err = sup.refusal(c.cli("results", "inspect", sup.results_path(copy, "root"), *flags), "unsupported_format")
    assert "session.json" in str(err["at"]), err


# --- 9. tools/baseline.py compare --pair on a made-up session state -----------------------------------------------------


@pytest.fixture(scope="module")
def made_up_state(w, base):
    """A copy of the root state whose attempt records a FEBio version (the stand-in's log gives none), resealed so the
    ordinary read-back accepts it: the baseline tool's environment verdict needs a version to compare."""
    copy = sup.copy_session(w, base)
    d = ts.sd(copy, "root")
    attempt = json.loads((d / "attempt.json").read_bytes())
    attempt["febio_version"] = "4.13.0"
    (d / "attempt.json").write_bytes(c.canonical(attempt))
    reseal(d)
    return copy


def seal_pair(w, s, folder: Path, *, move=None, drop=None):
    """A sealed baseline of the root state's own physics array (optionally one coordinate moved) and the pair.json
    written from the state's own records."""
    arr, surface = state_of(w, s, "root")
    tag = "case55"
    sealed = folder / tag
    (sealed / "inputs").mkdir(parents=True)
    (sealed / "physics").mkdir()
    inputs = {"scene.json": b'{"scene": "made up"}\n', "trajectory.json": b'{"motion": "made up"}\n'}
    for name, data in inputs.items():
        (sealed / "inputs" / name).write_bytes(data)
    kept = arr.copy()
    if move is not None:
        kept[move] += 1e-3
    np.save(sealed / "physics" / "display.npy", kept)
    attempt = json.loads((ts.sd(s, "root") / "attempt.json").read_bytes())
    threads = attempt["settings"]["solver_settings"]["environment"]["thread_env"]
    record = {"format": "asrp-baseline/1", "asrp_exit_code": 0, "software": {"febio": attempt["febio_version"], "python": "3"},
              "thread_environment": threads, "inputs": {n: sha(d) for n, d in inputs.items()},
              "results": {"physics/display.npy": {"frames": arr.shape[0], "vertices": arr.shape[1],
                                                  "sha256": sha((sealed / "physics" / "display.npy").read_bytes())}}}
    (sealed / "baseline.json").write_text(json.dumps(record), encoding="utf-8")
    scene = sup.manifest(s, "root")["scene"]
    pair = {"tag": tag, "sealed_manifest_sha256": sha((sealed / "baseline.json").read_bytes()),
            "sealed_motion": {"sha256": sha(inputs["trajectory.json"])}, "revision": scene["revision"],
            "store_id": scene["store_id"], "segment": {"sha256": sha((ts.sd(s, "root") / "segment.json").read_bytes())},
            "sealed_software": {"febio": attempt["febio_version"]}, "thread_environment": threads,
            "objects": [{"role": "tissue", "id": w.ids[ts.TISSUE], "surface_id": surface}]}
    (folder / "pair.json").write_text(json.dumps(pair), encoding="utf-8")
    if drop:
        (sealed / drop).unlink()
    return sealed, folder / "pair.json"


def baseline_compare(s, sealed, pair, report):
    proc = subprocess.run([sys.executable, "-B", str(REPO / "tools" / "baseline.py"), "compare", str(sealed),
                           str(sup.results_path(s, "root")), "--pair", str(pair), "--report", str(report)],
                          cwd=REPO, capture_output=True, text=True, encoding="utf-8", timeout=600)
    return proc, json.loads(report.read_bytes())


def test_baseline_pair_passes_for_the_honest_pair_and_one_moved_coordinate_fails_only_geometry(w, made_up_state, tmp_path):
    base = made_up_state
    sealed, pair = seal_pair(w, base, tmp_path / "honest")
    proc, report = baseline_compare(base, sealed, pair, tmp_path / "honest.json")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert {k: v["passed"] for k, v in report.items() if isinstance(v, dict) and "passed" in v} == {
        "identity": True, "drive": True, "environment": True, "geometry": True}
    sealed, pair = seal_pair(w, base, tmp_path / "moved", move=(2, 7, 1))  # 1e-3 mm on one coordinate of one vertex
    proc, report = baseline_compare(base, sealed, pair, tmp_path / "moved.json")
    assert proc.returncode == 1, proc.stdout
    assert {k: report[k]["passed"] for k in ("identity", "drive", "environment", "geometry")} == {
        "identity": True, "drive": True, "environment": True, "geometry": False}
    worst = report["geometry"]["layers"]["physics"]["max_mm"]
    assert abs(worst - 1e-3) < 1e-9, worst  # the moved amount, taken from the input


def test_baseline_pair_with_an_unreadable_seal_reports_the_pair_verdicts_not_the_run_ones(w, made_up_state, tmp_path):
    base = made_up_state
    sealed, pair = seal_pair(w, base, tmp_path / "broken", drop="physics/display.npy")
    proc, report = baseline_compare(base, sealed, pair, tmp_path / "broken.json")
    assert proc.returncode == 1
    assert set(report) >= {"identity", "drive", "environment", "geometry"}
    assert not ({"inputs", "pc2"} & set(report)), sorted(report)
    assert all(report[k]["passed"] is False for k in ("identity", "drive", "environment", "geometry"))


# --- 10. BRIEF_fix item 11: a rotating jaw, a resealed array, and no trace of a refusal -----------------------------------


def test_a_rotating_jaw_that_differs_by_a_tenth_of_a_degree_is_refused_and_the_same_one_is_compared(w, tmp_path):
    degrees = [0.0, 0.0, 2.5, 5.0, 7.5, 10.0]  # frames 0..5; the root segment is still until frame 1
    head = [ts.turn_z(math.radians(a), ts.HEAD_PIVOT) for a in degrees]
    s = ts.session(w, "t55rj", chain=())
    doc = ts.segment(0, 5, initialization={"kind": "gravity", "settle_until_frame": 1}, drivers={"head": head})
    out, _ = ts.advance_ok(w, s, "root", ts.seg(w, "rj_root", doc), "rj_root")
    s.states["root"] = out["state_id"]
    arr, surface = state_of(w, s, "root")
    points = arr + np.linspace(0.0, 0.5, 6)[:, None, None] * np.array([0.0, 0.0, 1.0])
    ids = list(range(6))
    honest = zexport(tmp_path / "z_honest", points, arr[0], ids, mats=head)
    res = run_compare(w, s, "root", surface, honest, tmp_path / "out_honest")
    assert res.returncode == 0, res.stdout + res.stderr  # the same motion, mapped to Ziva's axes: compared
    off = [ts.turn_z(math.radians(a * 0.99), ts.HEAD_PIVOT) for a in degrees]  # 9.9 degrees at the end
    wrong = zexport(tmp_path / "z_wrong", points, arr[0], ids, mats=off)
    (tmp_path / "res").mkdir()
    out = tmp_path / "res" / "out"
    err = sup.refusal(run_compare(w, s, "root", surface, wrong, out), "invalid")
    assert "same jaw motion" in err["message"], err
    nothing_left(out)


def test_a_resealed_array_tamper_passes_the_ordinary_read_and_is_caught_by_deep(w, pair_session):
    copy = sup.copy_session(w, pair_session)
    d = ts.sd(copy, "a")
    manifest_path = d / "results.json"
    manifest = json.loads(manifest_path.read_bytes())
    (stream,) = [x for x in manifest["streams"] if x["object_id"] == w.ids[ts.TISSUE] and x["layer"] == "physics"
                 and x["available"]]
    path = d / stream["array"]["path"]
    data = bytearray(path.read_bytes())
    data[-8:] = struct.pack("<d", struct.unpack("<d", data[-8:])[0] + 1e-3)  # the last float64, the header untouched
    path.write_bytes(bytes(data))
    was = stream["array"]["sha256"]
    stream["array"]["sha256"], stream["array"]["bytes"] = sha(data), len(data)
    header_path = d / stream["header"]["path"]  # the header names the array's digest; the manifest names the header's
    header = json.loads(header_path.read_bytes())

    def reseal_digest(x):
        if isinstance(x, dict):
            if x.get("sha256") == was:
                x["sha256"], x["bytes"] = stream["array"]["sha256"], len(data)
            for v in x.values():
                reseal_digest(v)
        elif isinstance(x, list):
            for v in x:
                reseal_digest(v)

    reseal_digest(header)
    header_path.write_bytes(c.canonical(header))
    stream["header"]["sha256"], stream["header"]["bytes"] = sha(header_path.read_bytes()), header_path.stat().st_size
    manifest_path.write_bytes(c.canonical(manifest))
    ordinary = c.cli("results", "inspect", manifest_path)
    assert ordinary.returncode == 0, ordinary.stderr  # resealed: the ordinary read-back sees nothing wrong
    err = sup.refusal(c.cli("results", "inspect", manifest_path, "--deep"), "invalid")
    assert "streams" in json.dumps(err) or "array" in json.dumps(err), err


def test_a_relative_store_is_read_from_the_working_folder_and_an_escape_is_still_refused(tmp_path, monkeypatch):
    """A researcher types `--store store` from the folder that holds it (docs/16); `..` out of it stays refused."""
    from asrp_core import revision_store
    (tmp_path / "store").mkdir()
    (tmp_path / "store" / "a.txt").write_text("x", encoding="utf-8")
    (tmp_path / "outside.txt").write_text("x", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    got = revision_store.resolved_under(Path("store"), "a.txt")
    assert got.read_text(encoding="utf-8") == "x"
    with pytest.raises(revision_store.RevisionError) as e:
        revision_store.resolved_under(Path("store"), "../outside.txt")
    assert e.value.details["code"] == "invalid"
