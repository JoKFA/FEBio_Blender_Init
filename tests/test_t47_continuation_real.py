"""T-47 slice 2, heavy tier: continuing equals computing in one go, on the REAL FEBio 4.13 (synthetic scene).

A session chain still -> move -> omit (a gravity root that never moves, a child that moves the plate and turns the head
about its off-origin pivot, a child that names nothing and so holds everything) against ONE whole input with one Step
per segment, built by the test (t47_session.whole_input) only from the files the session sealed: the root state's
model.feb and each child state's model.feb. Real FEBio runs that input once, single-threaded, in its own folder.

Judged: the positions of every node the ordinary lineage writes, at every absolute frame, within 1e-5 mm (R-15,
spike.md); the accepted step times of the chain and of the one-go run, as FEBio logs them; the published tissue
physics layer against the one-go node positions at the display vertices (found by coordinates), frame 0 included.

The scene hangs from its top face (t47_session.HOLDS["hanging"]) because the boxed cube cannot pass the gravity check
(c) on real FEBio (it sags about 40 times less than the bar estimate; measured on this machine), and a gravity root
must pass c (3.1).

Slice 3 (G-15) adds the comparison lineage at the end: `session create --comparison`, the same chain, against one go
asking for the same output: velocity within 1e-4 mm/s and stress within 1e-6 MPa as well as position, and the ordinary
lineage against the comparison lineage on the nodes both write (A-8 d). This replaces slice 2's BLOCKED skip: 2.9 now
names `--comparison`.
"""

import json

import c02_support as c
import numpy as np
import pytest
import t47_session as ts

ROOT_END, MOVE_END, OMIT_END = 6, 14, 20
PLATE_M = ts.mat(ts.translation(0.5, -0.4, 0.3)) @ ts.mat(ts.turn_z(0.2, ts.PLATE_PIVOT))
HEAD_M = 0.1


def _screw(target, n):
    return [[float(x) for x in (ts.se3_power(target, i / n)).ravel()] for i in range(n + 1)]


ROOT = ts.segment(0, ROOT_END, initialization={"kind": "gravity", "settle_until_frame": ROOT_END})
MOVE = ts.segment(ROOT_END, MOVE_END, drivers={"plate_drive": _screw(PLATE_M, MOVE_END - ROOT_END),
                                               "head": ts.turn_ramp(0.0, HEAD_M, MOVE_END - ROOT_END, ts.HEAD_PIVOT)},
                  landmarks={"lm_a": ts.lm_rows([0, 0, 0], [0, 0.3, 0], MOVE_END - ROOT_END)})
OMIT = ts.segment(MOVE_END, OMIT_END)
CHAIN = (("root", ROOT), ("move", MOVE), ("omit", OMIT))


def need_febio():
    if ts.febio_exe() is None:
        print("NOT VERIFIED: the real FEBio 4.13 (febio4.exe)")
        pytest.skip("NOT VERIFIED: the real FEBio 4.13 (febio4.exe)")


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    need_febio()
    tmp = tmp_path_factory.mktemp("t47real")
    v1 = ts.make_v1(tmp / "v1", holds="hanging")
    store = tmp / "store"
    revision = ts.migrate(v1["folder"], store)
    session = tmp / "session"
    c.ok(ts.create(revision, store, session, {}, profile=ts.write_profile(tmp), threads=1))
    states, parent = {}, "root"
    for name, doc in CHAIN:
        path = ts.write_segment(tmp / "segments", f"{name}.json", doc)
        proc = ts.advance(session, parent, path, {}, timeout=1800)
        assert proc.returncode == 0, (name, proc.stdout, proc.stderr)
        states[name] = ts.state_dir(session, json.loads(proc.stdout)["state_id"])
        parent = states[name].name
    texts = [(states[n] / "model.feb").read_text(encoding="iso-8859-1") for n, _ in CHAIN]
    root_input = ts.Input(texts[0])
    whole = tmp / "whole"
    whole.mkdir()
    (whole / "model.feb").write_text(ts.whole_input(texts[0], texts[1:], ts.output_all(root_input.node_ids())),
                                     encoding="iso-8859-1")
    proc = ts.run_febio(whole, ["-i", "model.feb", "-o", "model.log", "-p", "model.xplt"])
    assert proc.returncode == 0, proc.stdout[-800:]
    return {"v1": v1, "states": states, "whole": whole, "root_input": root_input, "revision": revision,
            "store": store}


