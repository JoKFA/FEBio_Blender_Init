"""T-55 `asrp compare RESULTS ZIVA --object OBJECT --surface SURFACE --ziva-physics STREAM --out OUT` (ADR-66, RULINGS
R-1; store-and-results-interface.md 2.7): pairing by object and surface, rest coordinates in original order within
1e-4 mm, same frame count, same driver per frame; no fallback to pairing by point count; a refused pairing writes no
report. Ours: a still root state of tests/t47_session.py's cube. Ziva: a synthetic export folder in the machine's format
(tests/c02_guard_support.make_ziva_export's layout) holding ours plus a known upward shift per frame, so the expected
distance of frame f is that shift. Waits for: the new synopsis."""

import hashlib
import json
import uuid
from pathlib import Path

import c02_support as c
import numpy as np
import pytest
import t47_session as ts
import test_t55_support as sup

FRAMES = 5
SHIFTS = [0.0, 0.25, 0.5, 0.75, 1.0]  # mm along +z, per frame: the distance the report must show
STREAM = "tissue_physics"


@pytest.fixture(scope="module")
def w(tmp_path_factory):
    return sup.world(tmp_path_factory)


@pytest.fixture(scope="module")
def ours(w):
    s = ts.session(w, "t55cmp", chain=())
    doc = ts.segment(0, FRAMES - 1, initialization={"kind": "gravity", "settle_until_frame": FRAMES - 1})
    out, _ = ts.advance_ok(w, s, "root", ts.seg(w, "still", doc), "still")
    s.states["root"] = out["state_id"]
    arr, surface = sup.array_of(s, "root", w.ids[ts.TISSUE], "physics")
    assert arr.shape[0] == FRAMES
    return s, arr, surface


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def ziva_export(folder: Path, points_mm: np.ndarray, *, jaw_shift: float = 0.0, role: str | None = "physics",
                no_motion_entries: bool = False) -> Path:
    """role: what the export writes for the stream (None: no `role` key). no_motion_entries: motion.json lists no
    entry at all (its frames are empty dicts). points_mm (frames, vertices, 3), mm, Z up -> the export folder: scene units (x, z, -y), float32, a seal over the
    file and over motion.json, the jaw `|root|head` (the scene's still `head` channel) as Maya row-vector matrices (translation at 12-14)."""
    folder.mkdir(parents=True)
    scene = np.stack([points_mm[..., 0], points_mm[..., 2], -points_mm[..., 1]], axis=-1).astype("<f4")
    frames, verts = scene.shape[:2]
    (folder / f"{STREAM}.points.f32").write_bytes(scene.tobytes())
    (folder / f"{STREAM}.obj").write_text("".join(f"v {x!r} {y!r} {z!r}\n" for x, y, z in scene[0].tolist())
                                          + "".join(f"f {i} {i + 1} {i + 2}\n" for i in range(1, verts - 1)),
                                          encoding="utf-8", newline="\n")
    ids = list(range(frames))
    mats = []
    for f in ids:
        m = np.eye(4)
        m[3, 2] = jaw_shift if f else 0.0  # row-vector convention: the translation is in the last row
        mats.append({} if no_motion_entries else {"|root|head": m.ravel().tolist()})
    (folder / "motion.json").write_text(json.dumps({"frame_ids": ids, "frames": mats}), encoding="utf-8", newline="\n")
    files = {n: {"bytes": (folder / n).stat().st_size, "sha256": sha((folder / n).read_bytes())}
             for n in (f"{STREAM}.points.f32", "motion.json")}
    (folder / "seal.json").write_text(json.dumps({"files": files}), encoding="utf-8", newline="\n")
    (folder / "session_report.json").write_text(json.dumps({
        "streams": [{"id": STREAM, **({"role": role} if role else {}), "vertices": verts, "topology": "abc",
                     "frames": ids, "rest_obj": f"{STREAM}.obj", "samples": f"{STREAM}.points.f32",
                     "topology_varies": True}],
        "requested_frames": [0, frames - 1], "fps": 30.0, "linear_unit": "mm"}), encoding="utf-8", newline="\n")
    return folder


def shifted(arr, shifts=SHIFTS):
    out = arr.copy()
    for f, d in enumerate(shifts):
        out[f, :, 2] += d
    return out


