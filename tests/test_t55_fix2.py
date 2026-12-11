"""T-55 second fix round, core side (E:/audit/asrp_t55/out_sol/FIX2A_REPORT.md items 1 to 5). One test per "Test:" line
of the report (line 50 is covered by tests/test_import_direction.py). Expected values come from the interface page
(store-and-results-interface.md 2.4, 2.7, 2.8, 2.9, 3.1), the report's stated contract or the input built here, never
from what the code printed. Scene, solver and sessions: tests/t47_session.py (stand-in solver); a Ziva export in the
machine's format: tests/test_t55_review_fixes.py::zexport."""

import hashlib
import inspect
import json
import re
import shutil
from pathlib import Path

import c02_support as c
import numpy as np
import pytest
import t47_session as ts
import test_t55_support as sup
from test_t55_review_fixes import (
    KID,
    ROOT_FRAMES,
    STREAM,
    find,
    lab_target,
    maya_rows,
    nothing_left,
    run_compare,
    sha,
    state_of,
    zexport,
)
from test_t55_run import plain_run

from asrp_core import export_playback, motions, results, revision_store, session_results

TRACEBACK = "Traceback (most recent call last)"


@pytest.fixture(scope="module")
def w(tmp_path_factory):
    return sup.world(tmp_path_factory)


@pytest.fixture(scope="module")
def base(w):
    """One session: a still root (frames 0-4) and a child of it (frames 5-8)."""
    s = ts.session(w, "t55fx", chain=())
    root = ts.segment(0, ROOT_FRAMES - 1, initialization={"kind": "gravity", "settle_until_frame": ROOT_FRAMES - 1})
    out, _ = ts.advance_ok(w, s, "root", ts.seg(w, "fx_root", root), "fx_root")
    s.states["root"] = out["state_id"]
    out, _ = ts.advance_ok(w, s, s.states["root"], ts.seg(w, "fx_kid", ts.segment(*KID)), "fx_kid")
    s.states["kid"] = out["state_id"]
    return s


def out_in_fresh_parent(tmp_path: Path, name: str = "out") -> Path:
    (tmp_path / "res").mkdir(exist_ok=True)
    return tmp_path / "res" / name


# --- 1. store: TestBarrier gone, store.json whitespace, import_v1 digest, edge_provenance -------------------------------


@pytest.fixture(scope="module")
def imported(w, tmp_path_factory):
    """The world's v2 store (published by the fixture of tests/t47_session.py), copied; its revision."""
    store = tmp_path_factory.mktemp("t55fxs") / "store"
    shutil.copytree(w.store, store)
    return {"revision": w.revision}, store, None


@pytest.fixture(scope="module")
def edited(w, imported, tmp_path_factory):
    """The copied store plus one `scene edit` (a rename): a revision and an event published by this code."""
    _, store, _ = imported
    folder = tmp_path_factory.mktemp("t55fxe")
    patch = folder / "rename.json"
    patch.write_text(json.dumps({"format": "asrp-scene-patch/1", "ops": [
        {"op": "rename", "id": w.ids[ts.TISSUE], "display_name": "Renamed"}]}), encoding="utf-8")
    return c.ok(c.cli("scene", "edit", w.revision, "--store", store, "--patch", patch)), store


def test_publish_installs_its_files_and_nothing_still_names_the_test_barrier(edited):
    out, store = edited
    assert not hasattr(revision_store, "TestBarrier")
    assert "halfway" not in inspect.signature(revision_store.write_new).parameters
    assert (store / "scenes" / out["revision"]).exists() and list((store / "blobs").iterdir())  # manifest and blobs
    assert (store / "history" / f"{out['event_id']}.json").is_file()  # the event


