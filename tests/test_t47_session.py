"""T-47 everyday judge tests: one session chain root -> A -> B (tests/t47_session.py's scene and chain, stand-in solver)
and the contract it shows. Expected values come from the segment files and hand arithmetic on them
(store-and-results-interface.md 2.9, 3.1, 3.2; RULINGS R-4, R-15, A-6, A-10; G-4, G-6, G-7), never from the code.
Refusals, transactions and exports are in tests/test_t47_transactions.py (heavy).
"""

import json
from collections import Counter
from pathlib import PurePath

import c02_support as c
import numpy as np
import pytest
import t47_session as ts
import t47_standin as sti

# the chain's segments, read from here by tests/test_t47_harness.py
ROOT_END, A_END, CHAIN, root_doc, root_variant = ts.ROOT_END, ts.A_END, ts.CHAIN, ts.root_doc, ts.root_variant
child_a_doc, child_b_doc, probe_doc = ts.child_a_doc, ts.child_b_doc, ts.probe_doc
FRAMES = {"root": list(range(0, ts.ROOT_END + 1)), "a": list(range(ts.ROOT_END + 1, ts.A_END + 1)),
          "b": list(range(ts.A_END + 1, ts.B_END + 1))}
SPAN = {"root": (0, ts.ROOT_END), "a": (ts.ROOT_END, ts.A_END), "b": (ts.A_END, ts.B_END)}
PARENT = {"root": None, "a": "root", "b": "a"}


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    w = ts.shared_world(tmp_path_factory)
    w.create = ts.create(w.revision, w.store, w.tmp / "session", w.env, profile=w.profile)
    w.created = c.ok(w.create)
    w.s = ts.Session(w.tmp / "session", w.created)
    w.out, w.journals, w.snapshots = {}, {}, {}
    parent = "root"
    for name in ("root", "a", "b"):
        proc, w.journals[name] = ts.advance_in(w, w.s, parent, w.seg[name], name)
        assert proc.returncode == 0, (name, proc.stdout, proc.stderr)
        w.out[name] = proc
        w.s.states[name] = parent = json.loads(proc.stdout)["state_id"]
        w.snapshots[name] = ts.tree(ts.sd(w.s, name))
    w.effective = ts.effective(ts.CHAIN)
    w.landmarks = ts.landmark_tracks(ts.CHAIN)
    w.root_input = ts.Input(ts.sd(w.s, "root") / "model.feb")
    return w


def manifest(w, name) -> dict:
    return json.loads((ts.sd(w.s, name) / "results.json").read_bytes())


def stream_array(w, name, object_id, layer) -> np.ndarray:
    (s,) = [s for s in manifest(w, name)["streams"] if s["object_id"] == object_id and s["layer"] == layer
            and s["available"]]
    arr = np.load(ts.sd(w.s, name) / s["array"]["path"], allow_pickle=False)
    assert arr.dtype == np.float64 and list(arr.shape) == s["shape"]
    return arr


# --- create and advance: what they print, the state id, the state folder ---------------------------------------------


def test_create_reports_the_session_it_made(world):
    out = world.created
    assert set(out) == {"build_id", "manifest", "revision", "session_id", "store_id", "warnings"}
    assert out["manifest"] == "session.json" and out["revision"] == world.revision
    assert c.is_uuid4(out["session_id"]) and isinstance(out["warnings"], list)
    session = json.loads((world.s.path / "session.json").read_bytes())
    assert session["format"] == "asrp-session/1" and session["session_id"] == out["session_id"]
    assert json.loads((world.s.path / "build" / "build.json").read_bytes())["build_id"] == out["build_id"]
    assert world.create.stderr == ""


