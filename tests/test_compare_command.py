"""`asrp compare` (T-11): the report, the heat-map data, Ziva's playback package, and where the output may go.

Two kinds of test. Made-up shapes and a made-up export folder have known answers and always run. The tests on the
lab's real Ziva export need the data outside the repository (tools/local_paths.py); without it they skip and say
`NOT VERIFIED`, with it they run on the real AA export of 2026-11-12 (full face, 47 frames, 10,240 vertices).
"""

import hashlib
import json
from pathlib import Path

import local_paths
import numpy as np
import pytest

from asrp_core import playback, ziva_compare, ziva_export
from asrp_core.asset import coords

REPO = Path(__file__).resolve().parents[1]
TRIP = local_paths.ziva_trip()
AA_JOB = "lab_motions/results/job_251205-190350/251205-190358"
MM = 0.962


# --- made-up shapes -----------------------------------------------------------------------------------------


def jaw_turn(degrees: float, frames: int, start: int = 2) -> np.ndarray:
    """A jaw turning about X through the origin from frame `start`: 4x4 column-vector transforms, mm, one per frame."""
    out = np.tile(np.eye(4), (frames, 1, 1))
    for i in range(start, frames):
        a = np.radians(degrees) * (i - start + 1) / (frames - start)
        out[i, :3, :3] = [[1, 0, 0], [0, np.cos(a), -np.sin(a)], [0, np.sin(a), np.cos(a)]]
    return out


def sides(frames=6, vertices=60, seed=1):
    rng = np.random.default_rng(seed)
    rest = rng.normal(size=(vertices, 3)) * 20
    jaw = jaw_turn(10.0, frames)
    glued = np.stack([rest @ t[:3, :3].T + t[:3, 3] for t in jaw])  # every vertex rides the jaw
    final = glued + rng.normal(size=glued.shape) * 0.5
    ours = ziva_compare.Side("ours", glued, final, jaw=jaw)
    theirs = ziva_compare.Side("ziva", glued.copy(), final.copy(), jaw=jaw.copy())
    return ours, theirs, {"lower_lip_on_jaw": np.arange(10), "other": np.arange(10, 30)}


def test_a_result_against_itself_is_zero_on_every_frame_and_both_layers():
    ours, theirs, groups = sides()
    parts, heat = ziva_compare.build_report(ours, theirs, groups)
    for layer in ("physics", "final"):
        for key in ("mean_mm", "p95_mm", "max_mm"):
            assert parts["layers"][layer][key] == [0.0] * 6
        assert heat[layer].shape == (6, 60) and not heat[layer].any()
    assert parts["rest_agreement_max_mm"] == 0.0


def test_a_one_millimetre_shift_is_reported_as_one_millimetre_and_only_in_the_layer_that_moved():
    ours, theirs, groups = sides()
    theirs.physics = theirs.physics + [0.0, 0.0, 1.0]  # along Z, mm
    parts, heat = ziva_compare.build_report(ours, theirs, groups)
    for key in ("mean_mm", "p95_mm", "max_mm"):
        assert np.allclose(parts["layers"]["physics"][key], 1.0, atol=1e-12)
        assert parts["layers"]["final"][key] == [0.0] * 6  # the two layers are reported apart
    assert np.allclose(heat["physics"], 1.0) and not heat["final"].any()


def test_vertex_numbering_off_by_one_reports_a_difference():
    ours, theirs, groups = sides()
    theirs.physics = np.roll(theirs.physics, 1, axis=1)
    parts, _ = ziva_compare.build_report(ours, theirs, groups)
    assert min(parts["layers"]["physics"]["mean_mm"]) > 1.0  # a clearly nonzero difference on every frame


def test_a_missing_final_shape_is_said_with_its_reason_not_left_out():
    ours, theirs, groups = sides()
    ours.final, ours.final_missing = None, "our run has no landmark layer"
    parts, heat = ziva_compare.build_report(ours, theirs, groups)
    assert parts["layers"]["final"] == {"available": False, "reason": "our run has no landmark layer"}
    assert "final" not in heat and "physics" in heat


