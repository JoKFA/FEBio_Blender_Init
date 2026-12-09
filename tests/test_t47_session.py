"""T-47 slice 2 judge tests: a session made from a scene revision and advanced, root and children (fast tier).

Written before the code by someone who does not write it. The solver is the synthetic stand-in tests/t47_standin.py
(it plays FEBio's restart and misbehaves on request); the scene is tests/t47_session.py's (a tissue called
`orbicularis`, three prescribed rigid bodies, one of them a blend, node ids from 1001, K = 0.5, two substeps).

Every expected value comes from the segment files written here and arithmetic on them (t47_session.effective,
curve_values, the stand-in's documented motion rules), from the scene the test declared, or from the docs
(docs/architecture/store-and-results-interface.md 2.9, 2.10, 3.1, 3.2; RULINGS R-4, R-15, A-6, A-10; GAP_RULINGS G-4,
G-6, G-7). None comes from the output of the code under test.

Left out here, because they belong to slice 3 or 4: the writer lock, reuse of an identical request (`reused: true`),
forks, kill safety, clear-archive, export-state, strict readers of a damaged parent cache, several bound surfaces.
"""

import json
import re
from collections import Counter

import c02_support as c
import numpy as np
import pytest
import t47_session as ts
import t47_standin as sti

ROOT_END, A_END, B_END = 8, 13, 16
SETTLE = 3
PLATE_A = ts.mat(ts.translation(0.6, -0.3, 0.45)) @ ts.mat(ts.turn_z(0.15, ts.PLATE_PIVOT))
PLATE_B = ts.mat(ts.translation(1.0, -0.5, 0.2)) @ ts.mat(ts.turn_z(0.25, ts.PLATE_PIVOT))
HEAD_A = 0.12  # rad about z through HEAD_PIVOT: the head ends the root turned, and the children never name it
LM_A_END = [0.0, 0.0, 0.5]
LM_C_REST = [0.1, 0.0, 0.0]  # a landmark that is not zero even at frame 0 (allowed: 3.1, root rules)


def rows(m) -> list[float]:
    return [float(x) for x in np.asarray(m).ravel()]


def screw_ramp(target: np.ndarray, n: int, start: np.ndarray | None = None) -> list[list[float]]:
    """n + 1 rigid rows from `start` (identity) to `target` along the screw between them (every row exactly rigid)."""
    a = np.eye(4) if start is None else start
    rel = np.linalg.inv(a) @ target
    return [rows(a @ ts.se3_power(rel, i / n)) for i in range(n + 1)]


def root_doc() -> dict:
    still = [ts.EYE] * (SETTLE + 1)
    moving = ROOT_END - SETTLE
    plate = still + screw_ramp(PLATE_A, moving)[1:]
    head = still + ts.turn_ramp(0.0, HEAD_A, moving, ts.HEAD_PIVOT)[1:]
    lm_a = [[0.0, 0.0, 0.0]] * (SETTLE + 1) + ts.lm_rows([0, 0, 0], LM_A_END, moving)[1:]
    return ts.segment(0, ROOT_END, initialization={"kind": "gravity", "settle_until_frame": SETTLE},
                      drivers={"plate_drive": plate, "head": head},
                      landmarks={"lm_a": lm_a, "lm_c": [LM_C_REST] * (ROOT_END + 1)})


def child_a_doc() -> dict:
    """Moves the plate on (row 0 = the parent's end), omits the head (held at a non-zero turn), returns lm_a to zero
    explicitly, starts lm_b from zero, omits lm_c (held at its non-zero value)."""
    n = A_END - ROOT_END
    lm_a = [LM_A_END, [0.0, 0.0, 0.2], [0.0, 0.0, 0.0], [0.0, 0.0, 0.0], [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]]
    return ts.segment(ROOT_END, A_END, drivers={"plate_drive": screw_ramp(PLATE_B, n, PLATE_A)},
                      landmarks={"lm_a": lm_a, "lm_b": ts.lm_rows([0, 0, 0], [0.2, 0.2, 0.0], n)})


def child_b_doc() -> dict:
    return ts.segment(A_END, B_END)


def probe_doc(tag: int) -> dict:
    """A child of the root like A, but with its own plate end, so it is never the same request as a published state
    (an identical request would be reused, slice 3, and never reach the solver)."""
    target = PLATE_B @ ts.mat(ts.translation(0.0, 0.0, 0.01 * tag))
    return ts.segment(ROOT_END, A_END, drivers={"plate_drive": screw_ramp(target, A_END - ROOT_END, PLATE_A)})


def root_variant(tag: int) -> dict:
    """The root with its own plate end, for the same reason."""
    doc = root_doc()
    target = PLATE_A @ ts.mat(ts.translation(0.01 * tag, 0.0, 0.0))
    still = [ts.EYE] * (SETTLE + 1)
    doc["drivers"] = {**doc["drivers"], "plate_drive": still + screw_ramp(target, ROOT_END - SETTLE)[1:]}
    return doc


CHAIN = [root_doc(), child_a_doc(), child_b_doc()]


# --- the world: one scene, one session, one chain root -> A -> B --------------------------------------------------------


class World:
    pass


def journal_env(w, name: str, **spec):
    folder = w.tmp / "journals" / name
    return ts.spec_env(w.env, w.tmp / "specs", {"journal": str(folder), "sag": w.sag, **spec}, name), folder


def calls(folder) -> list[dict]:
    if not folder.is_dir():
        return []
    return [json.loads((p / "call.json").read_text(encoding="utf-8")) for p in sorted(folder.iterdir())]


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    w = World()
    w.tmp = tmp_path_factory.mktemp("t47s2")
    w.v1 = ts.make_v1(w.tmp / "v1", holds="hanging")
    w.store = w.tmp / "store"
    w.revision = ts.migrate(w.v1["folder"], w.store)
    w.profile = ts.write_profile(w.tmp)
    w.env = ts.standin(w.tmp / "standin")
    w.sag_mm = ts.expected_sag_mm(w.v1)
    w.sag = w.sag_mm * ts.K  # febio length: the stand-in sags the free tissue by exactly what check (c) expects
    w.ids = ts.objects(w.revision, w.store)
    w.session = w.tmp / "session"
    w.create = ts.create(w.revision, w.store, w.session, w.env, profile=w.profile)
    w.created = c.ok(w.create)
    w.segments = {}
    w.states, w.out, w.journals, w.snapshots = {}, {}, {}, {}
    parent = "root"
    for name, doc in zip(("root", "a", "b"), CHAIN, strict=True):
        w.segments[name] = ts.write_segment(w.tmp / "segments", f"{name}.json", doc)
        env, folder = journal_env(w, name)
        proc = ts.advance(w.session, parent, w.segments[name], env)
        w.out[name] = proc
        assert proc.returncode == 0, (name, proc.stdout, proc.stderr)
        w.states[name] = json.loads(proc.stdout)["state_id"]
        w.journals[name] = folder
        w.snapshots[name] = ts.tree(ts.state_dir(w.session, w.states[name]))
        parent = w.states[name]
    w.effective = ts.effective(CHAIN)
    w.landmarks = ts.landmark_tracks(CHAIN)
    w.root_input = ts.Input(ts.state_dir(w.session, w.states["root"]) / "model.feb")
    return w


