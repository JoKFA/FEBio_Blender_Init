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


def ziva_export(folder: Path, points_mm: np.ndarray, *, jaw_shift: float = 0.0) -> Path:
    """points_mm (frames, vertices, 3), mm, Z up -> the export folder: scene units (x, z, -y), float32, a seal over the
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
        mats.append({"|root|head": m.ravel().tolist()})
    (folder / "motion.json").write_text(json.dumps({"frame_ids": ids, "frames": mats}), encoding="utf-8", newline="\n")
    files = {n: {"bytes": (folder / n).stat().st_size, "sha256": sha((folder / n).read_bytes())}
             for n in (f"{STREAM}.points.f32", "motion.json")}
    (folder / "seal.json").write_text(json.dumps({"files": files}), encoding="utf-8", newline="\n")
    (folder / "session_report.json").write_text(json.dumps({
        "streams": [{"id": STREAM, "role": "physics", "vertices": verts, "topology": "abc", "frames": ids,
                     "rest_obj": f"{STREAM}.obj", "samples": f"{STREAM}.points.f32", "topology_varies": True}],
        "requested_frames": [0, frames - 1], "fps": 30.0, "linear_unit": "mm"}), encoding="utf-8", newline="\n")
    return folder


def shifted(arr, shifts=SHIFTS):
    out = arr.copy()
    for f, d in enumerate(shifts):
        out[f, :, 2] += d
    return out


def compare(w, s, surface, zdir, out, *more, obj=None, stream=True):
    args = ["compare", sup.results_path(s, "root"), zdir, "--object", obj or w.ids[ts.TISSUE], "--surface", surface,
            *(["--ziva-physics", STREAM] if stream else []), "--ziva-driver", "head", "--out", out, *more]
    return c.cli(*args)


def floats(folder: Path) -> list[float]:
    found = []

    def walk(x):
        if isinstance(x, dict):
            [walk(v) for v in x.values()]
        elif isinstance(x, list):
            [walk(v) for v in x]
        elif isinstance(x, float):
            found.append(x)

    for p in folder.rglob("*.json"):
        walk(json.loads(p.read_text(encoding="utf-8")))
    return found


@pytest.mark.parametrize("rest_error", [0.0, 5e-5])  # the gate is 1e-4 mm: below it must still be compared
def test_a_paired_surface_is_compared_and_the_report_holds_the_known_distances(w, ours, tmp_path, rest_error):
    s, arr, surface = ours
    z = shifted(arr)
    z[0, 0, 2] += rest_error
    out = tmp_path / "out"
    res = compare(w, s, surface, ziva_export(tmp_path / "ziva", z), out)
    assert res.returncode == 0, res.stdout + res.stderr
    assert any(out.iterdir())
    values = np.array(floats(out))
    # each frame's distance is its shift (uniform, so mean = max = shift); a run that compared the wrong frames,
    # the wrong layer or unconverted units finds none of them
    for d in SHIFTS[1:]:
        assert np.abs(values - d).min() < 1e-3, (d, sorted(set(np.round(values, 4)))[:20])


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