@pytest.mark.parametrize("name", ["root", "a", "b"])
def test_advance_prints_one_object_and_the_state_folder_recomputes_its_id(world, name):
    """2.9 stdout; 3.2: state_id = sha256(canonical(identity)), recomputable from the state folder alone; settings_sha256
    is the digest of attempt.json#/settings; state.json holds no digest of results.json (results.json names state.json)."""
    w, proc = world, world.out[name]
    assert proc.stderr == ""
    out = json.loads(proc.stdout)  # exactly one JSON object: progress goes to work/active.json
    assert set(out) == {"parent_state_id", "results", "results_sha256", "reused", "session_id", "state_id", "warnings"}
    parent = w.s.states.get(PARENT[name]) if PARENT[name] else None
    assert out["parent_state_id"] == parent and out["reused"] is False and out["warnings"] == []
    assert out["session_id"] == w.created["session_id"] and out["results"] == f"states/{out['state_id']}/results.json"
    assert out["results_sha256"] == ts.sha((w.s.path / out["results"]).read_bytes())
    d = ts.sd(w.s, name)
    ident = json.loads((d / "state.json").read_bytes())["identity"]
    assert set(ident) == {"version", "session_id", "parent_state_id", "build_id", "input_sha256", "settings_sha256",
                          "output_plan_sha256", "policy", "scene"}
    assert ident["version"] == 1 and ident["policy"] == "asrp-session-checks/2" and ident["parent_state_id"] == parent  # T-57 S4: a new session pins /2
    assert ident["session_id"] == w.created["session_id"] and ident["build_id"] == w.created["build_id"]
    assert ident["input_sha256"] == ts.sha((d / "input.json").read_bytes())
    assert (d / "input.json").read_bytes() == c.canonical(json.loads((d / "input.json").read_bytes()))
    assert ident["output_plan_sha256"] == ts.sha((d / "output_plan.json").read_bytes()) == json.loads(
        (ts.sd(w.s, "root") / "state.json").read_bytes())["identity"]["output_plan_sha256"]  # the lineage's plan
    kept = json.loads((d / "attempt.json").read_bytes())["settings"]
    assert kept == {"solver_settings": json.loads((w.s.path / "session.json").read_bytes())["solver_settings"],
                    "segment_settings": {"interpolation": "linear", "smooth_samples_per_substep": 4}}
    assert ident["settings_sha256"] == ts.sha(c.canonical(kept)) == ts.settings_sha256(w.s.path, "linear")
    assert out["results_sha256"].encode() not in (d / "state.json").read_bytes()
    assert ts.sha(c.canonical(ident)) == out["state_id"]
    inspected = c.cli("results", "inspect", w.s.path / out["results"], "--expect-sha256", out["results_sha256"])
    assert c.ok(inspected)["subject"]["state_id"] == out["state_id"]


@pytest.mark.parametrize("name", ["root", "a", "b"])
def test_the_state_folder_holds_what_3_2_lists_and_its_own_frames(world, name):
    d = ts.sd(world.s, name)
    for f in ("state.json", "input.json", "output_plan.json", "results.json", "checks.json", "attempt.json",
              "segment.json", "samples.json", "model.feb", "model.log", "positions.txt"):
        assert (d / f).is_file(), f
    assert (d / "segment.json").read_bytes() == world.seg[name].read_bytes()  # the raw file first accepted
    assert json.loads((d / "samples.json").read_bytes())["format"] == "asrp-segment-samples/1"
    m = manifest(world, name)
    state = world.s.states[name]
    assert m["subject"]["kind"] == "session_state" and m["subject"]["continuable"] is True
    assert m["subject"]["state_id"] == state and m["subject"]["absent_reason"] is None
    assert m["subject"]["id"] == f"session-state.{state}"
    listed = {e["path"]: e for e in m["evidence"]}
    for f in ("segment.json", "samples.json", "checks.json", "attempt.json", "state.json"):
        assert listed[f]["sha256"] == ts.sha((d / f).read_bytes()), f
    assert not list(d.rglob("*.pc2"))
    cache = json.loads((d / "state.json").read_bytes())["cache"]
    for key, path in (("archive", "cache/state.dmp"), ("plot", "cache/state.xplt")):
        data = (d / path).read_bytes()
        assert cache[key]["path"] == path and cache[key]["bytes"] == len(data) and cache[key]["sha256"] == ts.sha(data)
    assert sti.read_archive(d / "cache" / "state.dmp")["time"] == pytest.approx(ts.frame_time(SPAN[name][1]), abs=1e-12)
    assert m["timeline"]["absolute_frames"] == FRAMES[name] and m["timeline"]["fps"] == ts.FPS
    assert m["timeline"]["seconds"] == [f / ts.FPS for f in FRAMES[name]]
    assert all(s["shape"][0] == len(FRAMES[name]) for s in m["streams"] if s["available"])