def by_frame(path) -> dict[int, dict[int, np.ndarray]]:
    out = {}
    for t, rows in ts.records(path):
        f = round(t * ts.FPS)
        assert abs(t - f / ts.FPS) < 1e-8, t
        out[f] = {r[0]: np.array(r[1:]) for r in rows}
    return out


def test_continuing_equals_one_go_at_every_written_node_and_frame(run):
    chain = {}
    for name, _ in CHAIN:
        chain.update(by_frame(run["states"][name] / "positions.txt"))
    whole = by_frame(run["whole"] / "positions.txt")
    assert sorted(chain) == list(range(1, OMIT_END + 1)) and sorted(whole) == sorted(chain)
    worst, where = 0.0, None
    for f, nodes in chain.items():
        assert set(nodes) <= set(whole[f])
        for n, x in nodes.items():
            d = float(np.abs(x - whole[f][n]).max()) / ts.K
            if d > worst:
                worst, where = d, (f, n)
    moved = max(float(np.abs(whole[OMIT_END][n] - whole[1][n]).max()) for n in chain[1]) / ts.K
    print(f"continuation vs one go: worst {worst:.3e} mm at frame/node {where}; largest motion {moved:.3f} mm")
    assert moved > 0.1
    assert worst <= ts.LIMIT_POSITION_MM


def test_the_accepted_step_times_agree(run):
    chain = []
    for name, _ in CHAIN:
        chain += ts.converged_times(run["states"][name] / "model.log")
    whole = ts.converged_times(run["whole"] / "model.log")
    assert len(whole) >= OMIT_END * ts.SUBSTEPS
    assert chain == whole


def test_the_published_physics_layer_equals_one_go(run):
    tissue_id = ts.objects(run["revision"], run["store"])[ts.TISSUE]
    nodes = {}
    for n in run["root_input"].root.find("Mesh/Nodes"):
        nodes[tuple(round(float(x) / ts.K, 9) for x in n.text.split(","))] = int(n.get("id"))
    ids = [nodes[tuple(round(float(x), 9) for x in p)] for p in np.asarray(run["v1"]["display"])]
    whole = by_frame(run["whole"] / "positions.txt")
    for name, doc in CHAIN:
        d = run["states"][name]
        manifest = json.loads((d / "results.json").read_bytes())
        (s,) = [s for s in manifest["streams"] if s["object_id"] == tissue_id and s["layer"] == "physics"]
        arr = np.load(d / s["array"]["path"], allow_pickle=False)
        first = 0 if name == "root" else doc["start_frame"] + 1
        for row, f in enumerate(range(first, doc["end_frame"] + 1)):
            want = np.asarray(run["v1"]["display"]) if f == 0 else np.stack([whole[f][i] for i in ids]) / ts.K
            assert np.abs(arr[row] - want).max() <= ts.LIMIT_POSITION_MM, (name, f)


# --- the comparison lineage (slice 3, G-15; card acceptance 1, ADR-49 3, A-8 d) ------------------------------------------
#
# `session create --comparison` (2.9) makes the lineage that writes the positions and velocities of all nodes and the
# stress of all elements from its root (3.2). Judged against one go of the same sealed inputs asking for the same:
# position 1e-5 mm, velocity 1e-4 mm/s, stress 1e-6 MPa (card acceptance 1, ADR-49 section 3), at every absolute frame
# and every id; and (A-8 d) the ordinary lineage's positions against the comparison lineage's on the nodes both write.
# Units measured with a throwaway run (E:/audit/asrp_t47/spike_stress): positions and velocities are FEBio lengths
# (mm x K, so the difference is divided by K); stress is in MPa unchanged (E is written in MPa, strain has no length).
# "All elements" (3.2, ruling in 84a8051) are the deformable and spring elements without the rigid stubs, FEBio's
# numbering kept: on this fixture 384 tets and 60 springs numbered after the tets and stubs; the springs' stress is zero.
# The state files are positions.txt, velocities.txt and stresses.txt (3.2). One go asks for the same ids explicitly.