def test_a_pretty_printed_store_json_with_valid_content_opens_and_a_wrong_one_is_invalid(imported, tmp_path):
    out, store, _ = imported
    copy = tmp_path / "store"
    shutil.copytree(store, copy)
    record = json.loads((copy / "store.json").read_bytes())
    (copy / "store.json").write_text(json.dumps(record, indent=4) + "\n", encoding="utf-8", newline="\n")
    c.ok(c.cli("scene", "inspect", out["revision"], "--store", copy))  # not the canonical bytes, still valid content
    for name, bad in (("extra_key", {**record, "extra": 1}), ("not_an_object", [record]),
                      ("wrong_format", {**record, "format": "asrp-store/9"})):
        (copy / "store.json").write_text(json.dumps(bad, indent=4) + "\n", encoding="utf-8", newline="\n")
        assert c.error(c.cli("scene", "inspect", out["revision"], "--store", copy))["code"] == "invalid", name


def test_every_new_history_event_has_a_null_source_json_sha256(edited):
    out, store = edited
    events = c.events(store)
    assert out["event_id"] in events and all(e["source_json_sha256"] is None for e in events.values()), events


# --- 3. compare: frames, child states, faces, driver, follow keys, training shape -------------------------------------


@pytest.mark.parametrize("listed", [[0, 0, 2, 3, 4], [0, 2, 1, 3, 4]])
def test_an_export_whose_listed_frames_repeat_or_run_out_of_order_is_refused(w, base, tmp_path, listed):
    arr, surface = state_of(w, base, "root")
    good = zexport(tmp_path / "good", arr, arr[0], list(range(ROOT_FRAMES)))
    assert run_compare(w, base, "root", surface, good, tmp_path / "ok").returncode == 0  # the control
    z = zexport(tmp_path / "z", arr, arr[0], listed, motion_ids=range(ROOT_FRAMES))
    out = out_in_fresh_parent(tmp_path)
    sup.refusal(run_compare(w, base, "root", surface, z, out), "invalid")
    nothing_left(out)


def test_an_exported_child_state_is_refused_like_a_live_one_at_frame_0(w, base, tmp_path):
    arr, surface = state_of(w, base, "kid")
    rest = state_of(w, base, "root")[0][0]
    z = zexport(tmp_path / "z", arr + 0.1, rest, list(range(KID[0] + 1, KID[1] + 1)))
    out = out_in_fresh_parent(tmp_path, "live")
    sup.refusal(run_compare(w, base, "kid", surface, z, out), "unsupported")
    nothing_left(out)
    package = tmp_path / "package"
    c.ok(c.cli("results", "export-state", sup.results_path(base, "kid"), "--out", package))
    out = out_in_fresh_parent(tmp_path, "packaged")
    res = c.cli("compare", package / "results.json", z, "--object", w.ids[ts.TISSUE], "--surface", surface,
                "--ziva-physics", STREAM, "--ziva-driver", "head", "--out", out)
    err = sup.refusal(res, "unsupported")
    assert err["expected"] == 0 and err["actual"] == KID[0] + 1, err
    assert not out.exists() and not any((tmp_path / "res").glob("*")), "a refusal left something behind"


def two_layer_export(folder: Path, points_mm, rest_mm, true_faces, final_varies=False) -> Path:
    """Physics stream: a fan of triangles that re-triangulates per frame (topology_varies). Final stream: our own face
    table, fixed. Same points in both. Layout of tests/test_t55_review_fixes.py::zexport."""
    folder.mkdir(parents=True)
    scene = lambda a: np.stack([a[..., 0], a[..., 2], -a[..., 1]], axis=-1).astype("<f4")  # noqa: E731
    pts, rest = scene(np.asarray(points_mm, dtype=np.float64)), scene(np.asarray(rest_mm, dtype=np.float64))
    verts, frames = pts.shape[1], pts.shape[0]
    streams = []
    for sid, role, varies in ((STREAM, "physics", True), ("tissue_final", "final", final_varies)):
        (folder / f"{sid}.points.f32").write_bytes(pts.tobytes())
        faces = ([[i, i + 1, i + 2] for i in range(1, verts - 1)] if sid == STREAM
                 else [[i + 1 for i in f] for f in true_faces])
        (folder / f"{sid}.obj").write_text("".join(f"v {x!r} {y!r} {z!r}\n" for x, y, z in rest.tolist())
                                           + "".join("f " + " ".join(map(str, f)) + "\n" for f in faces),
                                           encoding="utf-8", newline="\n")
        streams.append({"id": sid, "role": role, "vertices": verts, "topology": "abc", "frames": list(range(frames)),
                        "rest_obj": f"{sid}.obj", "samples": f"{sid}.points.f32", "topology_varies": varies})
    ids = list(range(frames))
    (folder / "motion.json").write_text(json.dumps({"frame_ids": ids, "frames": [{"|root|head": r} for r in maya_rows(
        [np.eye(4)] * frames)]}), encoding="utf-8", newline="\n")
    names = [f"{STREAM}.points.f32", "tissue_final.points.f32", "motion.json"]
    (folder / "seal.json").write_text(json.dumps({"files": {n: {"bytes": (folder / n).stat().st_size,
                                                                 "sha256": sha((folder / n).read_bytes())} for n in names}}),
                                      encoding="utf-8", newline="\n")
    (folder / "session_report.json").write_text(json.dumps({"streams": streams, "requested_frames": [0, frames - 1],
                                                           "fps": 30.0, "linear_unit": "mm"}), encoding="utf-8", newline="\n")
    return folder