def sdir(w, name):
    return ts.state_dir(w.session, w.states[name])


def manifest(w, name) -> dict:
    return json.loads((sdir(w, name) / "results.json").read_bytes())


def stream_array(w, name, object_id, layer) -> np.ndarray:
    m = manifest(w, name)
    (s,) = [s for s in m["streams"] if s["object_id"] == object_id and s["layer"] == layer and s["available"]]
    arr = np.load(sdir(w, name) / s["array"]["path"], allow_pickle=False)
    assert arr.dtype == np.float64 and list(arr.shape) == s["shape"]
    return arr


FRAMES = {"root": list(range(0, ROOT_END + 1)), "a": list(range(ROOT_END + 1, A_END + 1)),
          "b": list(range(A_END + 1, B_END + 1))}
SPAN = {"root": (0, ROOT_END), "a": (ROOT_END, A_END), "b": (A_END, B_END)}


# --- create and advance: the command contract ---------------------------------------------------------------------------


def test_create_reports_the_session_it_made(world):
    out = world.created
    assert set(out) == {"build_id", "manifest", "revision", "session_id", "store_id", "warnings"}
    assert out["manifest"] == "session.json" and out["revision"] == world.revision
    assert c.is_uuid4(out["session_id"]) and isinstance(out["warnings"], list)
    session = json.loads((world.session / "session.json").read_bytes())
    assert session["format"] == "asrp-session/1" and session["session_id"] == out["session_id"]
    assert json.loads((world.session / "build" / "build.json").read_bytes())["build_id"] == out["build_id"]
    assert world.create.stderr == ""


@pytest.mark.parametrize("name", ["root", "a", "b"])
def test_advance_reports_the_state_and_is_silent_otherwise(world, name):
    proc = world.out[name]
    assert proc.stderr == ""
    out = json.loads(proc.stdout)  # stdout is exactly one JSON object: progress goes to work/active.json
    assert set(out) == {"parent_state_id", "results", "results_sha256", "reused", "session_id", "state_id", "warnings"}
    parent = {"root": None, "a": world.states["root"], "b": world.states["a"]}[name]
    assert out["parent_state_id"] == parent and out["reused"] is False
    assert out["session_id"] == world.created["session_id"]
    assert out["results"] == f"states/{out['state_id']}/results.json"
    assert out["results_sha256"] == ts.sha((world.session / out["results"]).read_bytes())
    assert out["warnings"] == []


@pytest.mark.parametrize("name", ["root", "a", "b"])
def test_state_id_is_the_digest_of_its_identity(world, name):
    """3.2: state_id = sha256(canonical({version, session_id, parent_state_id, build_id, input_sha256,
    settings_sha256, output_plan_sha256, policy})), recomputable from the state folder alone."""
    d = sdir(world, name)
    state = json.loads((d / "state.json").read_bytes())
    ident = state["identity"]
    assert set(ident) == {"version", "session_id", "parent_state_id", "build_id", "input_sha256", "settings_sha256",
                          "output_plan_sha256", "policy"}
    assert ident["version"] == 1 and ident["policy"] == "asrp-session-checks/1"
    assert ident["session_id"] == world.created["session_id"] and ident["build_id"] == world.created["build_id"]
    assert ident["parent_state_id"] == {"root": None, "a": world.states["root"], "b": world.states["a"]}[name]
    assert ident["input_sha256"] == ts.sha((d / "input.json").read_bytes())
    assert ident["output_plan_sha256"] == ts.sha((d / "output_plan.json").read_bytes())
    assert (d / "input.json").read_bytes() == c.canonical(json.loads((d / "input.json").read_bytes()))
    assert ts.sha(c.canonical(ident)) == world.states[name]


@pytest.mark.parametrize("name", ["root", "a", "b"])
def test_the_state_folder_holds_what_3_2_lists(world, name):
    d = sdir(world, name)
    for f in ("state.json", "input.json", "output_plan.json", "results.json", "checks.json", "attempt.json",
              "segment.json", "samples.json", "model.feb", "model.log", "positions.txt"):
        assert (d / f).is_file(), f
    assert (d / "segment.json").read_bytes() == world.segments[name].read_bytes()  # the raw file first accepted
    assert json.loads((d / "samples.json").read_bytes())["format"] == "asrp-segment-samples/1"
    m = manifest(world, name)
    assert m["subject"]["kind"] == "session_state" and m["subject"]["continuable"] is True
    assert m["subject"]["state_id"] == world.states[name] and m["subject"]["absent_reason"] is None
    assert m["subject"]["id"] == f"session-state.{world.states[name]}"
    listed = {e["path"]: e for e in m["evidence"]}
    for f in ("segment.json", "samples.json", "checks.json", "attempt.json", "state.json"):
        assert listed[f]["sha256"] == ts.sha((d / f).read_bytes()), f
    assert not list(d.rglob("*.pc2"))
    cache = json.loads((d / "state.json").read_bytes())["cache"]
    for key, path in (("archive", "cache/state.dmp"), ("plot", "cache/state.xplt")):
        assert cache[key]["path"] == path
        data = (d / path).read_bytes()
        assert cache[key]["bytes"] == len(data) and cache[key]["sha256"] == ts.sha(data)


@pytest.mark.parametrize("name", ["root", "a", "b"])
def test_results_inspect_accepts_the_state(world, name):
    out = json.loads(world.out[name].stdout)
    proc = c.cli("results", "inspect", world.session / out["results"], "--expect-sha256", out["results_sha256"])
    assert c.ok(proc)["subject"]["state_id"] == world.states[name]