def test_parent_files_are_unchanged_byte_for_byte_after_children_run(world):
    for name in ("root", "a"):
        assert ts.tree(ts.sd(world.s, name)) == world.snapshots[name]


# --- what reaches the solver ----------------------------------------------------------------------------------------


def body_of(domain: str) -> str:
    assert domain.startswith("rb_"), domain
    return domain[3:]


@pytest.mark.parametrize("name", ["root", "a", "b"])
def test_rigid_curves_sent_to_the_solver_equal_the_hand_table(world, name):
    """Every rigid dof of every solver body at every frame of the segment equals the hand table from the segment files
    (identity where a root omits a channel, the parent's end where a child does, the derived corner from the effective
    head and plate; displacements of the body centre x K, rotation vectors), linear between frames (3.1)."""
    e = world.effective  # the table has the features it is meant to judge:
    assert np.abs(e["head"][ts.A_END] - ts.mat(ts.turn_z(ts.HEAD_A, ts.HEAD_PIVOT))).max() < 1e-15  # held turned, not zero
    assert np.abs(ts.mat(ts.turn_z(ts.HEAD_A, ts.HEAD_PIVOT))[:3, 3]).max() > 0.3  # off-origin pivot: a real translation
    assert np.abs(e["corner_drive"][ts.A_END] - ts.corner_of(np.eye(4), e["plate_drive"][ts.A_END])).max() > 1e-3
    doc = ts.Input(ts.sd(world.s, name) / "model.feb")
    bcs = world.root_input.rigid_bcs()
    centres = world.root_input.rigid_centres()
    assert {body_of(rb) for rb, _ in bcs} == {"skull", "plate", "corner"}
    for body, pivot in ts.PIVOT.items():
        assert centres[f"rb_{body}"] == pytest.approx([p * ts.K for p in pivot], abs=1e-12)
    start, end = SPAN[name]
    checked = 0
    for (rb, dof), lc in bcs.items():
        body = body_of(rb)
        assert lc in doc.curves, (name, rb, dof, "a curve the restart must redefine is missing")
        centre_mm = np.array(centres[rb]) / ts.K
        for f in range(start, end + 1):
            want = ts.curve_values(e[ts.BODY_CHANNEL[body]][f], centre_mm)[dof]
            assert abs(ts.evaluate(doc.curves[lc], ts.frame_time(f)) - want) <= 1e-9, (name, body, dof, f)
            if f < end:
                nxt = ts.curve_values(e[ts.BODY_CHANNEL[body]][f + 1], centre_mm)[dof]
                mid = ts.evaluate(doc.curves[lc], (f + 0.5) / ts.FPS)
                assert abs(mid - (want + nxt) / 2) <= 1e-9, (name, body, dof, f + 0.5)
            checked += 1
    assert checked == 18 * (end - start + 1)


@pytest.mark.parametrize("name", ["root", "a", "b"])
def test_control_and_must_points_sent_to_the_solver(world, name):
    """One Control with the session's locked settings and this segment's step count; the must-point curve (STEP,
    value dt) has a point at every frame time after the start up to the end and none beyond; dtmax uses it."""
    doc = ts.Input(ts.sd(world.s, name) / "model.feb")
    start, end = SPAN[name]
    v = doc.control_values()
    assert v["analysis"] == "DYNAMIC" and v["rhoi"] == ts.RHOI and v["qn_method"] == "BFGS"
    assert v["max_retries"] == 8 and v["opt_iter"] == 10 and v["time_steps"] == (end - start) * ts.SUBSTEPS
    assert v["step_size"] == pytest.approx(ts.DT, rel=1e-15) and v["dtmin"] == pytest.approx(ts.DT / 256, rel=1e-15)
    assert v["dtmax"] == pytest.approx(ts.DT, rel=1e-15) and v["dtmax_lc"] is not None
    must = doc.curves[v["dtmax_lc"]]
    assert doc.interpolation[v["dtmax_lc"]].upper() == "STEP"
    after = [t for t, _ in must if t > ts.frame_time(start) + 1e-12]
    assert after == pytest.approx([ts.frame_time(f) for f in range(start + 1, end + 1)], abs=1e-12)
    assert all(val == pytest.approx(ts.DT, rel=1e-15) for _, val in must)