def test_results_of_different_size_are_refused_never_cut_short():
    ours, theirs, groups = sides()
    theirs.physics = theirs.physics[:4]
    with pytest.raises(ziva_compare.CompareRunError, match="6 frames of 60 vertices, Ziva's 4 frames"):
        ziva_compare.build_report(ours, theirs, groups)


def test_the_target_distance_is_zero_on_the_target_and_not_available_without_one():
    ours, theirs, groups = sides()
    parts, _ = ziva_compare.build_report(ours, theirs, groups)
    assert parts["indicators"]["distance_to_target"] == {
        "available": False, "reason": "no target pose file was given (--target)"}
    target = {"file": "t.py", "end": ours.final[5].copy(), "start": ours.physics[0].copy()}
    training = ours.final.copy()
    parts, _ = ziva_compare.build_report(ours, theirs, groups, training=training, target=target)
    d = parts["indicators"]["distance_to_target"]
    for who in ("training_shape", "ours_final", "ziva_final"):
        at = d[who]["at_frame"]
        assert (at["mean_mm"], at["p95_mm"], at["max_mm"]) == (0.0, 0.0, 0.0) and at["frame"] == 5, who
        assert d[who]["final_over_initial"]["mean_mm"] == 0.0 and d[who]["initial_distance_mm"]["mean_mm"] > 1.0
    target["end"] = target["end"] + [0.0, 0.0, 2.0]  # control: a target 2 mm away is 2 mm away
    parts, _ = ziva_compare.build_report(ours, theirs, groups, training=training, target=target)
    assert np.isclose(parts["indicators"]["distance_to_target"]["training_shape"]["at_frame"]["mean_mm"], 2.0)
    parts, _ = ziva_compare.build_report(ours, theirs, groups, target=target)
    assert parts["indicators"]["distance_to_target"]["training_shape"]["available"] is False


def test_the_follow_ratio_is_one_for_a_lip_glued_to_the_jaw_and_not_applicable_when_the_jaw_is_still():
    ours, theirs, groups = sides()
    parts, _ = ziva_compare.build_report(ours, theirs, groups)
    f = parts["indicators"]["follow"]["lower_lip_on_jaw"]
    assert f["available"] and f["measured_at_frame"] == 5 and f["vertices"] == 10
    for who in ("ours", "ziva"):
        assert np.isclose(f["by_reference_frame"]["0"][who]["ratio"], 1.0)
    still = np.tile(np.eye(4), (6, 1, 1))
    ours.jaw = theirs.jaw = still
    parts, _ = ziva_compare.build_report(ours, theirs, groups)
    assert parts["indicators"]["follow"]["lower_lip_on_jaw"] == {"available": False,
                                                                 "reason": "the body does not move in this motion"}
    ours.jaw = None
    parts, _ = ziva_compare.build_report(ours, theirs, groups)
    assert "motion is missing" in parts["indicators"]["follow"]["lower_lip_on_jaw"]["reason"]


# --- the heat-map files and the package ---------------------------------------------------------------------


def test_the_heat_map_files_hold_exactly_the_distances_and_say_what_they_are(tmp_path):
    ours, theirs, groups = sides()
    theirs.physics = theirs.physics + [0.0, 0.6, 0.8]
    _, heat = ziva_compare.build_report(ours, theirs, groups)
    layers = ziva_compare.write_heatmaps(tmp_path, heat, {"format": ziva_compare.HEATMAP_FORMAT, "units": "mm",
                                                          "frames": 6, "vertex_count": 60, "_unavailable": {}})
    header = json.loads((tmp_path / "heatmap.json").read_text(encoding="utf-8"))
    assert (header["units"], header["frames"], header["vertex_count"]) == ("mm", 6, 60)
    back = np.fromfile(tmp_path / layers["physics"]["file"], dtype="<f4")
    assert back.size == 6 * 60 and np.allclose(back, 1.0, atol=1e-6)  # frame-major: index f * 60 + v
    assert layers["physics"]["size_bytes"] == 6 * 60 * 4 and abs(layers["physics"]["max_mm"] - 1.0) < 1e-6