# --- outcome 1: what reaches the solver -------------------------------------------------------------------------------


def body_of(domain: str) -> str:
    assert domain.startswith("rb_"), domain
    return domain[3:]


@pytest.mark.parametrize("name", ["root", "a", "b"])
def test_rigid_curves_sent_to_the_solver_equal_the_hand_table(world, name):
    """Every rigid dof of every solver body, at every absolute frame of the segment, equals the table computed by hand
    from the segment files: identity where a root leaves a channel out, the parent's end where a child leaves it out
    (the head, held turned), the derived corner from the effective head and plate (its reference, the head, moved in
    the root and is omitted after), displacements of the body's centre in FEBio length (x K = 0.5), rotations as
    rotation vectors. Between frames the curve is linear (`interpolation` linear, 3.1)."""
    doc = ts.Input(sdir(world, name) / "model.feb")
    bcs = world.root_input.rigid_bcs()
    centres = world.root_input.rigid_centres()
    assert {body_of(rb) for rb, _ in bcs} == {"skull", "plate", "corner"}
    start, end = SPAN[name]
    checked = 0
    for (rb, dof), lc in bcs.items():
        body = body_of(rb)
        assert lc in doc.curves, (name, rb, dof, "a curve the restart must redefine is missing")
        centre_mm = np.array(centres[rb]) / ts.K
        for f in range(start, end + 1):
            want = ts.curve_values(world.effective[ts.BODY_CHANNEL[body]][f], centre_mm)[dof]
            got = ts.evaluate(doc.curves[lc], ts.frame_time(f))
            assert abs(got - want) <= 1e-9, (name, body, dof, f, got, want)
            if f < end:
                nxt = ts.curve_values(world.effective[ts.BODY_CHANNEL[body]][f + 1], centre_mm)[dof]
                mid = ts.evaluate(doc.curves[lc], (f + 0.5) / ts.FPS)
                assert abs(mid - (want + nxt) / 2) <= 1e-9, (name, body, dof, f + 0.5)
            checked += 1
    assert checked == 18 * (end - start + 1)


def test_the_hand_table_is_not_trivial(world):
    """The table the curves are judged against really has the four features the brief asks for."""
    e = world.effective
    assert np.abs(e["head"][A_END] - ts.mat(ts.turn_z(HEAD_A, ts.HEAD_PIVOT))).max() < 1e-15  # held, not zero
    assert abs(ts.curve_values(e["head"][B_END], ts.HEAD_PIVOT)["Rw"] - HEAD_A) < 1e-12
    assert np.abs(ts.mat(ts.turn_z(HEAD_A, ts.HEAD_PIVOT))[:3, 3]).max() > 0.3  # off-origin pivot: a real translation
    blend_if_reference_dropped = ts.corner_of(np.eye(4), e["plate_drive"][A_END])
    assert np.abs(e["corner_drive"][A_END] - blend_if_reference_dropped).max() > 1e-3
    centres = world.root_input.rigid_centres()
    for body, pivot in ts.PIVOT.items():
        assert centres[f"rb_{body}"] == pytest.approx([p * ts.K for p in pivot], abs=1e-12)


@pytest.mark.parametrize("name", ["root", "a", "b"])
def test_control_and_must_points_sent_to_the_solver(world, name):
    """One Control, with the session's locked settings (slice 1) and this segment's step count; the must-point
    curve (STEP, value dt) has one point at every absolute frame time after the start up to the end, and none
    beyond; the time stepper's dtmax uses it."""
    doc = ts.Input(sdir(world, name) / "model.feb")
    start, end = SPAN[name]
    v = doc.control_values()
    assert v["analysis"] == "DYNAMIC" and v["rhoi"] == ts.RHOI and v["qn_method"] == "BFGS"
    assert v["max_retries"] == 8 and v["opt_iter"] == 10
    assert v["step_size"] == pytest.approx(ts.DT, rel=1e-15)
    assert v["time_steps"] == (end - start) * ts.SUBSTEPS
    assert v["dtmin"] == pytest.approx(ts.DT / 256, rel=1e-15)
    assert v["dtmax"] == pytest.approx(ts.DT, rel=1e-15) and v["dtmax_lc"] is not None
    must = doc.curves[v["dtmax_lc"]]
    assert doc.interpolation[v["dtmax_lc"]].upper() == "STEP"
    after = [t for t, _ in must if t > ts.frame_time(start) + 1e-12]
    assert after == pytest.approx([ts.frame_time(f) for f in range(start + 1, end + 1)], abs=1e-12)
    assert all(val == pytest.approx(ts.DT, rel=1e-15) for _, val in must)


def test_the_root_is_a_febio_spec_and_children_are_restarts_without_output(world):
    assert world.root_input.kind == "febio_spec"
    for name in ("a", "b"):
        doc = ts.Input(sdir(world, name) / "model.feb")
        assert doc.kind == "febio_restart" and doc.archive
        assert doc.root.find("Output") is None  # FEBio refuses <Output> in a restart: the plan is the root's
        assert len(doc.root.findall("Step/step")) == 1


@pytest.mark.parametrize("name", ["root", "a", "b"])
def test_what_is_sealed_is_what_the_solver_got(world, name):
    (call,) = calls(world.journals[name])
    sent = (sorted(world.journals[name].iterdir())[0] / f"input_{_input_name(call)}").read_bytes()
    assert sent == (sdir(world, name) / "model.feb").read_bytes()
    assert call["env_threads"] == "1"  # --threads 1 reaches the solver
    assert "-noappend" not in call["argv"]  # it crashes FEBio on the lips (spike.md)


def _input_name(call) -> str:
    argv = call["argv"]
    flag = "-r" if "-r" in argv else "-i"
    from pathlib import PurePath

    return PurePath(argv[argv.index(flag) + 1]).name


def test_the_root_writes_its_archive_at_the_end_and_children_continue_in_a_fresh_folder(world):
    (root_call,) = calls(world.journals["root"])
    assert "-i" in root_call["argv"] and "-dump=2" in root_call["argv"]
    seen_cwds = {root_call["cwd"]}
    for name, parent in (("a", "root"), ("b", "a")):
        (call,) = calls(world.journals[name])
        argv = call["argv"]
        assert "-r" in argv and "-dump=2" in argv
        assert call["cwd"] not in seen_cwds  # a fresh folder for every child
        seen_cwds.add(call["cwd"])
        parent_cache = sdir(world, parent) / "cache"
        files = call["files"]
        spec_files = [f for f in files if f.startswith("spec") or f.endswith(".json") and "spec" in f]
        files = {k: v for k, v in files.items() if k not in spec_files}
        assert len(files) == 3, files  # only: the parent's archive, the restart input, the root's small plot file
        assert ts.sha((parent_cache / "state.dmp").read_bytes()) in files.values()
        assert ts.sha((parent_cache / "state.xplt").read_bytes()) in files.values()
        restart = ts.Input(sdir(world, name) / "model.feb")
        assert files.get(restart.archive) == ts.sha((parent_cache / "state.dmp").read_bytes())


