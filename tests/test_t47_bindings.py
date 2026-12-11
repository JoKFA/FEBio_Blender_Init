"""T-47 heavy judge tests: several display bindings, eye-only and forehead-only segments, the layer rules
(scene-and-data.md 1 "显示绑定列表"; sessions-and-results.md "分层边界";
store-and-results-interface.md 3.1, 3.2 "层与基底"; G-5, G-19, G-20, G-21). Expected values are final = base + W @ T
from the weights and landmark rows this file writes, never from a command's output.

G-19: importers and migration write one binding (the solved tissue's, `base: "physics"`); several bindings enter only
through the manifest format, so this file writes the revision itself in the documented store layout (scene-and-data.md
2) from the migrated scene of tests/t47_session.py: the tissue's binding (lm_a, lm_b, lm_c, physics); `eye_l` and
`brow`, reference_only quads (eye_lid, eye_hold; brow_l, brow_r; base rest); `patch`, a reference_only triangle
(patch_pull, base physics, never solved: its final and physics are `object_not_solved`).
"""

import copy
import json
import re
import shutil
import uuid
from pathlib import Path

import c02_support as c
import numpy as np
import pytest
import t47_session as ts

from asrp_core import skinning
from asrp_core.scene_view import reference_sha256

ROOT_END, A_END = 8, 13
SETTLE = 3
TOL = 1e-9

EYE_V = [[30.0, 0.0, 5.0], [31.0, 0.0, 5.0], [31.0, 1.0, 5.0], [30.0, 1.0, 5.0]]
BROW_V = [[30.0, 5.0, 9.0], [32.0, 5.0, 9.0], [32.0, 6.0, 9.0], [30.0, 6.0, 9.0]]
PATCH_V = [[30.0, 10.0, 0.0], [31.0, 10.0, 0.0], [30.0, 11.0, 0.0]]
QUAD = [[0, 1, 2], [0, 2, 3]]
EYE_W = np.array([[1.0, 0.0], [0.5, 0.5], [0.0, 1.0], [0.25, 0.75]])
BROW_W = np.array([[1.0, 0.0], [0.7, 0.3], [0.3, 0.7], [0.0, 1.0]])
PATCH_W = np.ones((3, 1))
EYE_END = [0.4, -0.2, 0.6]
LM_A_END = [0.0, 0.0, 0.5]  # where the root leaves lm_a; every child here omits it, so it holds there
HOLD_END = A_END + 3
BROW_L_END, BROW_R_END = [0.0, 0.3, 0.5], [-0.2, 0.0, 0.25]


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    return ts.shared_world(tmp_path_factory)


def spec(w, name: str, **more) -> dict:
    w.counter += 1
    return ts.spec_env(w.env, w.tmp / "specs", {"sag": w.sag, **more}, f"{w.counter:03d}_{name}")


# --- writing a revision by hand (the documented store layout) ----------------------------------------------------------


def manifest_of(store: Path, revision: str) -> dict:
    return json.loads((store / "scenes" / revision / "scene.json").read_bytes())


def put_blob(store: Path, data: bytes, fmt: str) -> dict:
    digest = ts.sha(data)
    path = store / "blobs" / digest
    if not path.exists():
        path.write_bytes(data)
    return {"bytes": len(data), "format": fmt, "sha256": digest}


def write_revision(store: Path, manifest: dict) -> str:
    data = c.canonical(manifest)
    revision = ts.sha(data)
    folder = store / "scenes" / revision
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "scene.json").write_bytes(data)
    return revision


def add_reference_object(store: Path, m: dict, name: str, vertices, faces) -> tuple[str, str]:
    """A reference_only object with one surface (scene-and-data.md section 1: one main surface per object)."""
    oid, sid = str(uuid.uuid4()), str(uuid.uuid4())
    index = sum(o["role"] == "reference_only" for o in m["objects"])
    src = [{"name": name, "path": "scene.json", "pointer": f"/reference_only/{index}"}]
    mesh = put_blob(store, c.canonical({"faces": faces, "vertices_mm": vertices}), "asrp-rest-mesh/1")
    m["objects"].append({"display_name": name, "driver_id": None, "fields": {}, "handling": ["legacy_exact"],
                         "id": oid, "material_ids": [], "preferred_tet": None, "role": "reference_only",
                         "source": src, "surface_id": sid})
    m["surfaces"].append({"face_count": len(faces), "handling": ["legacy_exact"], "id": sid, "mesh": mesh,
                          "object_id": oid, "reference_sha256": reference_sha256(vertices, faces), "source": src,
                          "vertex_count": len(vertices)})
    m["source_to_id"][f"object/reference_only/{name}"] = oid
    m["source_to_id"][f"surface/reference_only/{name}"] = sid
    return oid, sid


