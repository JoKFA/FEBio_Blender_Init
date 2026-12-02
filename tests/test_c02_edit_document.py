"""C02 / T-44 ticket 013: the Blender add-on's Physics setup gets "Edit parameters". An edit made in file B publishes a
child revision and only B moves to it; file A keeps the parent (spec sections 3, 6 and 7; rulings 37, 38, 39, 54).

The add-on is driven in a headless Blender (tests/blender_c02_edit_document.py); saved files are read by a second
Blender process without the add-on (tests/blender_c02_edit_read.py); files are reopened in fresh Blender processes with
the add-on. Without Blender or FEBio the tests skip with NOT VERIFIED.

ASSUMED ENTRY POINT (the spec names none for editing; another choice is a written change request):
- `bpy.ops.asrp.apply_edits()` applies the pending edits of the open document in the current Blender Scene: it builds
  ONE patch `asrp-scene-patch/1` from the fields whose number differs from the view's value and the labels that differ
  from the view's display name (ruling 38), hands it to ONE `asrp scene edit R --store S --expect-store-id U --patch
  <file|->` subprocess, and sends nothing when nothing differs. A refusal is the operator reporting an error.
- The pending values are held where the Physics setup draws them: drawing ASRP_PT_setup (and panels whose bl_parent_id
  leads to it) draws one `layout.prop(data, name)` per editable view parameter, whose `data` has string attributes
  `owner_id` and `field` equal to the view's parameter row (spec section 4), and one per entity label, whose `data`
  has a string attribute `entity_id`. The test types into these drawn fields (see the driver's docstring); the
  storage type is the add-on's (a FLOAT property is single precision, so the unchanged values below, which are not
  float32 numbers, must still count as unchanged).
- The operator `asrp.apply_edits` is drawn in Physics setup (or its child panels).
- A conflict (spec section 2: the document, binding, U or parent changed before the response) is a refusal whose
  message contains "conflict" (the error code of spec section 2).
- In-memory document id: `asrp_document_id` on the bound Scenes (ruling 54); the binding is observed through what Save
  Copy writes (`asrp_ref`, ticket 012), which leaves memory as it was.
- Dirty: `bpy.data.is_dirty`. Measured on Blender 5.2.1 in --background: it stays False after custom-property writes
  and after an operator with bl_options UNDO, and becomes True after `bpy.ops.ed.undo_push()`.

THE IN-FLIGHT WINDOW (check 2). In --background an operator runs to its end on the main thread while it waits for its
subprocess, so nothing in Blender can change the document or the binding while the commit is in flight except at the
moment the response comes back. The driver reaches that moment deterministically at the subprocess boundary (after the
real `asrp scene edit` exited 0, before the add-on has its stdout) and changes the host there. The core's
ASRP_TEST_BARRIER stages (tests/test_c02_publish_kill.py) are not used: a child held at a barrier blocks on its stdin,
which the add-on owns, and nothing inside Blender could act while it waits. No new barrier stage is named.

Where expected values come from: the store is written here byte for byte (spec section 1); every child R is computed
here from the archived scene.json bytes by the rules of spec section 3 (the declaration regenerated with
`json.dumps(tree, indent=2, ensure_ascii=False, allow_nan=False) + "\\n"` on a real numeric change, value/source
"ours"/note removed in place; labels only in the entity rows) and section 1 (manifest, C, sha256); the frames and
float32 rows from the values written here with struct. The helpers are checked against the constants spec section 8
pins on tests/fixtures/s1. Never from the add-on's or the core's output.
"""

import dataclasses
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import uuid
from pathlib import Path

import cube_scene as cs
import numpy as np
import pytest

from asrp_core import doctor, skinning, tetmesh, trajectory
from asrp_core import scene as scene_module

REPO = Path(__file__).resolve().parents[1]
S1 = REPO / "tests" / "fixtures" / "s1"
DRIVER = REPO / "tests" / "blender_c02_edit_document.py"
READER = REPO / "tests" / "blender_c02_edit_read.py"

# spec section 8, pinned for tests/fixtures/s1
S1_R = "dc84936c4a28aeb2c76ffa4cbe7c0f23178764043ecc2915a94000ba60b35c8b"
S1_TISSUE = (58, 112, "b2a2dfd932a121cd1f3c0a3a4c65e2ae16dfe9f97e63db58b0f8b5b2ab96e680")
S1_INVENTORY = {"jaw.obj": ("reference_mesh", "obj"), "skull.obj": ("reference_mesh", "obj"),
                "tissue.obj": ("reference_mesh", "obj"), "tissue_tet.json": ("preferred_tet_mesh", "asrp-tetmesh/1")}
GROUPS = (("tissue", "soft_tissues"), ("bone", "bones"), ("anchor", "anchors"), ("driver", "drivers"),
          ("attachment", "attachments"))
EVENT_KEYS = {"event_id", "action", "parent_revision", "revision", "time_utc", "actor", "note", "source_hint",
              "source_json_sha256", "warnings"}

# The archive (as tickets 010 and 012 make it): a four-row tissue, two frames, the ticket's values.
O_T, F_T = "tissue.tissue", "surface.tissue.tissue.rest"
BONES = ("bone.skull", "bone.plate")
INVENTORY = {"tissue.obj": ("reference_mesh", "obj"), "tissue_tet.json": ("preferred_tet_mesh", "asrp-tetmesh/1"),
             "skull.obj": ("reference_mesh", "obj"), "plate.obj": ("reference_mesh", "obj"),
             "skin_mm.json": ("landmark_binding", "asrp-skin/1")}
TIE = 1.0 + 3 * 2.0 ** -24
REST = [[0.0, -0.0, 0.0], [2.0, 0.0, 0.0], [1.0, 1.0, 0.0], [TIE, 2.0, 0.0]]
FACES = [[0, 1, 2], [0, 2, 3]]
PLATE = [[5.0, 0.0, 3.0], [6.0, 0.0, 3.0], [6.0, 1.0, 3.0], [5.0, 1.0, 3.0]]
FPS = 30
PHYSICS = [REST, [[0.0, -0.0, 0.5], [2.0, 0.0, 1.0], [1.0, 1.0, 2.0], [TIE, 2.0, 1.5]]]
FINAL = [REST, [[0.0, -0.0, 3.0], [2.0, 0.0, 4.0], [1.0, 1.0, 5.0], [TIE, 2.0, 6.0]]]
CACHE_OF = {"physics": "playback.pc2", "final": "playback_final.pc2"}
PROVENANCE_TEXTS = ("Result from earlier revision", "Result from another revision")