def test_each_state_keeps_the_archive_its_own_run_wrote_at_its_end(world):
    for name, end in (("root", ROOT_END), ("a", A_END), ("b", B_END)):
        archive = sti.read_archive(sdir(world, name) / "cache" / "state.dmp")
        assert archive is not None and archive["time"] == pytest.approx(ts.frame_time(end), abs=1e-12)


# --- outcome 3: frames -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["root", "a", "b"])
def test_each_state_publishes_its_own_absolute_frames(world, name):
    m = manifest(world, name)
    frames = FRAMES[name]
    assert m["timeline"]["absolute_frames"] == frames
    assert m["timeline"]["seconds"] == [f / ts.FPS for f in frames]
    assert m["timeline"]["fps"] == ts.FPS
    for s in m["streams"]:
        if s["available"]:
            assert s["shape"][0] == len(frames), s


def test_parent_files_are_unchanged_byte_for_byte_after_children_run(world):
    for name in ("root", "a"):
        assert ts.tree(sdir(world, name)) == world.snapshots[name]


# --- the published layers against the hand table ---------------------------------------------------------------------


def _node_of_display(w) -> list[int]:
    """FEBio node id of each display vertex, found by coordinates in the root input (geometric mm x K)."""
    nodes = {}
    for n in w.root_input.root.find("Mesh/Nodes"):
        nodes[tuple(round(float(x) / ts.K, 9) for x in n.text.split(","))] = int(n.get("id"))
    tissue, _ = w.root_input.element_node_sets()
    out = []
    for p in np.asarray(w.v1["display"]):
        key = tuple(round(float(x), 9) for x in p)
        assert key in nodes and nodes[key] in tissue
        out.append(nodes[key])
    return out


def _rigid_set_nodes(w) -> set[int]:
    sets = {s.get("name"): {int(x) for x in s.text.split(",")} for s in w.root_input.root.iter("NodeSet")}
    out = set()
    for bc in w.root_input.root.find("Boundary"):
        if bc.get("type") == "rigid":
            out |= sets[bc.get("node_set")]
    return out


def expected_physics(w, f: int) -> np.ndarray:
    """The stand-in's rule: every tissue node follows the plate (the hard body); a node in no rigid set also sags by
    the stand-in's sag along gravity (-z) once the run has started (frame 0 is the rest pose)."""
    rest = np.asarray(w.v1["display"])
    m = w.effective["plate_drive"][f]
    moved = rest @ m[:3, :3].T + m[:3, 3]
    if f > 0:
        held = _rigid_set_nodes(w)
        free = np.array([n not in held for n in _node_of_display(w)])
        moved[free, 2] -= w.sag_mm
    return moved


@pytest.mark.parametrize("name", ["root", "a", "b"])
def test_tissue_physics_and_final_layers_follow_the_hand_table(world, name):
    phys = stream_array(world, name, world.ids[ts.TISSUE], "physics")
    final = stream_array(world, name, world.ids[ts.TISSUE], "final")
    for row, f in enumerate(FRAMES[name]):
        want = expected_physics(world, f)
        assert np.abs(phys[row] - want).max() <= 1e-9, (name, f, np.abs(phys[row] - want).max())
        t = np.stack([world.landmarks[lm][f] for lm in ts.LM])
        want_final = want + world.v1["W"] @ t
        assert np.abs(final[row] - want_final).max() <= 1e-9, (name, f)


@pytest.mark.parametrize("name", ["root", "a", "b"])
def test_bone_surfaces_follow_the_effective_tracks(world, name):
    for bone, channel in ts.BODY_CHANNEL.items():
        arr = stream_array(world, name, world.ids[bone], "physics")
        rest = np.array(ts.BONE_REST[bone])
        for row, f in enumerate(FRAMES[name]):
            m = world.effective[channel][f]
            assert np.abs(arr[row] - (rest @ m[:3, :3].T + m[:3, 3])).max() <= 1e-9, (name, bone, f)


def test_landmark_rules_are_visible_in_final(world):
    """Held (lm_c, omitted after the root, non-zero), explicit return to zero (lm_a), absent in the root (lm_b)."""
    assert world.landmarks["lm_c"][B_END].tolist() == LM_C_REST
    assert world.landmarks["lm_a"][ROOT_END].tolist() == LM_A_END and world.landmarks["lm_a"][A_END].tolist() == [0, 0, 0]
    assert world.landmarks["lm_b"][ROOT_END].tolist() == [0, 0, 0] and world.landmarks["lm_b"][B_END].tolist() == [0.2, 0.2, 0]


# --- outcome 5: which nodes an ordinary session writes ---------------------------------------------------------------


