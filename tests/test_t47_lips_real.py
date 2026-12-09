"""T-47 slice 5, heavy tier: the session on the REAL lips (lips-ours, the fine mesh), real FEBio 4.13.

Card docs/tasks/T-47.md acceptance 1 and 3 on the lab asset. Everything is read where it lives (local_paths.baselines(),
as tests/test_t47_baseline_root.py does); nothing is copied into the repo. Without the sealed baseline or FEBio each
test prints `NOT VERIFIED: <what>` and skips; the main session runs them.

1. Acceptance 1: a session on lips-ours that settles under gravity (the sealed trajectory's own settle window as the
   root), then a still child, a moving child (the sealed trajectory's next rows) and a child that names nothing and so
   holds the channels the moving child left non-zero, against ONE multi-Step input built only from the files the
   session sealed (tests/t47_session.whole_input: the same start, step sequence and actual samples). Judged: the
   positions of every node the session writes, at every absolute frame, within 1e-5 mm, and the accepted step times.
   The judge is shown to fail on a known-bad variant: the same records one frame off.
2. Acceptance 3, E-25 (docs/explanations/E-25.md): on the fine lips (26,721 tets, attachment rule `ours`, the lab's
   neutral-to-AA motion, 1 thread) the worst tet's volume ratio is 1.00 at the end of the settle (frame 14) and 3.987
   at frame 37, the largest over the motion; nothing inverts (smallest ratio 0.843). A child of the settled root that
   runs to frame 37 must publish, carry `volume_ratio_out_of_range` as a warning in its checks report, and report
   those numbers (E-25's stated values, three decimals).
3. Acceptance 6, the real-lips leg: the chain's root (the sealed trajectory's frames 0..14 with its settle window)
   against `asrp run --candidate-build` of the same input, same scene, same environment; every stream both publish,
   frames 0..14, within 1e-9 mm. It reuses the chain's root state instead of solving that root again; the test refuses
   to run when the settle window does not end at frame 14, because then the two would not be the same input.
An inverted tet on the lips is not made here: real physics does not invert one on this motion (E-25: smallest
ratio 0.843), and the stand-in solver cannot run a lips root without calibrating checks b2 and c to it. The rule
is judged with known coordinates in the everyday tier (tests/test_t47_session.py,
test_an_inverted_element_is_refused and test_a_volume_ratio_outside_the_band_publishes_with_the_warning).
"""

import json
from pathlib import Path

import c02_support as c
import local_paths
import numpy as np
import pytest
import t46_scene as t
import t47_session as ts
import test_t47_baseline_root as br

from asrp_core import doctor
from asrp_core import scene as sc

CASE = "lips-ours"
STILL, MOVE, OMIT = 3, 4, 3  # frames per child: a few, so the run finishes in minutes
E25_FRAME, E25_MAX, E25_MIN = 37, 3.987, 0.843  # docs/explanations/E-25.md, "实测定位" and the 2026-12-01 entry
E25_ROUND = 0.0005  # E-25 states three decimals


def not_verified(what: str):
    print(f"NOT VERIFIED: {what}")
    pytest.skip(f"NOT VERIFIED: {what}; " + local_paths.HOW_TO_SET)


@pytest.fixture(scope="module")
def lab():
    root = local_paths.baselines()
    if root is None or not (root / CASE / "baseline.json").is_file():
        not_verified(f"the sealed baseline {CASE}")
    try:
        doctor.febio_exe()
    except FileNotFoundError:
        not_verified("FEBio 4.13 (febio4.exe)")
    inputs = root / CASE / "inputs"
    trajectory = json.loads((inputs / "trajectory.json").read_text(encoding="utf-8"))
    scene = sc.load(inputs / "scene.json")
    derived = {d.name for d in scene.drivers if d.blend is not None}
    return {"inputs": inputs, "trajectory": trajectory, "derived": derived}


def rows_of(trajectory: dict, derived: set[str], first: int, last: int) -> tuple[dict, dict]:
    """The direct driver rows and the landmark rows of absolute frames first..last of the sealed trajectory."""
    drivers = {k: v[first:last + 1] for k, v in trajectory["drivers"].items() if k not in derived}
    landmarks = {}
    if trajectory.get("landmarks"):
        per_frame = trajectory["landmarks"]["translations_mm"]
        landmarks = {name: [per_frame[f][i] for f in range(first, last + 1)]
                     for i, name in enumerate(trajectory["landmarks"]["names"])}
    return drivers, landmarks


