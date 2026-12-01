"""T-42 items 1 (R4) and 9 (seal): `asrp compare` refuses two runs of different jaw motions, and does not take an
export without a complete seal as complete.

Synthetic part (always runs, no data outside the repository): the lab asset from data/lab_export imported with the
product's own command, a made-up run folder whose trajectory turns jaw01 about world X through the scene's own
pivot, and a made-up Ziva export folder in the Ziva machine's format whose motion.json holds the jaw as Maya world
matrices. How the export's matrix is written is the documented inverse of ziva_export.body_transforms (row-vector
matrix, scene units, Maya's Y-up axes; L = mm_per_scene_unit * [(1,0,0), (0,0,-1), (0,1,0)] maps scene axes to ours,
so a jaw transform (R, t) in mm, Z up is written as R_s = L^-1 R L, t_s = L^-1 t, transposed). The guard test (the
same motion on both sides is still compared) is what proves that this helper is right.

The tolerance this test holds the code to: two jaws that agree to rounding (both written from the same angles,
about 1e-13 mm apart, as docs/13 E-19 measured for one motion on both sides) must still be compared; jaws that
differ by 0.1 degree (about 0.1 mm at the chin, 60 mm or more from the pivot) or more must be refused. Where in
between the code puts its tolerance is its choice.

Real part (needs the Ziva trip data, else NOT VERIFIED): our run's trajectory from the lab's AU12 motion against
Ziva's AA export, and our AA trajectory against Ziva's EH export. Before the fix both say `compare DONE`.
"""

import hashlib
import json
import re
import shutil
from pathlib import Path

import local_paths
import numpy as np
import pytest

from asrp_core import cli, run, trajectory, ziva_export
from asrp_core import scene as scene_module

REPO = Path(__file__).resolve().parents[1]
TURN = np.array([[1.0, 0.0, 0.0], [0.0, 0.0, -1.0], [0.0, 1.0, 0.0]])  # scene axes (Y up) -> ours (Z up)
VERTICES = 10240
FRAMES = 6
STREAMS = ("lips_physics", "lips_final")


# --- the lab asset (in the repository) ----------------------------------------------------------------------------


@pytest.fixture(scope="module")
def asset(tmp_path_factory) -> dict:
    out = tmp_path_factory.mktemp("t42_compare") / "scene"
    assert cli.main(["import-asset", str(REPO / "data" / "lab_export"), str(out)]) == 0
    s = scene_module.load(out / "scene.json")
    jaw = next(d for d in s.drivers if d.name == "jaw01")
    return {"scene": out, "pivot": list(jaw.hinge.pivot_mm), "mm": float(s.units.mm_per_scene_unit.value)}


def jaw_angles(degrees: float, frames: int = FRAMES) -> list[float]:
    """Radians per frame: at rest on frames 0 and 1, then turning evenly to `degrees` on the last frame."""
    return [0.0, 0.0] + [np.radians(degrees) * (i + 1) / (frames - 2) for i in range(frames - 2)]


def jaw_matrices(asset: dict, degrees: float, frames: int = FRAMES) -> np.ndarray:
    """(F, 4, 4) column-vector transforms, mm, Z up: a turn about world X through the scene's jaw pivot."""
    flat = trajectory.hinge_transforms(asset["pivot"], (1.0, 0.0, 0.0), jaw_angles(degrees, frames))
    return np.asarray(flat, dtype=np.float64).reshape(-1, 4, 4)


def make_run(folder: Path, asset: dict, degrees: float, frames: int = FRAMES) -> Path:
    """A finished run folder of ours: the imported scene, a trajectory turning jaw01 by `degrees`, made-up physics."""
    shutil.copytree(asset["scene"], folder)
    motion = trajectory.Trajectory(fps=30.0, frames=frames, source="made up for a T-42 test",
                                   drivers={"jaw01": [m.ravel().tolist() for m in jaw_matrices(asset, degrees, frames)]})
    trajectory.write(folder / "trajectory.json", motion)
    (folder / "run_report.json").write_text(json.dumps({"run_id": folder.name, "status": "complete", "frames": frames}),
                                            encoding="utf-8")
    header = {"format": "asrp-display/2", "units": "mm", "fps": 30.0, "frames": frames, "vertex_count": VERTICES,
              "mesh": "meshes/lips.obj", "note": "made up for a T-42 test"}
    physics = np.random.default_rng(1).normal(size=(frames, VERTICES, 3)) * 10
    run.save_array(folder / "physics" / "display.json", header, physics, "display.npy")
    return folder