def _springs_against_the_fixture(w, tissue: set[int]) -> set[int]:
    """The emitted springs judged against the fixture's own connectivity (outside review, test-side item: a spring
    the writer drops must not vanish from both sides of the node-union check). Rules from generate.py's docstring
    (ADR-36): each attached display vertex uses one tet that contains it; `hard` joins that tet's nodes to the body;
    `spring` gives each of that tet's nodes three springs along world x, y, z to anchors delta away, and a node held
    hard keeps no spring. A grid vertex lies in many tets and which one holds it is the build's choice, sealed in its
    embedding (build/surfaces/<tissue>/nodes.npy, the four tet nodes of each display row); that choice is the only
    product fact used. Everything after it is the fixture's selected rows, its hold kinds and the rule above, so a
    spring lost anywhere after the embedding (numbering, writer, output plan) shows here. Returns the anchor nodes."""
    ids = {}
    for n in w.root_input.root.find("Mesh/Nodes"):
        ids[tuple(round(float(x) / ts.K, 9) for x in n.text.split(","))] = int(n.get("id"))
    assert {ids[tuple(round(float(x), 9) for x in p)] for p in np.asarray(w.v1["nodes"])} == tissue
    build = w.session / "build"
    record = json.loads((build / "build.json").read_bytes())
    (emb,) = [s["embedding"] for s in record["surfaces"] if s["embedding"]]
    mesh = np.load(build / "mesh" / "nodes.npy")
    held_by = np.load(build / emb["nodes"]["path"])  # display row -> its tet's four mesh node indices
    assert held_by.shape == (len(w.v1["display"]), 4)
    node_of_mesh = [ids[tuple(round(float(x), 9) for x in p)] for p in mesh]
    tet_of = [{node_of_mesh[int(i)] for i in row} for row in held_by]
    holds = ts.HOLDS[w.v1["holds"]]
    hard = set().union(*(tet_of[i] for name, (_, kind, _, _) in holds.items() if kind == "hard"
                         for i in w.v1["attached"][name]))
    assert _rigid_set_nodes(w) & tissue == hard, "the hard nodes are the union of the hard rows' tets"
    groups = {}
    for ds in w.root_input.root.iter("DiscreteSet"):
        name = ds.get("name")
        assert name.startswith("springs_"), name
        group = name[len("springs_"):].rsplit("_", 1)[0]
        groups.setdefault(group, []).extend(tuple(int(x) for x in d.text.split(",")) for d in ds.iter("delem"))
    springs = {name for name, (_, kind, _, _) in holds.items() if kind == "spring"}
    assert set(groups) == springs, (set(groups), springs)
    xyz = {}
    for n in w.root_input.root.find("Mesh/Nodes"):
        xyz[int(n.get("id"))] = np.array([float(x) for x in n.text.split(",")])
    offsets = []
    anchors = set()
    for group, pairs in groups.items():
        # every node of a row's tet has a spread weight (lambda + 1/4) / 2 >= 1/8 > 0, so every one gets springs
        want = set().union(*(tet_of[i] for i in w.v1["attached"][group])) - hard
        ends = Counter(a for a, _ in pairs)
        assert set(ends) == want, (group, sorted(want - set(ends)), sorted(set(ends) - want), "missing / extra")
        assert set(ends.values()) == {3}, (group, ends, "every spring node has exactly three springs")
        for a in ends:
            d = sorted((xyz[b] - xyz[a]).tolist() for e, b in pairs if e == a)
            lengths = [max(abs(c) for c in v) for v in d]
            for v in d:
                assert sum(abs(c) > 1e-12 for c in v) == 1 and min(v) >= 0, (group, a, d, "along +x, +y, +z")
            assert sorted(int(np.argmax(np.abs(v))) for v in d) == [0, 1, 2], (group, a, d)
            offsets += lengths
        anchors |= {b for _, b in pairs}
    assert offsets and max(offsets) - min(offsets) <= 1e-9, "one spring offset delta for every spring"
    total = sum(len(p) for p in groups.values())
    assert len(anchors) == total and not (anchors & tissue), "each spring has its own anchor node"
    return anchors


def test_an_ordinary_session_writes_positions_of_tissue_and_spring_anchors_only(world):
    tissue, stub = world.root_input.element_node_sets()
    anchors = world.root_input.spring_anchor_nodes()
    assert len(tissue) == 125 and min(tissue) == ts.START_ID  # the 5 x 5 x 5 cube, numbered from the profile's start
    assert stub and anchors and not (stub & (tissue | anchors))
    own = _springs_against_the_fixture(world, tissue)
    assert anchors == own
    want = tissue | own
    (nd,) = world.root_input.node_data()
    assert nd.get("data") == "x;y;z" and not world.root_input.element_data()
    assert {int(x) for x in nd.text.split(",")} == want
    for name in ("root", "a", "b"):
        recs = ts.records(sdir(world, name) / "positions.txt")
        assert len(recs) == len(FRAMES[name]) - (1 if name == "root" else 0)
        for _, rws in recs:
            assert {r[0] for r in rws} == want
        names = {p.name.lower() for p in sdir(world, name).rglob("*")}
        assert not any("velocity" in n or "stress" in n for n in names)


# --- outcome 2: segment input ----------------------------------------------------------------------------------------


def refuse(w, tmp_path, label, parent, doc, at, *, code="invalid", raw: bytes | None = None, file="seg.json"):
    path = ts.write_segment(tmp_path, file, raw if raw is not None else doc)
    before = ts.published_states(w.session)
    env, folder = journal_env(w, f"refuse_{label}_{tmp_path.name}")
    proc = ts.advance(w.session, parent, path, env)
    err = c.error(proc)
    assert err["code"] == code, (label, err)
    assert err["at"] == at, (label, err)
    assert ts.published_states(w.session) == before
    assert calls(folder) == [], f"{label}: the solver was started"
    return err


def ok_advance(w, tmp_path, label, parent, doc, **spec):
    path = ts.write_segment(tmp_path, f"{label}.json", doc)
    env, folder = journal_env(w, f"ok_{label}_{tmp_path.name}", **spec)
    proc = ts.advance(w.session, parent, path, env)
    assert proc.returncode == 0, (label, proc.stdout, proc.stderr)
    return json.loads(proc.stdout), folder


def parent_end(w, channel):
    return rows(w.effective[channel][ROOT_END])