def settle_root(trajectory: dict, derived: set[str]) -> tuple[dict, int]:
    settle = int(trajectory.get("settle_until_frame") or 0)
    if settle < 1:
        not_verified("a lips trajectory with a settle window (the root is a gravity settle)")
    cut = dict(trajectory, frames=settle + 1, drivers={k: v[:settle + 1] for k, v in trajectory["drivers"].items()})
    if trajectory.get("landmarks"):
        cut["landmarks"] = dict(trajectory["landmarks"],
                                translations_mm=trajectory["landmarks"]["translations_mm"][:settle + 1])
    doc = br.segment_from_trajectory(cut, derived)
    assert doc["initialization"] == {"kind": "gravity", "settle_until_frame": settle}
    return doc, settle


@pytest.fixture(scope="module")
def chain(lab, tmp_path_factory):
    tmp = tmp_path_factory.mktemp("t47lips")
    traj, derived = lab["trajectory"], lab["derived"]
    fps = traj["fps"]
    root, s = settle_root(traj, derived)
    if traj["frames"] < max(s + MOVE + 1, E25_FRAME + 1):
        not_verified(f"a lips trajectory of at least {max(s + MOVE + 1, E25_FRAME + 1)} frames")
    drivers, landmarks = rows_of(traj, derived, s, s + MOVE)
    a, b = s + STILL, s + STILL + MOVE
    docs = [("root", root), ("still", ts.segment(s, a, fps=fps)),
            ("move", ts.segment(a, b, fps=fps, drivers=drivers, landmarks=landmarks)),
            ("omit", ts.segment(b, b + OMIT, fps=fps))]
    store = tmp / "store"
    revision = c.imported(c.cli("scene", "migrate-v1", lab["inputs"], "--store", store, timeout=3600))["revision"]
    session = tmp / "session"
    c.ok(c.cli("session", "create", revision, "--store", store, "--profile", "legacy-v1", "--out", session,
               "--threads", "1", timeout=3600))
    states, parent = {}, "root"
    for name, doc in docs:
        out = c.ok(ts.advance(session, parent, ts.write_segment(tmp / "segments", f"{name}.json", doc), {},
                              timeout=7200))
        states[name] = ts.state_dir(session, out["state_id"])
        parent = out["state_id"]
    record = json.loads((session / "build" / "build.json").read_bytes())
    texts = [(states[n] / "model.feb").read_text(encoding="iso-8859-1") for n, _ in docs]
    whole = tmp / "whole"
    whole.mkdir()
    (whole / "model.feb").write_text(ts.whole_input(texts[0], texts[1:], ts.output_all(ts.Input(texts[0]).node_ids())),
                                     encoding="iso-8859-1")
    proc = ts.run_febio(whole, ["-i", "model.feb", "-o", "model.log", "-p", "model.xplt"], timeout=7200)
    assert proc.returncode == 0, proc.stdout[-800:]
    return {"tmp": tmp, "docs": docs, "states": states, "whole": whole, "fps": fps, "settle": s, "session": session,
            "store": store, "revision": revision, "k": record["physics_length_scale"], "drivers": drivers,
            "landmarks": landmarks, "end": b + OMIT}


def by_frame(path: Path, fps: float) -> dict[int, dict[int, np.ndarray]]:
    out = {}
    for time, rows in ts.records(path):
        f = round(time * fps)
        assert abs(time - f / fps) < 1e-8, time
        out[f] = {r[0]: np.array(r[1:]) for r in rows}
    return out


def worst(chain_frames: dict, whole: dict, k: float, shift: int = 0) -> tuple[float, tuple | None]:
    top, where = 0.0, None
    for f, nodes in chain_frames.items():
        other = whole[f - shift]
        assert set(nodes) <= set(other), f"frame {f}: one go does not write a node the session writes"
        for n, x in nodes.items():
            d = float(np.abs(x - other[n]).max()) / k
            if d > top:
                top, where = d, (f, n)
    return top, where