def test_a_physics_stream_that_retriangulates_and_a_fixed_final_stream_are_noted_per_layer(w, base, tmp_path):
    arr, surface = state_of(w, base, "root")
    path = sup.results_path(base, "root")
    manifest = results.inspect(path).manifest
    chosen, _ = export_playback._select(manifest, w.ids[ts.TISSUE], surface, "final")
    _, true_faces = export_playback._rest(results.rest_root(path.parent, chosen), chosen)
    z = two_layer_export(tmp_path / "z", arr + 0.1 * (np.arange(ROOT_FRAMES) > 0)[:, None, None], arr[0], true_faces)
    out = tmp_path / "out"
    res = run_compare(w, base, "root", surface, z, out, "--ziva-final", "tissue_final")
    assert res.returncode == 0, res.stdout + res.stderr
    report = json.loads((out / "compare_report.json").read_bytes())
    note = find(report, "faces")
    assert isinstance(note, str) and "physics:" in note and "final:" in note and "same face table" in note, note
    verts = arr.shape[1]
    fan = [[i, i + 1, i + 2] for i in range(verts - 2)]
    played = json.loads((out / "ziva_playback" / "playback.json").read_bytes())
    assert played["faces"] == fan and fan != [list(map(int, f)) for f in true_faces]  # the physics stream's triangles


def test_each_layer_plays_its_own_triangles_in_the_package(w, base, tmp_path):
    arr, surface = state_of(w, base, "root")
    verts = arr.shape[1]
    z = two_layer_export(tmp_path / "z", arr, arr[0], [[i + 2, i + 1, i] for i in range(verts - 2)], final_varies=True)
    out = tmp_path / "out"
    res = run_compare(w, base, "root", surface, z, out, "--ziva-final", "tissue_final")
    assert res.returncode == 0, res.stdout + res.stderr
    played = json.loads((out / "ziva_playback" / "playback.json").read_bytes())
    assert played["faces"] == [[i, i + 1, i + 2] for i in range(verts - 2)]  # the physics stream's fan, not the final's


def test_a_gravity_only_root_needs_no_ziva_driver_and_a_moving_rigid_track_does(w, base, tmp_path):
    arr, surface = state_of(w, base, "root")
    z = zexport(tmp_path / "z", arr, arr[0], list(range(ROOT_FRAMES)))
    res = c.cli("compare", sup.results_path(base, "root"), z, "--object", w.ids[ts.TISSUE], "--surface", surface,
                "--ziva-physics", STREAM, "--out", tmp_path / "still")
    assert res.returncode == 0, res.stdout + res.stderr
    moving = ts.session(w, "fx_mv", chain=("root",))
    marr, msurface = sup.array_of(moving, "root", w.ids[ts.TISSUE], "physics")
    z = zexport(tmp_path / "zm", marr, marr[0], list(range(marr.shape[0])))
    out = out_in_fresh_parent(tmp_path)
    res = c.cli("compare", sup.results_path(moving, "root"), z, "--object", w.ids[ts.TISSUE], "--surface", msurface,
                "--ziva-physics", STREAM, "--out", out)
    sup.refusal(res, "usage", 2)
    nothing_left(out)