# The editable parameters (spec section 3 / scene_view.is_editable): owner_id, field, path in the v1 declaration.
E = (O_T, "material.E_mpa", ("soft_tissues", 0, "material", "E_mpa"))
NU = (O_T, "material.nu", ("soft_tissues", 0, "material", "nu"))
RHO = (O_T, "material.density_t_per_mm3", ("soft_tissues", 0, "material", "density_t_per_mm3"))
DAMP = ("scene", "solver.damping", ("solver", "damping"))
EDITABLE = {(p[0], p[1]) for p in (E, NU, RHO, DAMP)}
# Start values: not float32 numbers (except damping 0.0), so a single-precision field that is merely loaded from the
# view differs from the view's binary64 value; the sources are not "ours", so an edit visibly changes them.
START = {E: 0.015, NU: 0.45, RHO: 1.06e-9, DAMP: 0.0}
LAB = "lab_setting"
# New values: exact float32 numbers, so whatever field type the add-on uses, the patch carries exactly these.
NEW_E, NEW_DAMP, SIB_E, SIB_DAMP = 0.03125, 0.125, 0.0625, 0.5
DUP = "骨头"  # both bones get this (Chinese) label; Blender then suffixes one object name
LABEL_T = "嘴唇"


# --- independent helpers (standard library) -----------------------------------------------------------------------


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")


def f32(x: float) -> float:
    return struct.unpack("<f", struct.pack("<f", x))[0]


def f32_hex(points) -> str:
    flat = [x for p in points for x in p]
    return struct.pack(f"<{len(flat)}f", *flat).hex()


def f32_rows(hex_text: str) -> list:
    raw = bytes.fromhex(hex_text)
    values = struct.unpack(f"<{len(raw) // 4}f", raw)
    return [list(values[i:i + 3]) for i in range(0, len(values), 3)]


def read_obj(path: Path):
    points, faces = [], []
    for line in path.read_text(encoding="utf-8").splitlines():
        words = line.split()
        if words[:1] == ["v"]:
            points.append([float(x) for x in words[1:4]])
        elif words[:1] == ["f"]:
            faces.append([int(x.split("/")[0]) - 1 for x in words[1:]])
    return points, faces


def fingerprint(points, faces) -> str:
    def u(n):
        return struct.pack("<Q", n)

    raw = b"ASRP-REST-1\0" + u(len(points))
    raw += b"".join(struct.pack("<3d", *(x if x else 0.0 for x in p)) for p in points)
    raw += u(len(faces)) + b"".join(u(len(f)) + b"".join(map(u, f)) for f in faces)
    return sha(raw)


def pc2_bytes(frames) -> bytes:
    head = struct.pack("<12siiffi", b"POINTCACHE2\0", 1, len(frames[0]), 0.0, 1.0, len(frames))
    return head + b"".join(struct.pack("<3f", *p) for frame in frames for p in frame)


def entities(v1: dict, names: dict | None = None) -> list:
    out = []
    for kind, group in GROUPS:
        for row in v1.get(group) or []:
            oid = f"{kind}.{row['name']}"
            out.append({"id": oid, "kind": kind, "legacy_key": row["name"],
                        "display_name": (names or {}).get(oid, row["name"]),
                        "surface_id": f"surface.{oid}.rest" if kind in ("tissue", "bone") else None})
    return out


def blob(data, purpose, fmt):
    return {"purpose": purpose, "format": fmt, "bytes": len(data), "sha256": sha(data)}


def manifest(folder: Path, inventory: dict, names: dict | None = None, declaration: bytes | None = None) -> bytes:
    """Spec section 1's manifest of `folder`; `declaration` replaces the scene blob (an edited child), `names` the
    display names of the entity rows. The entity rows always come from the ORIGINAL declaration's keys."""
    scene = (folder / "scene.json").read_bytes()
    decl = scene if declaration is None else declaration
    files = [{"path": n, "blob": blob((folder / n).read_bytes(), *inventory[n])} for n in sorted(inventory)]
    return canonical({"format": "asrp-v1-revision/1", "scene": blob(decl, "scene_declaration", "asrp-scene/1"),
                      "files": files, "entities": entities(json.loads(scene), names)})


def at(tree, path):
    for k in path:
        tree = tree[k]
    return tree