def maya_rows(asset: dict, transforms: np.ndarray) -> list[list[float]]:
    """Our jaw transforms as motion.json writes Maya's: R_s = L^-1 R L, t_s = L^-1 t, then transposed (row vectors)."""
    lm = asset["mm"] * TURN
    back = np.linalg.inv(lm)
    rows = []
    for m in transforms:
        w = np.eye(4)
        w[:3, :3] = back @ m[:3, :3] @ lm
        w[:3, 3] = back @ m[:3, 3]
        rows.append(w.T.ravel().tolist())
    return rows


def make_export(folder: Path, asset: dict, degrees: float, frames: int = FRAMES, seal: str = "full",
                jaw_rows: list | None = None) -> Path:
    """A Ziva export folder of the two lip streams, `frames` frames, the jaw turned by `degrees`.
    seal: "full" (both streams and motion.json sealed, sha256 and bytes right, as the real exports' seal.json lists
    them), "none" (no seal.json), "no_entry" (seal.json without lips_physics), "bad_bytes" (lips_physics sealed with the
    right sha256 but 12 bytes too many), "no_motion_entry" (seal.json without motion.json), "motion_bad_bytes" /
    "motion_bad_sha" (motion.json sealed with a wrong byte count / a wrong sha256), "array" (seal.json is a JSON array).
    `jaw_rows` replaces the jaw's motion.json rows (for a NaN in one frame)."""
    folder.mkdir(parents=True)
    rng = np.random.default_rng(4)
    streams, files = [], {}
    for sid in STREAMS:
        points = (rng.normal(size=(frames, VERTICES, 3)) * 10).astype("<f4")
        (folder / f"{sid}.points.f32").write_bytes(points.tobytes())
        obj = "".join(f"v {p[0]} {p[1]} {p[2]}\n" for p in points[0]) + "f 1 2 3\nf 1 3 4\n"
        (folder / f"{sid}.obj").write_text(obj, encoding="utf-8")
        files[f"{sid}.points.f32"] = {"bytes": points.nbytes, "sha256": hashlib.sha256(points.tobytes()).hexdigest()}
        streams.append({"id": sid, "role": sid.split("_")[1], "vertices": VERTICES, "topology": "abc",
                        "frames": list(range(frames)), "rest_obj": f"{sid}.obj", "samples": f"{sid}.points.f32",
                        "topology_varies": True})
    (folder / "session_report.json").write_text(json.dumps({
        "streams": streams, "requested_frames": [0, frames - 1], "fps": 30.0, "linear_unit": "cm"}), encoding="utf-8")
    rows = jaw_rows if jaw_rows is not None else maya_rows(asset, jaw_matrices(asset, degrees, frames))
    motion = json.dumps({"frame_ids": list(range(frames)), "frames": [{"|head|jaw01": r} for r in rows]}).encode("utf-8")
    (folder / "motion.json").write_bytes(motion)
    files["motion.json"] = {"bytes": len(motion), "sha256": hashlib.sha256(motion).hexdigest()}
    if seal == "no_entry":
        del files["lips_physics.points.f32"]
    if seal == "bad_bytes":
        files["lips_physics.points.f32"]["bytes"] += 12
    if seal == "no_motion_entry":
        del files["motion.json"]
    if seal == "motion_bad_bytes":
        files["motion.json"]["bytes"] += 1
    if seal == "motion_bad_sha":
        files["motion.json"]["sha256"] = hashlib.sha256(motion + b" ").hexdigest()
    if seal == "array":
        (folder / "seal.json").write_text(json.dumps([files]), encoding="utf-8")
    elif seal != "none":
        (folder / "seal.json").write_text(json.dumps({"files": files}), encoding="utf-8")
    (folder / "readback_report.json").write_text(json.dumps({"ok": True, "alembic_verified": True, "streams_checked": 2,
                                                             "max_error": 1e-6, "problems": []}), encoding="utf-8")
    return folder


def compare(capsys, run_folder: Path, export: Path, out: Path) -> tuple[int, str]:
    code = cli.main(["compare", str(run_folder), str(export), "--out", str(out)])
    return code, capsys.readouterr().out