ROOT_CASES = {
    "no_initialization": (lambda: {k: v for k, v in root_doc().items() if k != "initialization"}, "#/initialization"),
    "frame0_not_identity": (lambda: {**root_doc(), "drivers": {
        "plate_drive": [ts.translation(0.1, 0, 0)] + root_doc()["drivers"]["plate_drive"][1:]}},
        "#/drivers/plate_drive/0"),
    "moves_in_settle_window": (lambda: {**root_doc(), "drivers": {"plate_drive": [ts.EYE, ts.EYE, ts.translation(
        0, 0, 0.01)] + root_doc()["drivers"]["plate_drive"][3:]}}, "#/drivers/plate_drive/2"),
    "settle_beyond_end": (lambda: {**root_doc(), "initialization": {"kind": "gravity",
                                                                    "settle_until_frame": ROOT_END + 1}},
                          "#/initialization/settle_until_frame"),
    "unknown_init_key": (lambda: {**root_doc(), "initialization": {"kind": "gravity", "settle_until_frame": 2,
                                                                   "extra": 1}}, "#/initialization/extra"),
    "root_start_not_zero": (lambda: {**root_doc(), "start_frame": 1}, "#/start_frame"),
    "end_not_after_start": (lambda: {**root_doc(), "end_frame": 0}, "#/end_frame"),
    "fps_off": (lambda: {**root_doc(), "fps": ts.FPS + 1e-6}, "#/fps"),
    "fps_bool": (lambda: {**root_doc(), "fps": True}, "#/fps"),
    "unknown_top_key": (lambda: {**root_doc(), "step": {"substeps": 4}}, "#/step"),
    "bad_interpolation": (lambda: {**root_doc(), "interpolation": "cubic"}, "#/interpolation"),
    "drivers_missing": (lambda: {k: v for k, v in root_doc().items() if k != "drivers"}, "#/drivers"),
    "landmarks_not_object": (lambda: {**root_doc(), "landmarks": []}, "#/landmarks"),
    "row_count": (lambda: {**root_doc(), "drivers": {"plate_drive": root_doc()["drivers"]["plate_drive"][:-1]}},
                  "#/drivers/plate_drive"),
    "landmark_row_count": (lambda: {**root_doc(), "landmarks": {"lm_a": [[0, 0, 0]] * ROOT_END}}, "#/landmarks/lm_a"),
    "not_rigid_row": (lambda: {**root_doc(), "drivers": {"plate_drive": root_doc()["drivers"]["plate_drive"][:5] + [
        [2.0] + ts.EYE[1:]] + root_doc()["drivers"]["plate_drive"][6:]}}, "#/drivers/plate_drive/5"),
    "landmark_two_numbers": (lambda: {**root_doc(), "landmarks": {"lm_a": [[0, 0, 0]] * 4 + [[0, 0]] + [[0, 0, 0]] * 4}},
                             "#/landmarks/lm_a/4"),
    "derived_given": (lambda: {**root_doc(), "drivers": {**root_doc()["drivers"], "corner_drive": [ts.EYE] * (
        ROOT_END + 1)}}, "#/drivers/corner_drive"),
    "unknown_channel_moves": (lambda: {**root_doc(), "drivers": {**root_doc()["drivers"], "ghost": [ts.EYE] * 6 + [
        ts.translation(0, 0, 1e-3)] * (ROOT_END - 5)}}, "#/drivers/ghost/6"),
    "unknown_landmark_moves": (lambda: {**root_doc(), "landmarks": {**root_doc()["landmarks"], "lm_ghost": [
        [0, 0, 0]] * 7 + [[0, 1e-6, 0]] * (ROOT_END - 6)}}, "#/landmarks/lm_ghost/7"),
    "non_neutral_never_moves": (lambda: ts.segment(0, 4, initialization={"kind": "non_neutral"},
                                                   drivers={"plate_drive": [ts.EYE] * 5},
                                                   landmarks={"lm_a": ts.lm_rows([0, 0, 0], [0, 0, 1], 4)}),
                                "#/initialization"),
    "non_neutral_with_settle": (lambda: {**root_doc(), "initialization": {"kind": "non_neutral",
                                                                          "settle_until_frame": 2}},
                                "#/initialization/settle_until_frame"),
}


@pytest.mark.parametrize("label", sorted(ROOT_CASES))
def test_a_bad_root_segment_is_refused_where_3_1_says(world, tmp_path, label):
    make, pointer = ROOT_CASES[label]
    file = f"r_{label}.json"
    at = file + pointer
    if label == "non_neutral_never_moves":  # 3.1: "<segment>#/initialization or #/initialization/<key>"
        path = ts.write_segment(tmp_path, file, make())
        env, folder = journal_env(world, f"nn_{tmp_path.name}")
        err = c.error(ts.advance(world.session, "root", path, env))
        assert err["code"] == "invalid" and err["at"] in (at, at + "/kind"), err
        assert calls(folder) == []
        return
    refuse(world, tmp_path, label, "root", make(), at, file=file)


@pytest.mark.parametrize("label, raw", [
    ("not_json", b"{\"format\": \"asrp-segment/1\", "),
    ("duplicate_key", json.dumps(root_doc()).replace('"end_frame": 8', '"end_frame": 8, "end_frame": 8').encode()),
    ("nan", json.dumps(root_doc()).replace('"fps": 30', '"fps": NaN').encode()),
    ("not_utf8", json.dumps(root_doc()).encode().replace(b"asrp-segment/1", b"asrp-segment/1\xff", 1)),
])
def test_a_segment_that_is_not_strict_json_is_refused_at_the_file(world, tmp_path, label, raw):
    assert raw != json.dumps(root_doc()).encode()
    refuse(world, tmp_path, label, "root", None, f"bad_{label}.json", raw=raw, file=f"bad_{label}.json")


def test_an_unknown_format_is_unsupported(world, tmp_path):
    refuse(world, tmp_path, "format", "root", {**root_doc(), "format": "asrp-segment/2"}, "f.json#/format",
           code="unsupported_format", file="f.json")


def child_doc(**changes) -> dict:
    return {**child_a_doc(), **changes}


def test_a_child_seam_that_differs_from_the_parents_end_is_refused_with_actual_and_expected(world, tmp_path):
    plate = child_a_doc()["drivers"]["plate_drive"]
    bad_row = list(plate[0])
    bad_row[3] += 1e-6  # 1e-6 mm: far above 1e-9
    err = refuse(world, tmp_path, "seam", world.states["root"],
                 child_doc(drivers={"plate_drive": [bad_row] + plate[1:]}), "c.json#/drivers/plate_drive/0",
                 file="c.json")
    assert err["actual"] == pytest.approx(bad_row, abs=1e-15)
    assert err["expected"] == pytest.approx(parent_end(world, "plate_drive"), abs=1e-12)


def test_a_child_that_pulls_a_held_channel_back_to_zero_is_a_seam_mismatch(world, tmp_path):
    n = A_END - ROOT_END
    err = refuse(world, tmp_path, "zero", world.states["root"],
                 child_doc(drivers={**child_a_doc()["drivers"], "head": [ts.EYE] * (n + 1)}),
                 "z.json#/drivers/head/0", file="z.json")
    assert err["actual"] == pytest.approx(ts.EYE, abs=1e-15)
    assert err["expected"] == pytest.approx(rows(ts.mat(ts.turn_z(HEAD_A, ts.HEAD_PIVOT))), abs=1e-12)