@pytest.fixture(scope="module")
def comparison(run, tmp_path_factory):
    tmp = tmp_path_factory.mktemp("t47real_cmp")
    session = tmp / "session"
    c.ok(ts.create(run["revision"], run["store"], session, {}, profile=ts.write_profile(tmp), threads=1,
                   more=("--comparison",)))
    states, parent = {}, "root"
    for name, doc in CHAIN:
        path = ts.write_segment(tmp / "segments", f"{name}.json", doc)
        proc = ts.advance(session, parent, path, {}, timeout=1800)
        assert proc.returncode == 0, (name, proc.stdout, proc.stderr)
        states[name] = ts.state_dir(session, json.loads(proc.stdout)["state_id"])
        parent = states[name].name
    texts = [(states[n] / "model.feb").read_text(encoding="iso-8859-1") for n, _ in CHAIN]
    root_input = ts.Input(texts[0])
    files = {"position": "positions.txt", "velocity": "velocities.txt", "stress": "stresses.txt"}
    whole = tmp / "whole"
    whole.mkdir()
    (whole / "model.feb").write_text(ts.whole_input(texts[0], texts[1:], ts.output_all(
        root_input.node_ids(), velocity=True, stress=ts.comparison_element_ids(root_input))), encoding="iso-8859-1")
    proc = ts.run_febio(whole, ["-i", "model.feb", "-o", "model.log", "-p", "model.xplt"])
    assert proc.returncode == 0, proc.stdout[-800:]
    return {"states": states, "whole": whole, "files": files, "root_input": root_input,
            "whole_files": {"position": "positions.txt", "velocity": "velocity.txt", "stress": "stress.txt"}}


def _worst(chain: dict, whole: dict, scale: float) -> tuple[float, tuple | None]:
    worst, where = 0.0, None
    for f, rows in chain.items():
        assert set(rows) == set(whole[f]), f"frame {f}: the lineage and one go write different ids"
        for i, x in rows.items():
            d = float(np.abs(x - whole[f][i]).max()) / scale
            if d > worst:
                worst, where = d, (f, i)
    return worst, where


@pytest.mark.parametrize("key, scale, limit, unit", [("position", ts.K, ts.LIMIT_POSITION_MM, "mm"),
                                                     ("velocity", ts.K, ts.LIMIT_VELOCITY_MM_S, "mm/s"),
                                                     ("stress", 1.0, ts.LIMIT_STRESS_MPA, "MPa")])
def test_the_comparison_lineage_equals_one_go_in_position_velocity_and_stress(comparison, key, scale, limit, unit):
    chain = {}
    for name, _ in CHAIN:
        chain.update(by_frame(comparison["states"][name] / comparison["files"][key]))
    whole = by_frame(comparison["whole"] / comparison["whole_files"][key])
    assert sorted(chain) == list(range(1, OMIT_END + 1)) and sorted(whole) == sorted(chain)
    doc = comparison["root_input"]
    ids = ts.comparison_element_ids(doc) if key == "stress" else doc.node_ids()
    assert sorted(whole[1]) == sorted(ids), "one go does not write every id: the reference is not 'all'"
    worst, where = _worst(chain, whole, scale)
    largest = max(float(np.abs(x).max()) for rows in whole.values() for x in rows.values()) / scale
    print(f"comparison lineage vs one go, {key}: worst {worst:.3e} {unit} at frame/id {where}; "
          f"largest |value| {largest:.3e} {unit}")
    assert largest > {"position": 1.0, "velocity": 0.1, "stress": 1e-4}[key]  # not a field of zeros
    assert worst <= limit


def test_the_comparison_lineage_accepts_the_same_step_times_as_one_go(comparison):
    chain = []
    for name, _ in CHAIN:
        chain += ts.converged_times(comparison["states"][name] / "model.log")
    assert chain == ts.converged_times(comparison["whole"] / "model.log")


def test_the_ordinary_and_the_comparison_lineage_agree_on_the_nodes_both_write(run, comparison):
    """A-8 d: asking for more output does not change the dynamics."""
    ordinary, other = {}, {}
    for name, _ in CHAIN:
        ordinary.update(by_frame(run["states"][name] / "positions.txt"))
        other.update(by_frame(comparison["states"][name] / comparison["files"]["position"]))
    assert sorted(ordinary) == sorted(other) == list(range(1, OMIT_END + 1))
    worst = 0.0
    for f, rows in ordinary.items():
        assert set(rows) < set(other[f]), "the comparison lineage does not write every node the ordinary one writes"
        worst = max([worst] + [float(np.abs(x - other[f][n]).max()) / ts.K for n, x in rows.items()])
    print(f"ordinary vs comparison lineage on shared nodes: worst {worst:.3e} mm")
    assert worst <= ts.LIMIT_POSITION_MM


