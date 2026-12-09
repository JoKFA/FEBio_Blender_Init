"""T-47 slice 4 judge tests: several display bindings, eye-only and forehead-only segments, layer rules, return to
neutral (card docs/tasks/T-47.md acceptance 6; docs/architecture/scene-and-data.md section 1 "显示绑定列表";
sessions-and-results.md "分层边界"; store-and-results-interface.md 3.1 landmarks, 3.2 "层与基底"; GAP_RULINGS G-5).

Written before the code, by someone who does not write it. Expected values are `final = base + W @ T` worked out here
from the weights this file writes and the landmark rows of its own segment files (3.2), never from a command's output.

How the scene gets more than one binding. The pages say what a `display_bindings` entry holds (the keys of the old
`display_binding` object plus `base`) and that importers and `scene edit` read and write the list, but no importer or
edit operation can make a SECOND binding, a `base: "rest"` binding or a `reference_only` object (v1 has one landmark
set; `scene edit` has rename, set_material and set_mass_damping only). So this file writes the revision itself, in
the documented store layout (scene-and-data.md section 2: `blobs/<sha256>`, `scenes/<R>/scene.json` with R the
SHA-256 of the canonical manifest), starting from the migrated synthetic scene of tests/t47_session.py. That helper
is proved on today's format first (a known-good revision inspects, a broken blob is refused).

Constructed families (the real eye and forehead bindings are not on this machine: "real two families: not verified"):
- the tissue's own binding (lm_a, lm_b, lm_c), `base: "physics"`;
- `eye_l`, a reference_only quad with channels eye_lid, eye_hold, `base: "rest"`;
- `brow`, a reference_only quad with channels brow_l, brow_r, `base: "rest"`;
- `patch`, a reference_only triangle with channel patch_pull, `base: "physics"`: never solved, so `final` and
  `physics` are unavailable with `object_not_solved`, and a non-zero row on patch_pull is refused (G-19 (4)).
Rulings G-19 (GAP_RULINGS.md, b1712bc): importers and migration write one binding, the solved tissue's, with
`base: "physics"`; several bindings enter through the manifest format only (T-54 adds the importer path), so tests
write revisions in the store layout; build.json lists each binding with surface id, skin sha256 and base; every
published `final` stream record carries member `base`; a non-zero row on a landmark channel of a `base: "physics"`
binding whose object is not solved is refused before solving at `<segment>#/landmarks/<key>/<row>` (message names
`object_not_solved`), all zero or omitted publishes, and that surface's `final` and `physics` are then both
unavailable with `object_not_solved`.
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
NEUTRAL_END = 14  # card: frames 0 to 14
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


class World:
    pass


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    w = World()
    w.tmp = tmp_path_factory.mktemp("t47s4")
    w.v1 = ts.make_v1(w.tmp / "v1", holds="hanging")
    w.store = w.tmp / "store"
    w.revision = ts.migrate(w.v1["folder"], w.store)
    w.profile = ts.write_profile(w.tmp)
    w.env = ts.standin(w.tmp / "standin")
    w.sag = ts.expected_sag_mm(w.v1) * ts.K
    w.counter = 0
    return w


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


def bindings_of(manifest: dict) -> list[dict]:
    """The binding entries without `base`, whichever key the manifest uses (today's code writes the old one)."""
    if "display_bindings" in manifest:
        return [{k: v for k, v in b.items() if k != "base"} for b in manifest["display_bindings"]]
    return [manifest["display_binding"]] if manifest.get("display_binding") is not None else []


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


@pytest.fixture(scope="module")
def scene4(world):
    """The four-binding revision, in a copy of the store, plus the ids and weights the tests compute with."""
    w = world
    store = shutil.copytree(w.store, w.tmp / "store4")
    m = manifest_of(store, w.revision)
    (lips,) = bindings_of(m)
    out = {"store": store, "tissue_surface": lips["surface_id"]}
    entries = [dict(copy.deepcopy(lips), base="physics")]
    for name, verts, faces, channels, weights, base in (
            ("eye_l", EYE_V, QUAD, ["eye_lid", "eye_hold"], EYE_W, "rest"),
            ("brow", BROW_V, QUAD, ["brow_l", "brow_r"], BROW_W, "rest"),
            ("patch", PATCH_V, [[0, 1, 2]], ["patch_pull"], PATCH_W, "physics")):
        oid, sid = add_reference_object(store, m, name, verts, faces)
        entries.append(skin_entry(store, lips, name, sid, channels, weights, base))
        out[name] = {"object": oid, "surface": sid, "rest": np.array(verts), "W": weights, "base": base}
    m.pop("display_binding", None)
    m["display_bindings"] = entries
    out["manifest"] = m
    out["revision"] = write_revision(store, m)
    return out


def test_the_hand_written_revision_is_read_like_an_imported_one_and_a_broken_blob_is_refused(world, tmp_path):
    """Harness proof for write_revision / add_reference_object, on TODAY's manifest format (old key kept): a known-good
    hand-written revision with one more reference_only object inspects and lists it; the same with a skin blob whose
    bytes differ from its digest is refused."""
    w = world
    store = shutil.copytree(w.store, tmp_path / "store")
    m = manifest_of(store, w.revision)
    oid, _ = add_reference_object(store, m, "eye_l", EYE_V, QUAD)
    good = write_revision(store, m)
    view = c.ok(c.cli("scene", "inspect", good, "--store", store))
    assert [o["role"] for o in view["objects"] if o["id"] == oid] == ["reference_only"]
    bad = copy.deepcopy(m)
    bad["warnings"] = []  # same content, another R below because the surface blob is replaced
    surface = bad["surfaces"][-1]
    data = (store / "blobs" / surface["mesh"]["sha256"]).read_bytes()
    surface["mesh"] = dict(surface["mesh"], sha256=ts.sha(data + b" "))
    (store / "blobs" / surface["mesh"]["sha256"]).write_bytes(data)  # the file under that name has other bytes
    err = c.error(c.cli("scene", "inspect", write_revision(store, bad), "--store", store))
    assert err["code"] in ("digest_mismatch", "invalid"), err


# --- 1. the old single key is refused; build and session create carry every binding ---------------------------------


def test_the_migration_writes_one_binding_on_the_solved_tissue_with_base_physics(world):
    """G-19 (1): migrate-v1 writes `display_bindings` with exactly one entry, on the tissue's own surface, `base:
    "physics"`, and no old `display_binding` key."""
    w = world
    m = manifest_of(w.store, w.revision)
    assert "display_binding" not in m, "the migration still writes the old single key"
    (tissue,) = [o for o in m["objects"] if o["role"] == "tissue"]
    assert [(b["surface_id"], b["base"]) for b in m["display_bindings"]] == [(tissue["surface_id"], "physics")]


def test_a_manifest_that_still_has_the_single_display_binding_key_is_refused_by_session_create_and_build(
        world, scene4, tmp_path):
    """scene-and-data.md section 1 and 2.9 (`session create` `invalid` row): an existing manifest with the old key is
    refused, `invalid` at `scene.json#/display_binding`, and the message says to import the scene again."""
    w = world
    store = scene4["store"]
    m = copy.deepcopy(scene4["manifest"])
    first = {k: v for k, v in m.pop("display_bindings")[0].items() if k != "base"}
    m["display_binding"] = first
    old = write_revision(store, m)
    for args in (("session", "create", old, "--store", store, "--profile", w.profile, "--out", tmp_path / "s",
                  "--threads", "1"),
                 ("build", old, "--store", store, "--profile", w.profile, "--out", tmp_path / "b")):
        err = c.error(c.cli(*args, extra_env=w.env))
        assert (err["code"], err["at"]) == ("invalid", "scene.json#/display_binding"), (args[0], err)
        assert re.search(r"import", err["message"], re.I), err["message"]
        assert not (tmp_path / "s").exists() and not (tmp_path / "b").exists()


def test_build_and_session_create_carry_every_binding_with_its_base(world, scene4, tmp_path):
    w = world
    build = c.ok(c.cli("build", scene4["revision"], "--store", scene4["store"], "--profile", w.profile, "--out",
                       tmp_path / "build"))
    assert build
    text = (tmp_path / "build" / "build.json").read_text(encoding="utf-8")
    for entry in scene4["manifest"]["display_bindings"]:
        assert entry["surface_id"] in text and entry["blob"]["sha256"] in text, entry["surface_id"]
    record = json.loads(text)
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
    walk(record)
    assert bases == {e["surface_id"]: e["base"] for e in scene4["manifest"]["display_bindings"]}, bases
    c.ok(ts.create(scene4["revision"], scene4["store"], tmp_path / "s", w.env, profile=w.profile))


# --- 2 and 3. eye-only and forehead-only segments, and the layer rules ------------------------------------------------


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
    w = world
    session = w.tmp / "sb"
    c.ok(ts.create(scene4["revision"], scene4["store"], session, w.env, profile=w.profile))
    out = {"session": session}
    for name, parent, doc in (("root", "root", root_doc()), ("eye", "root", eye_doc()), ("brow", "root", brow_doc()),
                              ("eye_hold", "eye", ts.segment(A_END, HOLD_END))):
        path = ts.write_segment(w.tmp / "seg4", f"{name}.json", doc)
        proc = ts.advance(session, "root" if name == "root" else out[parent]["state_id"], path, spec(w, name))
        out[name] = c.ok(proc)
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


def want_final(rest: np.ndarray, w: np.ndarray, rows: list[list[float]], channel: int) -> np.ndarray:
    """rest + W @ T per frame, T zero except column `channel` of the binding's channels, read from the rows."""
    t = np.zeros((len(rows), w.shape[1], 3))
    t[:, channel, :] = np.asarray(rows, dtype=float)
    return rest[None, :, :] + np.einsum("vk,fkc->fvc", w, t)


def test_an_eye_only_segment_moves_the_eye_surface_by_w_times_t_and_nothing_else(world, scene4, bound):
    eye, brow = scene4["eye_l"], scene4["brow"]
    d = bound["eye"]["dir"]
    s = streams(d)
    rows = bound["eye"]["doc"]["landmarks"]["eye_lid"][1:]  # the child publishes ROOT_END + 1 .. A_END
    want = want_final(eye["rest"], eye["W"], rows, 0)
    assert np.abs(want - eye["rest"]).max() == pytest.approx(0.6)  # the judge: not a field of zeros
    got = array(d, s[eye["surface"], "final"])
    assert got.shape == want.shape, got.shape
    assert np.abs(got - want).max() <= TOL
    assert np.abs(got - eye["rest"]).max() > 0.5, "the eye surface did not move"
    assert np.abs(array(d, s[brow["surface"], "final"]) - brow["rest"]).max() <= TOL  # not driven: at rest
    assert_tissue_holds_lm_a(world, scene4, d, s)


def assert_tissue_holds_lm_a(world, scene4, d: Path, s: dict) -> None:
    """3.1 and R-7: a child that omits lm_a holds the root's end value LM_A_END, so the tissue's final is
    physics + W[:, 0] (x) LM_A_END at every published frame (W from tests/t47_session.make_v1, column 0 = lm_a)."""
    tissue = scene4["tissue_surface"]
    physics = array(d, s[tissue, "physics"])
    lift = np.outer(world.v1["W"][:, 0], LM_A_END)
    assert np.abs(lift).max() > 0.1  # the judge: the held control is not zero on this surface
    assert np.abs(array(d, s[tissue, "final"]) - (physics + lift[None])).max() <= TOL


def test_a_forehead_only_segment_moves_the_brow_surface_by_both_channels(world, scene4, bound):
    eye, brow = scene4["eye_l"], scene4["brow"]
    d = bound["brow"]["dir"]
    s = streams(d)
    lm = bound["brow"]["doc"]["landmarks"]
    want = (want_final(brow["rest"], brow["W"], lm["brow_l"][1:], 0)
            + want_final(brow["rest"], brow["W"], lm["brow_r"][1:], 1) - brow["rest"][None])
    assert np.abs(want - brow["rest"]).max() > 0.3
    got = array(d, s[brow["surface"], "final"])
    assert got.shape == want.shape and np.abs(got - want).max() <= TOL
    assert np.abs(array(d, s[eye["surface"], "final"]) - eye["rest"]).max() <= TOL  # the eye was never moved here
    assert_tissue_holds_lm_a(world, scene4, d, s)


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


# --- 4. return to neutral against a cold start --------------------------------------------------------------------------


def test_returning_to_neutral_gives_frames_0_to_14_of_a_cold_start_within_1e_9_mm(world, tmp_path):
    """Card acceptance 6: after a session went on from its root, `--parent root` with the same initialization is the
    root again, and its physics and final for frames 0..14 equal a cold start (`--candidate-build`) of the same input
    and environment, frame by frame within 1e-9 mm. The stand-in is deterministic, so any difference is a difference
    in what the two paths sent to the solver or how they read it back."""
    w = world
    doc = root_doc(NEUTRAL_END)
    session = w.tmp / "sn"
    c.ok(ts.create(w.revision, w.store, session, w.env, profile=w.profile))
    root_path = ts.write_segment(tmp_path, "root.json", doc)
    root = c.ok(ts.advance(session, "root", root_path, spec(w, "neutral_root")))
    away = ts.segment(NEUTRAL_END, NEUTRAL_END + 4,
                      drivers={"plate_drive": ts.ramp(doc["drivers"]["plate_drive"][-1], ts.translation(1, 1, 0), 4)})
    c.ok(ts.advance(session, root["state_id"], ts.write_segment(tmp_path, "away.json", away), spec(w, "away")))
    again = c.ok(ts.advance(session, "root", root_path, spec(w, "neutral_again")))
    assert again["state_id"] == root["state_id"] and ts.current(session) == root["state_id"]


    live = ts.state_dir(session, root["state_id"]) / "results.json"
    traj = ts.trajectory_of_root(doc, ts.LM)
    cold = ts.cold_start(w.revision, w.store, w.profile, traj, tmp_path / "cold", spec(w, "cold"),
                         settings={"motion_between_frames": "linear"})
    worst, where = ts.worst_against_cold(live, cold, NEUTRAL_END + 1)
    print(f"return to neutral vs cold start: worst {worst:.3e} mm at {where}")
    assert worst <= TOL
    # the judge itself: a cold start of another input (lm_a ends at 0.5 + 1e-6 mm) is told apart
    other = json.loads(json.dumps(traj))
    other["landmarks"]["translations_mm"][-1][0][2] += 1e-6
    off = ts.cold_start(w.revision, w.store, w.profile, other, tmp_path / "off", spec(w, "off"),
                        settings={"motion_between_frames": "linear"})
    assert ts.worst_against_cold(live, off, NEUTRAL_END + 1)[0] > 1e-7

# --- G-19 (4): a driven channel of a base-physics binding whose object is not solved --------------------------------


def patch_doc(rows) -> dict:
    return ts.segment(ROOT_END, A_END, landmarks={"patch_pull": rows})


def test_a_nonzero_row_on_an_unsolved_base_physics_channel_is_refused_before_solving_and_zeros_publish(
        world, scene4, bound, tmp_path):
    """G-19 (4) and 3.1: patch_pull belongs to the `base: "physics"` binding of `patch`, which this build does not
    solve. Row 2 non-zero (rows 0 and 1 zero, so the seam holds) is refused before the solver starts: `invalid` at
    `patch_bad.json#/landmarks/patch_pull/2`, the message names object_not_solved, the solver journal is empty and no
    state is published. The same channel with every row zero publishes (the control), and the patch surface's final
    and physics are both unavailable with object_not_solved."""
    import test_t47_session as s2

    w = world
    session = bound["session"]
    parent = bound["root"]["state_id"]
    n = A_END - ROOT_END
    rows = [[0.0, 0.0, 0.0]] * (n + 1)
    bad = [list(r) for r in rows]
    bad[2] = [0.0, 0.0, 0.25]
    before = ts.published_states(session)
    journal = tmp_path / "journal"
    path = ts.write_segment(tmp_path, "patch_bad.json", patch_doc(bad))
    err = c.error(ts.advance(session, parent, path, spec(w, "patch_bad", journal=str(journal))))
    assert (err["code"], err["at"]) == ("invalid", "patch_bad.json#/landmarks/patch_pull/2"), err
    assert "object_not_solved" in err["message"], err["message"]
    assert s2.calls(journal) == [], "the solver ran"
    assert ts.published_states(session) == before
    good = ts.write_segment(tmp_path, "patch_zero.json", patch_doc(rows))
    ran = tmp_path / "journal_zero"
    out = c.ok(ts.advance(session, parent, good, spec(w, "patch_zero", journal=str(ran))))
    assert len(s2.calls(ran)) == 1, "the journal does not record a run: the 'no solver run' check above proves nothing"
    s = streams(ts.state_dir(session, out["state_id"]))
    for layer in ("final", "physics"):
        x = s[scene4["patch"]["surface"], layer]
        assert not x["available"] and x["reason"] == "object_not_solved", (layer, x)


# --- G-20: a held eye control, build refusals, the candidate path ---------------------------------------------------


def test_a_child_that_omits_the_eye_channels_holds_the_eye_where_the_eye_segment_left_it(world, scene4, bound):
    """3.1 and R-7: after the eye segment, a child that names no landmark holds eye_lid at EYE_END, so the eye's final
    is rest + W[:, 0] (x) EYE_END at every published frame (A_END + 1 .. HOLD_END), not rest and not the ramp."""
    eye = scene4["eye_l"]
    d = bound["eye_hold"]["dir"]
    s = streams(d)
    held = eye["rest"] + np.outer(eye["W"][:, 0], EYE_END)
    assert np.abs(held - eye["rest"]).max() == pytest.approx(0.6)
    got = array(d, s[eye["surface"], "final"])
    assert got.shape == (HOLD_END - A_END, len(eye["rest"]), 3), got.shape
    assert np.abs(got - held[None]).max() <= TOL
    assert_tissue_holds_lm_a(world, scene4, d, s)


def _surface_of(m: dict, name: str) -> str:
    (row,) = [o for o in m["objects"] if o["display_name"] == name]
    return row["surface_id"]


def _vertex_count(m: dict, surface_id: str) -> int:
    (row,) = [x for x in m["surfaces"] if x["id"] == surface_id]
    return row["vertex_count"]


def _duplicate_channel(store, m, lips):
    m["display_bindings"][2] = skin_entry(store, lips, "brow", _surface_of(m, "brow"), ["eye_lid", "brow_r"],
                                          BROW_W, "rest")


def _rest_on_solved_tissue(store, m, lips):
    m["display_bindings"][0]["base"] = "rest"


def _binding_on_rigid(store, m, lips):
    skull = _surface_of(m, "skull")
    m["display_bindings"].append(skin_entry(store, lips, "skull", skull, ["skull_pull"],
                                            np.ones((_vertex_count(m, skull), 1)), "physics"))


def _same_binding_on_a_reference_surface(store, m, lips):
    _, sid = add_reference_object(store, m, "knob", PATCH_V, [[0, 1, 2]])
    m["display_bindings"].append(skin_entry(store, lips, "knob", sid, ["skull_pull"], PATCH_W, "physics"))


BUILD_REFUSALS = {
    # label: (what to change in the four-binding manifest, code, pointer or None, its legal neighbour or None for
    # the four-binding scene itself) -- scene-and-data.md section 1, G-20 (5)
    # eye_lid is first named by binding 1 (eye_l); binding 2 (brow) names it again, so the refusal points into the scene
    # at binding 2, before any build.json exists (mutation survivor 11a: only the build.json read-back guard left)
    "duplicate_channel_names": (_duplicate_channel, "invalid", "scene.json#/display_bindings/2", None),
    "rest_base_on_the_solved_tissue": (_rest_on_solved_tissue, "unsupported", "scene.json#/display_bindings/0", None),
    "binding_on_a_rigid_surface": (_binding_on_rigid, "unsupported", "scene.json#/display_bindings/4",
                                   _same_binding_on_a_reference_surface),
}


def _variant(scene4, change) -> str:
    store = scene4["store"]
    m = copy.deepcopy(scene4["manifest"])
    lips = {k: v for k, v in m["display_bindings"][0].items() if k != "base"}
    if change is not None:
        change(store, m, lips)
    return write_revision(store, m)


@pytest.mark.parametrize("label", sorted(BUILD_REFUSALS))
def test_build_refuses_the_binding_combinations_of_scene_and_data_1_and_writes_nothing(world, scene4, tmp_path, label):
    w = world
    change, code, at, neighbour = BUILD_REFUSALS[label]
    store = scene4["store"]
    bad = _variant(scene4, change)
    before = c.snapshot(store)
    out = tmp_path / "bad"
    err = c.error(c.cli("build", bad, "--store", store, "--profile", w.profile, "--out", out))
    assert err["code"] == code, (label, err)
    if at is not None:  # "位置指向那条绑定": the binding itself or a member of it
        assert err["at"] == at or err["at"].startswith(at + "/"), (label, err)
    assert not out.exists(), f"{label}: the refusal left {out}"
    assert c.snapshot(store) == before, f"{label}: the refusal changed the store"
    good = _variant(scene4, neighbour)  # the legal neighbour: the same scene without the refused combination
    c.ok(c.cli("build", good, "--store", store, "--profile", w.profile, "--out", tmp_path / "good"))
    assert (tmp_path / "good" / "build.json").is_file()


def test_the_candidate_entry_refuses_the_four_binding_build_as_unsupported_before_a_run(world, scene4, tmp_path):
    """G-20 (3): `asrp run --candidate-build` gets no new feature; a build with more than one binding (or a binding on
    an object it does not solve) is refused as `unsupported`, before a run folder or a solver run exists. Its
    behaviour on today's scenes is the T-46 tests' and this file's return-to-neutral test."""
    w = world
    build = tmp_path / "build"
    c.ok(c.cli("build", scene4["revision"], "--store", scene4["store"], "--profile", w.profile, "--out", build))
    motion = tmp_path / "motion.json"
    motion.write_text(json.dumps(ts.trajectory_of_root(root_doc(), ts.LM)), encoding="utf-8")
    journal = tmp_path / "journal"
    runs = tmp_path / "runs"
    err = c.error(c.cli("run", build, motion, "--candidate-build", "--store", scene4["store"], "--runs-dir", runs,
                        "--name", "cold", "--threads", "1", extra_env=spec(w, "candidate4", journal=str(journal))))
    assert err["code"] == "unsupported", err
    assert not runs.exists() or not any(runs.iterdir()), sorted(runs.rglob("*"))
    assert not journal.exists() or not any(journal.iterdir()), "the solver ran"


def test_each_refusal_variant_has_exactly_the_combination_it_is_named_for(scene4):
    """Harness proof for BUILD_REFUSALS, read back from the store: the bad manifest has the refused combination and
    its neighbour does not, and nothing else about the bindings differs."""
    store = scene4["store"]

    def bindings(revision):
        m = manifest_of(store, revision)
        roles = {o["surface_id"]: o["role"] for o in m["objects"]}
        rows = []
        for b in m["display_bindings"]:
            names = json.loads((store / "blobs" / b["blob"]["sha256"]).read_bytes())["names"]
            rows.append((roles[b["surface_id"]], b["base"], tuple(names)))
        return rows

    def duplicates(rows):
        names = [n for _, _, ns in rows for n in ns]
        return len(names) != len(set(names))

    four = bindings(scene4["revision"])
    assert not duplicates(four) and [r[:2] for r in four] == [("tissue", "physics"), ("reference_only", "rest"),
                                                              ("reference_only", "rest"), ("reference_only", "physics")]
    dup = bindings(_variant(scene4, _duplicate_channel))
    assert duplicates(dup) and [r[:2] for r in dup] == [r[:2] for r in four]
    rest = bindings(_variant(scene4, _rest_on_solved_tissue))
    assert rest[0][:2] == ("tissue", "rest") and rest[1:] == four[1:]
    rigid = bindings(_variant(scene4, _binding_on_rigid))
    near = bindings(_variant(scene4, _same_binding_on_a_reference_surface))
    assert rigid[:4] == near[:4] == four and rigid[4] == ("bone", "physics", ("skull_pull",))
    assert near[4] == ("reference_only", "physics", ("skull_pull",)) and not duplicates(rigid + near[4:4])


# --- mutation survivors of slice 4 (2, 11b, 16) ------------------------------------------------------------------------


def test_a_binding_without_base_is_refused_by_build_and_session_create_at_its_base(world, scene4, tmp_path):
    """scene-and-data.md section 1: every `display_bindings` entry declares `base` explicitly ("绝不按对象是否碰巧参与
    求解来猜"). The tissue's entry without `base` (the one entry where a guessed "physics" would even be legal) is
    refused, `invalid` at `scene.json#/display_bindings/0/base`, by build and by session create, and nothing is
    written. The four-binding scene with the member present builds (test_build_and_session_create_carry_...)."""
    w = world
    store = scene4["store"]
    m = copy.deepcopy(scene4["manifest"])
    del m["display_bindings"][0]["base"]
    assert "base" in m["display_bindings"][1] and "base" in scene4["manifest"]["display_bindings"][0]
    bad = write_revision(store, m)
    before = c.snapshot(store)
    for args in (("build", bad, "--store", store, "--profile", w.profile, "--out", tmp_path / "b"),
                 ("session", "create", bad, "--store", store, "--profile", w.profile, "--out", tmp_path / "s",
                  "--threads", "1")):
        err = c.error(c.cli(*args, extra_env=w.env))
        assert (err["code"], err["at"]) == ("invalid", "scene.json#/display_bindings/0/base"), (args[0], err)
        assert not (tmp_path / "b").exists() and not (tmp_path / "s").exists(), args[0]
    assert c.snapshot(store) == before


def _reseal_with_brow_l_renamed(build: Path, new_name: str) -> str:
    """Rename channel brow_l in the brow skin member of a sealed build, then reseal it the way build.json seals itself:
    every reference to that member gets the new bytes' sha256 (and length), and build_id is recomputed over the
    canonical record without it. Returns the new build_id."""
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
    """Mutation survivor 11b. The build.json read-back guard on its own: a sealed four-binding build, hand-edited so
    the brow skin names eye_lid (already the eye_l skin's channel) and resealed, is refused as `invalid` at a
    `build.json#` pointer by both readers of a sealed build: `run --candidate-build` (before its several-bindings
    refusal) and `session advance` on a session whose build was edited the same way (session.json's build_id updated
    too, so only the channel guard stands in the way). Nothing runs and no state is published. The legal neighbour,
    the same reseal with a fresh name, loads: the candidate entry then gives its own `unsupported` refusal."""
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
        assert not journal.exists() or not any(journal.iterdir()), "the solver ran"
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
    assert not journal.exists() or not any(journal.iterdir()), "the solver ran"
    assert not ts.published_states(session)


def test_a_driven_reference_surface_whose_final_stays_at_rest_fails_the_state_and_its_neighbour_publishes(
        world, scene4, bound, tmp_path):
    """Mutation survivor 16 (the 'controls had an effect' gate skipped for surfaces of unsolved objects).
    sessions-and-results.md "分层边界": a segment that drives a bound surface's channel but whose control has no effect
    fails the state; store-and-results-interface.md 2.9 `invalid` row: `checks.json#/surfaces/<surface_id>/layers/
    final`. Here the eye_l reference surface (base rest) gets eye_lid ramped to (1e-16, 0, 0) mm: W @ T is not zero
    (W[0, 0] = 1), but every eye vertex has x = 30 or 31 mm, where the spacing of doubles is 3.6e-15 mm, so rest + W @ T
    rounds back to rest bit for bit: the control drove the surface and had no effect. The state fails with that code
    and pointer, and nothing is published. The neighbour, the same segment ending at (1e-3, 0, 0) mm, publishes with
    final = rest + W[:, 0] (x) row."""
    w = world
    eye = scene4["eye_l"]
    assert np.all(eye["rest"][:, 0] >= 30.0) and np.spacing(30.0) > 2 * 1e-16
    assert np.array_equal(eye["rest"] + np.outer(eye["W"][:, 0], [1e-16, 0, 0]), eye["rest"])  # the premise
    session, parent = bound["session"], bound["root"]["state_id"]
    n = A_END - ROOT_END
    before = ts.published_states(session)
    path = ts.write_segment(tmp_path, "faint.json", ts.segment(ROOT_END, A_END, landmarks={
        "eye_lid": ts.lm_rows([0, 0, 0], [1e-16, 0.0, 0.0], n)}))
    err = c.error(ts.advance(session, parent, path, spec(w, "faint")))
    assert (err["code"], err["at"]) == ("invalid", f"checks.json#/surfaces/{eye['surface']}/layers/final"), err
    assert ts.published_states(session) == before
    rows = ts.lm_rows([0, 0, 0], [1e-3, 0.0, 0.0], n)
    path = ts.write_segment(tmp_path, "visible.json", ts.segment(ROOT_END, A_END, landmarks={"eye_lid": rows}))
    out = c.ok(ts.advance(session, parent, path, spec(w, "visible")))
    d = ts.state_dir(session, out["state_id"])
    got = array(d, streams(d)[eye["surface"], "final"])
    want = np.stack([eye["rest"] + np.outer(eye["W"][:, 0], r) for r in rows[1:]])
    assert got.shape == want.shape and np.abs(got - want).max() <= TOL


def test_a_driven_channel_whose_skin_column_is_all_zero_is_refused_before_solving_and_zero_rows_publish(
        world, scene4, tmp_path):
    """G-21 (GAP_RULINGS.md) and store-and-results-interface.md 3.1 "没有权重的绑定通道": eye_l's skin is rewritten
    with weights [0, 1] on every vertex, so eye_lid pushes no vertex. A child whose eye_lid rows are zero except row 2
    (EYE_END; row 0 zero, so the seam holds) is refused before the solver starts: `invalid` at
    `zero_bad.json#/landmarks/eye_lid/2`, the message says the channel has no weight, the solver journal is empty
    and nothing is published. The legal neighbour, the same skin with eye_lid rows all zero, publishes and leaves the
    eye's final at rest."""
    import test_t47_session as s2

    w = world
    store = scene4["store"]
    eye = scene4["eye_l"]
    m = copy.deepcopy(scene4["manifest"])
    lips = {k: v for k, v in m["display_bindings"][0].items() if k != "base"}
    m["display_bindings"][1] = skin_entry(store, lips, "eye_l", eye["surface"], ["eye_lid", "eye_hold"],
                                          np.array([[0.0, 1.0]] * len(EYE_V)), "rest")
    revision = write_revision(store, m)
    skin = json.loads((store / "blobs" / manifest_of(store, revision)["display_bindings"][1]["blob"]["sha256"])
                      .read_bytes())
    assert skin["names"][0] == "eye_lid" and all(j != 0 for row in skin["weights"] for j, _ in row)  # the premise
    session = tmp_path / "s"
    c.ok(ts.create(revision, store, session, w.env, profile=w.profile))
    root = c.ok(ts.advance(session, "root", ts.write_segment(tmp_path, "root.json", root_doc()), spec(w, "zroot")))
    n = A_END - ROOT_END
    rows = [[0.0, 0.0, 0.0]] * (n + 1)
    bad = [list(r) for r in rows]
    bad[2] = list(EYE_END)
    before = ts.published_states(session)
    journal = tmp_path / "journal"
    path = ts.write_segment(tmp_path, "zero_bad.json", ts.segment(ROOT_END, A_END, landmarks={"eye_lid": bad}))
    err = c.error(ts.advance(session, root["state_id"], path, spec(w, "zero_bad", journal=str(journal))))
    assert (err["code"], err["at"]) == ("invalid", "zero_bad.json#/landmarks/eye_lid/2"), err
    assert re.search(r"weight", err["message"], re.I), err["message"]
    assert s2.calls(journal) == [], "the solver ran"
    assert ts.published_states(session) == before
    ran = tmp_path / "journal_zero"
    path = ts.write_segment(tmp_path, "zero_ok.json", ts.segment(ROOT_END, A_END, landmarks={"eye_lid": rows}))
    out = c.ok(ts.advance(session, root["state_id"], path, spec(w, "zero_ok", journal=str(ran))))
    assert len(s2.calls(ran)) == 1, "the journal does not record a run: the 'no solver run' check above proves nothing"
    d = ts.state_dir(session, out["state_id"])
    got = array(d, streams(d)[eye["surface"], "final"])
    assert np.abs(got - eye["rest"][None]).max() <= TOL