def test_the_root_runs_a_spec_and_each_child_restarts_from_its_parents_archive_in_a_fresh_folder(world):
    """The sealed model.feb is what the solver got (--threads 1, no -noappend: spike.md); the root is a febio_spec run
    with -i and -dump=2; a child is a restart without <Output> (the plan is the root's) run with -r in a fresh folder
    holding only the parent's archive, the restart input and the root's plot file."""
    assert world.root_input.kind == "febio_spec"
    seen = set()
    for name in ("root", "a", "b"):
        (call,) = ts.calls(world.journals[name])
        argv = call["argv"]
        flag = "-i" if name == "root" else "-r"
        assert flag in argv and "-dump=2" in argv and "-noappend" not in argv and call["env_threads"] == "1"
        sent = sorted(world.journals[name].iterdir())[0] / f"input_{PurePath(argv[argv.index(flag) + 1]).name}"
        assert sent.read_bytes() == (ts.sd(world.s, name) / "model.feb").read_bytes()
        assert call["cwd"] not in seen
        seen.add(call["cwd"])
        if name == "root":
            continue
        doc = ts.Input(ts.sd(world.s, name) / "model.feb")
        assert doc.kind == "febio_restart" and doc.archive and doc.root.find("Output") is None
        assert len(doc.root.findall("Step/step")) == 1
        cache = ts.sd(world.s, PARENT[name]) / "cache"
        files = {k: v for k, v in call["files"].items() if not (k.startswith("spec") or k.endswith(".json") and "spec" in k)}
        assert len(files) == 3, files
        assert files.get(doc.archive) == ts.sha((cache / "state.dmp").read_bytes())
        assert ts.sha((cache / "state.xplt").read_bytes()) in files.values()


# --- the published layers against the hand table ---------------------------------------------------------------------


@pytest.mark.parametrize("name", ["root", "a", "b"])
def test_tissue_and_bone_layers_follow_the_hand_table(world, name):
    """Tissue physics by the stand-in's rule, final = physics + W @ T, bones by their effective tracks (3.2)."""
    w = world
    lm = w.landmarks  # the landmark rules the final layer shows: held lm_c, explicit return of lm_a, lm_b from zero
    assert lm["lm_c"][ts.B_END].tolist() == ts.LM_C_REST and lm["lm_a"][ts.ROOT_END].tolist() == ts.LM_A_END
    assert lm["lm_a"][ts.A_END].tolist() == [0, 0, 0] and lm["lm_b"][ts.ROOT_END].tolist() == [0, 0, 0]
    assert lm["lm_b"][ts.B_END].tolist() == [0.2, 0.2, 0]
    phys = stream_array(w, name, w.ids[ts.TISSUE], "physics")
    final = stream_array(w, name, w.ids[ts.TISSUE], "final")
    for row, f in enumerate(FRAMES[name]):
        want = ts.expected_physics(w, f)
        assert np.abs(phys[row] - want).max() <= 1e-9, (name, f, np.abs(phys[row] - want).max())
        t = np.stack([lm[k][f] for k in ts.LM])
        assert np.abs(final[row] - (want + w.v1["W"] @ t)).max() <= 1e-9, (name, f)
    for bone, channel in ts.BODY_CHANNEL.items():
        arr = stream_array(w, name, w.ids[bone], "physics")
        rest = np.array(ts.BONE_REST[bone])
        for row, f in enumerate(FRAMES[name]):
            m = w.effective[channel][f]
            assert np.abs(arr[row] - (rest @ m[:3, :3].T + m[:3, 3])).max() <= 1e-9, (name, bone, f)


# --- which nodes an ordinary session writes --------------------------------------------------------------------------


