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

Not judged here, BLOCKED: the comparison lineage (velocity within 1e-4 mm/s, stress within 1e-6 MPa, the ordinary
lineage against the comparison lineage on shared nodes). No document says how a caller asks a session for one (see the
test at the end).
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


def test_comparison_lineage_velocity_stress_and_shared_nodes():
    pytest.skip("BLOCKED: docs/architecture/store-and-results-interface.md 3.2 says a comparison lineage writes velocity "
                "and stress from its own root, but neither `session create` nor `session advance` (2.9) has a way to ask "
                "for one; the judge cannot be written until the interface names it")