def skin_entry(store: Path, template: dict, mesh: str, surface_id: str, channels: list[str], w: np.ndarray,
               base: str | None) -> dict:
    k = len(channels)
    skin = {"format": skinning.FORMAT, "units": "mm", "axes": "test", "convention": "column vectors, row by row",
            "mesh": mesh, "names": channels, "rest_world": [ts.EYE] * k, "bind_pre": [ts.EYE] * k, "geom": ts.EYE,
            "weights": [[[j, float(w[i, j])] for j in range(k) if w[i, j] != 0.0] for i in range(len(w))]}
    entry = copy.deepcopy(template)
    entry.update(surface_id=surface_id, blob=put_blob(store, json.dumps(skin).encode("utf-8"), skinning.FORMAT),
                 source=[{"path": "tests/test_t47_bindings.py", "pointer": None}])
    entry["rest_positions_mm"] = dict(entry["rest_positions_mm"], value=[[0.0, 0.0, 0.0]] * k)
    if base is not None:
        entry["base"] = base
    return entry


def lips_template(m: dict) -> dict:
    return {k: v for k, v in m["display_bindings"][0].items() if k != "base"}


@pytest.fixture(scope="module")
def scene4(world):
    """The four-binding revision, in a copy of the store, plus the ids and weights the tests compute with."""
    w = world
    store = shutil.copytree(w.store, w.tmp / "store4")
    m = manifest_of(store, w.revision)
    lips = lips_template(m)
    out = {"store": store, "tissue_surface": lips["surface_id"]}
    entries = [dict(copy.deepcopy(lips), base="physics")]
    for name, verts, faces, channels, weights, base in (
            ("eye_l", EYE_V, QUAD, ["eye_lid", "eye_hold"], EYE_W, "rest"),
            ("brow", BROW_V, QUAD, ["brow_l", "brow_r"], BROW_W, "rest"),
            ("patch", PATCH_V, [[0, 1, 2]], ["patch_pull"], PATCH_W, "physics")):
        oid, sid = add_reference_object(store, m, name, verts, faces)
        entries.append(skin_entry(store, lips, name, sid, channels, weights, base))
        out[name] = {"object": oid, "surface": sid, "rest": np.array(verts), "W": weights, "base": base}
    m["display_bindings"] = entries
    out["manifest"] = m
    out["revision"] = write_revision(store, m)
    return out


def refused_by_build_and_create(w, store: Path, revision: str, tmp_path: Path, code_at: tuple[str, str]) -> list[dict]:
    """`build` and `session create` both refuse with (code, at) and write nothing; their errors."""
    errors = []
    for args in (("build", revision, "--store", store, "--profile", w.profile, "--out", tmp_path / "b"),
                 ("session", "create", revision, "--store", store, "--profile", w.profile, "--out", tmp_path / "s",
                  "--threads", "1")):
        err = c.error(c.cli(*args, extra_env=w.env))
        assert (err["code"], err["at"]) == code_at, (args[0], err)
        assert not (tmp_path / "b").exists() and not (tmp_path / "s").exists(), args[0]
        errors.append(err)
    return errors


# --- the binding list in the scene, the build and the session ----------------------------------------------------------


def test_the_migration_writes_one_binding_on_the_solved_tissue_with_base_physics(world):
    """G-19 (1): migrate-v1 writes `display_bindings` with one entry, on the tissue's surface, `base: "physics"`."""
    m = manifest_of(world.store, world.revision)
    assert "display_binding" not in m, "the migration still writes the old single key"
    (tissue,) = [o for o in m["objects"] if o["role"] == "tissue"]
    assert [(b["surface_id"], b["base"]) for b in m["display_bindings"]] == [(tissue["surface_id"], "physics")]