def test_lips_still_move_omit_chain_equals_one_go_at_every_written_node_and_frame(chain):
    """Acceptance 1 on the real lips (position 1e-5 mm, R-15). The omit child must hold a non-zero channel: some
    direct driver or landmark the moving child leaves away from neutral (identity, zero)."""
    end_drivers = {k: v[-1] for k, v in chain["drivers"].items()}
    end_landmarks = {k: v[-1] for k, v in chain["landmarks"].items()}
    held = [k for k, v in end_drivers.items() if np.abs(np.asarray(v) - ts.EYE).max() > 1e-9]
    held += [k for k, v in end_landmarks.items() if np.abs(np.asarray(v)).max() > 1e-9]
    moved = [k for k, v in chain["drivers"].items() if np.abs(np.asarray(v[-1]) - v[0]).max() > 1e-9]
    moved += [k for k, v in chain["landmarks"].items() if np.abs(np.asarray(v[-1]) - v[0]).max() > 1e-9]
    print(f"[{CASE}] settle {chain['settle']}, end {chain['end']}; moved {moved}; held non-zero by the omit child "
          f"{held}")
    assert moved and held, "the moving child moves nothing or leaves nothing non-zero: the chain judges less"
    session = {}
    for name, _ in chain["docs"]:
        session.update(by_frame(chain["states"][name] / "positions.txt", chain["fps"]))
    whole = by_frame(chain["whole"] / "positions.txt", chain["fps"])
    assert sorted(session) == list(range(1, chain["end"] + 1)) and sorted(whole) == sorted(session)
    top, where = worst(session, whole, chain["k"])
    a = chain["settle"] + STILL
    moving = {f: session[f] for f in range(a + 2, chain["end"] + 1)}
    off, _ = worst(moving, whole, chain["k"], shift=1)  # the known-bad variant: the same records one frame off
    print(f"[{CASE}] continuation vs one go: worst {top:.3e} mm at frame/node {where}; one frame off: {off:.3e} mm")
    assert off > ts.LIMIT_POSITION_MM, "the judge cannot tell a frame from its neighbour here"
    assert top <= ts.LIMIT_POSITION_MM


def test_lips_chain_accepts_the_same_step_times_as_one_go(chain):
    times = []
    for name, _ in chain["docs"]:
        times += ts.converged_times(chain["states"][name] / "model.log")
    whole = ts.converged_times(chain["whole"] / "model.log")
    assert len(whole) >= chain["end"]
    assert times == whole


@pytest.fixture(scope="module")
def e25(lab, chain):
    """E-25's case: a child of the settled root running the sealed motion to frame 37."""
    s = chain["settle"]
    drivers, landmarks = rows_of(lab["trajectory"], lab["derived"], s, E25_FRAME)
    doc = ts.segment(s, E25_FRAME, fps=chain["fps"], drivers=drivers, landmarks=landmarks)
    root_id = chain["states"]["root"].name
    out = c.ok(ts.advance(chain["session"], root_id, ts.write_segment(chain["tmp"], "e25.json", doc), {},
                          timeout=7200))
    return out, ts.state_dir(chain["session"], out["state_id"])


def test_lips_e25_volume_ratio_out_of_band_publishes_with_the_warning(lab, chain, e25):
    """Acceptance 3 with E-25's case: a child of the settled root running the sealed motion to frame 37."""
    out, d = e25
    assert "volume_ratio_out_of_range" in out["warnings"], out
    assert (d / "results.json").is_file()
    report = json.loads((d / "checks.json").read_bytes())
    tissue = t.tissue_id(chain["revision"], chain["store"])
    n = report["objects"][tissue]["checks"]["d"]["measurement"]
    (warning,) = [w for w in report["warnings"] if w["code"] == "volume_ratio_out_of_range"]
    print(f"[{CASE}] E-25 child: max ratio {n['max_volume_ratio']:.4f} at frame {n['max_volume_ratio_frame']}, "
          f"min {n['min_volume_ratio']:.4f}, {n['out_of_bound_tets']} tet-frames out of band, worst {warning['worst']}")
    assert n["tets"] == 26721 and n["inverted_tets"] == 0
    assert abs(n["max_volume_ratio"] - E25_MAX) <= E25_ROUND and n["max_volume_ratio_frame"] == E25_FRAME, n
    assert n["min_volume_ratio"] >= E25_MIN - E25_ROUND, n  # 0.843 is the whole motion's smallest
    assert warning["worst"]["frame"] == E25_FRAME and abs(warning["worst"]["ratio"] - E25_MAX) <= E25_ROUND
    assert warning["count"] == n["out_of_bound_tets"] > 0
    # the root it continues from (the settle) has no tet out of the band: E-25's seven are the only ones over the
    # whole motion, and the worst of them is at 1.00 at the end of the settle
    root = json.loads((chain["states"]["root"] / "checks.json").read_bytes())
    r = root["objects"][tissue]["checks"]["d"]["measurement"]
    assert r["out_of_bound_tets"] == 0 and r["inverted_tets"] == 0, r
    assert not [w for w in root["warnings"] if w["code"] == "volume_ratio_out_of_range"]


def tissue_tets(model_feb: Path) -> tuple[dict[int, np.ndarray], list[tuple[int, int, int, int]]]:
    """Rest node coordinates and the tet4 connectivity of the deformable domains, read from the root's solver input
    with an XML parser: the mesh FEBio solved, read without the product's checks code."""
    doc = ts.Input(model_feb)
    rest = {int(n.get("id")): np.array([float(x) for x in n.text.split(",")]) for n in doc.root.find("Mesh/Nodes")}
    mats = {m.get("name"): m.get("type") for m in doc.root.find("Material")}
    domains = {d.get("name"): d.get("mat") for d in doc.root.find("MeshDomains")}
    tets = []
    for block in doc.root.find("Mesh").iter("Elements"):
        if mats.get(domains.get(block.get("name"))) == "rigid body":
            continue
        assert block.get("type") == "tet4", block.get("type")
        tets += [tuple(int(x) for x in e.text.split(",")) for e in block]
    return rest, tets