def edited_declaration(src: bytes, numeric: list) -> bytes:
    """Spec section 3: a Param whose value changes (compared as C(value)) gets the value in place, source "ours", its
    note removed, other keys and order kept; with no numeric change the original bytes stay."""
    tree = json.loads(src)
    changed = False
    for path, value in numeric:
        param = at(tree, path)
        if canonical(param["value"]) == canonical(value):
            continue
        param["value"], param["source"] = value, "ours"
        param.pop("note", None)
        changed = True
    return (json.dumps(tree, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8") if changed else src


def child(arc: dict, numeric: list, names: dict | None = None) -> str:
    """The R of the archive's revision after these numeric edits and labels (independent of the product)."""
    run = arc["run"]
    decl = edited_declaration((run / "scene.json").read_bytes(), numeric)
    return sha(manifest(run, INVENTORY, names, decl))


def is_uuid4(text) -> bool:
    try:
        return isinstance(text, str) and uuid.UUID(text).version == 4 and str(uuid.UUID(text)) == text
    except ValueError:
        return False


def strict(data: bytes):
    def pairs(items):
        keys = [k for k, _ in items]
        assert len(keys) == len(set(keys)), keys
        return dict(items)
    return json.loads(data.decode("utf-8"), object_pairs_hook=pairs)


def store_events(store: Path) -> list:
    """Every event of the store, each checked: canonical, the exact fields, its revision complete in the store."""
    out = []
    h = store / "history"
    for p in sorted(h.glob("*.json")) if h.is_dir() else []:
        data = p.read_bytes()
        e = strict(data)
        assert data == canonical(e) and set(e) == EVENT_KEYS and e["event_id"] == p.stem, p.name
        m = store / "scenes" / e["revision"] / "scene.json"
        assert m.is_file() and sha(m.read_bytes()) == e["revision"], f"event {p.stem}: revision not complete"
        out.append(e)
    return out


def official(store: Path) -> dict:
    return {p.relative_to(store).as_posix(): sha(p.read_bytes()) for p in sorted(store.rglob("*"))
            if p.is_file() and not p.relative_to(store).as_posix().startswith(".stage/")}


def real(path) -> str:
    return os.path.normcase(os.path.realpath(os.fspath(path)))


# --- the archive --------------------------------------------------------------------------------------------------


def _replace(obj, **changes):
    return dataclasses.replace(obj, **changes)


def four_row_scene(folder: Path) -> Path:
    """Ticket 010/012's scene (tissue of four rows, skull and plate bones, two edges, a landmark binding), with the
    four editable Params set to START and the source "lab_setting" with a note."""
    pivot, axis = (1.0, -3.0, 1.0), (1.0, 0.0, 0.0)
    c = cs.write(folder, size=(2.0, 2.0, 1.0), cells=(2, 2, 1), hinge=(pivot, axis), write_k=False, fps=FPS)
    cs._obj(folder / "tissue.obj", REST, FACES)
    cs._obj(folder / "plate.obj", PLATE, FACES)
    obj_sha = tetmesh.file_sha256(folder / "tissue.obj")
    content = tetmesh.save(folder / "tissue_tet.json", tetmesh.TetMesh(c["nodes"], c["tets"]), {
        "units": "mm", "up_axis": "Z", "axes_from_maya": "none: a test box", "mm_per_scene_unit": 1.0,
        "source": {"path": "tissue.obj", "sha256": obj_sha}, "params": {"tool": "tests/test_c02_edit_document.py"}})
    names, eye = ["lm_a", "lm_b"], np.eye(4).ravel().tolist()
    skin = {"format": skinning.FORMAT, "units": "mm", "axes": "test", "convention": "column vectors, row by row",
            "names": names, "rest_world": [eye] * 2, "bind_pre": [eye] * 2, "geom": eye,
            "weights": [[[0, 0.75], [1, 0.25]], [[0, 0.5], [1, 0.5]], [[0, 0.25], [1, 0.75]], [[1, 1.0]]]}
    (folder / "skin_mm.json").write_text(json.dumps(skin), encoding="utf-8", newline="\n")
    s = scene_module.load(folder / "scene.json")

    def ref(name):
        return scene_module.FileRef(name, tetmesh.file_sha256(folder / name))

    tissue = _replace(s.soft_tissues[0], mesh=ref("tissue.obj"), source_obj=scene_module.SourceObj("tissue.obj", obj_sha),
                      tet_mesh=scene_module.TetRef("tissue_tet.json", content))
    bones = [_replace(b, mesh=ref(b.mesh.path)) for b in s.bones]
    atts = [scene_module.Attachment("hold", "tissue", "skull", "hard", scene_module.Param(None, "ours", "test"),
                                    [[0, 1.0], [1, 1.0]]),
            scene_module.Attachment("pull", "tissue", "plate", "spring", scene_module.Param(0.37, "ours", "test"),
                                    [[3, 1.0], [2, 0.0]])]
    s = _replace(s, soft_tissues=[tissue], bones=bones, attachments=atts,
                 landmarks=scene_module.Landmarks(names, [[0.0] * 3] * 2, ref("skin_mm.json")))
    scene_module.write(folder / "scene.json", s)
    tree = json.loads((folder / "scene.json").read_bytes())
    for param, value in START.items():
        at(tree, param[2]).update(value=value, source=LAB, note="lab sheet 3")
    (folder / "scene.json").write_bytes((json.dumps(tree, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
    motion = cs.motion(folder, cs.still(2), fps=FPS)
    t = trajectory.read(motion)
    moves = np.zeros((2, 2, 3))
    moves[1, 0, 0], moves[1, 1, 2] = 1.0, 0.5
    trajectory.write(motion, _replace(t, landmarks={"names": names, "translations_mm": moves.tolist()}))
    return motion


def reseal(run_dir: Path) -> None:
    prov = json.loads((run_dir / "provenance.json").read_text(encoding="utf-8"))
    for name, entry in prov["outputs"].items():
        data = (run_dir / name).read_bytes()
        entry["sha256"], entry["bytes"] = sha(data), len(data)
    (run_dir / "provenance.json").write_text(json.dumps(prov, indent=2) + "\n", encoding="utf-8", newline="\n")


def set_layer(run_dir: Path, layer: str, frames) -> None:
    np.save(run_dir / layer / "display.npy", np.asarray(frames, dtype=np.float64), allow_pickle=False)
    (run_dir / CACHE_OF[layer]).write_bytes(pc2_bytes(frames))


def publish(store: Path, folder: Path) -> tuple[str, str]:
    """One revision of `folder` written into `store` exactly as spec section 1 lays a store out (no event)."""
    store.mkdir(parents=True)
    (store / "store.json").write_bytes(canonical({"format": "asrp-store/1", "store_id": str(uuid.uuid4())}))
    (store / "blobs").mkdir()
    for name in [*INVENTORY, "scene.json"]:
        data = (folder / name).read_bytes()
        (store / "blobs" / sha(data)).write_bytes(data)
    data = manifest(folder, INVENTORY)
    (store / "scenes" / sha(data)).mkdir(parents=True)
    (store / "scenes" / sha(data) / "scene.json").write_bytes(data)
    return json.loads((store / "store.json").read_bytes())["store_id"], sha(data)


def blender_exe() -> Path:
    found = doctor.locate("ASRP_BLENDER", ["blender"], doctor.BLENDER_CANDIDATES)
    if found.path is None:
        pytest.skip(f"NOT VERIFIED: no Blender on this machine ({found.how})")
    return found.path


@pytest.fixture(scope="module")
def archive(tmp_path_factory) -> dict:
    blender_exe()
    try:
        doctor.febio_exe()
    except FileNotFoundError:
        pytest.skip("NOT VERIFIED: FEBio is not installed, the archive (a real old run) cannot be made")
    root = tmp_path_factory.mktemp("c02_edit")
    folder = root / "scene"
    motion = four_row_scene(folder)
    runs = root / "runs"
    proc = subprocess.run([sys.executable, "-m", "asrp_core.cli", "run", str(folder / "scene.json"), str(motion),
                           "--threads", "1", "--runs-dir", str(runs)], cwd=root, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=1800)
    found = sorted(runs.iterdir()) if runs.is_dir() else []
    if proc.returncode != 0 or len(found) != 1:
        pytest.fail(f"SET-UP FAILED (`asrp run`, not the edit):\nstdout: {proc.stdout}\nstderr: {proc.stderr}")
    run_dir = found[0]
    for name in ("results.json", "results-required.json"):
        (run_dir / name).unlink(missing_ok=True)
    set_layer(run_dir, "physics", PHYSICS)
    set_layer(run_dir, "final", FINAL)
    reseal(run_dir)
    store = root / "库 store"
    store_id, revision = publish(store, run_dir)
    return {"root": root, "run": run_dir, "store": store, "store_id": store_id, "R": revision,
            "H": fingerprint(REST, FACES)}


def session_store(arc: dict, where: Path) -> Path:
    """A copy of the archive's store (same U, same R, no event) for one Blender session, so event counts are exact."""
    store = where / "库 store"
    shutil.copytree(arc["store"], store)
    return store


def cli_edit(arc: dict, store: Path, ops: list, tmp: Path) -> str:
    """A sibling edit made through the real core (ticket 004) for a set-up; returns its R, checked independently."""
    tmp.mkdir(parents=True, exist_ok=True)
    patch = tmp / f"patch_{uuid.uuid4().hex[:6]}.json"
    patch.write_text(json.dumps({"format": "asrp-scene-patch/1", "ops": ops}), encoding="utf-8")
    proc = subprocess.run([sys.executable, "-m", "asrp_core.cli", "scene", "edit", arc["R"], "--store", str(store),
                           "--expect-store-id", arc["store_id"], "--patch", str(patch)], cwd=tmp,
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
    if proc.returncode != 0:
        pytest.fail(f"SET-UP FAILED (`asrp scene edit`, ticket 004):\n{proc.stdout}\n{proc.stderr}")
    return json.loads(proc.stdout)["revision"]


# --- running Blender ----------------------------------------------------------------------------------------------


def child_env() -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith("ASRP_")}
    env.update({"ASRP_PROJECT": str(REPO), "PYTHONIOENCODING": "utf-8"})
    return env


def run_script(script: Path, tmp: Path, payload: dict, key: str) -> list:
    tmp.mkdir(parents=True, exist_ok=True)
    spec, result = tmp / f"{key}.json", tmp / f"{key}_result.json"
    result.unlink(missing_ok=True)
    spec.write_text(json.dumps({"result": str(result), **payload}, ensure_ascii=False), encoding="utf-8")
    done = subprocess.run([str(blender_exe()), "--background", "--factory-startup", "--python-exit-code", "1",
                           "--python", str(script), "--", str(spec)], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=1800, cwd=tmp, env=child_env())
    assert done.returncode == 0 and result.is_file(), done.stdout[-4000:] + done.stderr[-4000:]
    return json.loads(result.read_text(encoding="utf-8"))[key]


def run_blender(tmp: Path, steps: list) -> list:
    out = run_script(DRIVER, tmp, {"steps": steps}, "steps")
    assert len(out) == len(steps)
    return out


def read_files(tmp: Path, files: list) -> dict:
    out = run_script(READER, tmp, {"files": [str(f) for f in files]}, "files")
    return {real(f["path"]): f for f in out}


def named(steps: list, keys: list) -> dict:
    return dict(zip(keys, steps, strict=True))


def ok(step: dict) -> dict:
    assert "exception" not in step, step["exception"]
    return step


def done(step: dict, what: str) -> dict:
    ok(step)
    assert step["finished"], f"{what} was refused or failed: {step['error']}"
    return step


def refused(step: dict, what: str) -> dict:
    ok(step)
    assert not step["finished"] and step["error"], f"{what} was not refused: {step}"
    assert "could not be found" not in step["error"], f"the operator does not exist: {step['error']}"
    return step


def refs(entry: dict) -> dict:
    """{scene name: asrp_ref} of a file as the reader saw it (custom or registered property)."""
    assert entry["opened"], entry["error"]
    out = {}
    for s in entry["scenes"]:
        raw = s["props"].get("asrp_ref")
        if raw is None and s["registered"].get("asrp_ref"):
            raw = s["registered"]["asrp_ref"]
        if raw is None:
            continue
        value = json.loads(raw)
        if value is not None:
            out[s["name"]] = value
    return out


def the_ref(entry: dict) -> dict:
    found = refs(entry)
    assert len(found) == 1, f"bound Scenes: {sorted(found)}"
    return next(iter(found.values()))


def one(dump: dict, object_id: str) -> dict:
    found = [o for o in dump["objects"] if o["type"] == "MESH" and o.get("marks", {}).get("asrp_object_id") == object_id]
    assert len(found) == 1, f"{len(found)} objects marked {object_id}: {[o['name'] for o in found]}"
    return found[0]


def enabled_caches(obj: dict) -> list:
    return [m for m in obj["modifiers"] if m["type"] == "MESH_CACHE" and (m["show_viewport"] or m["show_render"])]


def row2(dump: dict) -> list:
    return f32_rows(one(dump, O_T)["eval_local_f32_hex"])[2]


def plays_final(dump: dict, arc: dict, mesh_revision: str, results_revision: str) -> None:
    """The tissue (marked with the open revision) plays the final layer of R_result at frame 1: row 2 at z = 5 mm,
    every row the float32 of FINAL[1]; the receipt beside the cache is of R_result with the same O/F/H."""
    assert dump["frame"] == 1
    t = one(dump, O_T)
    assert (t["marks"].get("asrp_revision"), t["marks"].get("asrp_store_id")) == (mesh_revision, arc["store_id"]), t["marks"]
    assert t["marks"].get("asrp_reference_sha256") == arc["H"] and t["rows"] == [0, 1, 2, 3]
    caches = enabled_caches(t)
    assert len(caches) == 1, f"enabled caches on the tissue: {t['modifiers']}"
    r = caches[0]["file"]["receipt"]
    assert isinstance(r, dict) and (r["revision"], r["object_id"], r["surface_id"], r["layer"], r["reference_sha256"]) == (
        results_revision, O_T, F_T, "final", arc["H"]), r
    assert t["eval_local_f32_hex"] == f32_hex(FINAL[1]), f"evaluated rows {f32_rows(t['eval_local_f32_hex'])}"
    assert row2(dump)[2] == 5.0


def at_rest(dump: dict) -> None:
    t = one(dump, O_T)
    assert not enabled_caches(t), f"a cache still plays on the tissue: {t['modifiers']}"
    assert t["eval_local_f32_hex"] == f32_hex(REST), f"the tissue is not at rest: {f32_rows(t['eval_local_f32_hex'])}"


def patch_of(step: dict) -> dict:
    """The one patch an apply handed to `asrp scene edit`."""
    edits = step["edits"]
    assert len(edits) == 1, f"{len(edits)} `asrp scene edit` processes started: {[e['argv'] for e in edits]}"
    e = edits[0]
    assert e["patch"] is not None, f"the patch could not be observed (--patch file or communicate input): {e['argv']}"
    return json.loads(e["patch"])


def op_set(patch: dict) -> list:
    assert patch.get("format") == "asrp-scene-patch/1" and isinstance(patch.get("ops"), list), patch
    return sorted(canonical(op).decode("utf-8") for op in patch["ops"])


def ops(*items) -> list:
    return sorted(canonical(op).decode("utf-8") for op in items)


def texts(panel: dict, setup_only: bool = True) -> list:
    return [t["text"] for t in panel["texts"] if not setup_only or panel["panels"][t["panel"]]["under_setup"]]


def results_texts(panel: dict) -> list:
    return [t["text"] for t in panel["texts"] if t["panel"].startswith("ASRP_PT_results")]


def open_step(arc: dict, store: Path, revision: str | None = None) -> dict:
    return {"do": "open", "store": str(store), "revision": revision or arc["R"], "store_id": arc["store_id"]}


def attach(arc: dict) -> dict:
    return {"do": "attach", "results": str(arc["run"]), "object_id": O_T, "surface_id": F_T, "layer": "final"}


def set_param(param, value) -> dict:
    return {"do": "set", "owner_id": param[0], "field": param[1], "value": value}


def set_label(entity, label) -> dict:
    return {"do": "set", "entity_id": entity, "label": label}


# --- guards -------------------------------------------------------------------------------------------------------


def test_the_helpers_reproduce_the_pinned_s1_constants_and_the_edit_rule():
    data = manifest(S1, S1_INVENTORY)
    assert (len(data), sha(data)) == (1604, S1_R)
    points, faces = read_obj(S1 / "tissue.obj")
    assert (len(points), len(faces), fingerprint(points, faces)) == S1_TISSUE
    src = b'{"m": {"value": 1, "source": "lab", "note": "n", "x": 2}}\n'
    assert edited_declaration(src, [(("m",), 1)]) == src  # same C(value): original bytes
    assert json.loads(edited_declaration(src, [(("m",), 1.0)])) == {"m": {"value": 1.0, "source": "ours", "x": 2}}
    assert list(json.loads(edited_declaration(src, [(("m",), 2.5)]))["m"]) == ["value", "source", "x"]


def test_the_start_and_new_values_are_what_the_tests_need():
    """Guard: the start values (but damping) are not float32 numbers, so a single-precision field loaded from the
    view differs from the view; the new values are float32 numbers, so the patch can carry them exactly."""
    for param, value in START.items():
        assert (f32(value) != value) == (param is not DAMP), param
    for value in (NEW_E, NEW_DAMP, SIB_E, SIB_DAMP):
        assert f32(value) == value
    assert f32(0.5) == 0.5  # nu = 0.5: out of range (0 <= nu < 0.5), and exact


def test_the_archive_is_what_the_edit_tests_need(archive):
    run = archive["run"]
    for layer, frames in (("physics", PHYSICS), ("final", FINAL)):
        assert np.load(run / layer / "display.npy", allow_pickle=False).tolist() == frames
        assert (run / CACHE_OF[layer]).read_bytes() == pc2_bytes(frames)
    tree = json.loads((run / "scene.json").read_bytes())
    for param, value in START.items():
        assert at(tree, param[2]) == {"value": value, "source": LAB, "note": "lab sheet 3"}, param
    assert [b["name"] for b in tree["bones"]] == ["skull", "plate"]
    assert archive["R"] == sha(manifest(run, INVENTORY)) == sha(manifest(archive["root"] / "scene", INVENTORY))
    r1 = child(archive, [(E[2], NEW_E), (DAMP[2], NEW_DAMP)], dict.fromkeys(BONES, DUP))
    assert len({archive["R"], r1, child(archive, [], {O_T: LABEL_T}), child(archive, [(E[2], NEW_E)])}) == 4


# --- check 1 (and 3): A to B by Save As, edit in B, save, reopen both ---------------------------------------------

MAIN_KEYS = ["open", "attach", "frame", "save_a", "sha_a1", "save_b", "sha_a2", "copy_b_before", "panel_b_r",
             "apply_nothing", "dirty_before", "set_e", "set_damp", "set_skull", "set_plate", "apply", "dirty_after",
             "sha_b_after_apply", "frame_after", "dump_after", "panel_after", "probe_after", "save_b2", "reattach",
             "frame_reattach", "dump_reattach", "panel_reattach", "save_b3", "sha_a3"]


@pytest.fixture(scope="module")
def main(archive) -> dict:
    root = archive["root"] / "main"
    store = session_store(archive, root)
    a, b = root / "a" / "A.blend", root / "b" / "deep" / "B.blend"
    before, probe = b.parent / "B_before_edit.blend", b.parent / "probe" / "after_apply.blend"
    for p in (a, b, probe):
        p.parent.mkdir(parents=True, exist_ok=True)
    steps = [open_step(archive, store), attach(archive), {"do": "frame", "frame": 1},
             {"do": "save", "how": "as", "filepath": str(a)}, {"do": "sha", "path": str(a)},
             {"do": "save", "how": "as", "filepath": str(b)}, {"do": "sha", "path": str(a)},
             {"do": "copy_file", "src": str(b), "dst": str(before)}, {"do": "panel"},
             {"do": "apply"}, {"do": "dirty"},
             set_param(E, NEW_E), set_param(DAMP, NEW_DAMP), set_label(BONES[0], DUP), set_label(BONES[1], DUP),
             {"do": "apply"}, {"do": "dirty"}, {"do": "sha", "path": str(b)},
             {"do": "frame", "frame": 1}, {"do": "dump"}, {"do": "panel"},
             {"do": "save", "how": "copy", "filepath": str(probe)},
             {"do": "save", "how": "save"},
             attach(archive), {"do": "frame", "frame": 1}, {"do": "dump"}, {"do": "panel"},
             {"do": "save", "how": "save"}, {"do": "sha", "path": str(a)}]
    out = named(run_blender(root / "session", steps), MAIN_KEYS)
    out.update(store=store, A=a, B=b, before=before, probe_path=probe, read=None, reopen=None)
    if all("exception" not in out[k] and out[k].get("finished") for k in ("open", "attach", "save_a", "save_b")):
        out["read"] = read_files(root / "read", [a, b, before, probe])
    return out


def ready(main: dict) -> None:
    """The set-up this ticket builds on: Open (009), attach (010), Save As (012)."""
    done(main["open"], "Open (ticket 009)")
    done(main["attach"], "attach_result (ticket 010)")
    done(main["save_a"], "the first save (ticket 012)")
    done(main["save_b"], "Save As B (ticket 012)")


def expected_b(arc: dict) -> str:
    return child(arc, [(E[2], NEW_E), (DAMP[2], NEW_DAMP)], dict.fromkeys(BONES, DUP))


def test_an_apply_with_nothing_changed_publishes_nothing(main, archive):
    """Ruling 38: right after Open every pending value is the view's (0.015, 0.45 and 1.06e-9 are not float32
    numbers); Apply starts no `asrp scene edit` and the store gets no event from it."""
    ready(main)
    step = ok(main["apply_nothing"])
    assert step["edits"] == [], f"Apply with nothing changed started {[e['argv'] for e in step['edits']]}"
    done(main["apply"], "Apply")
    assert len(store_events(main["store"])) == 1, "more than the one real edit reached the store"


def test_one_apply_hands_one_patch_with_only_the_changed_fields(main, archive):
    """Ruling 38: the patch holds exactly the two changed numbers and the two changed labels, nothing for nu,
    density or the unchanged labels; the command names R, the store and its U."""
    ready(main)
    step = done(main["apply"], "Apply")
    assert op_set(patch_of(step)) == ops(
        {"op": "set_material", "id": O_T, "field": "E_mpa", "value": NEW_E},
        {"op": "set_mass_damping", "value": NEW_DAMP},
        {"op": "rename", "id": BONES[0], "display_name": DUP},
        {"op": "rename", "id": BONES[1], "display_name": DUP})
    argv = step["edits"][0]["argv"]
    i = argv.index("edit")
    assert argv[i + 1] == archive["R"] and real(argv[argv.index("--store") + 1]) == real(main["store"]), argv
    assert argv[argv.index("--expect-store-id") + 1] == archive["store_id"], argv


def test_the_edit_publishes_one_child_event_with_the_independent_r(main, archive):
    ready(main)
    done(main["apply"], "Apply")
    events = store_events(main["store"])
    assert len(events) == 1, events
    e = events[0]
    want = expected_b(archive)
    assert (e["action"], e["parent_revision"], e["revision"]) == ("edit", archive["R"], want), e
    assert e["source_hint"] is None and e["source_json_sha256"] is None
    m = json.loads((main["store"] / "scenes" / want / "scene.json").read_bytes())
    rows = {r["id"]: (r["legacy_key"], r["display_name"]) for r in m["entities"]}
    assert rows["bone.skull"] == ("skull", DUP) and rows["bone.plate"] == ("plate", DUP), rows


def test_b_moves_to_the_child_and_a_keeps_the_parent(main, archive):
    """Check 1: read by a second process, A binds U/R with the same bytes as before; B binds the same U and R'."""
    ready(main)
    done(main["save_b3"], "Save of B")
    a1, a2, a3 = (ok(main[k])["sha256"] for k in ("sha_a1", "sha_a2", "sha_a3"))
    assert a1 == a2 == a3, "A's bytes changed after the edit in B"
    ra = the_ref(main["read"][real(main["A"])])
    rb = the_ref(main["read"][real(main["B"])])
    assert (ra["store_id"], ra["revision"]) == (archive["store_id"], archive["R"]), ra
    assert (rb["store_id"], rb["revision"]) == (archive["store_id"], expected_b(archive)), rb
    marks = {o["marks"].get("asrp_object_id"): o["marks"].get("asrp_revision")
             for o in main["read"][real(main["B"])]["objects"] if o["marks"].get("asrp_object_id")}
    assert all(marks.get(oid) == expected_b(archive) for oid in (O_T, *BONES)), marks
    marks_a = {o["marks"].get("asrp_object_id"): o["marks"].get("asrp_revision")
               for o in main["read"][real(main["A"])]["objects"] if o["marks"].get("asrp_object_id")}
    assert all(marks_a.get(oid) == archive["R"] for oid in (O_T, *BONES)), marks_a


def test_the_edit_leaves_b_dirty_and_only_a_manual_save_keeps_it(main, archive):
    """Check 2: after Save As B is clean; Apply makes it dirty and does not write B (same bytes as the copy taken
    before the edit, which still binds R); after Save, B binds R'."""
    ready(main)
    assert ok(main["dirty_before"])["dirty"] is False, "B is dirty after Save As and an Apply with nothing changed"
    done(main["apply"], "Apply")
    assert ok(main["dirty_after"])["dirty"] is True, "B is not dirty after the edit"
    assert ok(main["sha_b_after_apply"])["sha256"] == ok(main["copy_b_before"])["sha256"], "Apply wrote B"
    assert the_ref(main["read"][real(main["before"])])["revision"] == archive["R"]
    done(main["save_b2"], "Save of B")
    assert the_ref(main["read"][real(main["B"])])["revision"] == expected_b(archive)


def test_one_label_on_two_bones_keeps_their_execution_keys(main, archive):
    """Check 1: both bones labelled 骨头 in B; Blender suffixes one object name; each mesh keeps its own id."""
    ready(main)
    done(main["apply"], "Apply")
    for dump in (ok(main["dump_after"])["dump"], ok(main["dump_reattach"])["dump"]):
        names = [one(dump, oid)["name"] for oid in BONES]
        assert all(n.startswith(DUP) for n in names) and names[0] != names[1], names
    saved = {o["marks"].get("asrp_object_id"): o["name"] for o in main["read"][real(main["B"])]["objects"]}
    assert all(saved[oid].startswith(DUP) for oid in BONES) and saved[BONES[0]] != saved[BONES[1]], saved


def test_a_material_edit_clears_the_active_result(main, archive):
    """Check 3: after the material edit the active result is gone: the tissue (marked R') no longer plays at frame
    1, and the binding Save Copy writes has no selection."""
    ready(main)
    done(main["apply"], "Apply")
    dump = ok(main["dump_after"])["dump"]
    assert one(dump, O_T)["marks"].get("asrp_revision") == expected_b(archive)
    at_rest(dump)
    done(main["probe_after"], "Save Copy")
    ref = the_ref(main["read"][real(main["probe_path"])])
    assert ref["revision"] == expected_b(archive) and ref["selection"] is None, ref


def test_the_earlier_result_replays_on_b_s_current_surface(main, archive):
    """Check 1: R's final result, chosen again explicitly, plays on B's current mesh (marked R'), row 2 at z = 5 mm;
    the Results panel names the earlier revision with a short digest; saved B selects R's result."""
    ready(main)
    done(main["reattach"], "attaching R's result to B again")
    plays_final(ok(main["dump_reattach"])["dump"], archive, expected_b(archive), archive["R"])
    t = results_texts(ok(main["panel_reattach"]))
    assert [x for x in t if any(p in x for p in PROVENANCE_TEXTS)] and any(archive["R"][:7] in x for x in t), t
    sel = the_ref(main["read"][real(main["B"])])["selection"]
    assert isinstance(sel, dict) and (sel["revision"], sel["object_id"], sel["layer"]) == (archive["R"], O_T, "final")


def test_the_panel_shows_each_parameter_s_source_and_the_new_labels(main, archive):
    """Check 1: Physics setup shows where each parameter comes from: before the edit the lab's source, after it E and
    damping are "ours" (fewer "lab_setting", more "ours"); the new label is shown; every line fits 34 characters."""
    ready(main)
    done(main["apply"], "Apply")
    before, after = ok(main["panel_b_r"]), ok(main["panel_after"])
    for p in (before, after):
        assert not p["errors"], p["errors"]
        long = [x for x in (t["text"] for t in p["texts"]) if len(x.rstrip()) > 34]
        assert not long, f"lines longer than 34 characters: {long}"
    tb, ta = texts(before), texts(after)
    count = lambda ts, w: sum(w in x for x in ts)  # noqa: E731
    assert count(tb, LAB) > count(ta, LAB) and count(ta, "ours") > count(tb, "ours"), (tb, ta)
    assert any(DUP in x for x in ta), ta


@pytest.fixture(scope="module")
def reopened(main, archive) -> dict:
    ready(main)
    out = {}
    for name in ("A", "B"):
        out[name] = run_blender(archive["root"] / f"reopen_{name}", [
            {"do": "open_file", "filepath": str(main[name])}, {"do": "frame", "frame": 1}, {"do": "dump"},
            {"do": "panel"}])
    return out


def test_reopening_a_and_b_independently(reopened, archive):
    """Check 1: in fresh Blender processes, A plays R's final result on a mesh of R; B shows R' and plays R's
    result on it, reading row 2 at z = 5 mm, with the earlier revision named in Results."""
    a, b = reopened["A"], reopened["B"]
    done(a[0], "File > Open A")
    plays_final(ok(a[2])["dump"], archive, archive["R"], archive["R"])
    done(b[0], "File > Open B")
    plays_final(ok(b[2])["dump"], archive, expected_b(archive), archive["R"])
    t = results_texts(ok(b[3]))
    assert [x for x in t if any(p in x for p in PROVENANCE_TEXTS)] and any(archive["R"][:7] in x for x in t), t
    assert not [x for x in results_texts(ok(a[3])) if any(p in x for p in PROVENANCE_TEXTS)]


# --- check 3: the controls, and a rename-only edit ----------------------------------------------------------------


def test_physics_setup_holds_the_edit_controls_and_stays_closed_by_default(main):
    """Check 3: expanding Physics setup shows one control per editable parameter (exactly the four of spec section
    3), a label control per object, and the Apply operator; Physics setup is closed by default and no panel outside it
    draws an edit control or Apply, so the collapsed default layout does not grow."""
    ready(main)
    p = ok(main["panel_b_r"])
    assert not p["errors"], p["errors"]
    assert "DEFAULT_CLOSED" in p["panels"]["ASRP_PT_setup"]["options"]
    for name, info in p["panels"].items():
        if info["under_setup"] and name != "ASRP_PT_setup":
            assert "DEFAULT_CLOSED" not in info["options"], f"{name}: the controls are behind a second closed panel"
    params = {(o, f): n for o, f, n in p["controls"]["params"]}
    assert set(params) == EDITABLE and set(params.values()) == {1}, params
    labels = {e: n for e, n in p["controls"]["labels"]}
    assert {O_T, *BONES} <= set(labels) and all(labels[e] == 1 for e in (O_T, *BONES)), labels
    applies = [o for o in p["ops"] if o["idname"] == "asrp.apply_edits"]
    assert applies and all(p["panels"][o["panel"]]["under_setup"] for o in applies), applies
    outside = [x for x in p["props"] if not p["panels"][x["panel"]]["under_setup"]
               and (x["owner_id"] is not None or x["entity_id"] is not None)]
    assert not outside, f"edit controls drawn outside Physics setup: {outside}"


SINGLE_KEYS = ["open", "attach", "frame", "label", "apply_label", "frame_l", "dump_l", "set_e", "apply_e", "frame_e",
               "dump_e", "reattach", "frame_r", "dump_r", "set_d", "apply_d", "frame_d", "dump_d", "probe"]


@pytest.fixture(scope="module")
def single(archive) -> dict:
    root = archive["root"] / "single"
    store = session_store(archive, root)
    probe = root / "c" / "C.blend"
    probe.parent.mkdir(parents=True)
    steps = [open_step(archive, store), attach(archive), {"do": "frame", "frame": 1},
             set_label(O_T, LABEL_T), {"do": "apply"}, {"do": "frame", "frame": 1}, {"do": "dump"},
             set_param(E, NEW_E), {"do": "apply"}, {"do": "frame", "frame": 1}, {"do": "dump"},
             attach(archive), {"do": "frame", "frame": 1}, {"do": "dump"},
             set_param(DAMP, NEW_DAMP), {"do": "apply"}, {"do": "frame", "frame": 1}, {"do": "dump"},
             {"do": "save", "how": "copy", "filepath": str(probe)}]
    out = named(run_blender(root / "session", steps), SINGLE_KEYS)
    out.update(store=store, probe_path=probe, read=None)
    if out["probe"].get("finished"):
        out["read"] = read_files(root / "read", [probe])
    return out


def test_a_rename_only_edit_sends_one_op_and_keeps_the_verified_result(single, archive):
    """Check 3 / ruling 38: one changed label sends one rename op; the child is R with only that label; the
    attached result is checked again and still plays (row 2 at z = 5 mm) on the mesh, now marked with the child."""
    done(single["open"], "Open (ticket 009)")
    done(single["attach"], "attach_result (ticket 010)")
    step = done(single["apply_label"], "Apply (rename)")
    assert op_set(patch_of(step)) == ops({"op": "rename", "id": O_T, "display_name": LABEL_T})
    want = child(archive, [], {O_T: LABEL_T})
    events = store_events(single["store"])
    assert [(e["parent_revision"], e["revision"]) for e in events if e["parent_revision"] == archive["R"]] == [
        (archive["R"], want)], events
    plays_final(ok(single["dump_l"])["dump"], archive, want, archive["R"])
    assert one(ok(single["dump_l"])["dump"], O_T)["name"].startswith(LABEL_T)


def test_one_changed_number_sends_one_op_and_clears_the_result(single, archive):
    """Ruling 38 and check 3: then one changed number sends one set_material op from the renamed child; the result is
    no longer active (at rest at frame 1)."""
    done(single["apply_label"], "Apply (rename)")
    step = done(single["apply_e"], "Apply (E)")
    assert op_set(patch_of(step)) == ops({"op": "set_material", "id": O_T, "field": "E_mpa", "value": NEW_E})
    parent = child(archive, [], {O_T: LABEL_T})
    want = child(archive, [(E[2], NEW_E)], {O_T: LABEL_T})
    events = {(e["parent_revision"], e["revision"]) for e in store_events(single["store"])}
    assert (parent, want) in events, events
    at_rest(ok(single["dump_e"])["dump"])


def test_a_damping_edit_clears_the_result_too(single, archive):
    """Coordinator's ruling on check 3: any numeric edit clears the active session, state and selection, damping
    included. R's result chosen again plays on the E child; one changed damping sends one set_mass_damping op; the
    result is no longer active (at rest at frame 1; no selection in what Save Copy writes)."""
    done(single["apply_e"], "Apply (E)")
    parent = child(archive, [(E[2], NEW_E)], {O_T: LABEL_T})
    done(single["reattach"], "attaching R's result again")
    plays_final(ok(single["dump_r"])["dump"], archive, parent, archive["R"])
    step = done(single["apply_d"], "Apply (damping)")
    assert op_set(patch_of(step)) == ops({"op": "set_mass_damping", "value": NEW_DAMP})
    want = child(archive, [(E[2], NEW_E), (DAMP[2], NEW_DAMP)], {O_T: LABEL_T})
    events = {(e["parent_revision"], e["revision"]) for e in store_events(single["store"])}
    assert (parent, want) in events and len(events) == 3, events
    at_rest(ok(single["dump_d"])["dump"])
    ref = the_ref(single["read"][real(single["probe_path"])])
    assert ref["revision"] == want and ref["selection"] is None, ref


# --- check 2: a host change while the commit is in flight ---------------------------------------------------------

CONFLICT_KEYS = ["open", "attach", "frame", "set_e", "apply", "dump", "probe"]


@pytest.fixture(scope="module", params=["document", "binding", "sibling"])
def conflict(request, archive) -> dict:
    case = request.param
    root = archive["root"] / f"conflict_{case}"
    store = session_store(archive, root)
    probe = root / "p" / "probe.blend"
    probe.parent.mkdir(parents=True)
    apply = {"do": "apply", "interfere": case}
    want_binding = archive["R"]
    if case == "binding":
        want_binding = cli_edit(archive, store, [{"op": "set_mass_damping", "value": SIB_DAMP}], root / "setup")
        assert want_binding == child(archive, [(DAMP[2], SIB_DAMP)])
        apply.update(store=str(store), revision=want_binding, store_id=archive["store_id"])
    elif case == "sibling":  # published by the core's own command at the boundary, as another window would
        want_binding = child(archive, [(E[2], SIB_E)])
        patch = root / "sibling_patch.json"
        patch.write_text(json.dumps({"format": "asrp-scene-patch/1", "ops": [
            {"op": "set_material", "id": O_T, "field": "E_mpa", "value": SIB_E}]}), encoding="utf-8")
        apply.update(core=[sys.executable, "-m", "asrp_core.cli"], parent=archive["R"], store=str(store),
                     store_id=archive["store_id"], patch=str(patch))
    steps = [open_step(archive, store), attach(archive), {"do": "frame", "frame": 1}, set_param(E, NEW_E), apply,
             {"do": "dump"}, {"do": "save", "how": "copy", "filepath": str(probe)}]
    out = named(run_blender(root / "session", steps), CONFLICT_KEYS)
    out.update(case=case, store=store, probe_path=probe, want_binding=want_binding, read=None)
    if out["probe"].get("finished"):
        out["read"] = read_files(root / "read", [probe])
    return out


def test_a_host_change_before_the_response_is_a_conflict_and_the_child_stays_published(conflict, archive):
    """Check 2: the document, the binding changes, or another child of the same parent is published (through the core's own
    command, as another window would) and this file's binding moves to it, while the commit is in flight. The
    commit is published (its R inspectable with the store's U), the apply reports conflict, and the host keeps the
    binding it has now: not the published child."""
    done(conflict["open"], "Open (ticket 009)")
    step = refused(conflict["apply"], "Apply")
    assert "conflict" in step["error"].lower(), step["error"]
    assert step["events"] and step["events"][0]["interfere"] == conflict["case"], step["events"]
    if conflict["case"] in ("binding", "sibling"):
        assert step["events"][0]["state"] == ["FINISHED"], f"the interfering operator failed: {step['events']}"
    published = child(archive, [(E[2], NEW_E)])
    events = {(e["parent_revision"], e["revision"]) for e in store_events(conflict["store"])}
    assert (archive["R"], published) in events, events
    proc = subprocess.run([sys.executable, "-m", "asrp_core.cli", "scene", "inspect", published, "--store",
                           str(conflict["store"]), "--expect-store-id", archive["store_id"]], capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=300, cwd=archive["root"])
    assert proc.returncode == 0 and json.loads(proc.stdout)["revision"] == published, proc.stderr
    ref = the_ref(conflict["read"][real(conflict["probe_path"])])
    assert ref["revision"] == conflict["want_binding"] != published, ref
    assert one(ok(conflict["dump"])["dump"], O_T)["marks"].get("asrp_revision") == conflict["want_binding"]


# --- check 2: refused edits change nothing ------------------------------------------------------------------------

REFUSALS = {
    "bad_value": [set_param(NU, 0.5)],
    "bad_second_op": [set_param(E, NEW_E), set_param(NU, 0.5)],
    "control_label": [set_label(O_T, "a‮b")],  # a format character (Cf), ruling 37
    "long_label": [set_label(O_T, "x" * 121)],  # 121 characters, ruling 37
    "blank_label": [set_label(O_T, "   ")],
    "wrong_store": [set_param(E, NEW_E)],
    "fail_exit": [set_param(E, NEW_E)],
    "wrong_response": [set_param(E, NEW_E)],
}
REFUSAL_KEYS = ["open", "attach", "frame", "dump_before", "probe_before", "*sets", "swap", "apply", "unswap", "frame2",
                "dump_after", "probe_after"]


@pytest.fixture(scope="module", params=sorted(REFUSALS))
def refusal(request, archive) -> dict:
    case = request.param
    root = archive["root"] / f"refuse_{case}"
    store = session_store(archive, root)
    other = root / "other store"
    shutil.copytree(store, other)  # same R, another U
    (other / "store.json").write_bytes(canonical({"format": "asrp-store/1", "store_id": str(uuid.uuid4())}))
    p = root / "p"
    p.mkdir()
    swap = {"do": "swap_dirs", "a": str(store), "b": str(other)} if case == "wrong_store" else {"do": "dirty"}
    apply = {"do": "apply", **({"fault": case} if case in ("fail_exit", "wrong_response") else {})}
    sets = REFUSALS[case]
    snap, snap_other = official(store), official(other)
    steps = [open_step(archive, store), attach(archive), {"do": "frame", "frame": 1}, {"do": "dump"},
             {"do": "save", "how": "copy", "filepath": str(p / "before.blend")}, *sets, swap, apply, swap,
             {"do": "frame", "frame": 1}, {"do": "dump"},
             {"do": "save", "how": "copy", "filepath": str(p / "after.blend")}]
    raw = run_blender(root / "session", steps)
    keys = REFUSAL_KEYS[:5] + [f"set{i}" for i in range(len(sets))] + REFUSAL_KEYS[6:]
    out = named(raw, keys)
    out.update(case=case, store=store, other=other, before=snap, other_before=snap_other, read=None)
    if out["probe_after"].get("finished") and out["probe_before"].get("finished"):
        out["read"] = read_files(root / "read", [p / "before.blend", p / "after.blend"])
        out["paths"] = (p / "before.blend", p / "after.blend")
    return out


def test_a_refused_edit_changes_nothing_in_the_host(refusal, archive):
    """Check 2: a bad value, a batch whose second op is bad, a label the core's rule refuses, the store at the path
    holding another U, a failed core response and a response that is not this store's: the apply is refused and the
    host is as before (objects, names, marks, rows, caches, evaluated rows; the binding Save Copy writes)."""
    done(refusal["open"], "Open (ticket 009)")
    done(refusal["attach"], "attach_result (ticket 010)")
    for k in refusal:
        if k.startswith("set") and k[3:].isdigit():
            ok(refusal[k])
    step = refused(refusal["apply"], "Apply")
    if refusal["case"] in ("control_label", "long_label", "blank_label", "wrong_store", "fail_exit", "wrong_response"):
        assert len(step["edits"]) == 1, "the core was not asked (ruling 37: the label rule is the core's)"
    before, after = ok(refusal["dump_before"])["dump"], ok(refusal["dump_after"])["dump"]
    keep = ("name", "type", "marks", "rows", "co_f32_hex", "polygons", "modifiers", "eval_local_f32_hex")
    assert [{k: o.get(k) for k in keep} for o in after["objects"]] == [{k: o.get(k) for k in keep} for o in before["objects"]]
    plays_final(after, archive, archive["R"], archive["R"])
    rb, ra = (the_ref(refusal["read"][real(x)]) for x in refusal["paths"])
    assert ra == rb, f"the binding changed:\nbefore {rb}\nafter  {ra}"


def test_a_refused_edit_publishes_nothing(refusal, archive):
    """Check 2: zero events in both stores (the real one and the one with another U) after a refused batch, a wrong
    expected store or a failed response; only the response that was garbled after a real publish leaves that publish."""
    done(refusal["open"], "Open (ticket 009)")
    refused(refusal["apply"], "Apply")
    if refusal["case"] == "wrong_response":
        events = store_events(refusal["store"])
        assert [(e["parent_revision"], e["revision"]) for e in events] == [(archive["R"], child(archive, [(E[2], NEW_E)]))]
    else:
        assert official(refusal["store"]) == refusal["before"], "the store changed"
    assert official(refusal["other"]) == refusal["other_before"], "the store with another U changed"