def test_a_manifest_that_still_has_the_single_display_binding_key_is_refused_by_session_create_and_build(
        world, scene4, tmp_path):
    """scene-and-data.md 1 and 2.9: the old key is `invalid` at scene.json#/display_binding; the message says import."""
    m = copy.deepcopy(scene4["manifest"])
    m["display_binding"] = {k: v for k, v in m.pop("display_bindings")[0].items() if k != "base"}
    old = write_revision(scene4["store"], m)
    for err in refused_by_build_and_create(world, scene4["store"], old, tmp_path,
                                           ("invalid", "scene.json#/display_binding")):
        assert re.search(r"import", err["message"], re.I), err["message"]


def test_a_binding_without_base_is_refused_by_build_and_session_create_at_its_base(world, scene4, tmp_path):
    """Mutation survivor 2. scene-and-data.md 1: every entry declares `base` ("绝不按对象是否碰巧参与求解来猜"); the
    tissue's entry without it is `invalid` at scene.json#/display_bindings/0/base, and nothing is written."""
    store = scene4["store"]
    m = copy.deepcopy(scene4["manifest"])
    del m["display_bindings"][0]["base"]
    assert "base" in m["display_bindings"][1] and "base" in scene4["manifest"]["display_bindings"][0]
    bad = write_revision(store, m)
    before = c.snapshot(store)
    refused_by_build_and_create(world, store, bad, tmp_path, ("invalid", "scene.json#/display_bindings/0/base"))
    assert c.snapshot(store) == before


def test_build_and_session_create_carry_every_binding_with_its_base(world, scene4, tmp_path):
    w = world
    c.ok(c.cli("build", scene4["revision"], "--store", scene4["store"], "--profile", w.profile, "--out",
               tmp_path / "build"))
    text = (tmp_path / "build" / "build.json").read_text(encoding="utf-8")
    for entry in scene4["manifest"]["display_bindings"]:
        assert entry["surface_id"] in text and entry["blob"]["sha256"] in text, entry["surface_id"]
    bases = {}

    def walk(node):
        if isinstance(node, dict):
            if "surface_id" in node and "base" in node:
                bases[node["surface_id"]] = node["base"]
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
    walk(json.loads(text))
    assert bases == {e["surface_id"]: e["base"] for e in scene4["manifest"]["display_bindings"]}, bases
    c.ok(ts.create(scene4["revision"], scene4["store"], tmp_path / "s", w.env, profile=w.profile))


def _surface_of(m: dict, name: str) -> str:
    (row,) = [o for o in m["objects"] if o["display_name"] == name]
    return row["surface_id"]


def _duplicate_channel(store, m, lips):
    m["display_bindings"][2] = skin_entry(store, lips, "brow", _surface_of(m, "brow"), ["eye_lid", "brow_r"],
                                          BROW_W, "rest")


def _rest_on_solved_tissue(store, m, lips):
    m["display_bindings"][0]["base"] = "rest"


def _binding_on_rigid(store, m, lips):
    skull = _surface_of(m, "skull")
    (count,) = [x["vertex_count"] for x in m["surfaces"] if x["id"] == skull]
    m["display_bindings"].append(skin_entry(store, lips, "skull", skull, ["skull_pull"], np.ones((count, 1)), "physics"))


def _same_binding_on_a_reference_surface(store, m, lips):
    _, sid = add_reference_object(store, m, "knob", PATCH_V, [[0, 1, 2]])
    m["display_bindings"].append(skin_entry(store, lips, "knob", sid, ["skull_pull"], PATCH_W, "physics"))


BUILD_REFUSALS = {
    # label: (change to the four-binding manifest, code, pointer, its legal neighbour or None for the four-binding scene
    # itself, which builds in test_build_and_session_create_carry_...) -- scene-and-data.md 1, G-20 (5).
    # eye_lid is first named by binding 1 (eye_l); binding 2 (brow) names it again, so the refusal points into the scene
    # at binding 2, before any build.json exists (mutation survivor 11a: only the build.json read-back guard left)
    "duplicate_channel_names": (_duplicate_channel, "invalid", "scene.json#/display_bindings/2", None),
    "rest_base_on_the_solved_tissue": (_rest_on_solved_tissue, "unsupported", "scene.json#/display_bindings/0", None),
    "binding_on_a_rigid_surface": (_binding_on_rigid, "unsupported", "scene.json#/display_bindings/4",
                                   _same_binding_on_a_reference_surface),
}


