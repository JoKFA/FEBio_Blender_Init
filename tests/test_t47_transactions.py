"""T-47 heavy judge tests: segment refusals, solver-output gates, identity and reuse, session transactions, clear-archive,
export-state, strict readers, the locked environment, session create refusals, the comparison lineage (store-and-results-
interface.md 2.5-2.10, 3.1, 3.2, 4; G-1..G-17; hand arithmetic, never the code's output). The scene adds the unattached
`lid` (no solver body, 3.2). Most tests share the main session (root, A, B) and add children of the root with their own
plate end (`probe_doc(tag)`, one tag per request, so no request is reused by accident).
"""

import json
import os
import re
import shutil
import time
from pathlib import Path

import c02_support as c
import numpy as np
import pytest
import t47_session as ts
import t47_standin as sti

HEX64 = re.compile(r"[0-9a-f]{64}")
N_A = ts.A_END - ts.ROOT_END  # records a child A writes (frames ROOT_END + 1 .. A_END)


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    w = ts.make_world(tmp_path_factory.mktemp("t47s3"), extra_bone=True)
    w.main = ts.session(w, "main", ("root", "a", "b"))
    w.docs = {"root": ts.root_doc(), "a": ts.child_a_doc(), "b": ts.child_b_doc()}
    w.effective = ts.effective(ts.CHAIN)
    w.landmarks = ts.landmark_tracks(ts.CHAIN)
    w.root_input = ts.Input(ts.sd(w.main, "root") / "model.feb")
    return w


def manifest(folder: Path) -> dict:
    return json.loads((Path(folder) / "results.json").read_bytes())


def files_under(folder: Path) -> set[Path]:
    return {p for p in Path(folder).rglob("*") if p.is_file()} if Path(folder).is_dir() else set()


def identity(s, state: str) -> dict:
    return json.loads((ts.sd(s, state) / "state.json").read_bytes())["identity"]


def tissue_stream(m: dict, w, layer: str) -> dict:
    (found,) = [x for x in m["streams"] if x["object_id"] == w.ids[ts.TISSUE] and x["layer"] == layer and x["available"]]
    return found


def export_playback(results: Path, stream: dict, out: Path, *more, env=None):
    return c.cli("results", "export-playback", results, "--object", stream["object_id"], "--surface",
                 stream["surface_id"], "--layer", stream["layer"], "--out", out, *more, extra_env=env)


def snapshot(s) -> tuple[dict, bytes, list[str]]:
    return {name: ts.tree(ts.sd(s, name)) for name in s.states}, ts.pointer(s), ts.names(s)


def unchanged(s, snaps: dict, ptr: bytes, listing: list[str]) -> None:
    """2.9, 4: a failed or killed advance publishes nothing and changes no published state nor current.json."""
    assert ts.names(s) == listing, ("a state (or a half-published folder) appeared", sorted(set(ts.names(s)) ^ set(listing)))
    assert ts.pointer(s) == ptr, "current.json changed"
    for name, snap in snaps.items():
        assert ts.tree(ts.sd(s, name)) == snap, f"the files of published state {name} changed"


def active(s) -> dict | None:
    path = s.path / "work" / "active.json"
    return json.loads(path.read_bytes()) if path.is_file() else None