def test_follow_ratios_are_keyed_by_attachment_id_from_the_build(w, base, tmp_path):
    arr, surface = state_of(w, base, "root")
    z = zexport(tmp_path / "z", arr, arr[0], list(range(ROOT_FRAMES)))
    out = tmp_path / "out"
    res = run_compare(w, base, "root", surface, z, out)
    assert res.returncode == 0, res.stdout + res.stderr
    report = json.loads((out / "compare_report.json").read_bytes())
    tracks = {t["object_id"] for t in sup.manifest(base, "root")["rigid_tracks"]}
    build = json.loads((base.path / "build" / "build.json").read_bytes())
    rows = [json.loads((base.path / "build" / r["record"]["path"]).read_bytes()) for r in build["attachments"]]
    expected = {r["id"] for r in rows if r["source_surface_id"] == surface and r["target_object_id"] in tracks}
    follow = report["indicators"]["follow"]
    assert expected and set(follow) == expected, (sorted(follow), sorted(expected))  # ids, not a solver group's name
    assert not any("lip" in key or "group" in key for key in follow)


def test_the_training_shape_of_a_root_is_the_same_whether_a_bound_channel_is_omitted_or_written_as_zero(w, tmp_path):
    shapes = {}
    for name, landmarks in (("omit", {}), ("zero", {n: [[0.0, 0.0, 0.0]] * ROOT_FRAMES for n in ts.LM})):
        s = ts.session(w, f"fx_{name}", chain=())
        doc = ts.segment(0, ROOT_FRAMES - 1, landmarks=landmarks,
                         initialization={"kind": "gravity", "settle_until_frame": ROOT_FRAMES - 1})
        out, _ = ts.advance_ok(w, s, "root", ts.seg(w, f"fx_{name}", doc), f"fx_{name}")
        s.states["root"] = out["state_id"]
        arr, surface = state_of(w, s, "root")
        target = lab_target(tmp_path / f"{name}.py", arr[0])
        z = zexport(tmp_path / f"z_{name}", arr, arr[0], list(range(ROOT_FRAMES)))
        res = run_compare(w, s, "root", surface, z, tmp_path / f"out_{name}", "--target", target)
        assert res.returncode == 0, res.stdout + res.stderr
        shapes[name] = find(json.loads((tmp_path / f"out_{name}" / "compare_report.json").read_bytes()), "training_shape")
    assert shapes["omit"] and shapes["omit"].get("available") is not False, shapes["omit"]  # not a vacuous equality
    assert shapes["omit"] == shapes["zero"]


# --- 4. sessions and the plain run -------------------------------------------------------------------------------------