def _variant(scene4, change) -> str:
    m = copy.deepcopy(scene4["manifest"])
    change(scene4["store"], m, lips_template(m))
    return write_revision(scene4["store"], m)


@pytest.mark.parametrize("label", sorted(BUILD_REFUSALS))
def test_build_refuses_the_binding_combinations_of_scene_and_data_1_and_writes_nothing(world, scene4, tmp_path, label):
    w = world
    change, code, at, neighbour = BUILD_REFUSALS[label]
    store = scene4["store"]
    bad = _variant(scene4, change)
    before = c.snapshot(store)
    out = tmp_path / "bad"
    err = c.error(c.cli("build", bad, "--store", store, "--profile", w.profile, "--out", out))
    assert err["code"] == code and (err["at"] == at or err["at"].startswith(at + "/")), (label, err)  # "指向那条绑定"
    assert not out.exists() and c.snapshot(store) == before, f"{label}: the refusal wrote something"
    if neighbour is not None:
        c.ok(c.cli("build", _variant(scene4, neighbour), "--store", store, "--profile", w.profile, "--out",
                   tmp_path / "good"))
        assert (tmp_path / "good" / "build.json").is_file()


def _reseal_with_brow_l_renamed(build: Path, new_name: str) -> str:
    """Rename channel brow_l in the brow skin member of a sealed build and reseal it the way build.json seals itself
    (every reference to the member gets the new sha256 and length; build_id over the canonical record without it)."""
    record = json.loads((build / "build.json").read_bytes())
    (ref,) = [s["display_binding"]["skin"] for s in record["surfaces"] if s["display_binding"] and "brow_l" in
              json.loads((build / s["display_binding"]["skin"]["path"]).read_bytes())["names"]]
    skin = json.loads((build / ref["path"]).read_bytes())
    skin["names"] = [new_name if n == "brow_l" else n for n in skin["names"]]
    data = json.dumps(skin).encode("utf-8")
    (build / ref["path"]).write_bytes(data)
    old = ref["sha256"]
    hits = []

    def walk(node):
        if isinstance(node, dict):
            if node.get("sha256") == old:
                node["sha256"] = ts.sha(data)
                if "bytes" in node:
                    node["bytes"] = len(data)
                hits.append(node)
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
    walk(record)
    assert len(hits) >= 2, hits  # the surface's binding and the files list
    record.pop("build_id")
    record["build_id"] = ts.sha(c.canonical(record))
    (build / "build.json").write_bytes(c.canonical(record))
    return record["build_id"]


def test_a_sealed_build_whose_bindings_share_a_channel_is_refused_where_it_is_read(world, scene4, tmp_path):
    """Mutation survivor 11b: the build.json read-back guard on its own. A sealed four-binding build resealed with the
    brow skin naming eye_lid is `invalid` at a build.json# pointer for `run --candidate-build` and for `session advance`
    (session.json's build_id updated too); nothing runs, nothing is published. The legal neighbour (a fresh name) loads,
    and the candidate entry then refuses it as `unsupported` before a run (G-20 (3): no several-binding builds there)."""
    w = world
    store = scene4["store"]
    built = tmp_path / "built"
    c.ok(c.cli("build", scene4["revision"], "--store", store, "--profile", w.profile, "--out", built))
    motion = tmp_path / "motion.json"
    motion.write_text(json.dumps(ts.trajectory_of_root(root_doc(), ts.LM)), encoding="utf-8")

    def candidate(build, name):
        journal, runs = tmp_path / f"j_{name}", tmp_path / f"runs_{name}"
        err = c.error(c.cli("run", build, motion, "--candidate-build", "--store", store, "--runs-dir", runs,
                            "--name", name, "--threads", "1", extra_env=spec(w, name, journal=str(journal))))
        assert not runs.exists() or not any(runs.iterdir()), sorted(runs.rglob("*"))
        assert ts.calls(journal) == [], "the solver ran"
        return err

    near = shutil.copytree(built, tmp_path / "near")
    _reseal_with_brow_l_renamed(near, "brow_x")
    err = candidate(near, "near")
    assert err["code"] == "unsupported", f"the resealed build with no shared channel does not load: {err}"
    dup = shutil.copytree(built, tmp_path / "dup")
    _reseal_with_brow_l_renamed(dup, "eye_lid")
    err = candidate(dup, "dup")
    assert err["code"] == "invalid" and (err["at"] or "").startswith("build.json#"), err
    session = tmp_path / "s"
    c.ok(ts.create(scene4["revision"], store, session, w.env, profile=w.profile))
    meta = json.loads((session / "session.json").read_bytes())
    meta["build_id"] = _reseal_with_brow_l_renamed(session / "build", "eye_lid")
    (session / "session.json").write_bytes(c.canonical(meta))
    journal = tmp_path / "j_session"
    path = ts.write_segment(tmp_path, "root.json", root_doc())
    err = c.error(ts.advance(session, "root", path, spec(w, "dup_session", journal=str(journal))))
    assert err["code"] == "invalid" and (err["at"] or "").startswith("build.json#"), err
    assert ts.calls(journal) == [] and not ts.published_states(session), "the solver ran or a state was published"