def test_the_reference_package_reads_back_and_carries_the_topology_note(tmp_path):
    rng = np.random.default_rng(2)
    frames, faces = rng.normal(size=(4, 9, 3)) * 30, [[0, 1, 2], [3, 4, 5], [6, 7, 8]]
    manifest = playback.write_reference_bundle(tmp_path, frames[0], faces, frames, 30.0, {"feb": "ziva_x"},
                                               "fixed topology note", final_frames=frames + 1.0)
    data = json.loads(manifest.read_text(encoding="utf-8"))
    assert data["format"] == playback.FORMAT and data["fps"] == 30.0 and data["frame_count"] == 4
    assert data["topology"] == "fixed topology note" and data["versions"]["final"] == "playback_final.pc2"
    assert data["source"]["feb"] == "ziva_x" and data["node_ids"] is None
    assert np.abs(playback.read_pc2(tmp_path / "playback.pc2") - frames).max() < 1e-4
    assert np.abs(playback.read_pc2(tmp_path / "playback_final.pc2") - (frames + 1.0)).max() < 1e-4
    with pytest.raises(ValueError, match="'feb'"):
        playback.write_reference_bundle(tmp_path, frames[0], faces, frames, 30.0, {}, "n")
    (tmp_path / "bad.pc2").write_bytes(b"POINTCACHE2\0" + b"\0" * 8)
    with pytest.raises(ValueError):
        playback.read_pc2(tmp_path / "bad.pc2")


# --- where the output may go --------------------------------------------------------------------------------


def test_the_output_folder_must_be_outside_the_repository_or_under_its_ignored_runs(tmp_path):
    assert ziva_compare.check_out_folder(tmp_path / "somewhere") == (tmp_path / "somewhere").resolve()
    allowed = REPO / "runs" / "a" / "compare"  # runs/ is git-ignored: this one is fine
    assert ziva_compare.check_out_folder(allowed) == allowed.resolve()
    for inside in (REPO / "docs" / "x", REPO / "data" / "lab_export" / "x", REPO / "tests" / "x", REPO):
        with pytest.raises(ziva_compare.CompareRunError, match="inside the repository"):
            ziva_compare.check_out_folder(inside)


# --- a made-up export folder: identity, prefixes, frame rate ------------------------------------------------