def test_a_landmark_seam_mismatch_names_the_landmark_row_0(world, tmp_path):
    n = A_END - ROOT_END
    err = refuse(world, tmp_path, "lm", world.states["root"],
                 child_doc(landmarks={"lm_a": [[0.0, 0.0, 0.0]] * (n + 1)}), "l.json#/landmarks/lm_a/0", file="l.json")
    assert err["actual"] == [0.0, 0.0, 0.0] and err["expected"] == pytest.approx(LM_A_END, abs=1e-12)


CHILD_CASES = {
    "initialization_on_child": (lambda: child_doc(initialization={"kind": "non_neutral"}), "#/initialization"),
    "start_not_parent_end": (lambda: ts.segment(ROOT_END - 1, A_END), "#/start_frame"),
    "derived_given": (lambda: child_doc(drivers={**child_a_doc()["drivers"],
                                                 "corner_drive": [rows(ts.corner_of(
                                                     ts.mat(ts.turn_z(HEAD_A, ts.HEAD_PIVOT)), PLATE_A))] * 6}),
                      "#/drivers/corner_drive"),
    "row_count": (lambda: child_doc(drivers={"plate_drive": child_a_doc()["drivers"]["plate_drive"] + [
        rows(PLATE_B)]}), "#/drivers/plate_drive"),
    "unknown_channel_moves": (lambda: child_doc(drivers={**child_a_doc()["drivers"],
                                                         "ghost": [ts.EYE] * 3 + [ts.translation(1, 0, 0)] * 3}),
                              "#/drivers/ghost/3"),
    "unknown_top_key": (lambda: child_doc(note="hello"), "#/note"),
}


@pytest.mark.parametrize("label", sorted(CHILD_CASES))
def test_a_bad_child_segment_is_refused_where_3_1_says(world, tmp_path, label):
    make, pointer = CHILD_CASES[label]
    refuse(world, tmp_path, label, world.states["root"], make(), f"k_{label}.json" + pointer, file=f"k_{label}.json")


def test_legal_inputs_next_to_the_refusals(world, tmp_path):
    """An all-identity unknown channel and an all-zero unknown landmark are ignored and noted, not sent and not part
    of the state's identity; a seam row off by less than 1e-9 is accepted; a root shorter than 14 frames (here 9) is
    accepted (the chain's root); the explicit return to zero and the held channels are judged in the chain above."""
    n = A_END - ROOT_END
    plate = [list(r) for r in child_a_doc()["drivers"]["plate_drive"]]
    plate[0][3] += 4e-10
    doc = child_doc(drivers={"plate_drive": plate, "ghost": [ts.EYE] * (n + 1)},
                    landmarks={**child_a_doc()["landmarks"], "lm_ghost": [[0.0, 0.0, 0.0]] * (n + 1)})
    # a second session from the same revision, so this request is not the same state as the chain's A (reuse is
    # slice 3); its root is the chain's root
    other = world.tmp / "session2"  # slice 3: a session folder's full path must stay within 100 characters (2.9)
    c.ok(ts.create(world.revision, world.store, other, world.env, profile=world.profile))
    env, _ = journal_env(world, f"legal_root_{tmp_path.name}")
    root2 = c.ok(ts.advance(other, "root", world.segments["root"], env))
    path = ts.write_segment(tmp_path, "legal.json", doc)
    env, _ = journal_env(world, f"legal_{tmp_path.name}")
    proc = ts.advance(other, root2["state_id"], path, env)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    d = ts.state_dir(other, json.loads(proc.stdout)["state_id"])
    for f in ("input.json", "samples.json", "model.feb", "output_plan.json"):
        assert b"ghost" not in (d / f).read_bytes(), f
    # G-16 correction: exactly `attempt.json#/ignored_channels` (3.1 "未知通道"), {"drivers": [...], "landmarks": [...]}
    noted = json.loads((d / "attempt.json").read_bytes()).get("ignored_channels")
    assert noted == {"drivers": ["ghost"], "landmarks": ["lm_ghost"]}, noted
    # the seam row was replaced by the parent's sealed value: what is sent equals the chain's own state A
    assert ts.Input(d / "model.feb").curves == ts.Input(sdir(world, "a") / "model.feb").curves
    assert (d / "samples.json").read_bytes() == (sdir(world, "a") / "samples.json").read_bytes()


# --- outcome 4: raw-record gates -------------------------------------------------------------------------------------


N_A = A_END - ROOT_END  # records a child A writes
GATES = {
    "too_few": r"positions\.txt#/records/\d+/(time|rows)",
    "too_many": r"positions\.txt#/records/\d+/(time|rows)",
    "no_records": r"positions\.txt#/records/\d+/(time|rows)",
    "wrong_time": re.escape(f"positions.txt#/records/{N_A // 2}/time"),
    "wrong_end": re.escape(f"positions.txt#/records/{N_A - 1}/time"),
    "duplicate_time": re.escape("positions.txt#/records/2/time"),
    "coarse_time": r"positions\.txt#/records/[01]/time",  # "0.3" cannot tell frame 9 from frame 10
    "truncated_row": re.escape(f"positions.txt#/records/{N_A // 2}/rows"),
    "missing_id": re.escape(f"positions.txt#/records/{N_A // 2}/rows"),
    "foreign_id": re.escape(f"positions.txt#/records/{N_A // 2}/rows"),
    "nan": re.escape(f"positions.txt#/records/{N_A // 2}/rows"),
    "inf": re.escape(f"positions.txt#/records/{N_A // 2}/rows"),
}
FAILS = {"no_final_dump": "model.log", "dump_before_last": "model.log", "error_termination": None,
         "abnormal_exit": None, "short_log": None}


def test_the_gate_table_covers_every_misbehaviour_of_the_stand_in():
    assert set(GATES) | set(FAILS) == set(sti.DEFECTS)


@pytest.mark.parametrize("defect", sorted(GATES))
def test_a_normal_ending_fault_in_the_raw_records_is_refused_before_a_state_exists(world, tmp_path, defect):
    path = ts.write_segment(tmp_path, f"g_{defect}.json", probe_doc(1))
    before = ts.published_states(world.session)
    env, folder = journal_env(world, f"gate_{defect}", defect=defect, fail_on="restart")
    err = c.error(ts.advance(world.session, world.states["root"], path, env))
    assert len(calls(folder)) == 1  # the solver ran and ended "normally"; only the gate can catch it
    assert err["code"] == "invalid" and re.fullmatch(GATES[defect], err["at"] or ""), (defect, err)
    assert ts.published_states(world.session) == before