# --- eye-only and forehead-only segments, a held eye, and the layer rules ------------------------------------------------


def root_doc(end: int = ROOT_END) -> dict:
    still = [ts.EYE] * (SETTLE + 1)
    plate = still + ts.ramp(ts.EYE, ts.translation(0.5, -0.25, 0.4), end - SETTLE)[1:]
    lm_a = [[0.0, 0.0, 0.0]] * (SETTLE + 1) + ts.lm_rows([0, 0, 0], LM_A_END, end - SETTLE)[1:]
    return ts.segment(0, end, initialization={"kind": "gravity", "settle_until_frame": SETTLE},
                      drivers={"plate_drive": plate}, landmarks={"lm_a": lm_a})


def eye_doc() -> dict:
    return ts.segment(ROOT_END, A_END, landmarks={"eye_lid": ts.lm_rows([0, 0, 0], EYE_END, A_END - ROOT_END)})


def brow_doc() -> dict:
    n = A_END - ROOT_END
    return ts.segment(ROOT_END, A_END, landmarks={"brow_l": ts.lm_rows([0, 0, 0], BROW_L_END, n),
                                                  "brow_r": ts.lm_rows([0, 0, 0], BROW_R_END, n)})


@pytest.fixture(scope="module")
def bound(world, scene4):
    """One session of the four-binding scene: root, then eye and brow children of the root, then eye_hold after eye."""
    w = world
    session = w.tmp / "sb"
    c.ok(ts.create(scene4["revision"], scene4["store"], session, w.env, profile=w.profile))
    out = {"session": session}
    for name, parent, doc in (("root", "root", root_doc()), ("eye", "root", eye_doc()), ("brow", "root", brow_doc()),
                              ("eye_hold", "eye", ts.segment(A_END, HOLD_END))):
        path = ts.write_segment(w.tmp / "seg4", f"{name}.json", doc)
        out[name] = c.ok(ts.advance(session, "root" if name == "root" else out[parent]["state_id"], path, spec(w, name)))
        out[name]["dir"] = ts.state_dir(session, out[name]["state_id"])
        out[name]["doc"] = doc
    return out


def streams(state: Path) -> dict[tuple[str, str], dict]:
    m = json.loads((state / "results.json").read_bytes())
    return {(s["surface_id"], s["layer"]): s for s in m["streams"]}


def array(state: Path, stream: dict) -> np.ndarray:
    assert stream["available"], stream
    return np.load(state / stream["array"]["path"], allow_pickle=False)


def named_base(stream: dict):
    """G-19 (3): the published `final` stream record carries member `base`; nothing else counts."""
    assert "base" in stream, f"the stream record has no member base: {sorted(stream)}"
    return stream["base"]


def moved(b: dict, rows_by_column: dict[int, list]) -> np.ndarray:
    """rest + W @ T per frame for a binding `b`, T zero except the given channel columns, read from the rows."""
    frames = len(next(iter(rows_by_column.values())))
    t = np.zeros((frames, b["W"].shape[1], 3))
    for column, rws in rows_by_column.items():
        t[:, column, :] = np.asarray(rws, dtype=float)
    return b["rest"][None, :, :] + np.einsum("vk,fkc->fvc", b["W"], t)