def compare(w, s, surface, zdir, out, *more, obj=None, stream=True, driver=True, option="--ziva-physics",
            results=None):
    args = ["compare", results or sup.results_path(s, "root"), zdir, "--object", obj or w.ids[ts.TISSUE],
            "--surface", surface, *([option, STREAM] if stream else []), *(["--ziva-driver", "head"] if driver else []),
            "--out", out, *more]
    return c.cli(*args)


@pytest.mark.parametrize("rest_error", [0.0, 5e-5])  # the gate is 1e-4 mm: below it must still be compared
def test_a_paired_surface_is_compared_and_the_report_holds_the_known_distances(w, ours, tmp_path, rest_error):
    s, arr, surface = ours
    verts = arr.shape[1]
    half = verts // 2
    # the hand-built per-vertex distance of each frame: frames 1-3 move every vertex by the shift, the last frame moves
    # the first half by 1.0 mm and the rest by 0.5 mm, so its mean differs from its max; frame 0 has one vertex off
    # by rest_error (the rest gate), which is also the distance there
    dist = [np.zeros(verts) for _ in range(FRAMES)]
    dist[0][0] = rest_error
    for f in (1, 2, 3):
        dist[f][:] = SHIFTS[f]
    dist[-1][:half], dist[-1][half:] = 1.0, 0.5
    z = arr.copy()
    for f in range(FRAMES):
        z[f, :, 2] += dist[f]
    out = tmp_path / "out"
    res = compare(w, s, surface, ziva_export(tmp_path / "ziva", z), out)
    assert res.returncode == 0, res.stdout + res.stderr
    layer = json.loads((out / "compare_report.json").read_bytes())["layers"]["physics"]
    assert layer["frames"] == FRAMES and layer["vertices"] == verts, layer
    for key, want in (("mean_mm", [d.mean() for d in dist]), ("p95_mm", [np.percentile(d, 95) for d in dist]),
                      ("max_mm", [d.max() for d in dist])):
        assert len(layer[key]) == FRAMES, (key, layer[key])
        assert np.allclose(layer[key], want, atol=1e-4), (key, layer[key], want)  # in frame order, float32 export
    assert layer["mean_mm"][-1] < layer["max_mm"][-1] - 0.1  # the last frame is not uniform: a mean that equals its max is wrong
    assert rest_error / verts == pytest.approx(layer["mean_mm"][0], abs=1e-4)


def tamper_rest(z):
    z = z.copy()
    z[0, 3, 2] += 1e-3  # 10 times the gate
    return z


def swap_rows(z):
    z = z.copy()
    z[:, [0, 1]] = z[:, [1, 0]]  # the same shape, the same count, the points in the wrong order
    return z


# case: (how Ziva's points differ, how the command differs); every row must be refused with no report written
REFUSED = {
    "rest_off_by_ten_gates": (tamper_rest, {}),
    "rows_swapped": (swap_rows, {}),
    "fewer_vertices": (lambda z: z[:, :-1], {}),
    "fewer_frames": (lambda z: z[:-1], {}),
    "jaw_moved_in_ziva_only": (lambda z: z, {"jaw_shift": 5.0}),
    "wrong_object": (lambda z: z, {"obj": str(uuid.uuid4())}),
    "no_ziva_stream": (lambda z: z, {"stream": False}),
}


@pytest.mark.parametrize("case", sorted(REFUSED))
def test_an_unpaired_surface_is_refused_at_the_first_difference_and_no_report_is_written(w, ours, tmp_path, case):
    s, arr, surface = ours
    change, how = REFUSED[case]
    zdir = ziva_export(tmp_path / "ziva", change(shifted(arr)), jaw_shift=how.get("jaw_shift", 0.0))
    out = tmp_path / "out"
    res = compare(w, s, surface, zdir, out, obj=how.get("obj"), stream=how.get("stream", True))
    assert res.returncode in (1, 2), (res.returncode, res.stdout)  # refused: 1, or 2 for a missing option
    err = sup.refusal(res, None, res.returncode)
    assert "unrecognized arguments" not in err["message"]
    assert not out.exists() or not list(out.rglob("*.json")), "a refused pairing writes no report"