@pytest.mark.parametrize("defect", sorted(FAILS))
def test_a_run_that_did_not_end_right_is_solver_failed(world, tmp_path, defect):
    path = ts.write_segment(tmp_path, f"s_{defect}.json", probe_doc(1))
    before = ts.published_states(world.session)
    env, folder = journal_env(world, f"fail_{defect}", defect=defect, fail_on="restart")
    err = c.error(ts.advance(world.session, world.states["root"], path, env))
    assert err["code"] == "solver_failed", (defect, err)
    if FAILS[defect]:
        assert err["at"] == FAILS[defect], (defect, err)
    assert ts.published_states(world.session) == before


def test_a_root_with_too_few_records_is_refused_too(world, tmp_path):
    path = ts.write_segment(tmp_path, "rg.json", root_variant(1))
    env, _ = journal_env(world, "root_gate", defect="too_few")
    err = c.error(ts.advance(world.session, "root", path, env))
    assert err["code"] == "invalid" and re.fullmatch(GATES["too_few"], err["at"] or ""), err


# --- outcome 6: checks by identity, on a child whose first row is not frame 0 ----------------------------------------


def _top_hard_node(w) -> int:
    held = _rigid_set_nodes(w)
    tissue, _ = w.root_input.element_node_sets()
    coords = {int(n.get("id")): [float(x) / ts.K for x in n.text.split(",")] for n in w.root_input.root.find("Mesh/Nodes")}
    top = sorted(n for n in tissue & held if abs(coords[n][2] - 10.0) < 1e-9)
    assert top
    return top[len(top) // 2]


def _free_interior_node(w) -> int:
    held = _rigid_set_nodes(w)
    tissue, _ = w.root_input.element_node_sets()
    coords = {int(n.get("id")): [float(x) / ts.K for x in n.text.split(",")] for n in w.root_input.root.find("Mesh/Nodes")}
    want = [5.0, 5.0, 2.5]
    (node,) = [n for n in tissue - held if np.allclose(coords[n], want)]
    return node


def _tets(w):
    coords = {int(n.get("id")): np.array([float(x) / ts.K for x in n.text.split(",")])
              for n in w.root_input.root.find("Mesh/Nodes")}
    mats = {m.get("name"): m.get("type") for m in w.root_input.root.find("Material")}
    domains = {d.get("name"): d.get("mat") for d in w.root_input.root.find("MeshDomains")}
    tets = []
    for el in w.root_input.root.find("Mesh").iter("Elements"):
        if mats.get(domains.get(el.get("name"))) != "rigid body":
            tets += [[int(x) for x in e.text.split(",")] for e in el]
    return coords, tets


def _ratios(coords, tets, node, push):
    def vol(p):
        return np.dot(np.cross(p[1] - p[0], p[2] - p[0]), p[3] - p[0]) / 6

    out = []
    for t in tets:
        if node in t:
            rest = [coords[n] for n in t]
            moved = [coords[n] + (push if n == node else 0) for n in t]
            out.append(vol(moved) / vol(rest))
    return out


def push_spec(node: int, vec_mm, from_frame=ROOT_END + 2) -> dict:
    return {"from_time": ts.frame_time(from_frame), "nodes": {str(node): [v * ts.K for v in vec_mm]}}


def test_a_hard_attached_tissue_that_leaves_its_bone_is_refused(world, tmp_path):
    path = ts.write_segment(tmp_path, "b.json", probe_doc(1))
    env, _ = journal_env(world, "check_b", push=push_spec(_top_hard_node(world), [0.01, 0.0, 0.0]))
    err = c.error(ts.advance(world.session, world.states["root"], path, env))
    assert err["code"] == "invalid" and err["at"] == f"checks.json#/objects/{world.ids[ts.TISSUE]}/checks/b", err


def test_a_spring_anchor_that_leaves_its_body_is_refused(world, tmp_path):
    anchor = sorted(world.root_input.spring_anchor_nodes())[-1]
    path = ts.write_segment(tmp_path, "b2.json", probe_doc(1))
    env, _ = journal_env(world, "check_b2", push=push_spec(anchor, [0.0, 0.01, 0.0]))
    err = c.error(ts.advance(world.session, world.states["root"], path, env))
    assert err["code"] == "invalid" and err["at"] == f"checks.json#/objects/{world.ids[ts.TISSUE]}/checks/b2", err


def test_an_inverted_element_is_refused(world, tmp_path):
    node = _free_interior_node(world)
    coords, tets = _tets(world)
    push = np.array([0.0, 0.0, -6.0])
    assert min(_ratios(coords, tets, node, push)) < 0  # by my own arithmetic, some tet turns inside out
    path = ts.write_segment(tmp_path, "d.json", probe_doc(1))
    env, _ = journal_env(world, "check_d", push=push_spec(node, push.tolist()))
    err = c.error(ts.advance(world.session, world.states["root"], path, env))
    assert err["code"] == "invalid" and err["at"] == f"checks.json#/objects/{world.ids[ts.TISSUE]}/checks/d", err


def test_a_volume_ratio_outside_the_band_publishes_with_the_warning(world, tmp_path):
    node = _free_interior_node(world)
    coords, tets = _tets(world)
    chosen = None
    for size in np.arange(0.2, 2.5, 0.05):
        for axis in range(3):
            for sign in (1, -1):
                push = np.zeros(3)
                push[axis] = sign * size
                r = _ratios(coords, tets, node, push)
                if min(r) > 0.05 and (max(r) > 2.05 or min(r) < 0.48):
                    chosen = push
                    break
            if chosen is not None:
                break
        if chosen is not None:
            break
    assert chosen is not None
    out, _ = ok_advance(world, tmp_path, "vol", world.states["root"], probe_doc(9), push=push_spec(node, chosen.tolist()))
    assert "volume_ratio_out_of_range" in out["warnings"]
    d = ts.state_dir(world.session, out["state_id"])
    assert b"volume_ratio_out_of_range" in (d / "checks.json").read_bytes()


def test_a_gravity_root_whose_tissue_did_not_settle_is_refused_at_c(world, tmp_path):
    path = ts.write_segment(tmp_path, "c.json", root_variant(2))
    env = ts.spec_env(world.env, tmp_path, {"sag": world.sag / 100})  # 100 times less than check (c) expects
    err = c.error(ts.advance(world.session, "root", path, env))
    assert err["code"] == "invalid" and err["at"] == f"checks.json#/objects/{world.ids[ts.TISSUE]}/checks/c", err