@pytest.mark.parametrize("state", ["eye", "brow", "eye_hold"])
def test_a_segment_moves_only_the_surfaces_whose_channels_it_drives_or_holds(world, scene4, bound, state):
    """3.1, 3.2, R-7: the eye child moves eye_l by W @ T of eye_lid; the brow child moves brow by both channels; a child
    of the eye that names nothing holds eye_lid at EYE_END; an undriven surface stays at rest; the tissue holds lm_a at
    the root's end (final = physics + W[:, 0] (x) LM_A_END, W from make_v1, column 0 = lm_a)."""
    eye, brow = scene4["eye_l"], scene4["brow"]
    d, lm = bound[state]["dir"], bound[state]["doc"]["landmarks"]
    zero = [[0.0, 0.0, 0.0]] * len(ts.records(d / "positions.txt"))
    if state == "eye":
        want = {"eye_l": moved(eye, {0: lm["eye_lid"][1:]}), "brow": moved(brow, {0: zero})}
    elif state == "brow":
        want = {"eye_l": moved(eye, {0: zero}), "brow": moved(brow, {0: lm["brow_l"][1:], 1: lm["brow_r"][1:]})}
    else:
        want = {"eye_l": moved(eye, {0: [EYE_END] * len(zero)}), "brow": moved(brow, {0: zero})}
    moving = "brow" if state == "brow" else "eye_l"
    assert np.abs(want[moving] - scene4[moving]["rest"]).max() > 0.3  # the judge: not a field of zeros
    s = streams(d)
    for name, expected in want.items():
        got = array(d, s[scene4[name]["surface"], "final"])
        assert got.shape == expected.shape and np.abs(got - expected).max() <= TOL, (state, name)
    tissue = scene4["tissue_surface"]
    lift = np.outer(world.v1["W"][:, 0], LM_A_END)
    assert np.abs(lift).max() > 0.1  # the judge: the held control is not zero on this surface
    assert np.abs(array(d, s[tissue, "final"]) - (array(d, s[tissue, "physics"]) + lift[None])).max() <= TOL


@pytest.mark.parametrize("state", ["root", "eye", "brow"])
def test_the_layer_rules_of_3_2_hold_in_every_state(scene4, bound, state):
    d = bound[state]["dir"]
    s = streams(d)
    frames = bound[state]["doc"]["end_frame"] - (0 if state == "root" else ROOT_END + 1) + 1
    for name in ("eye_l", "brow"):  # base rest: no physics layer, a final that names its base
        sid = scene4[name]["surface"]
        assert not s[sid, "physics"]["available"] and s[sid, "physics"]["reason"] == "display_only_surface", name
        assert s[sid, "final"]["available"] and named_base(s[sid, "final"]) == "rest", name
        assert array(d, s[sid, "final"]).shape == (frames, len(scene4[name]["rest"]), 3)
    patch = scene4["patch"]["surface"]  # base physics on an object this build does not solve (G-19 (4))
    for layer in ("final", "physics"):
        x = s[patch, layer]
        assert not x["available"] and x["reason"] == "object_not_solved" and x["array"] is None, (layer, x)
    tissue = scene4["tissue_surface"]
    assert s[tissue, "physics"]["available"] and named_base(s[tissue, "final"]) == "physics"
    bones = [sid for (sid, layer), x in s.items() if layer == "physics" and x["producer"] == "rigid_transform"]
    assert len(bones) == 3, bones  # skull, plate, corner: physics from the sealed transforms, no final
    for sid in bones:
        assert not s[sid, "final"]["available"] and s[sid, "final"]["reason"] == "no_display_processing"


# --- refusals of a driven channel that cannot move its surface ----------------------------------------------------------


