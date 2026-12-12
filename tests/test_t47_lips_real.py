"""T-47 slice 5, heavy tier: the session on the REAL lips (lips-ours, the fine mesh), real FEBio 4.13.

Card docs/tasks/T-47.md acceptance 1 and 3 on the lab asset. The chain takes its scene and segment from the frozen
v2 store. The sealed baseline supplies the historical reference inputs. Without the baselines or FEBio each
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
   runs to frame 37 must publish, carry a volume warning in its checks report, and report those numbers (E-25's
   stated values, three decimals). T-57 S4 (policy /2, DESIGN 11): the fine mesh carries no tip set, so a ratio above
   2.0 there is REPORTED as `volume_ratio_unmarked_mesh`, not failed (07 check (d)); the same state replayed under
   policy /1 still gives `volume_ratio_out_of_range` with the same numbers. Both expectations are written down here.
3. Acceptance 6, the real-lips leg: the chain's root (the sealed trajectory's frames 0..14 with its settle window)
   against `asrp run --candidate-build` of the same input, same scene, same environment; every stream both publish,
   frames 0..14, within 1e-9 mm. It reuses the chain's root state instead of solving that root again; the test refuses
   to run when the settle window does not end at frame 14, because then the two would not be the same input.
An inverted tet on the lips is not made here: real physics does not invert one on this motion (E-25: smallest
ratio 0.843), and the stand-in solver cannot run a lips root without calibrating checks b2 and c to it. The rule
is judged with known coordinates in the everyday tier (tests/test_t47_session.py,
test_an_inverted_element_is_refused and, since T-57 S4, test_a_volume_ratio_above_two_on_an_unmarked_mesh_publishes_with_the_unmarked_mesh_warning and test_a_volume_ratio_below_half_is_refused_at_check_d_and_publishes_nothing in tests/test_t47_transactions.py).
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
    store, segment, pair = br.frozen_case(CASE, root / CASE)
    return dict(inputs=inputs, segment=json.loads(segment.read_bytes()), store=store, pair=pair)


def rows_of(segment: dict, first: int, last: int) -> tuple[dict, dict]:
    """The frozen root segment's direct driver and landmark rows for frames first..last."""
    return tuple({k: v[first:last + 1] for k, v in segment[key].items()} for key in ("drivers", "landmarks"))


def settle_root(segment: dict) -> tuple[dict, int]:
    settle = segment["initialization"].get("settle_until_frame", 0)
    if settle < 1:
        not_verified("a lips trajectory with a settle window (the root is a gravity settle)")
    drivers, landmarks = rows_of(segment, 0, settle)
    doc = dict(segment, end_frame=settle, drivers=drivers, landmarks=landmarks)
    assert doc["initialization"] == {"kind": "gravity", "settle_until_frame": settle}
    return doc, settle


@pytest.fixture(scope="module")
def chain(lab, tmp_path_factory):
    tmp = tmp_path_factory.mktemp("t47lips")
    segment = lab["segment"]
    fps = segment["fps"]
    root, s = settle_root(segment)
    if segment["end_frame"] < max(s + MOVE, E25_FRAME):
        not_verified(f"a lips trajectory of at least {max(s + MOVE + 1, E25_FRAME + 1)} frames")
    drivers, landmarks = rows_of(segment, s, s + MOVE)
    a, b = s + STILL, s + STILL + MOVE
    timing = dict(fps=fps, interpolation=segment["interpolation"])
    docs = [("root", root), ("still", ts.segment(s, a, **timing)),
            ("move", ts.segment(a, b, drivers=drivers, landmarks=landmarks, **timing)),
            ("omit", ts.segment(b, b + OMIT, **timing))]
    store, revision = lab["store"], lab["pair"]["revision"]
    session = tmp / "session"
    c.ok(c.cli("session", "create", revision, "--store", store, "--profile", "legacy-v1", "--out", session,
               "--expect-store-id", lab["pair"]["store_id"], "--threads", "1", timeout=3600))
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
    drivers, landmarks = rows_of(lab["segment"], s, E25_FRAME)
    doc = ts.segment(s, E25_FRAME, fps=chain["fps"], drivers=drivers, landmarks=landmarks,
                     interpolation=lab["segment"]["interpolation"])
    root_id = chain["states"]["root"].name
    out = c.ok(ts.advance(chain["session"], root_id, ts.write_segment(chain["tmp"], "e25.json", doc), {},
                          timeout=7200))
    return out, ts.state_dir(chain["session"], out["state_id"])