def test_ctrl_c_after_advance_gives_cancelled_naming_the_state_and_the_export_command(w, monkeypatch):
    def interrupt(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(session_results, "export_state", interrupt)
    runs = sup.short(w, "fxint")
    # the stand-in FEBio goes in through extra_env: cli_in_process drops every ASRP_* variable it finds outside
    proc = c.cli_in_process("run", w.revision, w.seg["root"], "--store", w.store, "--profile", w.profile, "--runs-dir",
                            runs, "--threads", "1", extra_env=w.env)
    err = sup.refusal(proc, "cancelled", 2)
    (state,) = [p.name for p in runs.glob("s*/states/*")]
    assert state in err["message"] and "export-state" in err["message"], err


def test_a_root_segment_refused_before_solving_leaves_no_session_folder(w):
    runs = sup.short(w, "fxs5")
    proc = plain_run(w, runs, segment=w.seg["a"])  # a child segment given as a root: refused by segment.resolve
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert not list(runs.glob("s*")), "a refused plain run left its session folder"
    good = c.ok(plain_run(w, runs))  # the control: a valid run does leave one
    assert len(list(runs.glob("s*"))) == 1 and good["state_id"]


def test_a_plain_run_writes_progress_to_stderr_and_one_json_to_stdout(w):
    proc = plain_run(w, sup.short(w, "fxs6"))
    out = c.ok(proc)
    # `solving frame N / END` is printed only when the solver reports frames (the stand-in does not): phases only here
    assert re.search(r"progress +checking", proc.stderr) and re.search(r"progress +publishing", proc.stderr), proc.stderr
    assert json.loads(proc.stdout) == out and proc.stdout.count("\n") == 1


@pytest.mark.parametrize("more", [["--timeout", "0"], ["--timeout", "nan"], ["--store", "somewhere"]])
def test_a_feb_run_with_a_bad_timeout_or_plain_run_options_is_one_json_usage_error(w, tmp_path, more):
    proc = c.cli("run", "--feb", tmp_path / "m.feb", *more)
    sup.refusal(proc, "usage", 2)


def test_clear_archive_works_when_the_session_has_no_work_folder(w, base):
    copy = sup.copy_session(w, base)
    shutil.rmtree(copy.path / "work", ignore_errors=True)
    assert not (copy.path / "work").exists()
    proc = ts.clear(copy, "kid")
    assert proc.returncode == 0, proc.stdout + proc.stderr


# --- 5. smaller readers -----------------------------------------------------------------------------------------------


def list_states(s):
    return c.cli("session", "list-states", s.path)


def test_list_states_refuses_each_damaged_session_with_one_json_and_no_traceback(w, base):
    assert c.ok(list_states(base))["states"]  # the control
    cases = {}

    def edit_session(s, **change):
        p = s.path / "session.json"
        doc = json.loads(p.read_bytes())
        doc.update(change)
        p.write_bytes(json.dumps(doc).encode())

    s = sup.copy_session(w, base)
    edit_session(s, seal="0" * 64)
    cases["seal"] = (s, "digest_mismatch", None)
    s = sup.copy_session(w, base)
    shutil.rmtree(s.path / "states")
    cases["no_states"] = (s, "missing", None)
    s = sup.copy_session(w, base)
    shutil.rmtree(s.path / "states")
    (s.path / "states").write_text("a file", encoding="utf-8")
    cases["states_is_a_file"] = (s, "invalid", "states")
    s = sup.copy_session(w, base)
    edit_session(s, build_id="f" * 64)
    cases["other_build_id"] = (s, None, None)  # sealed or not, it must be one refusal: see the assertion below
    for name, (s, code, at) in cases.items():
        proc = list_states(s)
        err = sup.refusal(proc, code)
        assert TRACEBACK not in proc.stderr, name
        if at:
            assert err["at"] == at, (name, err)
    # the build id check itself: the identity's build id differs from the session's
    err = sup.refusal(list_states(cases["other_build_id"][0]), None)
    assert err["code"] in {"invalid", "digest_mismatch"}, err


def test_a_start_frame_below_zero_points_at_start_frame_and_a_folder_named_json_is_not_a_motion(w, tmp_path):
    s = ts.session(w, "fx7", chain=())
    proc, _ = ts.advance_in(w, s, "root", ts.seg(w, "fx_neg", ts.segment(-1, 4)), "fx_neg")
    err = sup.refusal(proc, None)
    assert err["at"].endswith("/start_frame") or err["at"].endswith("#/start_frame"), err
    folder = tmp_path / "motions"
    ts.write_segment(folder, "a.json", ts.segment(0, 4))
    (folder / "x.json").mkdir()
    assert [m["file"] for m in motions.list_motions(folder)["motions"]] == ["a.json"]


def test_a_build_record_of_an_unknown_format_is_unsupported_format_for_results_inspect(w, base):
    copy = sup.copy_session(w, base)
    build_json = copy.path / "build" / "build.json"
    doc = json.loads(build_json.read_bytes())
    doc["format"] = "asrp-build/3"
    build_json.write_bytes(json.dumps(doc).encode())
    err = sup.refusal(c.cli("results", "inspect", sup.results_path(copy, "root")), None)
    assert err["code"] == "unsupported_format", err


def test_results_inspect_pinned_to_another_digest_is_digest_mismatch(w, base):
    path = sup.results_path(base, "root")
    err = sup.refusal(c.cli("results", "inspect", path, "--expect-sha256", hashlib.sha256(b"x").hexdigest()), "digest_mismatch")
    assert err["code"] == "digest_mismatch"