def refused_then_zero_publishes(w, session: Path, parent: str, tmp_path: Path, key: str, bad_row, at_file: str):
    """A child whose `key` rows are zero except row 2 is refused before the solver at <file>#/landmarks/<key>/2 and
    nothing is published; the same channel all zero then publishes (the control). Returns (error, published dir)."""
    rows = [[0.0, 0.0, 0.0]] * (A_END - ROOT_END + 1)
    bad = [list(r) for r in rows]
    bad[2] = list(bad_row)
    before = ts.published_states(session)
    journal = tmp_path / "journal"
    path = ts.write_segment(tmp_path, at_file, ts.segment(ROOT_END, A_END, landmarks={key: bad}))
    err = c.error(ts.advance(session, parent, path, spec(w, at_file, journal=str(journal))))
    assert (err["code"], err["at"]) == ("invalid", f"{at_file}#/landmarks/{key}/2"), err
    assert ts.calls(journal) == [] and ts.published_states(session) == before, "the solver ran or a state appeared"
    ran = tmp_path / "journal_zero"
    path = ts.write_segment(tmp_path, "zero_ok.json", ts.segment(ROOT_END, A_END, landmarks={key: rows}))
    out = c.ok(ts.advance(session, parent, path, spec(w, "zero_ok", journal=str(ran))))
    assert len(ts.calls(ran)) == 1, "the journal does not record a run: the 'no solver run' check above proves nothing"
    return err, ts.state_dir(session, out["state_id"])


def test_a_nonzero_row_on_an_unsolved_base_physics_channel_is_refused_before_solving_and_zeros_publish(
        world, scene4, bound, tmp_path):
    """G-19 (4) and 3.1: patch_pull belongs to the `base: "physics"` binding of `patch`, which the build does not solve;
    the message names object_not_solved; with zeros the patch's final and physics are unavailable, object_not_solved."""
    err, d = refused_then_zero_publishes(world, bound["session"], bound["root"]["state_id"], tmp_path, "patch_pull",
                                         [0.0, 0.0, 0.25], "patch_bad.json")
    assert "object_not_solved" in err["message"], err["message"]
    for layer in ("final", "physics"):
        x = streams(d)[scene4["patch"]["surface"], layer]
        assert not x["available"] and x["reason"] == "object_not_solved", (layer, x)


def test_a_driven_channel_whose_skin_column_is_all_zero_is_refused_before_solving_and_zero_rows_publish(
        world, scene4, tmp_path):
    """G-21 and 3.1 "没有权重的绑定通道": eye_l's skin rewritten with weights [0, 1] everywhere, so eye_lid pushes no
    vertex: a non-zero eye_lid row is refused (the message says the channel has no weight); zeros leave the eye at rest."""
    w = world
    store, eye = scene4["store"], scene4["eye_l"]
    m = copy.deepcopy(scene4["manifest"])
    m["display_bindings"][1] = skin_entry(store, lips_template(m), "eye_l", eye["surface"], ["eye_lid", "eye_hold"],
                                          np.array([[0.0, 1.0]] * len(EYE_V)), "rest")
    revision = write_revision(store, m)
    skin = json.loads((store / "blobs" / manifest_of(store, revision)["display_bindings"][1]["blob"]["sha256"])
                      .read_bytes())
    assert skin["names"][0] == "eye_lid" and all(j != 0 for row in skin["weights"] for j, _ in row)  # the premise
    session = tmp_path / "s"
    c.ok(ts.create(revision, store, session, w.env, profile=w.profile))
    root = c.ok(ts.advance(session, "root", ts.write_segment(tmp_path, "root.json", root_doc()), spec(w, "zroot")))
    err, d = refused_then_zero_publishes(w, session, root["state_id"], tmp_path, "eye_lid", EYE_END, "zero_bad.json")
    assert re.search(r"weight", err["message"], re.I), err["message"]
    assert np.abs(array(d, streams(d)[eye["surface"], "final"]) - eye["rest"][None]).max() <= TOL