def _springs_against_the_fixture(w, tissue: set[int]) -> set[int]:
    """The emitted springs judged against the fixture's own connectivity (outside review: a spring the writer drops must
    not vanish from both sides). ADR-36: each attached display vertex uses one tet that contains it (the build's choice,
    sealed in its embedding, the only product fact used); `hard` joins that tet's nodes to the body; `spring` gives each
    of its nodes not held hard three springs along +x, +y, +z to anchors delta away. Returns the anchor nodes."""
    ids = {}
    for n in w.root_input.root.find("Mesh/Nodes"):
        ids[tuple(round(float(x) / ts.K, 9) for x in n.text.split(","))] = int(n.get("id"))
    assert {ids[tuple(round(float(x), 9) for x in p)] for p in np.asarray(w.v1["nodes"])} == tissue
    build = w.s.path / "build"
    (emb,) = [s["embedding"] for s in json.loads((build / "build.json").read_bytes())["surfaces"] if s["embedding"]]
    mesh = np.load(build / "mesh" / "nodes.npy")
    held_by = np.load(build / emb["nodes"]["path"])  # display row -> its tet's four mesh node indices
    assert held_by.shape == (len(w.v1["display"]), 4)
    node_of_mesh = [ids[tuple(round(float(x), 9) for x in p)] for p in mesh]
    tet_of = [{node_of_mesh[int(i)] for i in row} for row in held_by]
    holds = ts.HOLDS[w.v1["holds"]]
    hard = set().union(*(tet_of[i] for name, (_, kind, _, _) in holds.items() if kind == "hard"
                         for i in w.v1["attached"][name]))
    assert ts.rigid_set_nodes(w.root_input) & tissue == hard, "the hard nodes are the union of the hard rows' tets"
    groups = {}
    for ds in w.root_input.root.iter("DiscreteSet"):
        name = ds.get("name")
        assert name.startswith("springs_"), name
        group = name[len("springs_"):].rsplit("_", 1)[0]
        groups.setdefault(group, []).extend(tuple(int(x) for x in d.text.split(",")) for d in ds.iter("delem"))
    assert set(groups) == {name for name, (_, kind, _, _) in holds.items() if kind == "spring"}, set(groups)
    xyz = {int(n.get("id")): np.array([float(x) for x in n.text.split(",")])
           for n in w.root_input.root.find("Mesh/Nodes")}
    offsets, anchors = [], set()
    for group, pairs in groups.items():
        # every node of a row's tet has a spread weight (lambda + 1/4) / 2 >= 1/8 > 0, so every one gets springs
        want = set().union(*(tet_of[i] for i in w.v1["attached"][group])) - hard
        ends = Counter(a for a, _ in pairs)
        assert set(ends) == want, (group, sorted(want - set(ends)), sorted(set(ends) - want), "missing / extra")
        assert set(ends.values()) == {3}, (group, ends, "every spring node has exactly three springs")
        for a in ends:
            d = sorted((xyz[b] - xyz[a]).tolist() for e, b in pairs if e == a)
            for v in d:
                assert sum(abs(c) > 1e-12 for c in v) == 1 and min(v) >= 0, (group, a, d, "along +x, +y, +z")
            assert sorted(int(np.argmax(np.abs(v))) for v in d) == [0, 1, 2], (group, a, d)
            offsets += [max(abs(c) for c in v) for v in d]
        anchors |= {b for _, b in pairs}
    assert offsets and max(offsets) - min(offsets) <= 1e-9, "one spring offset delta for every spring"
    assert len(anchors) == sum(len(p) for p in groups.values()) and not (anchors & tissue), "one anchor per spring"
    return anchors


def test_an_ordinary_session_writes_positions_of_tissue_and_spring_anchors_only(world):
    tissue, stub = world.root_input.element_node_sets()
    anchors = world.root_input.spring_anchor_nodes()
    assert len(tissue) == 125 and min(tissue) == ts.START_ID  # the 5 x 5 x 5 cube, numbered from the profile's start
    assert stub and anchors and not (stub & (tissue | anchors))
    own = _springs_against_the_fixture(world, tissue)
    assert anchors == own
    (nd,) = world.root_input.node_data()
    assert nd.get("data") == "x;y;z" and not world.root_input.element_data()
    assert {int(x) for x in nd.text.split(",")} == tissue | own
    for name in ("root", "a", "b"):
        recs = ts.records(ts.sd(world.s, name) / "positions.txt")
        assert len(recs) == len(FRAMES[name]) - (1 if name == "root" else 0)
        assert all({r[0] for r in rws} == tissue | own for _, rws in recs)
        assert not any("velocity" in p.name.lower() or "stress" in p.name.lower() for p in ts.sd(world.s, name).rglob("*"))