def test_lips_e25_volume_ratio_out_of_band_publishes_with_the_unmarked_mesh_warning(lab, chain, e25):
    """Acceptance 3 with E-25's case: a child of the settled root running the sealed motion to frame 37. Policy /2: a
    report (`volume_ratio_unmarked_mesh`), not a failure, on the fine mesh that has no tip set (T-57 S4)."""
    out, d = e25
    assert out["warnings"] == ["volume_ratio_unmarked_mesh"], out
    assert (d / "results.json").is_file()
    report = json.loads((d / "checks.json").read_bytes())
    tissue = t.tissue_id(chain["revision"], chain["store"])
    n = report["objects"][tissue]["checks"]["d"]["measurement"]
    assert not [w for w in report["warnings"] if w["code"] == "volume_ratio_out_of_range"]
    (warning,) = [w for w in report["warnings"] if w["code"] == "volume_ratio_unmarked_mesh"]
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
    assert not [w for w in root["warnings"] if w["code"].startswith("volume_ratio")]


def replay_checks(state: Path, policy: str) -> dict:
    """The state's checks recomputed from positions.txt and the sealed build under `policy`: the steps of the deep audit
    (session_audit.verify) with the policy chosen here instead of the one the session pinned."""
    from asrp_core import build, session_audit, session_checks
    from asrp_core import session_results as sr

    session, meta, identity, attempt = session_audit._verified_context(state)
    snapshot = build.load(session / "build")
    effective, plan, tracks, _, _ = session_audit._replay(state, snapshot, meta, identity, attempt)
    measured = session_audit._solver_observations(state, snapshot, effective, plan, attempt)
    frames, bodies, columns, positions, nodes, layers = sr.project(snapshot, effective, tracks, plan, measured)
    return session_checks.evaluate(snapshot, effective, frames, columns, positions, nodes, bodies, layers, policy=policy)


def test_lips_e25_state_replayed_under_policy_one_is_unchanged_and_under_two_is_a_report(lab, chain, e25):
    """T-57 起步约束 (外审): the frame-37 case `3.987` is locked to /1 as a warning and is a report, not a failure, under
    /2. The same positions, the same sealed build, both policies: same count, same worst, only the code differs."""
    _, d = e25
    tissue = t.tissue_id(chain["revision"], chain["store"])
    stored = json.loads((d / "checks.json").read_bytes())
    two, one = replay_checks(d, "asrp-session-checks/2"), replay_checks(d, "asrp-session-checks/1")
    assert two == stored, "the /2 replay is what the program stored"
    (old,) = [w for w in one["warnings"] if w["code"] == "volume_ratio_out_of_range"]
    (new,) = [w for w in two["warnings"] if w["code"] == "volume_ratio_unmarked_mesh"]
    assert not [w for w in one["warnings"] if w["code"] == "volume_ratio_unmarked_mesh"]
    assert old["worst"]["frame"] == new["worst"]["frame"] == E25_FRAME
    assert abs(old["worst"]["ratio"] - E25_MAX) <= E25_ROUND and old["worst"]["ratio"] == new["worst"]["ratio"]
    assert old["count"] == new["count"] == one["objects"][tissue]["checks"]["d"]["measurement"]["out_of_bound_tets"] > 0
    assert one["objects"][tissue]["checks"]["d"]["measurement"] == two["objects"][tissue]["checks"]["d"]["measurement"]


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
    segment = lab["segment"]
    end = segment["end_frame"]
    if end != 46:
        not_verified(f"the neutral-to-AA trajectory of E-25 (47 frames, 0..46), found {end + 1}")
    _, child = e25
    drivers, landmarks = rows_of(segment, E25_FRAME, end)
    doc = ts.segment(E25_FRAME, end, fps=chain["fps"], drivers=drivers, landmarks=landmarks,
                     interpolation=segment["interpolation"])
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