def test_the_helpers_write_the_jaw_the_reader_reads(tmp_path, asset):
    """The export helper is the documented inverse of body_transforms: what the reader gives back is our transform."""
    export = make_export(tmp_path / "e", asset, 10.0)
    back = ziva_export.body_transforms(export, "jaw01", asset["mm"], list(range(FRAMES)))
    assert np.abs(back - jaw_matrices(asset, 10.0)).max() < 1e-9
    assert np.abs(back[-1] - np.eye(4)).max() > 0.1  # control: the jaw does move
    folder = make_run(tmp_path / "r", asset, 10.0)
    ours = trajectory.read(folder / "trajectory.json")
    assert np.abs(np.asarray(ours.drivers["jaw01"]).reshape(-1, 4, 4) - jaw_matrices(asset, 10.0)).max() == 0.0


# --- item 1: the same motion on both sides -------------------------------------------------------------------------


def test_the_same_jaw_motion_on_both_sides_is_compared(tmp_path, asset, capsys):  # guard
    code, out = compare(capsys, make_run(tmp_path / "run", asset, 10.0), make_export(tmp_path / "e", asset, 10.0),
                        tmp_path / "out")
    assert code == 0 and "compare DONE" in out, out
    assert (tmp_path / "out" / "compare_report.json").is_file()


@pytest.mark.parametrize("ours, theirs", [
    (10.0, 0.0),  # our jaw opens, Ziva's stays shut (as AU12 against AA)
    (-5.0, 5.0),  # the jaw turns the other way
    (10.0, 9.9),  # 0.1 degree apart at the end: the smallest difference the test says must be refused
])
def test_a_different_jaw_motion_is_refused(tmp_path, asset, capsys, ours, theirs):
    out_dir = tmp_path / "out"
    code, out = compare(capsys, make_run(tmp_path / "run", asset, ours), make_export(tmp_path / "e", asset, theirs),
                        out_dir)
    assert code == 1, f"two different jaw motions ({ours} and {theirs} degrees) were compared:\n{out}"
    assert "compare DONE" not in out and re.search("jaw", out, re.IGNORECASE), out
    assert not (out_dir / "compare_report.json").exists()


# --- item 9: the seal ----------------------------------------------------------------------------------------------


def test_a_fully_sealed_export_is_complete(tmp_path, asset):  # guard
    ident = ziva_export.identity(make_export(tmp_path / "e", asset, 0.0, frames=3), "lips_physics")
    assert ident["complete"] is True and ident["why_not_complete"] == []
    assert ident["file"]["sha256_matches_seal"] is True


@pytest.mark.parametrize("seal, must_say", [
    ("none", ["seal.json"]),
    ("no_entry", ["seal", "lips_physics.points.f32"]),
    ("bad_bytes", ["bytes"]),
])
def test_an_export_without_a_complete_seal_is_not_complete_and_says_why(tmp_path, asset, seal, must_say):
    export = make_export(tmp_path / "e", asset, 0.0, frames=3, seal=seal)
    ident = ziva_export.identity(export, "lips_physics")
    why = " ".join(ident["why_not_complete"])
    assert ident["complete"] is False, f"seal {seal!r}: the stream was judged complete"
    for word in must_say:
        assert word.lower() in why.lower(), (seal, why)
    if seal == "bad_bytes":  # the two byte counts that disagree are both given
        size = (export / "lips_physics.points.f32").stat().st_size
        assert str(size) in why and str(size + 12) in why, why
    other = ziva_export.identity(export, "lips_final")
    if seal == "none":  # no seal.json: no stream has a seal, so the other stream is not complete either
        assert other["complete"] is False and "seal.json" in " ".join(other["why_not_complete"]), other
    else:  # only lips_physics's entry is missing or wrong: the other stream's seal is intact, still complete
        assert other["complete"] is True, other["why_not_complete"]


def test_the_command_refuses_an_export_without_seal(tmp_path, asset, capsys):
    out_dir = tmp_path / "out"
    code, out = compare(capsys, make_run(tmp_path / "run", asset, 10.0),
                        make_export(tmp_path / "e", asset, 10.0, seal="none"), out_dir)
    assert code == 1 and "compare DONE" not in out and "seal.json" in out, out
    assert not (out_dir / "compare_report.json").exists()


# --- round 2, B3: the seal must vouch for motion.json --------------------------------------------------------------