def _flip(path: Path) -> None:
    data = bytearray(path.read_bytes())
    data[len(data) // 2] ^= 0x01
    path.write_bytes(bytes(data))


def child_of_root(w, tag: int) -> str:
    """Publish probe_doc(tag) as a child of the main root; its state id."""
    out, _ = ts.advance_ok(w, w.main, w.main.states["root"], ts.seg(w, f"probe{tag}", ts.probe_doc(tag)), f"probe{tag}")
    return out["state_id"]


# --- segment refusals (3.1 table) -------------------------------------------------------------------------------------


def refuse(w, tmp_path, parent: str, file: str, doc, code: str, at) -> dict:
    path = ts.write_segment(tmp_path, file, doc)
    before = ts.names(w.main)
    proc, journal = ts.advance_in(w, w.main, parent, path, file)
    err = c.error(proc)
    assert err["code"] == code and (err["at"] in at if isinstance(at, tuple) else err["at"] == at), (file, err)
    assert ts.names(w.main) == before and ts.calls(journal) == [], f"{file}: published or started the solver"
    return err


def _root(**changes) -> dict:
    return {**ts.root_doc(), **changes}


def _child(**changes) -> dict:
    return {**ts.child_a_doc(), **changes}


def _without(key: str) -> dict:
    return {k: v for k, v in ts.root_doc().items() if k != key}


_RAW = json.dumps(ts.root_doc())
_PLATE = ts.root_doc()["drivers"]["plate_drive"]
SEGMENT_CASES = {
    # label: (parent "root" or the main root's child, document or raw bytes, code, pointer after the file name);
    # a file that is not JSON or not UTF-8 is refused by any decoder, so only the strict-JSON rules are judged here
    "duplicate_key": ("root", _RAW.replace('"end_frame": 8', '"end_frame": 8, "end_frame": 8').encode(), "invalid", ""),
    "format": ("root", _root(format="asrp-segment/2"), "unsupported_format", "#/format"),
    "unknown_top_key": ("root", _root(step={"substeps": 4}), "invalid", "#/step"),
    "start_not_parent_end": ("child", ts.segment(ts.ROOT_END - 1, ts.A_END), "invalid", "#/start_frame"),
    "no_initialization": ("root", _without("initialization"), "invalid", "#/initialization"),
    "initialization_on_child": ("child", _child(initialization={"kind": "non_neutral"}), "invalid", "#/initialization"),
    "settle_beyond_end": ("root", _root(initialization={"kind": "gravity", "settle_until_frame": ts.ROOT_END + 1}),
                          "invalid", "#/initialization/settle_until_frame"),
    "non_neutral_never_moves": ("root", ts.segment(0, 4, initialization={"kind": "non_neutral"},
                                                   drivers={"plate_drive": [ts.EYE] * 5},
                                                   landmarks={"lm_a": ts.lm_rows([0, 0, 0], [0, 0, 1], 4)}),
                                "invalid", ("#/initialization", "#/initialization/kind")),  # 3.1: either
    "moves_in_settle_window": ("root", _root(drivers={"plate_drive": [ts.EYE, ts.EYE, ts.translation(0, 0, 0.01)]
                                                      + _PLATE[3:]}), "invalid", "#/drivers/plate_drive/2"),
    "row_count": ("root", _root(drivers={"plate_drive": _PLATE[:-1]}), "invalid", "#/drivers/plate_drive"),
    "derived_given": ("root", _root(drivers={**ts.root_doc()["drivers"], "corner_drive": [ts.EYE] * (ts.ROOT_END + 1)}),
                      "invalid", "#/drivers/corner_drive"),
    "not_rigid_row": ("root", _root(drivers={"plate_drive": _PLATE[:5] + [[2.0] + ts.EYE[1:]] + _PLATE[6:]}),
                      "invalid", "#/drivers/plate_drive/5"),
    "unknown_channel_moves": ("root", _root(drivers={**ts.root_doc()["drivers"], "ghost": [ts.EYE] * 6 + [
        ts.translation(0, 0, 1e-3)] * (ts.ROOT_END - 5)}), "invalid", "#/drivers/ghost/6"),
    "unknown_landmark_moves": ("root", _root(landmarks={**ts.root_doc()["landmarks"], "lm_ghost": [[0, 0, 0]] * 7 + [
        [0, 1e-6, 0]] * (ts.ROOT_END - 6)}), "invalid", "#/landmarks/lm_ghost/7"),
}


@pytest.mark.parametrize("label", sorted(SEGMENT_CASES))
def test_a_bad_segment_is_refused_where_3_1_says_before_the_solver(world, tmp_path, label):
    parent, doc, code, pointer_ = SEGMENT_CASES[label]
    file = f"x_{label}.json"
    at = tuple(file + p for p in pointer_) if isinstance(pointer_, tuple) else file + pointer_
    refuse(world, tmp_path, "root" if parent == "root" else world.main.states["root"], file, doc, code, at)


def _seam_off() -> list[list[float]]:
    plate = [list(r) for r in ts.child_a_doc()["drivers"]["plate_drive"]]
    plate[0][3] += 1e-6  # 1e-6 mm: far above 1e-9
    return plate


SEAMS = {
    # label: (child document, pointer, actual, expected) -- 3.1: a seam row off by more than 1e-9, with both values
    "explicit_channel": (lambda: _child(drivers={"plate_drive": _seam_off()}), "#/drivers/plate_drive/0",
                         lambda: _seam_off()[0], lambda w: ts.rows(w.effective["plate_drive"][ts.ROOT_END])),
    "held_channel_pulled_to_zero": (lambda: _child(drivers={**ts.child_a_doc()["drivers"], "head": [ts.EYE] * (N_A + 1)}),
                                    "#/drivers/head/0", lambda: ts.EYE,
                                    lambda w: ts.rows(ts.mat(ts.turn_z(ts.HEAD_A, ts.HEAD_PIVOT)))),
    "landmark": (lambda: _child(landmarks={"lm_a": [[0.0, 0.0, 0.0]] * (N_A + 1)}), "#/landmarks/lm_a/0",
                 lambda: [0.0, 0.0, 0.0], lambda w: ts.LM_A_END),
}


@pytest.mark.parametrize("label", sorted(SEAMS))
def test_a_child_seam_off_the_parents_end_is_refused_with_actual_and_expected(world, tmp_path, label):
    make, pointer_, actual, expected = SEAMS[label]
    file = f"seam_{label}.json"
    err = refuse(world, tmp_path, world.main.states["root"], file, make(), "invalid", file + pointer_)
    assert err["actual"] == pytest.approx(actual(), abs=1e-15)
    assert err["expected"] == pytest.approx(expected(world), abs=1e-12)


def test_unknown_all_identity_channels_are_ignored_noted_and_not_sent(world):
    """3.1 "未知通道": an all-identity unknown channel and an all-zero unknown landmark are left out of input, samples,
    model and plan and noted exactly at attempt.json#/ignored_channels (G-16)."""
    w = world
    doc = ts.probe_doc(33)
    doc["drivers"]["ghost"] = [ts.EYE] * (N_A + 1)
    doc["landmarks"]["lm_ghost"] = [[0.0, 0.0, 0.0]] * (N_A + 1)
    out, _ = ts.advance_ok(w, w.main, w.main.states["root"], ts.seg(w, "ghost", doc), "ghost")
    d = ts.sd(w.main, out["state_id"])
    for f in ("input.json", "samples.json", "model.feb", "output_plan.json"):
        assert b"ghost" not in (d / f).read_bytes(), f
    noted = json.loads((d / "attempt.json").read_bytes()).get("ignored_channels")
    assert noted == {"drivers": ["ghost"], "landmarks": ["lm_ghost"]}, noted


# --- the solver's output: raw-record gates, how a run ended, the must-do checks -----------------------------------------


_AT = re.escape(f"positions.txt#/records/{N_A // 2}/")
GATES = {
    # label: (stand-in defect, on the root?, code, `at` pattern or None). A duplicated time is also off its planned
    # time (the same pointer), and the printed-time rule is G-26's (tests/test_t47_review.py).
    "too_few": ("too_few", False, "invalid", r"positions\.txt#/records/\d+/(time|rows)"),
    "wrong_time": ("wrong_time", False, "invalid", _AT + "time"),
    "truncated_row": ("truncated_row", False, "invalid", _AT + "rows"),
    "no_final_dump": ("no_final_dump", False, "solver_failed", "model.log"),
    "dump_before_last": ("dump_before_last", False, "solver_failed", "model.log"),
    "abnormal_exit": ("abnormal_exit", False, "solver_failed", None),
    "short_log": ("short_log", False, "solver_failed", None),
}


@pytest.mark.parametrize("label", sorted(GATES))
def test_a_run_whose_records_or_ending_are_wrong_is_refused_after_the_solver_and_publishes_nothing(world, label):
    """2.9: a fault in the raw records of a run that ended normally is `invalid` at the record (only the gate can catch
    it); a run that did not end right is `solver_failed`."""
    w, s = world, world.main
    defect, on_root, code, at = GATES[label]
    before = ts.names(s)
    parent, doc, more = ("root", ts.root_variant(1), {}) if on_root else (s.states["root"], ts.probe_doc(1),
                                                                         {"fail_on": "restart"})
    proc, journal = ts.advance_in(w, s, parent, ts.seg(w, label, doc), label, defect=defect, **more)
    err = c.error(proc)
    assert len(ts.calls(journal)) == 1 and err["code"] == code, (label, err)
    assert at is None or re.fullmatch(at, err["at"] or ""), (label, err)
    assert ts.names(s) == before


@pytest.mark.parametrize("spec", [{"defect": "error_termination"}, {"log_ends_early": True}],
                         ids=["error_termination", "last_convergence_short_of_the_end"])
def test_a_run_whose_log_fails_while_its_restart_files_are_complete_is_solver_failed_and_publishes_nothing(world, spec):
    """Mutation survivors 5b and 9. 2.9 `solver_failed` (`model.log`): error termination, or the last convergence short
    of the planned end, while records and final archive are those of a good run; the request without the fault runs."""
    w, s = world, world.main
    snaps, ptr, listing = snapshot(s)
    segment = ts.seg(w, "log_fails", ts.probe_doc(26 if "defect" in spec else 27))
    proc, journal = ts.advance_in(w, s, s.states["root"], segment, "log_fails", fail_on="restart", **spec)
    err = c.error(proc)
    assert err["code"] == "solver_failed" and err["at"] == "model.log", err
    assert len(ts.calls(journal)) == 1, "the stand-in did not run"
    unchanged(s, snaps, ptr, listing)
    out, _ = ts.advance_ok(w, s, s.states["root"], segment, "log_fails_again")
    assert out["reused"] is False and ts.current(s.path) == out["state_id"]


@pytest.mark.parametrize("writer", ["advance", "clear-archive"])
def test_failed_attempts_keep_text_and_the_next_writer_keeps_the_latest_failure(world, writer):
    w = world
    s = ts.session(w, "failed_cleanup", ("root", "a"))
    before = snapshot(s)
    attempt_dirs = []
    probe = ts.seg(w, "failed_cleanup", ts.probe_doc(77))
    for tag in ("first", "second"):
        proc, _ = ts.advance_in(w, s, s.states["root"], probe, tag, defect="no_final_dump", fail_on="restart")
        assert c.error(proc)["code"] == "solver_failed"
        attempt = s.path / "work" / active(s)["attempt_id"]
        attempt_dirs.append(attempt)
        expected_text = {"continue.rst", "model.log", "positions.txt", "solver-console.txt"}
        files = files_under(attempt)
        assert expected_text <= {file.name for file in files}
        assert all(file.suffix not in (".dmp", ".xplt", ".npy") for file in files)
    unchanged(s, *before)
    first, second = attempt_dirs
    assert first.is_dir() and second.is_dir()
    newer = time.time() + 3600
    os.utime(first, times=(newer, newer))  # Directory mtime now picks the wrong failure.
    partial = second / "solve" / "state.dmp.partial"
    partial.write_bytes(b"unfinished binary")
    text = second / "solve" / "positions.txt"
    original = text.read_bytes()
    diagnostic = second / "solve" / "state.dmp.txt"
    diagnostic.write_bytes(b"archive diagnostics")
    unknown = s.path / "work" / "unrelated.txt"
    unknown.write_bytes(b"external note")
    if writer == "advance":
        out, _ = ts.advance_ok(w, s, s.states["root"], probe, "after_failures")
        assert not out["reused"]
    else:
        assert c.ok(ts.clear(s, "a", w.env))["removed"]
        assert ts.pointer(s) == before[1] and ts.names(s) == before[2]
    assert not first.exists() and not partial.exists() and text.read_bytes() == original
    assert unknown.read_bytes() == b"external note"
    assert diagnostic.read_bytes() == b"archive diagnostics"
    assert ts.tree(ts.sd(s, "root")) == before[0]["root"]


def _coords(w) -> dict[int, np.ndarray]:
    return {int(n.get("id")): np.array([float(x) / ts.K for x in n.text.split(",")])
            for n in w.root_input.root.find("Mesh/Nodes")}


def _tets(w) -> list[list[int]]:
    mats = {m.get("name"): m.get("type") for m in w.root_input.root.find("Material")}
    domains = {d.get("name"): d.get("mat") for d in w.root_input.root.find("MeshDomains")}
    return [[int(x) for x in e.text.split(",")] for el in w.root_input.root.find("Mesh").iter("Elements")
            if mats.get(domains.get(el.get("name"))) != "rigid body" for e in el]


def _ratios(coords, tets, node, push) -> list[float]:
    def vol(p):
        return np.dot(np.cross(p[1] - p[0], p[2] - p[0]), p[3] - p[0]) / 6

    return [vol([coords[n] + (push if n == node else 0) for n in t]) / vol([coords[n] for n in t])
            for t in tets if node in t]


def _free_interior_node(w) -> int:
    held = ts.rigid_set_nodes(w.root_input)
    tissue, _ = w.root_input.element_node_sets()
    coords = _coords(w)
    (node,) = [n for n in tissue - held if np.allclose(coords[n], [5.0, 5.0, 2.5])]
    return node


def push_spec(node: int, vec_mm, from_frame=ts.ROOT_END + 2) -> dict:
    return {"from_time": ts.frame_time(from_frame), "nodes": {str(node): [v * ts.K for v in vec_mm]}}


def _check_push(w, check: str) -> dict:
    if check == "b":  # a hard-attached tissue node on the top face leaves the plate
        tissue, coords = w.root_input.element_node_sets()[0], _coords(w)
        top = sorted(n for n in tissue & ts.rigid_set_nodes(w.root_input) if abs(coords[n][2] - 10.0) < 1e-9)
        return push_spec(top[len(top) // 2], [0.01, 0.0, 0.0])
    if check == "b2":  # a spring anchor leaves its body
        return push_spec(sorted(w.root_input.spring_anchor_nodes())[-1], [0.0, 0.01, 0.0])
    node, push = _free_interior_node(w), np.array([0.0, 0.0, -6.0])
    assert min(_ratios(_coords(w), _tets(w), node, push)) < 0  # by my own arithmetic, some tet turns inside out
    return push_spec(node, push.tolist())


@pytest.mark.parametrize("check, tag", [("b", 15), ("b2", 16), ("d", 17)])
def test_a_failed_must_do_check_is_refused_at_its_check_publishes_nothing_and_changes_nothing(world, check, tag):
    """2.9 `invalid` at checks.json#/objects/<id>/checks/<b,b2,d>; nothing published, the attempt's diagnostics and a
    `failed` progress file stay in work/ (G-9); the same request without the fault then runs."""
    w, s = world, world.main
    snaps, ptr, listing = snapshot(s)
    segment = ts.seg(w, f"check_{check}", ts.probe_doc(tag))
    proc, _ = ts.advance_in(w, s, s.states["root"], segment, f"check_{check}", push=_check_push(w, check))
    err = c.error(proc)
    assert err["code"] == "invalid" and err["at"] == f"checks.json#/objects/{w.ids[ts.TISSUE]}/checks/{check}", err
    unchanged(s, snaps, ptr, listing)
    assert files_under(s.path / "work") and (active(s) or {}).get("phase") == "failed", active(s)
    out, _ = ts.advance_ok(w, s, s.states["root"], segment, f"check_{check}_again")
    assert out["reused"] is False and ts.current(s.path) == out["state_id"]


def _band_push(w, accept):
    """(node, push in mm) of the first axis push of a free tissue node whose tet volume ratios, by my own arithmetic on the
    root input's mesh, `accept` says. T-57 S4: the pushes of the two tests below can no longer come from one interior
    node, because a ratio below 0.5 now fails (policy /2) while one above 2.0 on this unmarked mesh is only reported."""
    held, (tissue, _) = ts.rigid_set_nodes(w.root_input), w.root_input.element_node_sets()
    coords, tets = _coords(w), _tets(w)
    for node in sorted(tissue - held):
        for axis in ([0, 0, -1], [0, 0, 1], [1, 0, 0], [-1, 0, 0], [0, 1, 0], [0, -1, 0]):
            for size in np.arange(0.5, 12.0, 0.25):
                push = np.array(axis, float) * size
                if accept(_ratios(coords, tets, node, push)):
                    return node, push
    pytest.fail("no push of a free node has the wanted volume ratios: the helper's search is wrong")


def _clear_of_the_bounds(r) -> bool:
    return not any(1.95 < x <= 2.1 or 0.45 < x < 0.55 for x in r)


def test_a_volume_ratio_above_two_on_an_unmarked_mesh_publishes_with_the_unmarked_mesh_warning(world):
    """T-57 S4 (07 check (d), policy /2): the cube's lattice mesh carries no tip set, so a ratio above 2.0 cannot be told
    from a tip: reported (`volume_ratio_unmarked_mesh`), published. Before S4 the code was `volume_ratio_out_of_range`."""
    w = world
    node, push = _band_push(w, lambda r: min(r) > 0.55 and max(r) > 2.1 and _clear_of_the_bounds(r))
    out, _ = ts.advance_ok(w, w.main, w.main.states["root"], ts.seg(w, "vol", ts.probe_doc(9)), "vol",
                           push=push_spec(node, push.tolist()))
    assert out["warnings"] == ["volume_ratio_unmarked_mesh"], out
    assert b"volume_ratio_unmarked_mesh" in (ts.sd(w.main, out["state_id"]) / "checks.json").read_bytes()
    assert b"volume_ratio_out_of_range" not in (ts.sd(w.main, out["state_id"]) / "checks.json").read_bytes()


def test_a_volume_ratio_below_half_is_refused_at_check_d_and_publishes_nothing(world):
    """T-57 S4: a ratio below 0.5 fails on every mesh under /2 (it was a warning under /1)."""
    w, s = world, world.main
    node, push = _band_push(w, lambda r: 0.1 < min(r) < 0.45 and max(r) < 1.9)
    snaps, ptr, listing = snapshot(s)
    segment = ts.seg(w, "vol_low", ts.probe_doc(18))
    proc, _ = ts.advance_in(w, s, s.states["root"], segment, "vol_low", push=push_spec(node, push.tolist()))
    err = c.error(proc)
    assert err["code"] == "invalid" and err["at"] == f"checks.json#/objects/{w.ids[ts.TISSUE]}/checks/d", err
    unchanged(s, snaps, ptr, listing)


# --- identity and reuse -----------------------------------------------------------------------------------------------


def test_an_identical_request_is_reused_and_another_input_on_the_same_parent_forks(world):
    """2.9, 3.2: a second input on a parent is a sibling that touches neither parent nor sibling; the same parent and
    input again is reused (no solver), prints the published state and moves current.json."""
    w, s = world, world.main
    root, a = s.states["root"], s.states["a"]
    snaps = {name: ts.tree(ts.sd(s, name)) for name in ("root", "a")}
    fork, _ = ts.advance_ok(w, s, root, ts.seg(w, "fork3", ts.probe_doc(3)), "fork3")
    f = fork["state_id"]
    assert f != a and fork["parent_state_id"] == root == identity(s, f)["parent_state_id"]
    assert ts.current(s.path) == f and all(ts.tree(ts.sd(s, name)) == snap for name, snap in snaps.items())
    for state in (a, f):
        c.ok(c.cli("results", "inspect", ts.state_dir(s.path, state)))
    listing = ts.names(s)
    out, journal = ts.advance_ok(w, s, root, w.seg["a"], "again_a")
    assert out == {"parent_state_id": root, "results": f"states/{a}/results.json",
                   "results_sha256": ts.sha((ts.sd(s, "a") / "results.json").read_bytes()), "reused": True,
                   "session_id": s.id, "state_id": a, "warnings": []}
    assert ts.calls(journal) == [] and ts.current(s.path) == a
    assert ts.tree(ts.sd(s, "a")) == snaps["a"] and ts.names(s) == listing


def reverse_keys(value):
    """The same JSON value with every object's keys in reverse order (a reformatted file, same content)."""
    if isinstance(value, dict):
        return {k: reverse_keys(value[k]) for k in sorted(value, reverse=True)}
    if isinstance(value, list):
        return [reverse_keys(v) for v in value]
    return value


def explicit_hold_of_b() -> dict:
    """B names no channel; this names every declared channel held at A's end exactly as sealed, and says `linear`."""
    n = ts.B_END - ts.A_END
    a, root = ts.child_a_doc(), ts.root_doc()
    return ts.segment(ts.A_END, ts.B_END, interpolation="linear",
                      drivers={"plate_drive": [a["drivers"]["plate_drive"][-1]] * (n + 1),
                               "head": [root["drivers"]["head"][-1]] * (n + 1), "lid_drive": [ts.EYE] * (n + 1)},
                      landmarks={"lm_a": [a["landmarks"]["lm_a"][-1]] * (n + 1),
                                 "lm_b": [a["landmarks"]["lm_b"][-1]] * (n + 1), "lm_c": [ts.LM_C_REST] * (n + 1)})


def a_with_unknown_identity_channels() -> dict:
    doc = ts.child_a_doc()
    return {**doc, "drivers": {**doc["drivers"], "ghost": [ts.EYE] * (N_A + 1)},
            "landmarks": {**doc["landmarks"], "lm_ghost": [[0.0, 0.0, 0.0]] * (N_A + 1)}}


def a_with_seam_inside_tolerance() -> dict:
    doc = ts.child_a_doc()
    plate = [list(r) for r in doc["drivers"]["plate_drive"]]
    plate[0][3] += 4e-10  # within the 1e-9 mm seam tolerance (3.1): replaced by the parent's sealed value
    return {**doc, "drivers": {**doc["drivers"], "plate_drive": plate}}


SAME_STATE = {
    # label: (parent name, document or raw bytes, the published state it must be)
    "reformatted_file": ("root", lambda: json.dumps(reverse_keys(ts.child_a_doc()), separators=(",", ":")).encode(), "a"),
    "explicit_hold_against_omitted": ("a", explicit_hold_of_b, "b"),
    "all_identity_unknown_channels": ("root", a_with_unknown_identity_channels, "a"),
    "row_0_inside_the_seam_tolerance": ("root", a_with_seam_inside_tolerance, "a"),
}


@pytest.mark.parametrize("label", sorted(SAME_STATE))
def test_what_must_not_change_a_state_id(world, label):
    """3.2: the raw file is evidence only; these give the same effective input, so the same state, reused and current."""
    w, s = world, world.main
    parent, make, want = SAME_STATE[label]
    doc = make()
    assert doc != w.docs[want]  # a file that really differs from the one that made the state
    out, journal = ts.advance_ok(w, s, s.states[parent], ts.seg(w, label, doc), label)
    assert out["state_id"] == s.states[want] and out["reused"] is True, (label, out)
    assert ts.calls(journal) == [] and ts.current(s.path) == s.states[want]


def root_with_settle(n: int) -> dict:
    return {**ts.root_doc(), "initialization": {"kind": "gravity", "settle_until_frame": n}}


def test_another_settle_window_is_another_state_and_one_file_on_both_roots_differs_only_by_the_parent(world):
    """3.2: settle 2 against 3 (same rows) differs only in input_sha256; both roots end with the same values, so a child
    naming no channel has one effective input on both and only parent_state_id tells them apart (A-13)."""
    w, s = world, world.main
    out, _ = ts.advance_ok(w, s, "root", ts.seg(w, "settle2", root_with_settle(2)), "settle2")
    other = out["state_id"]
    assert out["reused"] is False and other != s.states["root"]
    assert json.loads((ts.sd(s, other) / "input.json").read_bytes())["initialization"] == \
        {"kind": "gravity", "settle_until_frame": 2}
    mine, theirs = identity(s, other), identity(s, "root")
    assert mine["input_sha256"] != theirs["input_sha256"]
    assert {k: v for k, v in mine.items() if k != "input_sha256"} == {k: v for k, v in theirs.items() if k != "input_sha256"}
    hold = ts.seg(w, "hold", ts.segment(ts.ROOT_END, ts.ROOT_END + 2))
    x, _ = ts.advance_ok(w, s, s.states["root"], hold, "hold_x")
    y, _ = ts.advance_ok(w, s, other, hold, "hold_y")
    assert x["state_id"] != y["state_id"] and not x["reused"] and not y["reused"]
    ix, iy = identity(s, x["state_id"]), identity(s, y["state_id"])
    assert ix["input_sha256"] == iy["input_sha256"] and ix["parent_state_id"] != iy["parent_state_id"]


def test_moving_a_rigid_surface_without_a_solver_curve_is_another_state(world):
    """3.2 / A-5: the effective input holds every rigid transform per frame, whether or not it makes a solver curve."""
    w, s = world, world.main
    doc = ts.child_a_doc()
    doc["drivers"]["lid_drive"] = ts.ramp(ts.EYE, ts.translation(0.0, 0.0, 0.3), N_A)
    out, _ = ts.advance_ok(w, s, s.states["root"], ts.seg(w, "lid", doc), "lid")
    assert out["reused"] is False and out["state_id"] != s.states["a"]
    assert ts.Input(ts.sd(s, out["state_id"]) / "model.feb").curves == ts.Input(ts.sd(s, "a") / "model.feb").curves
    assert identity(s, out["state_id"])["input_sha256"] != identity(s, "a")["input_sha256"]


def test_another_interpolation_is_another_state_and_its_settings_digest_says_so(world):
    w, s = world, world.main
    out, _ = ts.advance_ok(w, s, s.states["root"], ts.seg(w, "smooth", {**ts.child_a_doc(), "interpolation": "smooth"}), "smooth")
    assert out["state_id"] != s.states["a"]
    assert identity(s, out["state_id"])["settings_sha256"] == ts.settings_sha256(s.path, "smooth") != \
        identity(s, "a")["settings_sha256"]


def test_a_damaged_published_state_with_the_same_identity_is_refused_never_recomputed_over(world):
    """2.9 `digest_mismatch`: "已存在的同身份状态 ... 与已封存成员摘要不符" (here a stream array with one bit flipped)."""
    w, s = world, world.main
    segment = ts.seg(w, "damaged", ts.probe_doc(30))
    state = ts.advance_ok(w, s, s.states["root"], segment, "damaged")[0]["state_id"]
    target = ts.sd(s, state) / [x["array"]["path"] for x in manifest(ts.sd(s, state))["streams"] if x["available"]][0]
    _flip(target)
    damaged, ptr, listing = ts.tree(ts.sd(s, state)), ts.pointer(s), ts.names(s)
    proc, journal = ts.advance_in(w, s, s.states["root"], segment, "damaged_again")
    assert c.error(proc)["code"] == "digest_mismatch" and ts.calls(journal) == [], "the damaged state was recomputed"
    assert ts.tree(ts.sd(s, state)) == damaged and ts.pointer(s) == ptr and ts.names(s) == listing


# --- one writer, kill, time-out, the two publication steps --------------------------------------------------------------


def test_a_second_writer_is_refused_at_once_readers_go_on_and_a_killed_writers_lock_blocks_nothing(world, tmp_path):
    """2.9 and 4: another writer (advance, new or published request, or clear-archive) gets `session_busy` at
    `.writer.lock` at once; inspect and exports are not blocked; the lock file a killed writer leaves blocks nothing."""
    w, s = world, world.main
    root, a = s.states["root"], s.states["a"]
    snaps, ptr, listing = snapshot(s)
    work_before = files_under(s.path / "work")
    ready = tmp_path / "ready.json"
    held = ts.seg(w, "lock_held", ts.probe_doc(4))
    env, _ = ts.journal_env(w, "lock_held", hang="restart", ready=str(ready))
    proc = ts.popen_cli("session", "advance", s.path, "--parent", root, "--segment", held, extra_env=env)
    try:
        standin = ts.wait_ready(ready, proc)
        assert ts.alive(standin)
        for label, segment in (("new request", ts.seg(w, "lock_other", ts.probe_doc(5))), ("published request", w.seg["a"])):
            started = time.monotonic()
            other, journal = ts.advance_in(w, s, root, segment, "lock_other", timeout=120)
            err = c.error(other)
            assert err["code"] == "session_busy" and err["at"] == ".writer.lock", (label, err)
            assert time.monotonic() - started < 60 and ts.calls(journal) == [], label
        err = c.error(c.cli("session", "clear-archive", s.path, "--state", a, timeout=120))
        assert err["code"] == "session_busy" and err["at"] == ".writer.lock", err
        live = ts.sd(s, "a") / "results.json"
        m = c.ok(c.cli("results", "inspect", live, timeout=120))
        assert m["subject"]["state_id"] == a
        c.ok(c.cli("results", "export-state", live, "--out", tmp_path / "package", timeout=120))
        c.ok(export_playback(live, tissue_stream(m, w, "physics"), tmp_path / "playback"))
        assert proc.poll() is None, "the first writer ended while the others ran: the lock was not held throughout"
    finally:
        ts.kill_tree(proc.pid)
        proc.communicate(timeout=60)
    assert ts.gone(standin), "killing the command's process tree left the solver running"
    assert (s.path / ".writer.lock").is_file(), "the killed writer's lock file is gone: this run does not test a stale one"
    unchanged(s, snaps, ptr, listing)
    assert files_under(s.path / "work") - work_before, "the killed attempt left no diagnostics in work/"
    out, journal = ts.advance_ok(w, s, root, held, "lock_after")
    assert out["reused"] is False and len(ts.calls(journal)) == 1 and ts.current(s.path) == out["state_id"]


@pytest.mark.parametrize("how, tag", [("mid_run", 21), ("after_first_archive_write", 22)])
def test_a_killed_advance_publishes_nothing_changes_nothing_and_the_next_write_succeeds(world, tmp_path, how, tag):
    """2.9, 4, acceptance 4, A-1: killed mid-run or right after a continuation wrote its first archive: no state, the
    parent (with its cache) and current.json byte for byte, diagnostics in work/; the same request then runs."""
    w, s = world, world.main
    snaps, ptr, listing = snapshot(s)
    work_before = files_under(s.path / "work")
    ready = tmp_path / "ready.json"
    segment = ts.seg(w, f"kill_{how}", ts.probe_doc(tag))
    spec = {"hang": "restart"} if how == "mid_run" else {"hang_after_first_dump": True}
    env, _ = ts.journal_env(w, f"kill_{how}", ready=str(ready), **spec)
    proc = ts.popen_cli("session", "advance", s.path, "--parent", s.states["root"], "--segment", segment, extra_env=env)
    try:
        standin = ts.wait_ready(ready, proc)
    finally:
        ts.kill_tree(proc.pid)
        proc.communicate(timeout=60)
    assert ts.gone(standin), "killing the command's process tree left the solver running"
    unchanged(s, snaps, ptr, listing)
    work = files_under(s.path / "work") - work_before
    assert work, "the killed attempt left no diagnostics in work/"
    if how == "after_first_archive_write":
        firsts = [p for p in work if (sti.read_archive(p) or {}).get("time") == pytest.approx(ts.frame_time(ts.ROOT_END))]
        assert firsts, "the stand-in's first archive write is not in the attempt folder: the kill came too early"
    out, journal = ts.advance_ok(w, s, s.states["root"], segment, f"kill_{how}_again")
    assert out["reused"] is False and len(ts.calls(journal)) == 1 and ts.current(s.path) == out["state_id"]
    d = ts.sd(s, out["state_id"])
    assert sti.read_archive(d / "cache" / "state.dmp")["time"] == pytest.approx(ts.frame_time(ts.A_END), abs=1e-12)
    assert manifest(d)["timeline"]["absolute_frames"] == list(range(ts.ROOT_END + 1, ts.A_END + 1))


def test_a_time_out_is_solver_failed_kills_the_solver_and_changes_nothing(world, tmp_path):
    w, s = world, world.main
    snaps, ptr, listing = snapshot(s)
    ready = tmp_path / "ready.json"
    segment = ts.seg(w, "timeout", ts.probe_doc(23))
    started = time.monotonic()
    proc, _ = ts.advance_in(w, s, s.states["root"], segment, "timeout", "--timeout", "3", timeout=300, hang="restart",
                         ready=str(ready))
    err = c.error(proc)
    assert err["code"] == "solver_failed" and err["at"] == "--timeout", err
    assert time.monotonic() - started < 240 and ready.is_file(), "the solver never started: this is not a time-out"
    assert ts.gone(json.loads(ready.read_text(encoding="utf-8"))["pid"]), "the timed-out solver is still running"
    unchanged(s, snaps, ptr, listing)
    assert (active(s) or {}).get("phase") == "failed", active(s)  # G-9
    out, _ = ts.advance_ok(w, s, s.states["root"], segment, "timeout_again")
    assert out["reused"] is False and active(s) is None  # G-9: removed after a successful publication


def test_a_state_published_while_the_pointer_could_not_move_is_complete_and_the_same_request_moves_it(world):
    """2.9 `io` row and 4: replacing current.json fails (this process holds it open): `io` at current.json with the
    published state id in `actual`; that state is complete, the pointer is old, and the same request reuses and moves."""
    w, s = world, world.main
    ptr, listing = ts.pointer(s), ts.names(s)
    segment = ts.seg(w, "pointer_held", ts.probe_doc(24))
    with open(s.path / "current.json", "rb"):
        proc, journal = ts.advance_in(w, s, s.states["root"], segment, "pointer_held")
    err = c.error(proc)
    assert err["code"] == "io" and err["at"] == "current.json", err
    new = err["actual"]
    assert isinstance(new, str) and HEX64.fullmatch(new) and len(ts.calls(journal)) == 1
    assert ts.names(s) == sorted(listing + [new]) and ts.pointer(s) == ptr
    assert c.ok(c.cli("results", "inspect", ts.state_dir(s.path, new)))["subject"]["state_id"] == new
    assert ts.sha(c.canonical(identity(s, new))) == new
    out, journal = ts.advance_ok(w, s, s.states["root"], segment, "pointer_held_again")
    assert out["reused"] is True and out["state_id"] == new and ts.calls(journal) == [] and ts.current(s.path) == new



# --- clear-archive and the continuation cache -------------------------------------------------------------------------


def test_clear_archive_keeps_results_and_id_reuses_finished_children_refuses_continuing_and_can_run_twice(world, tmp_path):
    """2.9 clear-archive, 3.2, G-1, G-10, acceptance 4: on P (a child of the root, with a child Q) clear-archive removes
    the cache only (results, state.json, id, pointer, inspect and playback unchanged; export-state works); Q's request
    is still reused; a new request from P is `recompute_required`; clearing again says removed false."""
    w, s = world, world.main
    p = child_of_root(w, 28)
    q, _ = ts.advance_ok(w, s, p, w.seg["b"], "clear_q")
    d = ts.state_dir(s.path, p)
    live = d / "results.json"
    stream = tissue_stream(manifest(d), w, "final")
    inspected = c.ok(c.cli("results", "inspect", live))
    c.ok(export_playback(live, stream, tmp_path / "before"))
    keep = {f: (d / f).read_bytes() for f in ("results.json", "state.json")}
    ptr = ts.pointer(s)
    assert c.ok(ts.clear(s, p)) == {"removed": True, "session_id": s.id, "state_id": p}
    assert not files_under(d / "cache"), "the cache is not gone"
    assert {f: (d / f).read_bytes() for f in keep} == keep and ts.pointer(s) == ptr
    assert ts.sha(c.canonical(identity(s, p))) == p and c.ok(c.cli("results", "inspect", live)) == inspected
    c.ok(export_playback(live, stream, tmp_path / "after"))
    assert ts.tree(tmp_path / "after") == ts.tree(tmp_path / "before")
    c.ok(c.cli("results", "export-state", live, "--out", tmp_path / "package"))
    out, journal = ts.advance_ok(w, s, p, w.seg["b"], "clear_q_again")
    assert out["reused"] is True and out["state_id"] == q["state_id"] and ts.calls(journal) == []
    listing = ts.names(s)
    proc, journal = ts.advance_in(w, s, p, ts.seg(w, "clear_new", ts.segment(ts.A_END, ts.A_END + 2)), "clear_new")
    err = c.error(proc)
    assert err["code"] == "recompute_required" and err["at"] in ("state.json#/cache/archive", "state.json#/cache/plot")
    assert ts.calls(journal) == [] and ts.names(s) == listing
    assert c.ok(ts.clear(s, p)) == {"removed": False, "session_id": s.id, "state_id": p}


CACHE_FAULTS = {
    # label: (what to do to the pair, code, pointer)
    "plot_missing": (lambda d: (d / "cache" / "state.xplt").unlink(), "recompute_required", "state.json#/cache/plot"),
    "archive_missing": (lambda d: (d / "cache" / "state.dmp").unlink(), "recompute_required", "state.json#/cache/archive"),
    "archive_same_size_other_bytes": (lambda d: _flip(d / "cache" / "state.dmp"), "digest_mismatch",
                                      "state.json#/cache/archive"),
    "plot_longer": (lambda d: (d / "cache" / "state.xplt").write_bytes((d / "cache" / "state.xplt").read_bytes() + b"\0"),
                    "digest_mismatch", "state.json#/cache/plot"),
}


def test_a_cache_with_a_file_missing_and_one_with_other_bytes_are_told_apart_and_a_damaged_cache_can_be_cleared(world):
    """3.2 / G-1: a missing file of the pair is `recompute_required`, a file with other bytes `digest_mismatch`, each at
    its pointer, before the solver; the good pair continues; a damaged cache is cleared without checking digests."""
    w, s = world, world.main
    p = child_of_root(w, 29)
    d = ts.state_dir(s.path, p)
    backup = {name: (d / "cache" / name).read_bytes() for name in ("state.dmp", "state.xplt")}

    def restore():
        for name, data in backup.items():
            (d / "cache" / name).write_bytes(data)

    listing = ts.names(s)
    for label, (fault, code, at) in CACHE_FAULTS.items():
        restore()
        fault(d)
        proc, journal = ts.advance_in(w, s, p, w.seg["b"], f"cache_{label}")
        err = c.error(proc)
        assert (err["code"], err["at"]) == (code, at), (label, err)
        assert ts.calls(journal) == [] and ts.names(s) == listing, label
    restore()
    out, journal = ts.advance_ok(w, s, p, w.seg["b"], "cache_control")
    assert out["reused"] is False and len(ts.calls(journal)) == 1
    _flip(d / "cache" / "state.dmp")
    assert c.ok(ts.clear(s, p))["removed"] is True and not files_under(d / "cache")
    c.ok(c.cli("results", "inspect", d / "results.json"))


# --- reading back and carrying away -----------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def carried(world, tmp_path_factory):
    """A session made from a COPY of the store (root, A and P, a second child of the root); the copy is then deleted."""
    w = world
    tmp = tmp_path_factory.mktemp("t47s3_carry")
    store = shutil.copytree(w.store, tmp / "store_copy")
    s = ts.session(w, "carry", store=store)
    s.states["p"] = ts.advance_ok(w, s, s.states["root"], ts.seg(w, "carry_p", ts.probe_doc(2)), "carry_p")[0]["state_id"]
    shutil.rmtree(store)
    return {"s": s, "tmp": tmp}


def check_child_playback(w, folder: Path, layer: str) -> None:
    """2.6, A-9, G-12: header start 0.0 and step 1.0 with the child's own frames; the receipt's absolute frames start
    at parent_end + 1; the first and the last child frame equal the hand table."""
    frames = list(range(ts.ROOT_END + 1, ts.A_END + 1))
    head = ts.pc2_header(folder / "playback.pc2")
    assert head["magic"] == b"POINTCACHE2\0" and head["version"] == 1
    assert head["start"] == 0.0 and head["rate"] == 1.0 and head["samples"] == len(frames), head
    receipt = json.loads((folder / "playback.json").read_bytes())
    assert receipt["absolute_frames"] == frames and receipt["seconds"] == [f / ts.FPS for f in frames]
    assert receipt.get("first_row", 0) == 0
    data = np.frombuffer((folder / "playback.pc2").read_bytes()[32:], dtype="<f4").reshape(len(frames), -1, 3)
    for row, f in ((0, frames[0]), (len(frames) - 1, frames[-1])):
        want = ts.expected_physics(w, f)
        if layer == "final":
            want = want + w.v1["W"] @ np.stack([w.landmarks[lm][f] for lm in ts.LM])
        assert np.abs(data[row] - want).max() <= 1e-5, (layer, f, np.abs(data[row] - want).max())


def test_a_live_child_state_reads_and_exports_without_the_store_its_parent_or_any_cache(world, carried, tmp_path):
    w, s = world, carried["s"]
    d = ts.sd(s, "a")
    live = d / "results.json"
    before = {k: v for k, v in ts.tree(d).items() if not k.startswith("cache/")}
    m = manifest(d)
    assert all(x["first_row"] == 0 for x in m["streams"] if x["available"])
    first = c.ok(c.cli("results", "inspect", live))
    for layer in ("physics", "final"):
        c.ok(export_playback(live, tissue_stream(m, w, layer), tmp_path / f"live_{layer}"))
        check_child_playback(w, tmp_path / f"live_{layer}", layer)
    shutil.rmtree(ts.sd(s, "root"))  # no parent folder, no cache anywhere: the live state still reads and exports the same
    for name in ("a", "p"):
        shutil.rmtree(ts.sd(s, name) / "cache", ignore_errors=True)
    assert c.ok(c.cli("results", "inspect", live)) == first
    c.ok(export_playback(live, tissue_stream(m, w, "physics"), tmp_path / "live_again"))
    assert ts.tree(tmp_path / "live_again") == ts.tree(tmp_path / "live_physics")
    assert {k: v for k, v in ts.tree(d).items() if not k.startswith("cache/")} == before, "reading wrote into the state"
    assert not list(d.rglob("*.pc2"))


@pytest.fixture(scope="module")
def package(world, carried):
    s = carried["s"]
    out = carried["tmp"] / "package"
    live = ts.sd(s, "a") / "results.json"
    proc = c.cli("results", "export-state", live, "--out", out, "--expect-sha256", ts.sha(live.read_bytes()))
    return {"proc": proc, "out": out, "live": ts.sd(s, "a"), "s": s}


def test_export_state_prints_both_digests_and_the_package_holds_what_2_10_lists_and_nothing_it_excludes(world, package):
    printed = c.ok(package["proc"])
    s, out, live = package["s"], package["out"], package["live"]
    assert set(printed) == {"manifest", "results_sha256", "source_results_sha256", "state_id"}
    assert printed["manifest"] == "results.json" and printed["state_id"] == s.states["a"]
    assert printed["source_results_sha256"] == ts.sha((live / "results.json").read_bytes())
    assert printed["results_sha256"] == ts.sha(c.canonical(manifest(out))) == ts.sha((out / "results.json").read_bytes())
    c.ok(c.cli("results", "inspect", out, "--expect-sha256", printed["results_sha256"]))
    pm, lm = manifest(out), manifest(live)
    sub = pm["subject"]
    assert sub["kind"] == "session_state_export" and sub["continuable"] is False
    assert sub["absent_reason"] == "exported_state" and sub["recorded_run_id"] is None
    for key in ("session_id", "state_id", "parent_state_id", "build_id"):
        assert sub[key] == lm["subject"][key], key
    assert sub["id"] == f"session-state.{lm['subject']['state_id']}"
    for f in ("segment.json", "samples.json", "checks.json", "attempt.json", "state.json"):
        assert (out / f).read_bytes() == (live / f).read_bytes(), f
    live_arrays = {(x["object_id"], x["surface_id"], x["layer"]): x for x in lm["streams"] if x["available"]}
    pkg_arrays = {(x["object_id"], x["surface_id"], x["layer"]): x for x in pm["streams"] if x["available"]}
    assert set(pkg_arrays) == set(live_arrays) and pkg_arrays
    for key, x in pkg_arrays.items():
        data = (out / x["array"]["path"]).read_bytes()
        assert ts.sha(data) == x["array"]["sha256"] == live_arrays[key]["array"]["sha256"], key  # bytes unchanged
        assert ts.sha((out / x["header"]["path"]).read_bytes()) == x["header"]["sha256"], key
    for surface in pm["surfaces"]:
        rest = surface["rest"]
        assert "base" not in rest and ".." not in rest["path"] and not Path(rest["path"]).is_absolute()
        assert ts.sha((out / rest["path"]).read_bytes()) == rest["sha256"]
    files = set(ts.tree(out))
    assert not {f for f in files if f.startswith(("cache/", "build/")) or f.endswith(".pc2")}, sorted(files)
    assert not files & {"source-results.json", "state-identity.json", ".writer.lock", "current.json", "session.json"}
    ident = json.loads((out / "state.json").read_bytes())["identity"]
    assert ts.sha(c.canonical(ident)) == sub["state_id"]
    assert ts.sha(c.canonical(json.loads((out / "attempt.json").read_bytes())["settings"])) == ident["settings_sha256"]


def test_the_package_works_after_it_was_moved_and_exporting_again_and_exporting_an_export_behave_as_2_10_says(
        world, package, tmp_path):
    w = world
    printed = c.ok(package["proc"])
    moved = tmp_path / "elsewhere" / "pkg"
    moved.parent.mkdir()
    shutil.copytree(package["out"], moved)
    shutil.rmtree(package["out"])
    m = c.ok(c.cli("results", "inspect", moved, "--expect-sha256", printed["results_sha256"]))
    for layer in ("physics", "final"):
        c.ok(export_playback(moved, tissue_stream(m, w, layer), tmp_path / f"pkg_{layer}"))
        check_child_playback(w, tmp_path / f"pkg_{layer}", layer)
    live = package["live"] / "results.json"
    before = ts.tree(moved)
    assert c.ok(c.cli("results", "export-state", live, "--out", moved)) == printed  # idempotent onto itself
    assert ts.tree(moved) == before
    again = c.ok(c.cli("results", "export-state", moved, "--out", tmp_path / "pkg2"))  # an export of the export
    assert again == printed and ts.tree(tmp_path / "pkg2") == before
    err = c.error(c.cli("results", "export-state", ts.sd(package["s"], "p") / "results.json", "--out", moved))
    assert err["code"] == "conflict" and ts.tree(moved) == before, err


def test_a_package_whose_stream_array_has_other_bytes_is_refused_by_inspect_at_that_array(world, tmp_path):
    """Survivor test. 2.10 / 2.9: a package is read as strictly as a live state; one array with one bit flipped (same
    size) is digest_mismatch at that member's path, while an untouched copy inspects."""
    live = ts.sd(world.main, "a") / "results.json"
    good, bad = tmp_path / "good", tmp_path / "bad"
    c.ok(c.cli("results", "export-state", live, "--out", good))
    shutil.copytree(good, bad)
    arrays = [x["array"]["path"] for x in manifest(bad)["streams"] if x["available"]]
    assert arrays, "the package has no available stream to damage"
    target = arrays[len(arrays) // 2]
    size = (bad / target).stat().st_size
    _flip(bad / target)
    assert (bad / target).stat().st_size == size
    c.ok(c.cli("results", "inspect", good / "results.json"))
    err = c.error(c.cli("results", "inspect", bad / "results.json"))
    assert err["code"] == "digest_mismatch" and err["at"] == target, err
    c.ok(c.cli("results", "inspect", live))


def test_the_session_sequence_runs_and_readers_are_strict(world):
    """The list after A-14: create, root, child, inspect (live and exported), both exports and clear, each in a fresh
    process (the v1 modules are gone: tests/test_import_direction.py); a missing or damaged manifest is refused."""
    w = world
    tmp_path = w.tmp / "o8"  # a short folder: 2.9 refuses a session --out longer than 100 characters
    tmp_path.mkdir()

    def run(*args, env=None, ok=True, strict=False):
        proc = c.cli(*args, extra_env=env if env is not None else w.env)
        if ok:
            assert proc.returncode == 0, proc.stdout + proc.stderr
        return proc

    path = tmp_path / "session"
    c.ok(run("session", "create", w.revision, "--store", w.store, "--profile", w.profile, "--out", path, "--threads", "1"))
    env_root, _ = ts.journal_env(w, "blocked_root")
    root = c.ok(run("session", "advance", path, "--parent", "root", "--segment", w.seg["root"], env=env_root))["state_id"]
    env_a, _ = ts.journal_env(w, "blocked_a")
    a = c.ok(run("session", "advance", path, "--parent", root, "--segment", w.seg["a"], env=env_a))["state_id"]
    live = ts.state_dir(path, a) / "results.json"
    m = c.ok(run("results", "inspect", live, strict=True))
    package = tmp_path / "package"
    printed = c.ok(run("results", "export-state", live, "--out", package, strict=True))
    c.ok(run("results", "inspect", package, "--expect-sha256", printed["results_sha256"], strict=True))
    stream = tissue_stream(m, w, "final")
    for source, out in ((live, tmp_path / "pb_live"), (package, tmp_path / "pb_pkg")):
        c.ok(run("results", "export-playback", source, "--object", stream["object_id"], "--surface",
                 stream["surface_id"], "--layer", "final", "--out", out, strict=True))
    assert c.ok(run("session", "clear-archive", path, "--state", root))["removed"] is True
    c.ok(run("results", "inspect", ts.state_dir(path, root), strict=True))
    cases = []  # damaged and missing manifests, live and exported
    broken_live = shutil.copytree(path, tmp_path / "broken_live")
    raw = (ts.state_dir(broken_live, a) / "results.json").read_bytes()
    (ts.state_dir(broken_live, a) / "results.json").write_bytes(raw[: len(raw) // 2])
    cases.append((ts.state_dir(broken_live, a), {"invalid", "digest_mismatch"}))
    gone_pkg = shutil.copytree(package, tmp_path / "gone_pkg")
    (gone_pkg / "results.json").unlink()
    cases.append((gone_pkg, {"missing"}))
    for folder, codes in cases:
        err = c.error(run("results", "inspect", folder, ok=False, strict=True))
        assert err["code"] in codes, (folder.name, err)
        err = c.error(run("results", "export-state", folder, "--out", tmp_path / f"x_{folder.name}", ok=False,
                          strict=True))
        assert err["code"] in codes | {"unsupported_format"} and not (tmp_path / f"x_{folder.name}").exists(), err


# --- the locked environment and where a session lives -------------------------------------------------------------------


@pytest.mark.parametrize("rename", [False, True])
def test_another_solver_program_is_refused_with_environment_mismatch(world, tmp_path, rename):
    """Another program: the stand-in's wrapper with one more line (same name, other SHA-256), or the same bytes renamed."""
    w, s = world, world.main
    original = Path(w.env["ASRP_FEBIO"])
    target = tmp_path / ("febio_other_name.cmd" if rename else original.name)
    target.write_bytes(original.read_bytes() if rename else b"@rem another program\r\n" + original.read_bytes())
    listing = ts.names(s)
    proc, journal = ts.advance_in(w, s, s.states["root"], ts.seg(w, "env_program", ts.probe_doc(31)), "env_program",
                               base={**w.env, "ASRP_FEBIO": str(target)})
    err = c.error(proc)
    assert err["code"] == "environment_mismatch", err
    assert err["at"].startswith("session.json#/solver_settings/environment/"), err
    assert ts.calls(journal) == [] and ts.names(s) == listing


def test_two_thread_counts_share_the_build_lock_their_environment_and_another_effective_count_is_refused(world):
    """A-7 / card change (5): one revision gives one build identity, the locked settings differ in the environment only;
    G-13: the effective thread count is locked (PYTHON_CPU_COUNT sets os.cpu_count(), tests/test_t47_harness.py): the
    threads-2 session on "1 CPU" is refused, on 2 CPUs it runs FEBio with 2 threads."""
    w = world
    two_cpus = {**w.env, "PYTHON_CPU_COUNT": "2"}
    one = ts.session(w, "threads1", (), env=two_cpus, threads=1)
    two = ts.session(w, "threads2", (), env=two_cpus, threads=2)
    assert one.created["build_id"] == two.created["build_id"] and one.id != two.id
    assert (one.path / "build" / "build.json").read_bytes() == (two.path / "build" / "build.json").read_bytes()
    first, second = (json.loads((s.path / "session.json").read_bytes())["solver_settings"] for s in (one, two))
    assert first["values"] == second["values"] == ts.LOCKED and first["sources"] == second["sources"]
    for settings, n in ((first, 1), (second, 2)):
        e = settings["environment"]
        assert e["threads_requested"] == n == e["threads_effective"] and e["thread_env"]["OMP_NUM_THREADS"] == str(n), e
    proc, journal = ts.advance_in(w, two, "root", w.seg["root"], "threads_on_1", base={**w.env, "PYTHON_CPU_COUNT": "1"})
    err = c.error(proc)
    assert err["code"] == "environment_mismatch" and err["at"].startswith(
        "session.json#/solver_settings/environment/"), err
    assert ts.calls(journal) == [] and ts.names(two) == []
    out, journal = ts.advance_ok(w, two, "root", w.seg["root"], "threads_on_2", base=two_cpus)
    (call,) = ts.calls(journal)
    assert call["env_threads"] == "2"


def _path_of_length(parent: Path, n: int) -> Path:
    """An absolute path of exactly n characters under `parent` (one ASCII folder name)."""
    parent = Path(parent).resolve()
    path = parent / ("p" * (n - len(str(parent)) - 1))
    assert len(str(path)) == n and path.is_absolute(), (len(str(path)), path)
    return path


def test_a_session_at_a_100_character_path_runs_is_its_own_lineage_and_continues_after_a_move(world):
    """2.9 (84a8051): an --out of 100 characters runs root and child and its deepest file stays within Windows' 259; 4 and
    A-2: every name given to FEBio is relative in a fresh attempt folder, so the moved session continues."""
    w = world
    base = w.tmp.resolve() / "l"
    base.mkdir()
    path = _path_of_length(base, 100) if len(str(base)) <= 90 else base / "s"
    s = ts.Session(path, c.ok(ts.create(w.revision, w.store, path, w.env, profile=w.profile, threads=1)))
    for name, parent in (("root", "root"), ("a", None)):
        out, _ = ts.advance_ok(w, s, parent or s.states["root"], w.seg[name], f"len100_{name}")
        assert out["reused"] is False and ts.current(path) == out["state_id"]
        s.states[name] = out["state_id"]
    c.ok(c.cli("results", "inspect", ts.sd(s, "a")))
    deepest = max(len(str(p)) for p in path.rglob("*"))
    assert s.states["root"] != w.main.states["root"]  # the same file in another session is another lineage
    target = w.tmp / "moved_here" / "session"
    target.parent.mkdir()
    shutil.move(str(path), str(target))
    s.path = target
    out, journal = ts.advance_ok(w, s, s.states["a"], w.seg["b"], "after_move")
    (call,) = ts.calls(journal)
    assert "-r" in call["argv"] and Path(call["cwd"]).resolve().is_relative_to(target.resolve()), call
    for state in (out["state_id"], s.states["root"]):
        c.ok(c.cli("results", "inspect", ts.state_dir(target, state)))
    if len(str(path)) != 100:
        pytest.skip(f"NOT VERIFIED: the test folder {base} leaves no room for a 100-character session path")
    assert deepest <= 259, deepest


# --- session create refusals (2.9) ------------------------------------------------------------------------------------


def _altered_store(w) -> Path:
    store = w.tmp / "store_altered"
    if not store.exists():
        shutil.copytree(w.store, store)
        path = store / "scenes" / w.revision / "scene.json"
        m = json.loads(path.read_bytes())
        m["solver"]["damping"]["value"] = 0.125  # still canonical JSON, no longer the bytes of its revision
        path.write_bytes(c.canonical(m))
    return store


def _bad_profile(w) -> Path:
    path = w.tmp / "bad_profile.json"
    path.write_bytes(c.canonical({**ts.PROFILE, "bogus": 1}))
    return path


def _create_args(w, out, *, revision=None, store=None, profile=None, more=()):
    return [revision or w.revision, "--store", store or w.store, "--profile", profile or w.profile, "--out", out, *more]


CREATE_REFUSALS = {
    # label: (args after "session create" given (world, out), extra env, code, at or None, exit code)
    "no_profile": (lambda w, out: [w.revision, "--store", w.store, "--out", out], None, "usage", None, 2),
    "revision_not_in_store": (lambda w, out: _create_args(w, out, revision="ab" * 32), None, "missing", None, 1),
    "febio_missing": (lambda w, out: _create_args(w, out), lambda w: {"ASRP_FEBIO": str(w.tmp / "no_febio.exe")},
                      "missing", None, 1),
    "store_id_mismatch": (lambda w, out: _create_args(w, out, more=("--expect-store-id",
                                                                    "11111111-1111-4111-8111-111111111111")),
                          None, "store_mismatch", "store.json#/store_id", 1),
    # T-55 (ADR-63): "v1_format_revision" made its revision with import-v1, which is gone; none can be made any more
    "altered_revision": (lambda w, out: _create_args(w, out, store=_altered_store(w)), None, "digest_mismatch", None, 1),
    # the old holes of mutation testing: both must name their own option, not fail somewhere else
    "out_inside_store": (lambda w, out: _create_args(w, w.store / "sessions_here"), None, "invalid", "--out", 1),
    "threads_zero": (lambda w, out: _create_args(w, out, more=("--threads", "0")), None, "invalid", "--threads", 1),
    "out_not_ascii": (lambda w, out: _create_args(w, out.parent / "会话"), None, "invalid", None, 1),
    "profile_field": (lambda w, out: _create_args(w, out, profile=_bad_profile(w)), None, "invalid", None, 1),
    # 2.9 (ruling in 84a8051): the full path of --out may hold at most 100 characters
    "out_too_long": (lambda w, out: _create_args(w, _path_of_length(out.parent, 101)), None, "invalid", "--out", 1),
}


@pytest.mark.parametrize("label", sorted(CREATE_REFUSALS))
def test_session_create_refuses_as_2_9_says_and_writes_nothing(world, label):
    w = world
    make, extra, code, at, exit_code = CREATE_REFUSALS[label]
    out = w.tmp / "cr" / f"{sorted(CREATE_REFUSALS).index(label):02d}" / "session"  # short: 2.9's 100 characters
    out.parent.mkdir(parents=True)
    args = make(w, out)
    store_before = c.snapshot(w.store)
    err = c.error(c.cli("session", "create", *args, extra_env={**w.env, **(extra(w) if extra else {})}), exit_code)
    assert err["code"] == code and (at is None or err["at"] == at), (label, err)
    for target in (out, out.parent / "会话", w.store / "sessions_here", _path_of_length(out.parent, 101)):
        assert not target.exists(), f"{label}: the refusal left {target}"
    assert c.snapshot(w.store) == store_before, f"{label}: the refusal changed the store"


def test_session_create_onto_an_existing_folder_is_a_conflict_and_leaves_it_as_it_was(world):
    w = world
    out = w.tmp / "taken"
    out.mkdir()
    (out / "mine.txt").write_bytes(b"keep")
    assert c.error(ts.create(w.revision, w.store, out, w.env, profile=w.profile))["code"] == "conflict"
    assert ts.tree(out) == {"mine.txt": b"keep"}


def test_two_creates_of_one_folder_at_the_same_time_give_one_session_and_one_conflict(world):
    w = world
    out = w.tmp / "raced"
    args = ("session", "create", w.revision, "--store", w.store, "--profile", w.profile, "--out", out, "--threads", "1")
    procs = [ts.popen_cli(*args, extra_env=w.env) for _ in range(2)]
    results = [p.communicate(timeout=600) + (p.returncode,) for p in procs]
    assert sorted(r[2] for r in results) == [0, 1], results
    (failed,) = [r for r in results if r[2] == 1]
    assert json.loads(failed[1])["code"] == "conflict", failed
    (good,) = [r for r in results if r[2] == 0]
    assert json.loads((out / "session.json").read_bytes())["session_id"] == json.loads(good[0])["session_id"]


# --- G-15: the comparison lineage (stand-in; numbers against one go are judged on real FEBio in
# tests/test_t47_continuation_real.py). 3.2: `session create --comparison` locks session.json#/output_plan; its root asks
# for positions and velocities of every node (ids listed or left out) and stresses of every deformable and spring element
# (listed: an element_data with no list means every element FEBio numbers, stubs included, and a restart that inherits
# that crashes), in positions.txt, velocities.txt and stresses.txt; restarts inherit the plan. ----------------------------

STRESS = {"sx", "sy", "sz", "sxy", "syz", "sxz"}
FILES = {"position": "positions.txt", "velocity": "velocities.txt", "stress": "stresses.txt"}


@pytest.fixture(scope="module")
def comparison(world):
    return ts.session(world, "comparison", ("root", "a", "b"), more=("--comparison",))


def plan_items(s) -> dict:
    doc = ts.Input(ts.sd(s, "root") / "model.feb")
    items = ts.output_items(doc)
    return {"doc": doc, "items": items,
            "position": [i for i in items if i["tag"] == "node_data" and i["data"] == "x;y;z"],
            "velocity": [i for i in items if i["tag"] == "node_data" and i["data"] == "vx;vy;vz"],
            "stress": [i for i in items if i["tag"] == "element_data" and set((i["data"] or "").split(";")) == STRESS]}


def test_a_comparison_session_locks_its_plan_and_its_root_asks_for_all_nodes_and_all_elements(world, comparison):
    assert json.loads((comparison.path / "session.json").read_bytes())["output_plan"] == "comparison"
    assert json.loads((world.main.path / "session.json").read_bytes())["output_plan"] == "ordinary"
    p = plan_items(comparison)
    nodes, elements = p["doc"].node_ids(), ts.comparison_element_ids(p["doc"])
    assert len(elements) < len(ts.febio_element_ids(p["doc"])), "the fixture has no rigid-stub element to leave out"
    assert len(p["position"]) == len(p["velocity"]) == len(p["stress"]) == 1 and len(p["items"]) == 3, p["items"]
    assert all(item["ids"] is None or item["ids"] == nodes for item in p["position"] + p["velocity"])
    assert p["stress"][0]["ids"] == elements, "the stress request is not every deformable and spring element"
    assert {k: p[k][0]["file"] for k in FILES} == FILES
    ordinary = plan_items(world.main)
    assert ordinary["velocity"] == [] and ordinary["stress"] == [], "the ordinary root asks for velocity or stress"
    for name in ("a", "b"):
        assert ts.Input(ts.sd(comparison, name) / "model.feb").root.find("Output") is None, name


@pytest.mark.parametrize("name, frames", [("root", range(1, ts.ROOT_END + 1)), ("a", range(ts.ROOT_END + 1, ts.A_END + 1)),
                                          ("b", range(ts.A_END + 1, ts.B_END + 1))])
def test_each_comparison_state_keeps_position_velocity_and_stress_of_everything_at_its_own_frames(
        comparison, name, frames):
    p = plan_items(comparison)
    ids = {"position": p["doc"].node_ids(), "velocity": p["doc"].node_ids(),
           "stress": ts.comparison_element_ids(p["doc"])}
    width = {"position": 3, "velocity": 3, "stress": 6}
    for key, file in FILES.items():
        path = ts.sd(comparison, name) / file
        assert path.is_file(), f"{name}: the state does not keep {file}"
        recs = ts.records(path)
        assert [t for t, _ in recs] == pytest.approx([f / ts.FPS for f in frames], abs=1e-8), (name, file)
        for t, rws in recs:
            assert [r[0] for r in rws] == ids[key] and all(len(r) == 1 + width[key] for r in rws), (name, file, t)
    state = ts.sd(comparison, name)
    assert c.ok(c.cli("results", "inspect", state, "--deep")) == manifest(state)


def test_the_two_lineages_never_share_a_state_and_differ_only_in_the_plan(world, comparison):
    """The comparison root differs from the ordinary root in output_plan_sha256 (and session_id) only; every comparison
    state carries its root's plan; the published arrays are the same; a state of one lineage is no parent in the other."""
    w, mine, theirs = world, comparison, world.main
    a, b = identity(mine, "root"), identity(theirs, "root")
    assert mine.states["root"] != theirs.states["root"]
    assert a["output_plan_sha256"] != b["output_plan_sha256"] and a["session_id"] != b["session_id"]
    same = ("input_sha256", "settings_sha256", "build_id", "parent_state_id", "policy", "version")
    assert {k: a[k] for k in same} == {k: b[k] for k in same}
    for name in ("a", "b"):
        assert identity(mine, name)["output_plan_sha256"] == a["output_plan_sha256"], name
        assert (ts.sd(mine, name) / "output_plan.json").read_bytes() == (ts.sd(mine, "root") / "output_plan.json").read_bytes()
    for name in ("root", "a", "b"):
        pm, om = manifest(ts.sd(mine, name)), manifest(ts.sd(theirs, name))
        c.ok(c.cli("results", "inspect", ts.sd(mine, name)))
        for layer in ("physics", "final"):
            assert tissue_stream(pm, w, layer)["array"]["sha256"] == tissue_stream(om, w, layer)["array"]["sha256"]
    proc, journal = ts.advance_in(w, theirs, mine.states["a"], w.seg["b"], "cross_lineage")
    err = c.error(proc)
    assert err["code"] == "missing" and err["at"] == "--parent" and ts.calls(journal) == [], err


@pytest.mark.parametrize("defect, field, tag", [("truncated_row", "rows", 40)])
def test_a_bad_record_in_a_comparison_childs_stress_file_is_refused_at_that_file_and_publishes_nothing(
        world, comparison, defect, field, tag):
    """2.9 `invalid` row (84a8051): record faults point at the file at fault. The stand-in spoils record N_A // 2 of the
    child's stresses.txt only; the solver ran, nothing is published, the request without the fault then runs."""
    w, s = world, comparison
    snaps, ptr, listing = snapshot(s)
    segment = ts.seg(w, f"cmp_{defect}", ts.probe_doc(tag))
    proc, journal = ts.advance_in(w, s, s.states["root"], segment, f"cmp_{defect}", stress_defect=defect,
                               fail_on="restart")
    err = c.error(proc)
    assert err["code"] == "invalid" and err["at"] == f"stresses.txt#/records/{N_A // 2}/{field}", err
    assert len(ts.calls(journal)) == 1, "the stand-in did not run: the refusal is not about its records"
    unchanged(s, snaps, ptr, listing)
    out, _ = ts.advance_ok(w, s, s.states["root"], segment, f"cmp_{defect}_again")
    assert out["reused"] is False and ts.current(s.path) == out["state_id"]


# --- the last review round: the path of a moved session (G-32) and two old holes of `advance` ------------------------------


def _rewrite_session(s, change) -> None:
    """Edit session.json; when it carries a seal (G-37) it is recomputed over the edited members (3.2), so the edit under
    test is the only difference."""
    path = s.path / "session.json"
    doc = json.loads(path.read_bytes())
    change(doc)
    if "seal" in doc:
        doc["seal"] = ts.sha(c.canonical({k: doc[k] for k in ("build_id", "output_plan", "policy", "solver_settings")}))
    path.write_bytes(c.canonical(doc))


@pytest.mark.parametrize("label", ["non_ascii", "101_characters"])
def test_advance_refuses_a_session_folder_that_create_would_have_refused_before_any_solver(world, label):
    """Agy review 1, G-32 (2.9 `invalid` at SESSION): a session moved to a non-ASCII path or one of 101 characters
    would have been refused as `--out`; `advance` refuses it before it starts a solver."""
    w = world
    s = ts.session(w, "g32", chain=())
    target = w.tmp / "g32" / "会话" / "s" if label == "non_ascii" else _path_of_length(w.tmp / "g32long", 101)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(s.path), str(target))
    s.path = target
    proc, journal = ts.advance_in(w, s, "root", w.seg["root"], f"g32_{label}")
    err = c.error(proc)
    assert (err["code"], err["at"]) == ("invalid", "SESSION"), err
    assert ts.calls(journal) == [] and ts.names(s) == []


def test_advance_refuses_a_session_whose_build_folder_is_another_build(world):
    """Old hole: `advance` compares the session's build with `session.json#/build_id` (2.9 `digest_mismatch`). A root
    has no parent whose own check would catch it, so the folder of a different, self-consistent build (other FEBio start
    id) is the only difference: nothing is solved or published."""
    w = world
    s = ts.session(w, "bld", chain=())
    profile = w.tmp / "profile_other.json"
    profile.write_bytes(c.canonical({**ts.PROFILE, "start_id": ts.START_ID + 1000}))
    w.counter += 1
    other = w.tmp / "s" / f"{w.counter:03d}"
    made = c.ok(ts.create(w.revision, w.store, other, w.env, profile=profile))
    assert made["build_id"] != s.created["build_id"]
    shutil.rmtree(s.path / "build")
    shutil.copytree(other / "build", s.path / "build")
    proc, journal = ts.advance_in(w, s, "root", w.seg["root"], "bld")
    err = c.error(proc)
    assert (err["code"], err["at"]) == ("digest_mismatch", "build.json#/build_id"), err
    assert ts.calls(journal) == [] and ts.names(s) == []


def test_advance_refuses_a_parent_written_under_another_output_plan(world):
    """Old hole: a session whose plan is now `comparison` (the seal, if any, recomputed) must not continue a parent that
    was written under `ordinary`: `digest_mismatch` at output_plan.json before the solver (2.9, 3.2)."""
    w = world
    s = ts.session(w, "plan", chain=("root",))
    _rewrite_session(s, lambda d: d.update(output_plan="comparison"))
    proc, journal = ts.advance_in(w, s, s.states["root"], w.seg["a"], "plan")
    err = c.error(proc)
    assert (err["code"], err["at"]) == ("digest_mismatch", "output_plan.json"), err
    assert ts.calls(journal) == [] and ts.names(s) == [s.states["root"]]