def test_the_comparison_lineage_writes_spring_stress_rows_and_real_tissue_stress_in_every_segment(comparison):
    """3.2 (84a8051): the springs are in, numbered after the stubs, and the stubs are out; the tissue's stress is a
    real field, not zeros, in the root and in each continuation (a restart that lost the request would write none)."""
    doc = comparison["root_input"]
    mats = {m.get("name"): m.get("type") for m in doc.root.find("Material")}
    domains = {d.get("name"): d.get("mat") for d in doc.root.find("MeshDomains")}
    tets, stubs = [], []
    for el in doc.root.find("Mesh").iter("Elements"):
        (stubs if mats.get(domains.get(el.get("name"))) == "rigid body" else tets).extend(int(e.get("id")) for e in el)
    springs = sum(len(d) for d in doc.root.find("Mesh").iter("DiscreteSet"))
    top = max(tets + stubs)
    assert stubs and springs > 0, "the fixture has no rigid stub or no spring: this test judges nothing"
    for name, _ in CHAIN:
        frames = by_frame(comparison["states"][name] / "stresses.txt")
        assert frames, name
        for f, rows in frames.items():
            assert sorted(rows) == sorted(tets + list(range(top + 1, top + 1 + springs))), (name, f)
            assert not set(rows) & set(stubs), (name, f)
            assert all(len(rows[e]) == 6 for e in rows)
        last = frames[max(frames)]
        peak = max(float(np.abs(last[e]).max()) for e in tets)
        print(f"{name}: {len(tets)} tissue rows, largest |stress| {peak:.3e} MPa at frame {max(frames)}; "
              f"{springs} spring rows")
        # The still root carries only its own weight: rho*g*h ~ 1.06e-9 t/mm3 * 9810 mm/s2 * 6 mm ~ 6e-5 MPa, so
        # 1e-4 would refuse a correct root; moving segments stretch the springs to ~5e-3 MPa.
        floor = 1e-5 if name == CHAIN[0][0] else 1e-4
        assert peak > floor, f"{name}: the tissue stress is all zero"


# --- slice 4: return to neutral against a cold start on real FEBio (card acceptance 6) ---------------------------------


def test_a_session_root_equals_a_cold_start_on_real_febio_for_frames_0_to_14(tmp_path):
    """The synthetic scene, a gravity root of frames 0..14 (settle 3, then the plate and lm_a move), against
    `asrp run --candidate-build` of the same input and environment (tests/t47_session.trajectory_of_root), every
    stream both publish, frame by frame within 1e-9 mm."""
    need_febio()
    v1 = ts.make_v1(tmp_path / "v1", holds="hanging")
    store = tmp_path / "store"
    revision = ts.migrate(v1["folder"], store)
    profile = ts.write_profile(tmp_path)
    end, settle = 14, 3
    plate = [ts.EYE] * (settle + 1) + ts.ramp(ts.EYE, ts.translation(0.5, -0.25, 0.4), end - settle)[1:]
    lm_a = [[0.0, 0.0, 0.0]] * (settle + 1) + ts.lm_rows([0, 0, 0], [0.0, 0.0, 0.5], end - settle)[1:]
    doc = ts.segment(0, end, initialization={"kind": "gravity", "settle_until_frame": settle},
                     drivers={"plate_drive": plate}, landmarks={"lm_a": lm_a}, interpolation="linear")
    session = tmp_path / "s"
    c.ok(ts.create(revision, store, session, {}, profile=profile, threads=1))
    proc = ts.advance(session, "root", ts.write_segment(tmp_path, "root.json", doc), {}, timeout=1800)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    live = ts.state_dir(session, json.loads(proc.stdout)["state_id"]) / "results.json"
    cold = ts.cold_start(revision, store, profile, ts.trajectory_of_root(doc, ts.LM), tmp_path / "cold", {},
                         settings={"motion_between_frames": "linear"}, timeout=1800)
    worst, where = ts.worst_against_cold(live, cold, end + 1)
    print(f"real FEBio, session root vs cold start, frames 0..{end}: worst {worst:.3e} mm at {where}")
    assert worst <= 1e-9