def test_the_helper_seals_motion_json_as_the_real_exports_do(tmp_path, asset):
    export = make_export(tmp_path / "e", asset, 0.0, frames=3)
    sealed = json.loads((export / "seal.json").read_text(encoding="utf-8"))["files"]["motion.json"]
    data = (export / "motion.json").read_bytes()
    assert sealed == {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


@pytest.mark.parametrize("seal, must_say", [
    ("no_motion_entry", ["motion.json"]),
    ("motion_bad_bytes", ["motion.json"]),
    ("motion_bad_sha", ["motion.json"]),
])
def test_an_export_whose_seal_does_not_vouch_for_motion_json_is_not_complete(tmp_path, asset, seal, must_say):
    ident = ziva_export.identity(make_export(tmp_path / "e", asset, 0.0, frames=3, seal=seal), "lips_physics")
    why = " ".join(ident["why_not_complete"])
    assert ident["complete"] is False, f"seal {seal!r}: the stream was judged complete"
    for word in must_say:
        assert word in why, (seal, why)


@pytest.mark.parametrize("seal", ["no_motion_entry", "motion_bad_bytes", "motion_bad_sha"])
def test_the_command_refuses_an_export_whose_motion_json_is_not_sealed(tmp_path, asset, capsys, seal):
    out_dir = tmp_path / "out"
    code, out = compare(capsys, make_run(tmp_path / "run", asset, 10.0),
                        make_export(tmp_path / "e", asset, 10.0, seal=seal), out_dir)
    assert code == 1 and "compare DONE" not in out and "motion.json" in out, out
    assert not (out_dir / "compare_report.json").exists()


def test_a_seal_json_that_is_an_array_is_reported_not_a_crash(tmp_path, asset, capsys):
    export = make_export(tmp_path / "e", asset, 10.0, seal="array")
    try:
        ident = ziva_export.identity(export, "lips_physics")
    except ziva_export.ZivaExportError as e:  # reported as an error of the export: allowed
        assert "seal.json" in str(e), str(e)
    else:  # or reported as the reason the stream is not complete
        assert ident["complete"] is False and "seal.json" in " ".join(ident["why_not_complete"]), ident
    code, out = compare(capsys, make_run(tmp_path / "run", asset, 10.0), export, tmp_path / "out")
    assert code == 1 and "compare DONE" not in out and "seal.json" in out, out


# --- round 2, B4: bad numbers in a jaw -----------------------------------------------------------------------------


def test_a_non_finite_jaw_frame_is_refused_as_non_finite_and_named(tmp_path, asset, capsys):
    rows = maya_rows(asset, jaw_matrices(asset, 10.0))
    rows[3] = list(rows[3])
    rows[3][5] = float("nan")  # one entry of frame 3 of Ziva's jaw (json writes NaN, Python's json reads it back)
    export = make_export(tmp_path / "e", asset, 10.0, jaw_rows=rows)
    assert np.isnan(ziva_export.body_transforms(export, "jaw01", asset["mm"], list(range(FRAMES)))[3]).any()  # helper
    code, out = compare(capsys, make_run(tmp_path / "run", asset, 10.0), export, tmp_path / "out")
    assert code == 1 and "compare DONE" not in out, out
    line = next((s for s in out.splitlines() if s.startswith("ERROR")), "")
    assert re.search(r"finite|nan", line, re.IGNORECASE), f"not refused as non-finite: {line!r}"
    assert re.search(r"\bframe 3\b", line), f"the frame is not named: {line!r}"
    assert re.search(r"ziva|export", line, re.IGNORECASE), f"the side is not named: {line!r}"
    assert not re.search(r"differs by 0(\.0+)?\b", line), line


@pytest.mark.parametrize("shape", [(0, 4, 4), (FRAMES, 3, 3)])
def test_a_jaw_array_of_the_wrong_shape_is_the_commands_own_error(asset, shape):
    from asrp_core import ziva_compare

    good = jaw_matrices(asset, 10.0)
    physics = np.zeros((FRAMES, 4, 3))
    bad = np.zeros(shape) if shape[0] == 0 else good[:, :3, :3].copy()
    for ours_jaw, theirs_jaw in ((bad, good), (good, bad), (bad, bad.copy())):  # one side, or both the same bad shape
        ours = ziva_compare.Side("ours", physics, jaw=ours_jaw)
        theirs = ziva_compare.Side("ziva", physics.copy(), jaw=theirs_jaw)
        with pytest.raises(ziva_compare.CompareRunError):
            ziva_compare.check_same_jaw_motion(ours, theirs)


# --- item 1 on the lab's real data --------------------------------------------------------------------------------

AA_JOB = "lab_motions/results/job_251205-190350/251205-190358"


def need_trip() -> Path:
    trip = local_paths.ziva_trip()
    if trip is None:
        pytest.skip("NOT VERIFIED: the Ziva trip data is not on this machine; " + local_paths.HOW_TO_SET)
    return trip


def motion_of(trip: Path, transition: str) -> Path:
    """The lab's motion file of one transition, found through the trip's copy of the lab's transition table."""
    inventory = json.loads((trip / "probes" / "inventory.json").read_text(encoding="utf-8"))
    entry = inventory["transitions"]["deformation_paths"].get(transition)
    if not entry:
        pytest.skip(f"NOT VERIFIED: no transition {transition!r} in the trip's table")
    job, run_id = entry["path"].replace("\\", "/").split("/")[-2:]
    path = trip / "lab_motions" / "results" / job / run_id / "combined_checkpoints.pkl"
    if not path.is_file():
        pytest.skip(f"NOT VERIFIED: {path.name} of {transition!r} is not in the trip data")
    return path


def export_of(trip: Path, pattern: str) -> Path:
    found = sorted((trip / "ziva_reference").glob(pattern))
    if not found:
        pytest.skip(f"NOT VERIFIED: no Ziva export matches {pattern}")
    return found[-1]


@pytest.fixture(scope="module")
def lab(tmp_path_factory) -> dict:
    trip = need_trip()
    work = tmp_path_factory.mktemp("t42_compare_lab")
    scene = work / "scene"
    assert cli.main(["import-asset", str(REPO / "data" / "lab_export"), str(scene), "--tissue-settings", "lab"]) == 0
    motions = {}
    for name, path in (("AA", trip / AA_JOB / "combined_checkpoints.pkl"),
                       ("AU12", motion_of(trip, "dataV22_AU0_neutral to AU12"))):
        motions[name] = work / f"{name}.json"
        assert cli.main(["convert-motion", str(path), str(scene / "scene.json"), str(motions[name]),
                         "--starts-at-rest", "--transitions", str(trip / "probes" / "inventory.json")]) == 0, name
    return {"trip": trip, "scene": scene, "motions": motions}


def fake_run(folder: Path, lab: dict, motion: str, export: Path) -> Path:
    """A run folder of ours with the given trajectory whose physics IS the export's own points (mm, Z up)."""
    from asrp_core import ziva_compare

    shutil.copytree(lab["scene"], folder)
    shutil.copy(lab["motions"][motion], folder / "trajectory.json")
    frames = trajectory.read(folder / "trajectory.json").frames
    z = ziva_compare.read_ziva(export, 0.962, frames)
    (folder / "run_report.json").write_text(json.dumps({"run_id": folder.name, "status": "complete", "frames": frames}),
                                            encoding="utf-8")
    header = {"format": "asrp-display/2", "units": "mm", "fps": 30.0, "frames": frames, "vertex_count": VERTICES,
              "mesh": "meshes/lips.obj", "note": "Ziva's points, for a T-42 test"}
    run.save_array(folder / "physics" / "display.json", header, z.side.physics, "display.npy")
    return folder


def test_the_lab_aa_run_against_zivas_aa_export_is_compared(tmp_path, lab, capsys):  # guard
    aa = export_of(lab["trip"], "neutral_to_AA_export_*")
    code, out = compare(capsys, fake_run(tmp_path / "run", lab, "AA", aa), aa, tmp_path / "out")
    assert code == 0 and "compare DONE" in out, out


@pytest.mark.parametrize("motion, pattern", [("AU12", "neutral_to_AA_export_*"), ("AA", "neutral_to_EH_export_*")])
def test_a_lab_run_against_zivas_export_of_another_motion_is_refused(tmp_path, lab, capsys, motion, pattern):
    export = export_of(lab["trip"], pattern)
    out_dir = tmp_path / "out"
    code, out = compare(capsys, fake_run(tmp_path / "run", lab, motion, export), export, out_dir)
    assert code == 1, f"our {motion} run was compared with {export.name}:\n{out}"
    assert "compare DONE" not in out and re.search("jaw", out, re.IGNORECASE), out
    assert not (out_dir / "compare_report.json").exists()