def signed_volumes(xyz: dict[int, np.ndarray], tets: np.ndarray) -> np.ndarray:
    a, b, c_, d = (np.array([xyz[n] for n in tets[:, k]]) for k in range(4))
    return np.einsum("ij,ij->i", b - a, np.cross(c_ - a, d - a)) / 6.0


def test_lips_e25_out_of_band_counts_recounted_from_the_raw_positions(lab, chain, e25):
    """E-25's two counts, recounted here from FEBio's own files (outside review, test-side item): over the whole
    neutral-to-AA motion (frames 15..46 after the settle; the settle has none) 122 tet-frames lie outside the band
    [0.5, 2.0] of check (d), and they are 7 distinct tets (E-25 "数量与 122 的含义"). The motion is the E-25 child
    (to frame 37) and a grandchild that runs the sealed rows on to the motion's last frame. The recount uses only
    the root's model.feb (rest nodes, tets) and positions.txt; each state's report must agree with it."""
    traj = lab["trajectory"]
    end = traj["frames"] - 1
    if end != 46:
        not_verified(f"the neutral-to-AA trajectory of E-25 (47 frames, 0..46), found {traj['frames']}")
    _, child = e25
    drivers, landmarks = rows_of(traj, lab["derived"], E25_FRAME, end)
    doc = ts.segment(E25_FRAME, end, fps=chain["fps"], drivers=drivers, landmarks=landmarks)
    out = c.ok(ts.advance(chain["session"], child.name, ts.write_segment(chain["tmp"], "e25_end.json", doc), {},
                          timeout=7200))
    grandchild = ts.state_dir(chain["session"], out["state_id"])
    rest, tets = tissue_tets(chain["states"]["root"] / "model.feb")
    assert len(tets) == 26721
    tets = np.array(tets)
    v0 = signed_volumes(rest, tets)
    assert np.all(v0 > 0)
    tissue = t.tissue_id(chain["revision"], chain["store"])
    frames, unique, total = set(), set(), 0
    for state in (child, grandchild):
        mine = 0
        for f, nodes in by_frame(state / "positions.txt", chain["fps"]).items():
            frames.add(f)
            ratio = signed_volumes(nodes, tets) / v0
            bad = np.flatnonzero((ratio < 0.5) | (ratio > 2.0))
            mine += len(bad)
            unique.update(int(i) for i in bad)
        report = json.loads((state / "checks.json").read_bytes())["objects"][tissue]["checks"]["d"]["measurement"]
        print(f"[{CASE}] {state.name[:12]}: recount {mine} tet-frames out of band, report {report['out_of_bound_tets']}")
        assert report["out_of_bound_tets"] == mine
        total += mine
    print(f"[{CASE}] frames {min(frames)}..{max(frames)}: {total} tet-frames, {len(unique)} tets out of band")
    assert frames == set(range(chain["settle"] + 1, end + 1))
    assert total == 122 and len(unique) == 7


NEUTRAL_FRAMES = 15  # card acceptance 6: frames 0 to 14


def test_lips_ours_session_root_equals_a_cold_start_for_frames_0_to_14(lab, chain):
    """Card acceptance 6, the real-lips leg: the chain's root state against a cold start of the same root segment,
    every stream both publish, frames 0..14, within 1e-9 mm (tests/t47_session.worst_against_cold)."""
    if chain["settle"] != NEUTRAL_FRAMES - 1:
        not_verified("a lips trajectory whose settle window ends at frame 14 (acceptance 6 compares frames 0..14)")
    traj = lab["trajectory"]
    doc = chain["docs"][0][1]
    names = traj["landmarks"]["names"] if traj.get("landmarks") else []
    drivers = {k: v[:NEUTRAL_FRAMES] for k, v in traj["drivers"].items()}  # the derived channels as sealed
    cold = ts.cold_start(chain["revision"], chain["store"], "legacy-v1",
                         dict(ts.trajectory_of_root(doc, names), drivers=drivers), chain["tmp"] / "cold", {},
                         timeout=7200)
    worst_mm, where = ts.worst_against_cold(chain["states"]["root"] / "results.json", cold, NEUTRAL_FRAMES)
    print(f"[{CASE}] session root vs cold start, frames 0..{NEUTRAL_FRAMES - 1}: worst {worst_mm:.3e} mm at {where}")
    assert worst_mm <= br.TOL