def test_a_landmark_control_too_small_to_move_any_coordinate_publishes_with_final_at_the_base_bit_for_bit(
        world, scene4, bound, tmp_path):
    """sessions-and-results.md "分层边界" (绑定基底显式声明, last two sentences), 2.9 `invalid` row: a bound surface is
    "driven" only if adding W @ T to its base changes a float64 coordinate. eye_lid ramped to (1e-16, 0, 0) mm adds
    nothing to eye_l (x = 30 or 31 mm, double spacing 3.6e-15): the state publishes and final equals the rest shape
    bit for bit. Ending at 1e-3 mm publishes rest + W @ T."""
    w = world
    eye = scene4["eye_l"]
    assert np.all(eye["rest"][:, 0] >= 30.0) and np.spacing(30.0) > 2 * 1e-16
    assert np.array_equal(eye["rest"] + np.outer(eye["W"][:, 0], [1e-16, 0, 0]), eye["rest"])  # the premise
    session, parent = bound["session"], bound["root"]["state_id"]
    n = A_END - ROOT_END
    before = ts.published_states(session)
    path = ts.write_segment(tmp_path, "faint.json", ts.segment(ROOT_END, A_END, landmarks={
        "eye_lid": ts.lm_rows([0, 0, 0], [1e-16, 0.0, 0.0], n)}))
    faint = c.ok(ts.advance(session, parent, path, spec(w, "faint")))
    d = ts.state_dir(session, faint["state_id"])
    assert d.is_dir() and ts.published_states(session) == sorted({*before, faint["state_id"]})
    got = array(d, streams(d)[eye["surface"], "final"])
    assert got.shape == (n, len(EYE_V), 3) and np.array_equal(got, np.broadcast_to(eye["rest"], got.shape))
    rows = ts.lm_rows([0, 0, 0], [1e-3, 0.0, 0.0], n)
    path = ts.write_segment(tmp_path, "visible.json", ts.segment(ROOT_END, A_END, landmarks={"eye_lid": rows}))
    d = ts.state_dir(session, c.ok(ts.advance(session, parent, path, spec(w, "visible")))["state_id"])
    got = array(d, streams(d)[eye["surface"], "final"])
    assert np.abs(got - moved(eye, {0: rows[1:]})).max() <= TOL


def test_a_really_driven_bound_surface_whose_produced_final_stays_at_its_base_still_fails_the_state(
        world, scene4, bound, tmp_path):
    """sessions-and-results.md "分层边界" (old rule, still in force for real controls), 2.9 `invalid`: eye_lid driven to
    2e-3 mm moves eye_l (2e-3 is far above the 3.6e-15 spacing), so a `final` equal to its base fails the state at
    checks.json#/surfaces/<eye surface>/layers/final and publishes nothing. Correct code cannot produce that, so the
    fault is injected in the real CLI process, in the producer of final only (the `skinning` name inside
    asrp_core.session_results; asrp_core.skinning itself is untouched, the check does not trust its producer)."""
    from test_t47_review import hooked

    w = world
    eye = scene4["eye_l"]
    session, parent = bound["session"], bound["root"]["state_id"]
    n = A_END - ROOT_END
    # 2e-3, not the 1e-3 of the test above: the same rows on the same session and parent would be a reuse of its state
    rows = ts.lm_rows([0, 0, 0], [2e-3, 0.0, 0.0], n)
    assert np.any(eye["rest"] + np.outer(eye["W"][:, 0], [2e-3, 0, 0]) != eye["rest"])  # the premise: really driven
    path = ts.write_segment(tmp_path, "driven.json", ts.segment(ROOT_END, A_END, landmarks={"eye_lid": rows}))
    fault = "\n".join([
        "import types",
        "import numpy as np",
        "from asrp_core import session_results, skinning",
        "real = skinning.deform",
        "def deform(base, weights, translations):",
        "    if np.shape(weights)[1] != 2:  # only the eye and brow skins (two channels) are faulty; the tissue's is real",
        "        return real(base, weights, translations)",
        "    base = np.asarray(base, dtype=np.float64)",
        "    t = np.asarray(translations, dtype=np.float64)",
        "    if base.ndim == 2 and t.ndim == 3:",
        "        base = np.broadcast_to(base, (len(t), *base.shape))",
        "    return base.copy()",
        "session_results.skinning = types.SimpleNamespace(deform=deform)",
    ])
    before = ts.published_states(session)
    proc = hooked(fault, "session", "advance", session, "--parent", parent, "--segment", path, env=spec(w, "fault"))
    err = c.error(proc)
    assert (err["code"], err["at"]) == ("invalid", f"checks.json#/surfaces/{eye['surface']}/layers/final"), err
    assert ts.published_states(session) == before