def make_export(folder: Path, frames=5, listed=None, requested=None, fps=30.0, motion=True, vertices=4, seal=True):
    """An export folder with the two lip streams, in the machine's format, with `frames` real frames in the file."""
    folder.mkdir(parents=True)
    listed = list(range(frames if listed is None else listed))
    rng = np.random.default_rng(4)
    streams, files = [], {}
    for sid in ("lips_physics", "lips_final"):
        points = (rng.normal(size=(frames, vertices, 3)) * 10).astype("<f4")
        (folder / f"{sid}.points.f32").write_bytes(points.tobytes())
        (folder / f"{sid}.obj").write_text("".join(f"v {p[0]} {p[1]} {p[2]}\n" for p in points[0]) + "f 1 2 3\nf 1 3 4\n", encoding="utf-8")
        files[f"{sid}.points.f32"] = {"bytes": points.nbytes, "sha256": hashlib.sha256(points.tobytes()).hexdigest()}
        streams.append({"id": sid, "role": sid.split("_")[1], "vertices": vertices, "topology": "abc", "frames": listed,
                        "rest_obj": f"{sid}.obj", "samples": f"{sid}.points.f32", "topology_varies": True})
    (folder / "session_report.json").write_text(json.dumps({
        "streams": streams, "requested_frames": requested or [0, len(listed) - 1], "fps": fps, "linear_unit": "cm"}), encoding="utf-8")
    if motion:
        key = "|root|head"
        (folder / "motion.json").write_text(json.dumps({
            "frame_ids": list(range(frames)), "frames": [{key: list(np.eye(4).ravel())} for _ in range(frames)]}), encoding="utf-8")
        data = (folder / "motion.json").read_bytes()  # the real exports' seal lists motion.json too
        files["motion.json"] = {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    if seal:
        (folder / "seal.json").write_text(json.dumps({"files": files}), encoding="utf-8")
    (folder / "readback_report.json").write_text(json.dumps({"ok": True, "alembic_verified": True,
                                                             "streams_checked": 2, "max_error": 1e-6, "problems": []}), encoding="utf-8")
    return folder


def test_the_identity_of_a_stream_holds_what_the_card_lists(tmp_path):
    ident = ziva_export.identity(make_export(tmp_path / "AA_export_1"), "lips_physics")
    assert ident["run_id"] == "AA_export_1" and ident["stream_id"] == "lips_physics"
    assert ident["real_frames"] == {"first": 0, "last": 4, "count": 5, "listed_in_report": 5}
    assert ident["file"]["bytes"] == 5 * 4 * 12 and ident["file"]["sha256_matches_seal"] is True
    assert ident["motion_coverage"] == {"first": 0, "last": 4}
    assert ident["readback"]["alembic_verified"] is True and ident["complete"] and not ident["why_not_complete"]


def test_a_file_that_does_not_match_its_seal_is_not_complete(tmp_path):
    export = make_export(tmp_path / "e")
    data = bytearray((export / "lips_physics.points.f32").read_bytes())
    data[0] ^= 0x01
    (export / "lips_physics.points.f32").write_bytes(bytes(data))
    ident = ziva_export.identity(export, "lips_physics")
    assert ident["file"]["sha256_matches_seal"] is False and not ident["complete"]


# --- the lab's real Ziva export -----------------------------------------------------------------------------


def need_trip() -> Path:
    if TRIP is None:
        pytest.skip("NOT VERIFIED: the Ziva trip data is not on this machine; " + local_paths.HOW_TO_SET)
    return TRIP


def export_folder(pattern: str) -> Path:
    found = sorted((need_trip() / "ziva_reference").glob(pattern))
    if not found:
        pytest.skip(f"NOT VERIFIED: no Ziva export matches {pattern} in the trip data")
    return found[-1]


@pytest.fixture(scope="module")
def aa() -> Path:
    return export_folder("neutral_to_AA_export_*")


def test_every_real_export_is_identified_and_the_prefixes_are_not_complete():
    root = need_trip() / "ziva_reference"
    known = {"neutral_to_AA_export_*": (47, True), "neutral_to_Y_export_*": (34, False),
             "AA_substeps4_export_*": (2, False), "AA_substeps4_newton20_export_*": (5, False),
             "head_shake_export_*": (127, True), "AA_round_trip_x10_export_*": (605, True)}
    for pattern, (frames, complete) in known.items():
        found = sorted(root.glob(pattern))
        if not found:
            pytest.skip(f"NOT VERIFIED: no export matches {pattern}")
        ident = ziva_export.identity(found[-1], "lips_physics")
        assert ident["real_frames"]["count"] == frames and ident["complete"] is complete, (pattern, ident["why_not_complete"])
        assert ident["file"]["sha256_matches_seal"] is True


# --- the whole command on a run folder made from Ziva's own numbers -----------------------------------------


# --- the command on a made-up cube state: export frames, rate and the training shape ---------------------------

import c02_support as c  # noqa: E402
import t47_session as ts  # noqa: E402
import test_t55_support as sup  # noqa: E402
from test_t55_compare import FRAMES, shifted  # noqa: E402
from test_t55_compare import compare as compare_state  # noqa: E402
from test_t55_compare import ziva_export as write_export  # noqa: E402


@pytest.fixture(scope="module")
def cube(tmp_path_factory):
    """A still root state of the cube, as tests/test_t55_compare.py's `ours`: (world, session, physics, surface)."""
    w = sup.world(tmp_path_factory)
    s = ts.session(w, "cmp", chain=())
    doc = ts.segment(0, FRAMES - 1, initialization={"kind": "gravity", "settle_until_frame": FRAMES - 1})
    out, _ = ts.advance_ok(w, s, "root", ts.seg(w, "still", doc), "still")
    s.states["root"] = out["state_id"]
    arr, surface = sup.array_of(s, "root", w.ids[ts.TISSUE], "physics")
    assert arr.shape[0] == FRAMES
    return w, s, arr, surface


def rewrite(z: Path, name: str, change) -> None:
    data = json.loads((z / name).read_text(encoding="utf-8"))
    change(data)
    (z / name).write_text(json.dumps(data), encoding="utf-8", newline="\n")


def test_a_prefix_export_a_foreign_rate_and_foreign_frames_are_refused_and_write_nothing(cube, tmp_path):
    w, s, arr, surface = cube
    frames = arr.shape[0]
    prefix = write_export(tmp_path / "prefix", shifted(arr)[:3])
    rewrite(prefix, "session_report.json", lambda r: r.update(requested_frames=[0, frames - 1]))
    rate = write_export(tmp_path / "rate", shifted(arr))
    rewrite(rate, "session_report.json", lambda r: r.update(fps=24.0))
    foreign = write_export(tmp_path / "foreign", shifted(arr))
    rewrite(foreign, "session_report.json", lambda r: (r.update(requested_frames=[10, 9 + frames]),
                                                       r["streams"][0].update(frames=list(range(10, 10 + frames)))))
    for z, says in ((prefix, "complete"), (rate, "at 24 fps"), (foreign, "")):
        err = sup.refusal(compare_state(w, s, surface, z, tmp_path / f"out_{z.name}"), "invalid")
        assert says in err["message"] and not (tmp_path / f"out_{z.name}").exists(), (z.name, err)


def target_file(path: Path, shape_mm: np.ndarray) -> Path:
    """The lab's target-pose format: the target set in scene units, Y up (an mm export: one to one)."""
    rows = np.stack([shape_mm[:, 0], shape_mm[:, 2], -shape_mm[:, 1]], axis=1).tolist()
    path.write_text(f"x_middleres_OrbicularisOris1 = {rows!r}\n", encoding="utf-8")
    return path


def test_the_training_shape_of_a_still_state_is_its_rest_and_a_target_two_millimetres_away_is_two(cube, tmp_path):
    w, s, arr, surface = cube
    z = write_export(tmp_path / "z", shifted(arr))
    for name, lift in (("on", 0.0), ("off", 2.0)):
        target = target_file(tmp_path / f"{name}.py", arr[0] + [0.0, 0.0, lift])
        c.ok(compare_state(w, s, surface, z, tmp_path / name, "--target", target))
        d = json.loads((tmp_path / name / "compare_report.json").read_text(encoding="utf-8"))
        training = d["indicators"]["distance_to_target"]["training_shape"]["at_frame"]
        assert abs(training["mean_mm"] - lift) < 1e-3 and abs(training["max_mm"] - lift) < 1e-3, (name, training)


# --- the frozen lips state against Ziva's real exports (lab data and FEBio) -------------------------------------


@pytest.fixture(scope="module")
def lips(tmp_path_factory):
    """One root state solved from the frozen lips-ours v2 store, and its paired lips object."""
    root = local_paths.baselines_v2()
    if root is None or not (root / "lips-ours" / "pair.json").is_file():
        pytest.skip("NOT VERIFIED: the frozen v2 lips store; " + local_paths.HOW_TO_SET)
    folder = root / "lips-ours"
    pair = json.loads((folder / "pair.json").read_bytes())
    session = tmp_path_factory.mktemp("lips") / "session"
    c.ok(c.cli("session", "create", pair["revision"], "--store", folder / "store", "--expect-store-id",
               pair["store_id"], "--profile", "legacy-v1", "--out", session, "--threads", "1", timeout=3600))
    out = c.ok(c.cli("session", "advance", session, "--parent", "root", "--segment", folder / "segment.json",
                     timeout=7200))
    (tissue,) = [row for row in pair["objects"] if row["role"] == "tissue"]
    return session / out["results"], tissue


def lips_compare(lips, export: Path, out: Path, obj=None, surface=None):
    state, tissue = lips
    final = [] if obj else ["--ziva-final", "lips_final"]  # a bone surface has no final layer to pair
    return c.cli("compare", state, export, "--object", obj or tissue["id"], "--surface", surface or tissue["surface_id"],
                 "--ziva-physics", "lips_physics", *final, "--ziva-driver", "jaw01", "--out", out)


def test_the_lips_state_against_zivas_aa_export_gives_the_prototypes_numbers(lips, aa, tmp_path):
    c.ok(lips_compare(lips, aa, tmp_path / "out"))
    report = json.loads((tmp_path / "out" / "compare_report.json").read_text(encoding="utf-8"))
    fixed = json.loads((REPO / "data" / "preview" / "prototype_compare_fine_full_face.json").read_text(encoding="utf-8"))
    for layer in ("physics", "final"):
        for key in ("mean_mm", "p95_mm", "max_mm"):
            assert np.allclose(report["layers"][layer][key], fixed["layers"][layer][key], rtol=0, atol=1e-6), (layer, key)
    assert abs(max(report["layers"]["physics"]["max_mm"]) - 7.650962) < 1e-6
    # follow ratios are keyed by attachment id (page 2.7): the lower lip on the jaw is the build's attachment row whose
    # target is the jaw object (the first rigid track), read from the state's build record
    session_folder = Path(lips[0]).parent.parent.parent
    jaw = json.loads(Path(lips[0]).read_bytes())["rigid_tracks"][0]["object_id"]
    records = [json.loads((session_folder / "build" / row["record"]["path"]).read_bytes())
               for row in json.loads((session_folder / "build" / "build.json").read_bytes())["attachments"]]
    (lip_row,) = [row for row in records if row["target_object_id"] == jaw and row["source_surface_id"] == lips[1]["surface_id"]]
    assert lip_row["id"] in report["indicators"]["follow"] and "lower_lip_on_jaw" not in report["indicators"]["follow"]
    follow = report["indicators"]["follow"][lip_row["id"]]
    assert follow["vertices"] == 76 and set(follow["by_reference_frame"]) == {"0", "14"}
    assert abs(follow["by_reference_frame"]["0"]["ziva"]["moved_mean_mm"] - 11.80) < 0.01  # docs/13 E-15, frame 36
    assert follow["measured_at_frame"] == 36
    raw = np.fromfile(aa / "lips_physics.points.f32", dtype="<f4").reshape(47, 10240, 3).astype(np.float64)
    again = np.stack([coords.to_mm_zup(f, MM) for f in raw])  # the export's own bytes, converted independently
    back = playback.read_pc2(tmp_path / "out" / ziva_compare.PACKAGE / "playback.pc2")
    assert back.shape == (47, 10240, 3) and np.linalg.norm(back - again, axis=2).max() < 1e-4


def test_a_bone_surface_and_another_motions_export_are_refused_and_write_nothing(lips, aa, tmp_path):
    track = json.loads(Path(lips[0]).read_bytes())["rigid_tracks"][0]
    err = sup.refusal(lips_compare(lips, aa, tmp_path / "bone", track["object_id"], track["surface_id"]), "invalid")
    assert "vertices" in err["message"] and not (tmp_path / "bone").exists()
    err = sup.refusal(lips_compare(lips, export_folder("neutral_to_EH_export_*"), tmp_path / "eh"), "invalid")
    assert not (tmp_path / "eh").exists()