# page 2.7: a stream is matched to a layer by the `role` the export writes; with no `--ziva-driver` both sides must be
# still. case: (how the export differs, how the command differs, the documented code, the exit code)
ROLE_AND_DRIVER_REFUSED = {
    "final_role_given_to_ziva_physics": ({"role": "final"}, {}, "invalid", 1),
    "stream_with_no_role": ({"role": None}, {}, "invalid", 1),
    "ours_still_ziva_head_moves_no_driver_given": ({"jaw_shift": 5.0}, {"driver": False}, "usage", 2),
    "motion_json_lists_no_entry_no_driver_given": ({"no_motion_entries": True}, {"driver": False}, "invalid", 1),
}


@pytest.mark.parametrize("case", sorted(ROLE_AND_DRIVER_REFUSED))
def test_a_wrong_role_or_unproven_stillness_is_refused_with_the_documented_code_and_writes_nothing(
        w, ours, tmp_path, case):
    s, arr, surface = ours
    export_how, cmd_how, code, exit_code = ROLE_AND_DRIVER_REFUSED[case]
    zdir = ziva_export(tmp_path / "ziva", shifted(arr), **export_how)
    out = tmp_path / "out"
    res = compare(w, s, surface, zdir, out, **cmd_how)
    sup.refusal(res, code, exit_code)
    assert not out.exists() or not list(out.rglob("*.json")), "a refused pairing writes no report"


def test_a_physics_role_is_the_only_one_ziva_physics_takes_and_body_physics_is_accepted(w, ours, tmp_path):
    s, arr, surface = ours
    res = compare(w, s, surface, ziva_export(tmp_path / "ziva", shifted(arr), role="body_physics"), tmp_path / "out")
    assert res.returncode == 0, res.stdout + res.stderr  # the control: the second role the page names


def test_ziva_final_refuses_a_physics_stream(w, ours, tmp_path):
    s, arr, surface = ours
    out = tmp_path / "out"
    res = compare(w, s, surface, ziva_export(tmp_path / "ziva", shifted(arr), role="physics"), out,
                  option="--ziva-final")
    sup.refusal(res, "invalid", 1)
    assert not out.exists() or not list(out.rglob("*.json"))


def test_ours_still_and_ziva_still_need_no_driver_and_the_report_says_how_both_stillness_was_checked(w, ours, tmp_path):
    s, arr, surface = ours
    out = tmp_path / "out"
    res = compare(w, s, surface, ziva_export(tmp_path / "ziva", shifted(arr)), out, driver=False)
    assert res.returncode == 0, res.stdout + res.stderr
    for pairing in (json.loads(res.stdout)["pairing"],
                    json.loads((out / "compare_report.json").read_bytes())["pairing"]):
        driver = pairing["driver"]
        assert isinstance(driver, dict), driver
        assert driver["ziva_source"] is None
        assert isinstance(driver["channel"], str) and driver["channel"].strip(), driver
        assert driver["tolerance"] == 1e-9
        assert 0.0 <= driver["largest_element_difference"] <= 1e-9, driver


def test_an_exported_state_reports_follow_as_unavailable_as_a_whole_and_a_live_state_keeps_its_table(w, ours, tmp_path):
    s, arr, surface = ours
    z = ziva_export(tmp_path / "ziva", shifted(arr))
    live_out, package_out, package = tmp_path / "live", tmp_path / "pkg", tmp_path / "package"
    c.ok(c.cli("results", "export-state", sup.results_path(s, "root"), "--out", package))
    live = compare(w, s, surface, z, live_out)
    assert live.returncode == 0, live.stdout + live.stderr
    packed = compare(w, s, surface, z, package_out, results=package / "results.json")
    assert packed.returncode == 0, packed.stdout + packed.stderr
    follow_live = json.loads((live_out / "compare_report.json").read_bytes())["indicators"]["follow"]
    follow_pkg = json.loads((package_out / "compare_report.json").read_bytes())["indicators"]["follow"]
    assert follow_pkg.get("available") is False, follow_pkg  # as a whole, not an empty {}
    assert isinstance(follow_pkg.get("reason"), str) and follow_pkg["reason"].strip(), follow_pkg
    assert set(follow_pkg) == {"available", "reason"}, follow_pkg
    assert follow_live != follow_pkg and "available" not in follow_live, follow_live
