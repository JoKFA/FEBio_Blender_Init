"""C02 / T-44 ticket 010: attach one selected results layer to a scene mesh in Blender, only after every check of spec
section 6 has passed; a result of revision R may be attached to the same reference surface of a later revision R'.

The add-on is driven in a headless Blender (tests/blender_c02_attach.py), as tests/test_c02_open_view.py (ticket 009)
does; without Blender or FEBio on this machine the tests skip with NOT VERIFIED. Everything is read back from
Blender's own data (mesh datablocks, modifiers, the depsgraph's evaluated mesh in local mm) and from the files a
modifier points at, never from what the add-on reports.

ASSUMED ENTRY POINT (the spec names none; one line in the Blender script, so another name is a one-line change
request):
- `bpy.ops.asrp.attach_result(results=<results.json or run folder>, object_id=O, surface_id=F, layer=L)` attaches
  the stream (O, F, L) of that results source to the one instance of O in the current Blender Scene, in the scene
  opened with ticket 009's `bpy.ops.asrp.open_scene(store=, revision=, store_id=)`. The add-on itself asks the core
  (`asrp results inspect`, `asrp results export-playback`, `asrp scene inspect`) for what it needs; where it puts the
  export folder D is its choice. A refusal is the operator reporting an error (CANCELLED) and changing nothing.
- The Mesh Cache modifier points at D/playback.pc2 and D/playback.json lies beside it (spec section 6: D holds
  exactly these two files); the receipt is read from there.
- The Results panel shows the selected layer as drawn operators/properties of the panels named ASRP_PT_results*; the
  cross-revision source line is drawn there as text containing "Result from earlier revision" or "Result from
  another revision" and a short digest of R_result of at least 7 hex characters.
- The add-on starts the core through subprocess.Popen (as today); the fault tests of check 3 damage the export
  folder at that boundary after the real export has exited 0 (the script's docstring lists the faults).

Set-up: a real `asrp run` (FEBio) on a synthetic v1 scene whose tissue display surface is four rows and two triangles
(row 0 holds -0.0, row 3 a binary64 that lies exactly half way between two float32s), two frames, with a landmark
layer; a fixed bone, and a plate bone with another four-row surface (same size, other O/F). Its display arrays are
then set to the ticket's values (row 2: z = 0 at frame 0; 2 mm physics and 5 mm final at frame 1), the caches
rewritten as their float32 and provenance resealed, exactly as tests/test_c02_export_playback.py (ticket 008) does,
so the folder is a self-consistent old run. The store is written here byte for byte (spec section 1) with R (the
run's sealed scene) and a rename-only R' (spec section 3: the scene blob reused, only entity rows change; written by
hand, not by ticket 004). One test makes a material edit R'' with `asrp scene edit` (ticket 004).

Where expected values come from: the frames, rest rows and faces written here; float32 bytes by struct; the PC2 by
the header of spec section 6 and struct; R and the rest fingerprint by the rules of spec sections 1 and 4 with
hashlib (both helpers checked against the constants spec section 8 pins on tests/fixtures/s1). Never from the add-on
or the core.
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
SCRIPT = REPO / "tests" / "blender_c02_attach.py"

# spec section 8, pinned for tests/fixtures/s1
S1_R = "dc84936c4a28aeb2c76ffa4cbe7c0f23178764043ecc2915a94000ba60b35c8b"
S1_TISSUE_H = "b2a2dfd932a121cd1f3c0a3a4c65e2ae16dfe9f97e63db58b0f8b5b2ab96e680"
S1_INVENTORY = {"jaw.obj": ("reference_mesh", "obj"), "skull.obj": ("reference_mesh", "obj"),
                "tissue.obj": ("reference_mesh", "obj"), "tissue_tet.json": ("preferred_tet_mesh", "asrp-tetmesh/1")}
GROUPS = (("tissue", "soft_tissues"), ("bone", "bones"), ("anchor", "anchors"), ("driver", "drivers"),
          ("attachment", "attachments"))

O_T, F_T = "tissue.tissue", "surface.tissue.tissue.rest"
O_P, F_P = "bone.plate", "surface.bone.plate.rest"
INVENTORY = {"tissue.obj": ("reference_mesh", "obj"), "tissue_tet.json": ("preferred_tet_mesh", "asrp-tetmesh/1"),
             "skull.obj": ("reference_mesh", "obj"), "plate.obj": ("reference_mesh", "obj"),
             "skin_mm.json": ("landmark_binding", "asrp-skin/1")}
RENAMES = {O_T: "嘴唇", O_P: "嘴唇"}  # R': two objects with one (Chinese) display name; Blender suffixes one

# The four-row tissue surface. TIE = 1 + 3*2^-24 lies exactly half way between the float32s 1+2^-23 and 1+2^-22;
# round-to-nearest-even gives 1+2^-22, truncation 1+2^-23. Row 0 holds a negative zero.
TIE = 1.0 + 3 * 2.0 ** -24
TIE_F32, TIE_TRUNCATED = 1.0 + 2.0 ** -22, 1.0 + 2.0 ** -23
REST = [[0.0, -0.0, 0.0], [2.0, 0.0, 0.0], [1.0, 1.0, 0.0], [TIE, 2.0, 0.0]]
FACES = [[0, 1, 2], [0, 2, 3]]
PLATE = [[5.0, 0.0, 3.0], [6.0, 0.0, 3.0], [6.0, 1.0, 3.0], [5.0, 1.0, 3.0]]  # the other surface of the same size
FPS = 30
# The ticket's values (spec section 8, third row): row 2 is (1,1,0) at frame 0, physics (1,1,2), final (1,1,5) at 1.
PHYSICS = [REST, [[0.0, -0.0, 0.5], [2.0, 0.0, 1.0], [1.0, 1.0, 2.0], [TIE, 2.0, 1.5]]]
FINAL = [REST, [[0.0, -0.0, 3.0], [2.0, 0.0, 4.0], [1.0, 1.0, 5.0], [TIE, 2.0, 6.0]]]
# A producer that re-triangulates its second frame (spec section 6): rows 1 and 3 rise, so it cuts the quad along the
# 1-3 diagonal; the archive carries only these rows' positions and the one rest connectivity.
PRODUCER = [{"positions": REST, "faces": FACES},
            {"positions": [[0.0, -0.0, 0.0], [2.0, 0.0, 2.5], [1.0, 1.0, 0.0], [TIE, 2.0, 2.5]],
             "faces": [[0, 1, 3], [1, 2, 3]]}]
PC2_HEAD = "<12siiffi"
CACHE_OF = {"physics": "playback.pc2", "final": "playback_final.pc2"}
PROVENANCE_TEXTS = ("Result from earlier revision", "Result from another revision")
LAYER_OPS = ("asrp.attach_result", "asrp.set_layer")  # the two operators the Results panel draws as layer buttons

# <repo>/runs/_playback as it was when this file was collected, i.e. before any test of the session ran
REPO_PLAYBACK = REPO / "runs" / "_playback"


def repo_playback_entries() -> set:
    return {p.name for p in REPO_PLAYBACK.iterdir()} if REPO_PLAYBACK.is_dir() else set()


PLAYBACK_AT_START = repo_playback_entries()


# --- independent helpers (standard library) -----------------------------------------------------------------------


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical(value) -> bytes:
    """Spec section 1, encoding C."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")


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
    """Spec section 4, reference_sha256."""
    def u(n):
        return struct.pack("<Q", n)

    raw = b"ASRP-REST-1\0" + u(len(points))
    raw += b"".join(struct.pack("<3d", *(x if x else 0.0 for x in p)) for p in points)
    raw += u(len(faces)) + b"".join(u(len(f)) + b"".join(map(u, f)) for f in faces)
    return sha(raw)


def f32_hex(points) -> str:
    """The float32 bytes of these rows, each struct.pack('<f') of its binary64 (spec section 6 step 3)."""
    flat = [x for p in points for x in p]
    return struct.pack(f"<{len(flat)}f", *flat).hex()


def f32_rows(hex_text: str) -> list:
    raw = bytes.fromhex(hex_text)
    values = struct.unpack(f"<{len(raw) // 4}f", raw)
    return [list(values[i:i + 3]) for i in range(0, len(values), 3)]


def pc2_bytes(frames, start=0.0, rate=1.0) -> bytes:
    """Spec section 6: <12siiffi (POINTCACHE2\\0, 1, V, start, rate, T), then little-endian f32 per frame/row/xyz."""
    head = struct.pack(PC2_HEAD, b"POINTCACHE2\0", 1, len(frames[0]), start, rate, len(frames))
    return head + b"".join(struct.pack("<3f", *p) for frame in frames for p in frame)


def entities(v1: dict, names: dict | None = None) -> list:
    out = []
    for kind, group in GROUPS:
        for row in v1.get(group) or []:
            oid = f"{kind}.{row['name']}"
            out.append({"id": oid, "kind": kind, "legacy_key": row["name"], "display_name": (names or {}).get(oid, row["name"]),
                        "surface_id": f"surface.{oid}.rest" if kind in ("tissue", "bone") else None})
    return out


def manifest(folder: Path, inventory: dict, names: dict | None = None) -> bytes:
    """The revision manifest of spec section 1 for a v1 folder whose closure is `inventory`."""
    def blob(data, purpose, fmt):
        return {"purpose": purpose, "format": fmt, "bytes": len(data), "sha256": sha(data)}

    scene = (folder / "scene.json").read_bytes()
    files = [{"path": n, "blob": blob((folder / n).read_bytes(), *inventory[n])} for n in sorted(inventory)]
    return canonical({"format": "asrp-v1-revision/1", "scene": blob(scene, "scene_declaration", "asrp-scene/1"),
                      "files": files, "entities": entities(json.loads(scene), names)})


def publish(store: Path, folder: Path, inventory: dict, names: dict | None = None) -> tuple[str, str]:
    """Write one revision of `folder` into `store` exactly as spec section 1 lays a store out; (U, R)."""
    store.mkdir(parents=True, exist_ok=True)
    meta = store / "store.json"
    if not meta.exists():
        meta.write_bytes(canonical({"format": "asrp-store/1", "store_id": str(uuid.uuid4())}))
    store_id = json.loads(meta.read_bytes())["store_id"]
    (store / "blobs").mkdir(exist_ok=True)
    for name in [*inventory, "scene.json"]:
        data = (folder / name).read_bytes()
        (store / "blobs" / sha(data)).write_bytes(data)
    data = manifest(folder, inventory, names)
    revision = sha(data)
    (store / "scenes" / revision).mkdir(parents=True, exist_ok=True)
    (store / "scenes" / revision / "scene.json").write_bytes(data)
    return store_id, revision


def tree(root: Path) -> dict:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


# --- the archive: a real old run with the ticket's values ---------------------------------------------------------


def four_row_scene(folder: Path, plate: bool = True) -> Path:
    """A v1 scene: a 2x2x1 mm tet box whose display surface is the four rows REST (embedded in the box), held hard to
    a fixed skull by rows 0 and 1 and by a spring to a turning plate whose surface is the four rows PLATE; a landmark
    binding of two landmarks; a two-frame motion with landmark translations. Returns the trajectory path.
    plate=False: the same tissue and skull without the plate bone and its spring (the scene has no bone.plate)."""
    pivot, axis = (1.0, -3.0, 1.0), (1.0, 0.0, 0.0)
    c = cs.write(folder, size=(2.0, 2.0, 1.0), cells=(2, 2, 1), hinge=(pivot, axis), write_k=False, fps=FPS)
    cs._obj(folder / "tissue.obj", REST, FACES)
    cs._obj(folder / "plate.obj", PLATE, FACES)
    obj_sha = tetmesh.file_sha256(folder / "tissue.obj")
    content = tetmesh.save(folder / "tissue_tet.json", tetmesh.TetMesh(c["nodes"], c["tets"]), {
        "units": "mm", "up_axis": "Z", "axes_from_maya": "none: a test box", "mm_per_scene_unit": 1.0,
        "source": {"path": "tissue.obj", "sha256": obj_sha}, "params": {"tool": "tests/test_c02_attach.py"}})
    names, eye = ["lm_a", "lm_b"], np.eye(4).ravel().tolist()
    skin = {"format": skinning.FORMAT, "units": "mm", "axes": "test", "convention": "column vectors, row by row",
            "mesh": "tissue", "names": names, "rest_world": [eye] * 2, "bind_pre": [eye] * 2, "geom": eye,
            "weights": [[[0, 0.75], [1, 0.25]], [[0, 0.5], [1, 0.5]], [[0, 0.25], [1, 0.75]], [[1, 1.0]]]}
    (folder / "skin_mm.json").write_text(json.dumps(skin), encoding="utf-8", newline="\n")
    s = scene_module.load(folder / "scene.json")

    def ref(name):
        return scene_module.FileRef(name, tetmesh.file_sha256(folder / name))

    tissue = _replace(s.soft_tissues[0], mesh=ref("tissue.obj"), source_obj=scene_module.SourceObj("tissue.obj", obj_sha),
                      tet_mesh=scene_module.TetRef("tissue_tet.json", content))
    bones = [_replace(b, mesh=ref(b.mesh.path)) for b in s.bones if plate or b.name != "plate"]
    stiff = scene_module.Param(0.37, "ours", "test")
    atts = [scene_module.Attachment("hold", "tissue", "skull", "hard", scene_module.Param(None, "ours", "test"),
                                    [[0, 1.0], [1, 1.0]])]
    if plate:
        atts.append(scene_module.Attachment("pull", "tissue", "plate", "spring", stiff, [[3, 1.0], [2, 0.0]]))
    s = _replace(s, soft_tissues=[tissue], bones=bones, attachments=atts,
                 landmarks=scene_module.Landmarks(names, [[0.0] * 3] * 2, ref("skin_mm.json")))
    scene_module.write(folder / "scene.json", s)
    motion = cs.motion(folder, cs.turn(2, 1, -0.05, pivot, axis), fps=FPS)
    t = trajectory.read(motion)
    moves = np.zeros((2, 2, 3))
    moves[1, 0, 0], moves[1, 1, 2] = 1.0, 0.5
    trajectory.write(motion, _replace(t, landmarks={"names": names, "translations_mm": moves.tolist()}))
    return motion


def _replace(obj, **changes):
    return dataclasses.replace(obj, **changes)


def as_old_run(run_dir: Path) -> None:
    """An old run before its bytes are edited on purpose (ticket 008's helper): a results.json a newer `asrp run`
    may publish, and its marker, would name the old digests."""
    for name in ("results.json", "results-required.json"):
        (run_dir / name).unlink(missing_ok=True)


def reseal(run_dir: Path) -> None:
    """Rewrite provenance.json's digests and lengths of every listed output from the bytes on disk (ticket 008's
    helper), so the run is self-consistent after an edit made on purpose."""
    prov = json.loads((run_dir / "provenance.json").read_text(encoding="utf-8"))
    for name, entry in prov["outputs"].items():
        data = (run_dir / name).read_bytes()
        entry["sha256"], entry["bytes"] = sha(data), len(data)
    (run_dir / "provenance.json").write_text(json.dumps(prov, indent=2) + "\n", encoding="utf-8", newline="\n")


def set_layer(run_dir: Path, layer: str, frames) -> None:
    np.save(run_dir / layer / "display.npy", np.asarray(frames, dtype=np.float64), allow_pickle=False)
    (run_dir / CACHE_OF[layer]).write_bytes(pc2_bytes(frames))


def make_archive(root: Path, plate: bool = True) -> Path:
    folder = root / "scene"
    motion = four_row_scene(folder, plate)
    runs = root / "runs"
    proc = subprocess.run([sys.executable, "-m", "asrp_core.cli", "run", str(folder / "scene.json"), str(motion),
                           "--threads", "1", "--runs-dir", str(runs)], cwd=root, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=1800)
    folders = sorted(runs.iterdir()) if runs.is_dir() else []
    if proc.returncode != 0 or len(folders) != 1:
        pytest.fail(f"SET-UP FAILED (`asrp run`, not the attach):\nstdout: {proc.stdout}\nstderr: {proc.stderr}")
    run_dir = folders[0]
    for layer in ("physics", "final"):
        if not (run_dir / layer / "display.npy").is_file():
            pytest.fail(f"SET-UP FAILED: the run has no {layer} layer: {sorted(p.name for p in run_dir.iterdir())}")
    as_old_run(run_dir)
    set_layer(run_dir, "physics", PHYSICS)
    set_layer(run_dir, "final", FINAL)
    reseal(run_dir)
    return run_dir


def febio_or_skip() -> None:
    try:
        doctor.febio_exe()
    except FileNotFoundError:
        pytest.skip("NOT VERIFIED: FEBio is not installed, the archive (a real old run) cannot be made")


def blender_exe() -> Path:
    found = doctor.locate("ASRP_BLENDER", ["blender"], doctor.BLENDER_CANDIDATES)
    if found.path is None:
        pytest.skip(f"NOT VERIFIED: no Blender on this machine ({found.how})")
    return found.path


@pytest.fixture(scope="module")
def archive(tmp_path_factory) -> dict:
    febio_or_skip()
    tmp = tmp_path_factory.mktemp("c02_attach_archive")
    run_dir = make_archive(tmp)
    retri = tmp / "retri" / run_dir.name
    shutil.copytree(run_dir, retri)
    set_layer(retri, "physics", [f["positions"] for f in PRODUCER])
    reseal(retri)
    store = tmp / "库 store"
    store_id, revision = publish(store, run_dir, INVENTORY)
    store2, renamed = publish(store, run_dir, INVENTORY, RENAMES)
    assert store2 == store_id
    return {"tmp": tmp, "run": run_dir, "retri": retri, "store": store, "store_id": store_id, "R": revision,
            "R2": renamed, "H": fingerprint(REST, FACES), "H_plate": fingerprint(PLATE, FACES)}


# --- running the add-on -------------------------------------------------------------------------------------------


def run_blender(tmp: Path, steps: list[dict]) -> list[dict]:
    tmp.mkdir(parents=True, exist_ok=True)
    spec = tmp / "steps.json"
    result = tmp / "result.json"
    spec.write_text(json.dumps({"result": str(result), "steps": steps}, ensure_ascii=False), encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith("ASRP_")}
    # every export (and a Run's folder) goes under this test's temporary folder, never into <repo>/runs
    env.update({"ASRP_PROJECT": str(REPO), "ASRP_RUNS_DIR": str(tmp / "asrp_runs"), "PYTHONIOENCODING": "utf-8"})
    done = subprocess.run([str(blender_exe()), "--background", "--factory-startup", "--python-exit-code", "1",
                           "--python", str(SCRIPT), "--", str(spec)], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=1800, cwd=tmp, env=env)
    assert done.returncode == 0 and result.is_file(), done.stdout[-4000:] + done.stderr[-4000:]
    out = json.loads(result.read_text(encoding="utf-8"))["steps"]
    assert len(out) == len(steps)
    return out


def ok(step: dict) -> dict:
    assert "exception" not in step, step["exception"]
    return step


def done(step: dict, what: str = "the operator") -> dict:
    assert "exception" not in step, step["exception"]
    assert step["finished"], f"{what} was refused or failed: {step['error']}"
    return step


def refused(step: dict) -> dict:
    assert "exception" not in step, step["exception"]
    assert not step["finished"] and step["error"], f"expected a refusal, got {step}"
    assert "could not be found" not in step["error"], f"the operator does not exist: {step['error']}"
    return step


def one(dump: dict, object_id: str) -> dict:
    found = [o for o in dump["objects"] if o["type"] == "MESH" and o.get("marks", {}).get("asrp_object_id") == object_id]
    assert len(found) == 1, f"{len(found)} objects of scene {dump['scene']} are marked {object_id}: {[o['name'] for o in found]}"
    return found[0]


def caches(obj: dict) -> list:
    return [m for m in obj["modifiers"] if m["type"] == "MESH_CACHE"]


def check_playing(dump: dict, archive: dict, revision: str, layer: str, frame_values, results_revision: str) -> dict:
    """The tissue instance plays exactly one ASRP cache of `layer`: first in the stack, the modifier settings of spec
    section 6, the file the PC2 of that layer bit for bit, the receipt beside it of R_result with the same O/F/H as
    the mesh's marks; the mesh datablock itself still the rest rows and faces, marked with the open revision; the
    evaluated mesh in local mm the frame's float32 rows."""
    t = one(dump, O_T)
    want_marks = {"asrp_store_id": archive["store_id"], "asrp_revision": revision, "asrp_object_id": O_T,
                  "asrp_surface_id": F_T, "asrp_reference_sha256": archive["H"]}
    assert {k: t["marks"].get(k) for k in want_marks} == want_marks, t["marks"]
    assert t["rows"] == [0, 1, 2, 3] and t["co_f32_hex"] == f32_hex(REST) and t["polygons"] == FACES
    mods = caches(t)
    assert len(mods) == 1, f"the tissue has {len(mods)} Mesh Cache modifiers: {t['modifiers']}"
    m = mods[0]
    assert t["modifiers"].index(m) == 0, "the ASRP cache modifier is not first in the stack"
    assert (m["cache_format"], m["deform_mode"], m["time_mode"], m["play_mode"], m["forward_axis"], m["up_axis"]) == (
        "PC2", "OVERWRITE", "FRAME", "SCENE", "POS_Y", "POS_Z"), m
    assert (m["frame_start"], m["frame_scale"]) == (0.0, 1.0), m  # the first absolute frame is 0
    f = m["file"]
    want = pc2_bytes(PHYSICS if layer == "physics" else FINAL)
    assert f["exists"] and f["hex"] == want.hex(), f"the cache is not the {layer} PC2: {f}"
    r = f["receipt"]
    assert isinstance(r, dict), f"no readable playback.json beside the cache: {f}"
    assert (r["format"], r["revision"], r["object_id"], r["surface_id"], r["layer"], r["reference_sha256"]) == (
        "asrp-playback/2", results_revision, O_T, F_T, layer, archive["H"]), r
    assert r["cache"] == {"path": "playback.pc2", "format": "pc2/1", "bytes": len(want), "sha256": sha(want)}, r["cache"]
    assert dump["frame_start"] <= 0 and dump["frame_end"] >= 1, (dump["frame_start"], dump["frame_end"])
    assert dump["fps"] / dump["fps_base"] == FPS, (dump["fps"], dump["fps_base"])
    assert t["eval_local_f32_hex"] == f32_hex(frame_values), (
        f"evaluated rows {f32_rows(t['eval_local_f32_hex'])}, wanted the float32 of {frame_values}")
    return t


KEEP = ("name", "type", "mesh_name", "marks", "attributes", "rows", "co_f32_hex", "polygons", "modifiers",
        "animation", "matrix_world", "eval_local_f32_hex", "eval_polygons")


def state(dump: dict) -> dict:
    """What a refused attach must leave as it was: every object (mesh, marks, rows, modifiers with their settings and
    the bytes of the files they point at, animation, evaluated rows) and the scene's frame and frame range."""
    return {"frame": [dump["frame"], dump["frame_start"], dump["frame_end"], dump["fps"], dump["fps_base"]],
            "objects": [{k: o.get(k) for k in KEEP} for o in dump["objects"]]}


def selection(panel: dict) -> dict:
    """The Results panel's operators (with their properties and pressed state) and properties: the selected layer as
    drawn. Texts are left out: a refusal may say so on screen."""
    assert not panel["errors"], panel["errors"]
    return {"ops": [o for o in panel["ops"] if o["panel"].startswith("ASRP_PT_results")],
            "props": [p for p in panel["props"] if p["panel"].startswith("ASRP_PT_results")]}


def results_texts(panel: dict) -> list:
    return [t["text"] for t in panel["texts"] if t["panel"].startswith("ASRP_PT_results")]


def attach(archive: dict, layer: str, results=None, **extra) -> dict:
    return {"do": "attach", "results": str(results or archive["run"]), "object_id": O_T, "surface_id": F_T,
            "layer": layer, **extra}


def open_step(archive: dict, revision: str) -> dict:
    return {"do": "open", "store": str(archive["store"]), "revision": revision, "store_id": archive["store_id"]}


# --- guards: the helpers and the inputs ---------------------------------------------------------------------------


def test_the_helpers_reproduce_the_pinned_s1_constants():
    assert sha(manifest(S1, S1_INVENTORY)) == S1_R
    points, faces = read_obj(S1 / "tissue.obj")
    assert (len(points), len(faces), fingerprint(points, faces)) == (58, 112, S1_TISSUE_H)
    assert fingerprint([[-0.0, 1.0, 2.0]], [[0, 0, 0]]) == fingerprint([[0.0, 1.0, 2.0]], [[0, 0, 0]])
    assert canonical(json.loads(r'{"z":"唇","a":[1.0,-0.0,1e-7]}')).hex() == \
        "7b2261223a5b312e302c2d302e302c31652d30375d2c227a223a22e59487227d"


def test_the_float32_cases_are_what_they_claim():
    """Guard: TIE rounds to nearest-even (not truncated), -0.0 keeps its sign bit, f32_hex/pc2_bytes write what
    they say; the frames put row 2 at z = 0 / 2 / 5 mm."""
    assert struct.unpack("<f", struct.pack("<f", TIE))[0] == TIE_F32 != TIE_TRUNCATED
    assert TIE_F32 - TIE == TIE - TIE_TRUNCATED  # exactly half way
    assert struct.pack("<f", TIE_TRUNCATED) != struct.pack("<f", TIE)
    assert f32_hex([[-0.0, 0.0, 1.0]]) == "00000080" + "00000000" + "0000803f"
    raw = pc2_bytes(PHYSICS, start=1.0)
    assert len(raw) == 32 + 12 * 2 * 4 and struct.unpack(PC2_HEAD, raw[:32])[1:] == (1, 4, 1.0, 1.0, 2)
    assert struct.unpack_from("<3f", raw, 32 + 12 * (4 + 2)) == (1.0, 1.0, 2.0)
    assert (PHYSICS[0][2], PHYSICS[1][2], FINAL[1][2]) == ([1.0, 1.0, 0.0], [1.0, 1.0, 2.0], [1.0, 1.0, 5.0])
    assert fingerprint(REST, FACES) != fingerprint(PLATE, FACES) and len(REST) == len(PLATE)


def test_the_producer_really_cuts_its_second_frame_another_way():
    """Guard (ticket check 3): the re-triangulating sample's source has another connectivity on frame 1 (another
    diagonal), the same rows, and frame 0 is the rest; it is not a cache that never changed its faces."""
    def edges(faces):
        return {tuple(sorted((f[i], f[(i + 1) % len(f)]))) for f in faces for i in range(len(f))}

    f0, f1 = PRODUCER
    assert f0["faces"] == FACES and f0["positions"] == REST
    assert edges(f1["faces"]) != edges(f0["faces"]) and (0, 2) in edges(f0["faces"]) and (1, 3) in edges(f1["faces"])
    assert len(f1["positions"]) == len(REST) and f1["positions"] != REST


def test_the_archive_is_what_the_attach_tests_need(archive):
    """Guard: a complete old run of four rows and two frames with both layers holding the ticket's values, its caches
    the float32 of its arrays, provenance consistent with the bytes, its OBJ the rest rows (sign of zero kept), R
    equal to that of the source folder, the plate another four-row surface; the old v1 check accepts it."""
    run = archive["run"]
    for layer, frames in (("physics", PHYSICS), ("final", FINAL)):
        arr = np.load(run / layer / "display.npy", allow_pickle=False)
        assert arr.dtype == np.float64 and arr.shape == (2, 4, 3) and arr.tolist() == frames
        assert np.signbit(arr[0, 0, 1])  # -0.0 survived
        assert (run / CACHE_OF[layer]).read_bytes() == pc2_bytes(frames)
    prov = json.loads((run / "provenance.json").read_text(encoding="utf-8"))
    for name, entry in prov["outputs"].items():
        assert entry["sha256"] == sha((run / name).read_bytes()), name
    points, faces = read_obj(run / "tissue.obj")
    assert points == REST and faces == FACES and str(points[0][1]) == "-0.0"
    assert read_obj(run / "plate.obj") == (PLATE, FACES)
    assert archive["R"] == sha(manifest(run, INVENTORY)) == sha(manifest(archive["tmp"] / "scene", INVENTORY))
    assert archive["R2"] != archive["R"]
    rows = json.loads((archive["store"] / "scenes" / archive["R2"] / "scene.json").read_bytes())["entities"]
    assert {r["id"]: r["display_name"] for r in rows if r["id"] in RENAMES} == RENAMES
    proc = subprocess.run([sys.executable, "-m", "asrp_core.cli", "check", str(run / "scene.json")], cwd=archive["tmp"],
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    retri = np.load(archive["retri"] / "physics" / "display.npy", allow_pickle=False)
    assert retri.tolist() == [f["positions"] for f in PRODUCER]


# --- check 1: play both layers, then attach R's cache to the same surface of R' ----------------------------------


@pytest.fixture(scope="module")
def check1(archive, tmp_path_factory) -> dict:
    """Open R; attach physics, read frames 1 and 0; attach final, read frame 1. Open R' (both objects labelled 嘴唇,
    Blender names then swapped so the plate carries the tissue's first name); attach R's physics and final."""
    a = archive
    before = tree(a["run"])
    steps = [{"do": "bystander", "name": "Bystander"},
             open_step(a, a["R"]),
             attach(a, "physics"), {"do": "frame", "frame": 1}, {"do": "dump"},
             {"do": "frame", "frame": 0}, {"do": "dump"}, {"do": "panel"},
             attach(a, "final"), {"do": "frame", "frame": 1}, {"do": "dump"}, {"do": "panel"},
             open_step(a, a["R2"]), {"do": "dump"},
             {"do": "swap_names", "a": O_T, "b": O_P}, {"do": "dump"},
             attach(a, "physics"), {"do": "frame", "frame": 1}, {"do": "dump"}, {"do": "panel"},
             attach(a, "final"), {"do": "frame", "frame": 1}, {"do": "dump"}, {"do": "panel"}]
    out = run_blender(tmp_path_factory.mktemp("c02_attach_check1"), steps)
    keys = ["bystander", "open_r", "att_p", "f1", "p1", "f0", "p0", "panel_p", "att_f", "f1b", "f1_final", "panel_f",
            "open_r2", "r2", "swap", "r2_swapped", "att2_p", "f2", "p2", "panel2_p", "att2_f", "f2b", "f2_final",
            "panel2_f"]
    return {"run_before": before, "run_after": tree(a["run"]), **dict(zip(keys, out, strict=True))}


def test_attaching_physics_then_final_reads_back_z_0_2_5_on_the_evaluated_mesh(archive, check1):
    """Check 1: in Blender, the archive's physics layer gives row 2 z = 2 mm at frame 1 and 0 mm at frame 0 on the
    evaluated mesh in local mm, its final layer 5 mm; every row is the float32 of the archive's value, bit for bit
    (the -0.0 and the half-way value included); one ASRP cache, first in the stack, set as spec section 6 says."""
    done(check1["open_r"], "Open R")
    done(check1["att_p"], "attaching physics")
    t = check_playing(ok(check1["p1"])["dump"], archive, archive["R"], "physics", PHYSICS[1], archive["R"])
    assert f32_rows(t["eval_local_f32_hex"])[2][2] == 2.0
    t0 = check_playing(ok(check1["p0"])["dump"], archive, archive["R"], "physics", PHYSICS[0], archive["R"])
    assert f32_rows(t0["eval_local_f32_hex"])[2][2] == 0.0
    done(check1["att_f"], "switching to final")
    t = check_playing(ok(check1["f1_final"])["dump"], archive, archive["R"], "final", FINAL[1], archive["R"])
    assert f32_rows(t["eval_local_f32_hex"])[2][2] == 5.0


def test_the_cache_goes_on_the_marked_tissue_only_and_the_archive_is_not_written(archive, check1):
    """Check 1: the plate (another surface with the same row count) and the bystander get no cache and keep their
    rows; no file of the archive changes (the export lives elsewhere or is new)."""
    done(check1["att_f"], "switching to final")
    dump = ok(check1["f1_final"])["dump"]
    plate = one(dump, O_P)
    assert not caches(plate) and plate["eval_local_f32_hex"] == f32_hex(PLATE)
    [by] = [o for o in dump["objects"] if o["name"] == "Bystander"]
    assert not by["modifiers"] and not by["marks"]
    after = check1["run_after"]
    assert {k: after.get(k) for k in check1["run_before"]} == check1["run_before"], "the attach changed the archive"


def test_a_same_revision_result_claims_no_other_revision(archive, check1):
    """Check 1 / spec section 6: the result of R on a mesh of R shows no cross-revision source line."""
    done(check1["att_f"], "switching to final")
    for key in ("panel_p", "panel_f"):
        texts = results_texts(ok(check1[key]))
        assert not [t for t in texts if any(p in t for p in PROVENANCE_TEXTS)], texts


def test_after_a_rename_r_cache_plays_on_the_mesh_of_r_prime_by_its_marks(archive, check1):
    """Check 1: after the display names change (R'), R's cache attaches to the current mesh: the mesh stays marked R',
    the receipt is R's, O/F/H agree on mesh, receipt and the independent values. Two objects carry one display name
    and their Blender names are swapped; the cache lands on the datablock marked tissue.tissue, not on the plate that
    now has the tissue's name."""
    done(check1["open_r2"], "Open R'")
    r2 = ok(check1["r2"])["dump"]
    names = {oid: one(r2, oid)["name"] for oid in (O_T, O_P)}
    assert all("嘴唇" in n for n in names.values()) and names[O_T] != names[O_P], names
    swapped = ok(check1["r2_swapped"])["dump"]
    assert one(swapped, O_P)["name"] == names[O_T] and one(swapped, O_T)["name"] == names[O_P]
    done(check1["att2_p"], "attaching R's physics to R'")
    t = check_playing(ok(check1["p2"])["dump"], archive, archive["R2"], "physics", PHYSICS[1], archive["R"])
    assert f32_rows(t["eval_local_f32_hex"])[2][2] == 2.0
    done(check1["att2_f"], "switching R's result to final on R'")
    dump = ok(check1["f2_final"])["dump"]
    t = check_playing(dump, archive, archive["R2"], "final", FINAL[1], archive["R"])
    assert f32_rows(t["eval_local_f32_hex"])[2][2] == 5.0
    plate = one(dump, O_P)
    assert not caches(plate) and plate["eval_local_f32_hex"] == f32_hex(PLATE)


def test_the_results_panel_names_the_earlier_revision(archive, check1):
    """Check 1 / spec section 6: with R's result on R', the Results panel shows "Result from earlier revision" (or
    "another revision") and a short digest of R; every line fits the 34-character limit of tools/check_panel.py."""
    done(check1["att2_f"], "switching R's result to final on R'")
    for key in ("panel2_p", "panel2_f"):
        p = ok(check1[key])
        assert not p["errors"], p["errors"]
        texts = results_texts(p)
        assert [t for t in texts if any(x in t for x in PROVENANCE_TEXTS)], f"no cross-revision source line: {texts}"
        assert any(archive["R"][:7] in t for t in texts), f"no short digest of R ({archive['R'][:7]}): {texts}"
        long = [t for t in (x["text"] for x in p["texts"]) if len(t.rstrip()) > 34]
        assert not long, f"lines longer than 34 characters: {long}"


def test_after_a_material_edit_r_cache_still_attaches(archive, tmp_path):
    """Check 1 ("显示名/材质"): a material edit (`asrp scene edit`, ticket 004) gives R'' with a new scene blob and the
    same OBJ; R's final cache attaches to R'''s mesh, which stays marked R''."""
    a = archive
    patch = tmp_path / "patch.json"
    patch.write_text(json.dumps({"format": "asrp-scene-patch/1", "ops": [
        {"op": "set_material", "id": O_T, "field": "E_mpa", "value": 0.03}]}), encoding="utf-8")
    proc = subprocess.run([sys.executable, "-m", "asrp_core.cli", "scene", "edit", a["R"], "--store", str(a["store"]),
                           "--expect-store-id", a["store_id"], "--patch", str(patch)], cwd=tmp_path,
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
    assert proc.returncode == 0, f"SET-UP FAILED (`asrp scene edit`, ticket 004):\n{proc.stdout}\n{proc.stderr}"
    edited = json.loads(proc.stdout)["revision"]
    old = json.loads((a["store"] / "scenes" / a["R"] / "scene.json").read_bytes())
    new = json.loads((a["store"] / "scenes" / edited / "scene.json").read_bytes())
    assert edited != a["R"] and new["files"] == old["files"] and new["scene"] != old["scene"]  # same OBJ, new scene
    out = run_blender(tmp_path / "blender", [open_step(a, edited), attach(a, "final"), {"do": "frame", "frame": 1},
                                             {"do": "dump"}, {"do": "panel"}])
    done(out[0], "Open R''")
    done(out[1], "attaching R's final to R''")
    check_playing(ok(out[3])["dump"], a, edited, "final", FINAL[1], a["R"])
    texts = results_texts(ok(out[4]))
    assert [t for t in texts if any(x in t for x in PROVENANCE_TEXTS)], texts


# --- check 2: a target that does not match is refused and changes nothing -----------------------------------------

OTHER_U = "7d0f4c9e-3b1a-4f6e-9a2d-5c8b7e6f1a20"
CASES = {
    "same_rows_other_faces": {"how": "faces", "faces": [[0, 1, 2, 3]]},
    "other_object_id": {"how": "mark", "key": "asrp_object_id", "value": "tissue.other"},
    "other_store_id": {"how": "mark", "key": "asrp_store_id", "value": OTHER_U},
    "instance_in_another_scene": None,  # move_to_scene
    "forged_reference_sha256": {"how": "mark", "key": "asrp_reference_sha256", "value": "<plate>"},
    "other_surface_id": {"how": "mark", "key": "asrp_surface_id", "value": F_P},
    "row_attribute_missing": {"how": "drop_rows"},
    "row_attribute_on_faces": {"how": "rows_domain"},
    "row_attribute_two_rows_swapped": {"how": "rows_values", "values": [0, 2, 1, 3]},
    "coordinates_of_two_rows_swapped": {"how": "swap_co", "a": 1, "b": 2},
    "one_coordinate_moved": {"how": "co", "row": 2, "axis": 2, "value": 0.5},
    "rest_diagonal_swapped": {"how": "faces", "faces": [[0, 1, 3], [1, 2, 3]]},
    "first_corner_rotated": {"how": "faces", "faces": [[1, 2, 0], [0, 2, 3]]},
    "winding_reversed": {"how": "faces", "faces": [[0, 2, 1], [0, 3, 2]]},
    "negative_zero_made_positive": {"how": "co", "row": 0, "axis": 1, "value": 0.0},
    "positive_zero_made_negative": {"how": "co", "row": 1, "axis": 1, "value": -0.0},
    "half_way_value_truncated": {"how": "co", "row": 3, "axis": 0, "value": TIE_TRUNCATED},
}
PER_CASE = 10  # steps per case


@pytest.fixture(scope="module")
def refusals(archive, tmp_path_factory) -> dict:
    """Per case: open R', attach R's physics (it plays), go to frame 1, dump, change the target, dump, draw the panel,
    try to switch to final, dump, draw the panel (and the other Blender Scene's state for the scene case)."""
    a = archive
    steps = []
    for name, how in CASES.items():
        if name == "instance_in_another_scene":
            change = {"do": "move_to_scene", "object_id": O_T, "scene": "Other"}
        else:
            change = {"do": "tamper", "object_id": O_T, **how}
            if change.get("value") == "<plate>":
                change["value"] = a["H_plate"]
        # the step after the change and the last step: the other Blender Scene's state, or the panel
        side = {"do": "dump", "scene": "Other"} if name == "instance_in_another_scene" else {"do": "panel"}
        steps += [open_step(a, a["R2"]), attach(a, "physics"), {"do": "frame", "frame": 1}, {"do": "dump"}, change,
                  {"do": "dump"}, dict(side), attach(a, "final"), {"do": "dump"}, dict(side)]
    out = run_blender(tmp_path_factory.mktemp("c02_attach_refusals"), steps)
    keys = ["open", "attach_p", "frame", "playing", "change", "changed", "before2", "attach_f", "after", "after2"]
    return {name: dict(zip(keys, out[i * PER_CASE:(i + 1) * PER_CASE], strict=True)) for i, name in enumerate(CASES)}


@pytest.mark.parametrize("case", list(CASES))
def test_a_target_that_does_not_match_is_refused_and_nothing_changes(archive, refusals, case):
    """Check 2: starting from R's physics playing on R', each change of the target (faces with the same row count,
    another O / U / F mark, a forged H, the row attribute missing / on faces / two rows swapped, coordinates swapped
    or moved with the faces kept, the rest diagonal / first corner / winding changed, the sign of a zero flipped, the
    half-way value truncated instead of rounded, or the instance only in another Blender Scene) makes switching to
    final fail; the old modifier, its file, the frame, the selected layer, the bone animation and the mesh stay."""
    r = refusals[case]
    done(r["open"], "Open R'")
    done(r["attach_p"], "attaching physics (the starting state)")
    playing = ok(r["playing"])["dump"]
    check_playing(playing, archive, archive["R2"], "physics", PHYSICS[1], archive["R"])
    ok(r["change"])
    changed = ok(r["changed"])["dump"]
    assert state(changed) != state(playing), "the test's change did not take"
    refused(r["attach_f"])
    after = ok(r["after"])["dump"]
    assert state(after) == state(changed), "a refused attach changed the scene"
    if case == "instance_in_another_scene":
        assert not [o for o in changed["objects"] if o.get("marks", {}).get("asrp_object_id") == O_T]
        other_before, other_after = ok(r["before2"])["dump"], ok(r["after2"])["dump"]
        assert other_before["scene"] == "Other" and one(other_before, O_T)
        assert state(other_after) == state(other_before), "the instance in the other Blender Scene was changed"
        assert caches(one(other_after, O_T))[0]["file"]["hex"] == pc2_bytes(PHYSICS).hex()
    else:
        assert selection(ok(r["after2"])) == selection(ok(r["before2"])), "the selected layer changed on a refusal"
        name = one(playing, O_T)["name"]  # the tissue by its Blender name (a changed mark may no longer say so)
        [t] = [o for o in after["objects"] if o["name"] == name]
        assert [m["file"]["hex"] for m in caches(t)] == [pc2_bytes(PHYSICS).hex()], "the physics cache was replaced"


# --- check 3: right identity, wrong data; an existing modifier is checked again; re-triangulated source ----------

FAULTS = ["other_layer", "frames", "seconds", "array_sha", "results_sha", "receipt_digest", "pc2_start", "pc2_rate",
          "pc2_counts_swapped", "pc2_version", "pc2_magic", "pc2_length", "pc2_sha", "pc2_frames_swapped"]
PER_FAULT = 7


@pytest.fixture(scope="module")
def faults(archive, tmp_path_factory) -> dict:
    """Per fault: attach R's physics on R' (plays), frame 1, dump, panel, try final with the fault, dump, panel.
    Then final without a fault; the re-triangulated sample; an existing modifier after a mesh change; an existing
    modifier whose cache file lost a bit."""
    a = archive
    steps = [open_step(a, a["R2"])]
    for fault in FAULTS:
        steps += [attach(a, "physics"), {"do": "frame", "frame": 1}, {"do": "dump"}, {"do": "panel"},
                  attach(a, "final", fault=fault), {"do": "dump"}, {"do": "panel"}]
    steps += [attach(a, "final"), {"do": "frame", "frame": 1}, {"do": "dump"},
              # the re-triangulated sample
              attach(a, "physics", results=a["retri"]), {"do": "frame", "frame": 1}, {"do": "dump"},
              {"do": "frame", "frame": 0}, {"do": "dump"},
              # an existing modifier, after the mesh moved one row
              open_step(a, a["R2"]), attach(a, "physics"), {"do": "frame", "frame": 1},
              {"do": "tamper", "object_id": O_T, "how": "co", "row": 2, "axis": 2, "value": 0.5}, {"do": "dump"},
              attach(a, "physics"), {"do": "dump"},
              # an existing modifier whose cache file was changed on disk
              open_step(a, a["R2"]), attach(a, "physics"), {"do": "frame", "frame": 1},
              {"do": "flip_cache_byte", "object_id": O_T}, {"do": "dump"}, attach(a, "physics"), {"do": "dump"}]
    out = run_blender(tmp_path_factory.mktemp("c02_attach_faults"), steps)
    keys = ["attach_p", "frame", "playing", "panel_before", "attach_f", "after", "panel_after"]
    res = {"open": out[0]}
    for i, fault in enumerate(FAULTS):
        res[fault] = dict(zip(keys, out[1 + i * PER_FAULT:1 + (i + 1) * PER_FAULT], strict=True))
    rest = out[1 + len(FAULTS) * PER_FAULT:]
    names = ["final_ok", "final_frame", "final_dump", "retri_attach", "retri_f1", "retri_dump1", "retri_f0",
             "retri_dump0", "mesh_open", "mesh_attach", "mesh_frame", "mesh_tamper", "mesh_changed", "mesh_again",
             "mesh_after", "file_open", "file_attach", "file_frame", "file_flip", "file_changed", "file_again",
             "file_after"]
    res.update(dict(zip(names, rest, strict=True)))
    return res


@pytest.mark.parametrize("fault", FAULTS)
def test_a_receipt_or_cache_that_is_not_the_selection_is_refused(archive, faults, fault):
    """Check 3: what the core hands back has the right identity but the wrong layer, frames, seconds, source array,
    results digest or receipt digest, or a PC2 whose start, rate, length, sha256 or frame order is wrong, or whose
    header has the point and sample counts swapped (same product, same length), another version or another magic
    with the receipt's cache digest recomputed (so only the header check can see them): switching to final is refused (the fault really hit an export), and the playing physics cache, frame, selected layer and
    bone animation stay; the same switch without the fault then succeeds (end of the session)."""
    done(faults["open"], "Open R'")
    r = faults[fault]
    done(r["attach_p"], "attaching physics (the starting state)")
    playing = ok(r["playing"])["dump"]
    check_playing(playing, archive, archive["R2"], "physics", PHYSICS[1], archive["R"])
    step = refused(r["attach_f"])
    assert step["fault_hits"] >= 1, f"no `results export-playback` ran, so the fault never hit: {step['spawned']}"
    assert state(ok(r["after"])["dump"]) == state(playing), "a refused attach changed the scene"
    assert selection(ok(r["panel_after"])) == selection(ok(r["panel_before"])), "the selected layer changed"
    done(faults["final_ok"], "switching to final without a fault")
    check_playing(ok(faults["final_dump"])["dump"], archive, archive["R2"], "final", FINAL[1], archive["R"])


def test_a_source_that_recut_its_second_frame_plays_on_the_rest_connectivity(archive, faults):
    """Check 3: a sample whose source cut its second frame along the other diagonal (proved by a guard), carrying one
    rest and fixed rows, plays: frame 1 reads the source's row positions, the polygons stay the rest's. The evidence
    (both source connectivities and the rows read) is printed."""
    done(faults["retri_attach"], "attaching the re-triangulated sample")
    d1, d0 = ok(faults["retri_dump1"])["dump"], ok(faults["retri_dump0"])["dump"]
    t1, t0 = one(d1, O_T), one(d0, O_T)
    assert t1["eval_local_f32_hex"] == f32_hex(PRODUCER[1]["positions"])
    assert t0["eval_local_f32_hex"] == f32_hex(PRODUCER[0]["positions"])
    assert t1["polygons"] == t1["eval_polygons"] == FACES and t1["marks"]["asrp_revision"] == archive["R2"]
    print(json.dumps({"evidence": "ticket 010 re-triangulated source", "source_faces": [f["faces"] for f in PRODUCER],
                      "rest_faces_on_mesh": t1["polygons"], "rows_read_frame0": f32_rows(t0["eval_local_f32_hex"]),
                      "rows_read_frame1": f32_rows(t1["eval_local_f32_hex"])}))


def test_using_an_existing_modifier_again_checks_the_mesh_again(archive, faults):
    """Check 3: with R's physics already attached, the mesh's row 2 is moved; attaching physics again (the modifier
    exists) is refused and nothing changes."""
    done(faults["mesh_attach"], "attaching physics")
    ok(faults["mesh_tamper"])
    changed = ok(faults["mesh_changed"])["dump"]
    assert f32_rows(one(changed, O_T)["co_f32_hex"])[2][2] == 0.5
    refused(faults["mesh_again"])
    assert state(ok(faults["mesh_after"])["dump"]) == state(changed)


def test_using_an_existing_modifier_again_checks_its_cache_file_again(archive, faults):
    """Check 3: one bit of the cache file the existing modifier points at is flipped on disk; attaching physics
    again either is refused (the damage reported, nothing changed), or ends with the modifier on a file that is the
    physics PC2 bit for bit. It never reports success while the damaged bytes stay attached."""
    done(faults["file_attach"], "attaching physics")
    ok(faults["file_flip"])
    changed = ok(faults["file_changed"])["dump"]
    assert caches(one(changed, O_T))[0]["file"]["hex"] != pc2_bytes(PHYSICS).hex(), "the bit flip did not take"
    again = faults["file_again"]
    assert "exception" not in again, again["exception"]
    after = ok(faults["file_after"])["dump"]
    if again["finished"]:
        check_playing(after, archive, archive["R2"], "physics", PHYSICS[1], archive["R"])
    else:
        refused(again)
        assert state(after) == state(changed)


# --- spec section 6 step 2: a result that names its store attaches only in that store -----------------------------


@pytest.fixture(scope="module")
def two_stores(archive, tmp_path_factory) -> dict:
    """The archive's scene folder published into two new stores A and B (the same revision R, two store ids); a real
    `asrp run R --store A --expect-store-id U_A` (its results.json names U_A). In one Blender session: open R from B,
    attach the archive's physics (an old run without a store id: it plays), frame 1, dump, panel, try the store-A
    run's final, dump, panel; then open R from A and attach the store-A run's physics, frame 1, dump."""
    a = archive
    tmp = tmp_path_factory.mktemp("c02_attach_two_stores")
    source = a["tmp"] / "scene"
    stores = {}
    for key in ("A", "B"):
        u, r = publish(tmp / f"store_{key}", source, INVENTORY)
        stores[key] = {"store": tmp / f"store_{key}", "store_id": u, "R": r}
    runs = tmp / "runs"
    proc = subprocess.run([sys.executable, "-m", "asrp_core.cli", "run", stores["A"]["R"], str(source / "motion.json"),
                           "--store", str(stores["A"]["store"]), "--expect-store-id", stores["A"]["store_id"],
                           "--threads", "1", "--runs-dir", str(runs)], cwd=tmp, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=1800)
    folders = sorted(runs.iterdir()) if runs.is_dir() else []
    if proc.returncode != 0 or len(folders) != 1:
        pytest.fail(f"SET-UP FAILED (`asrp run R --store A`, not the attach):\nstdout: {proc.stdout}\nstderr: {proc.stderr}")
    run_a = folders[0]

    def open_in(key):
        s = stores[key]
        return {"do": "open", "store": str(s["store"]), "revision": s["R"], "store_id": s["store_id"]}

    steps = [open_in("B"), attach(a, "physics"), {"do": "frame", "frame": 1}, {"do": "dump"}, {"do": "panel"},
             attach(a, "final", results=run_a), {"do": "dump"}, {"do": "panel"},
             open_in("A"), attach(a, "physics", results=run_a), {"do": "frame", "frame": 1}, {"do": "dump"}]
    out = run_blender(tmp / "blender", steps)
    keys = ["open_b", "attach_old", "frame_b", "playing", "panel_before", "attach_a_in_b", "after", "panel_after",
            "open_a", "attach_a_in_a", "frame_a", "in_a"]
    return {"stores": stores, "run_a": run_a, **dict(zip(keys, out, strict=True))}


def test_the_two_stores_hold_one_revision_and_the_run_names_store_a(archive, two_stores):
    """Guard: both stores hold the archive's R under two different store ids, and the run's published results name
    store A, so the refusal below is about the store and nothing else."""
    a, b = two_stores["stores"]["A"], two_stores["stores"]["B"]
    assert a["R"] == b["R"] == archive["R"] and a["store_id"] != b["store_id"]
    results = json.loads((two_stores["run_a"] / "results.json").read_text(encoding="utf-8"))
    assert results["scene"]["store_id"] == a["store_id"] and results["scene"]["revision"] == a["R"], results["scene"]


def test_a_result_made_in_another_store_is_refused_and_nothing_changes(archive, two_stores):
    """Spec section 6 step 2: with R opened from store B and the archive's physics playing, the store-A run's result
    of the same R is refused as made in another store; the scene, the playing cache and the selected layer stay."""
    r = two_stores
    u_b = r["stores"]["B"]["store_id"]
    done(r["open_b"], "Open R from store B")
    done(r["attach_old"], "attaching the archive's physics (the starting state)")
    playing = ok(r["playing"])["dump"]
    t = one(playing, O_T)
    assert t["marks"]["asrp_store_id"] == u_b and len(caches(t)) == 1, (t["marks"], t["modifiers"])
    step = refused(r["attach_a_in_b"])
    assert "store" in step["error"].lower(), f"refused for another reason than the store: {step['error']}"
    assert state(ok(r["after"])["dump"]) == state(playing), "a refused attach changed the scene"
    assert selection(ok(r["panel_after"])) == selection(ok(r["panel_before"])), "the selected layer changed"


def test_the_same_result_attaches_in_the_store_it_names(archive, two_stores):
    """Positive control: the same store-A result attached in R opened from store A plays: one cache whose receipt
    names U_A and R, and at frame 1 the evaluated rows are the float32 of the run's own physics array."""
    r = two_stores
    u_a, rev = r["stores"]["A"]["store_id"], r["stores"]["A"]["R"]
    done(r["open_a"], "Open R from store A")
    done(r["attach_a_in_a"], "attaching the store-A run's physics in store A")
    t = one(ok(r["in_a"])["dump"], O_T)
    assert (t["marks"]["asrp_store_id"], t["marks"]["asrp_revision"]) == (u_a, rev), t["marks"]
    [m] = caches(t)
    receipt = m["file"]["receipt"]
    assert isinstance(receipt, dict), m["file"]
    assert (receipt["store_id"], receipt["revision"], receipt["layer"]) == (u_a, rev, "physics"), receipt
    frames = np.load(r["run_a"] / "physics" / "display.npy", allow_pickle=False)
    assert frames.shape == (2, 4, 3)
    assert t["eval_local_f32_hex"] == f32_hex(frames[1].tolist())


# --- spec section 6 step 4: the selection changes whole; what an attach leaves behind -----------------------------


@pytest.fixture(scope="module")
def old_path(archive, tmp_path_factory) -> dict:
    """Open R'; set the state the old Load path leaves (asrp_asset_run = the run folder, asrp_asset_layer = physics);
    a refused attach (a PC2 bit flipped after the export), then a successful attach of final."""
    a = archive
    names = ["asrp_asset_run", "asrp_asset_layer"]
    values = {"asrp_asset_run": str(a["run"]), "asrp_asset_layer": "physics"}
    steps = [open_step(a, a["R2"]), {"do": "set_props", "values": values}, {"do": "props", "names": names},
             {"do": "panel"}, attach(a, "physics", fault="pc2_sha"), {"do": "props", "names": names},
             attach(a, "final"), {"do": "props", "names": names}, {"do": "panel"}]
    out = run_blender(tmp_path_factory.mktemp("c02_attach_old_path"), steps)
    keys = ["open", "set", "props_before", "panel_before", "refused", "props_refused", "attach", "props_after",
            "panel_after"]
    return {"values": values, **dict(zip(keys, out, strict=True))}


def layer_buttons(panel: dict) -> list:
    return [o for o in selection(panel)["ops"] if o["idname"] in LAYER_OPS]


def test_a_successful_attach_leaves_no_old_path_selection_behind(archive, old_path):
    """Spec section 6 step 4: the panel's layer and the selected result change together. After attaching final over
    the old path's state, asrp_asset_run and asrp_asset_layer are empty and the Results panel draws one set of layer
    buttons: the attached result's physics and final (final pressed), no button of the old run."""
    done(old_path["open"], "Open R'")
    assert ok(old_path["props_before"])["props"] == old_path["values"], "the starting state did not take"
    old = [o for o in layer_buttons(ok(old_path["panel_before"])) if o["idname"] == "asrp.set_layer"]
    assert old, "set-up: the panel drew no layer button of the old run, so this test would prove nothing"
    done(old_path["attach"], "attaching final")
    props = ok(old_path["props_after"])["props"]
    assert props == {"asrp_asset_run": "", "asrp_asset_layer": ""}, f"the old path's result is still selected: {props}"
    buttons = layer_buttons(ok(old_path["panel_after"]))
    drawn = [(o["idname"], o["props"].get("layer"), o["depress"]) for o in buttons]
    assert drawn == [("asrp.attach_result", "physics", False), ("asrp.attach_result", "final", True)], drawn


def test_a_refused_attach_leaves_the_old_path_selection_as_it_was(archive, old_path):
    """Spec section 6: a refusal changes nothing; from the old path's state both properties keep their values."""
    done(old_path["open"], "Open R'")
    step = refused(old_path["refused"])
    assert step["fault_hits"] >= 1, f"the fault never hit an export: {step['spawned']}"
    assert ok(old_path["props_refused"])["props"] == old_path["values"]


# --- ruling 46: asrp_order_scope only while a result is attached --------------------------------------------------

LAB_TISSUE = ("tissue.lips", "surface.tissue.lips.rest")  # the lab export's one soft tissue (data/lab_export)


@pytest.fixture(scope="module")
def cleared(tmp_path_factory) -> dict:
    """Open asset (the lab export), a real two-frame `asrp run` of the scene folder it imported (frames 0 and 1 of
    jaw_open_12deg.json), attach its physics layer, then press Run of step 3: the panel's one entry that clears the
    asset's result in place (Open asset / Open scene replace the meshes instead). Cancel, and quit the add-on."""
    febio_or_skip()
    source = REPO / "data" / "lab_export" / "trajectories" / "jaw_open_12deg.json"
    if not source.is_file():
        pytest.skip(f"NOT VERIFIED: no lab export motion {source}")
    tmp = tmp_path_factory.mktemp("c02_attach_cleared")
    t = trajectory.read(source)
    landmarks = dict(t.landmarks, translations_mm=t.landmarks["translations_mm"][:2]) if t.landmarks else t.landmarks
    motion = tmp / "two_frames.json"
    trajectory.write(motion, _replace(t, frames=2, drivers={k: v[:2] for k, v in t.drivers.items()},
                                      landmarks=landmarks, settle_until_frame=None))
    runs = tmp / "lab_runs"
    oid, sid = LAB_TISSUE
    steps = [{"do": "open_asset"},
             {"do": "cli", "args": [sys.executable, "-m", "asrp_core.cli", "run", "<asset_scene>", str(motion),
                                    "--threads", "1", "--runs-dir", str(runs)]},
             {"do": "attach", "results": f"only-child:{runs}", "object_id": oid, "surface_id": sid, "layer": "physics"},
             {"do": "dump"}, {"do": "run_motion"}, {"do": "cancel_run"}, {"do": "dump"}, {"do": "unregister"}]
    out = run_blender(tmp / "blender", steps)
    keys = ["open", "run", "attach", "attached", "clear", "cancel", "after", "quit"]
    return dict(zip(keys, out, strict=True))


def test_clearing_the_result_removes_the_order_scope_and_the_cache(cleared):
    """Ruling 46: with a result attached the lips mesh carries asrp_order_scope and the ASRP cache; once the panel's
    Run has cleared the result, the mesh carries neither."""
    done(cleared["open"], "Open asset")
    run = ok(cleared["run"])
    assert run["returncode"] == 0, f"SET-UP FAILED (`asrp run`, not the attach): {run['stdout']} {run['stderr']}"
    done(cleared["attach"], "attaching the lab run's physics layer")
    lips = one(ok(cleared["attached"])["dump"], LAB_TISSUE[0])
    assert lips["marks"].get("asrp_order_scope") == "archived_reference" and len(caches(lips)) == 1, (
        "set-up: the attach left no order scope or no cache", lips["marks"], lips["modifiers"])
    done(cleared["clear"], "pressing Run (it clears the result before it starts)")
    lips = one(ok(cleared["after"])["dump"], LAB_TISSUE[0])
    assert not caches(lips), f"the cache stayed after the result was cleared: {lips['modifiers']}"
    assert "asrp_order_scope" not in lips["marks"], f"asrp_order_scope stayed after the result was cleared: {lips['marks']}"


# --- a bone the new result does not move keeps no animation of the previous result ------------------------------

INVENTORY_NO_PLATE = {k: v for k, v in INVENTORY.items() if k != "plate.obj"}


@pytest.fixture(scope="module")
def bone_pair(archive, tmp_path_factory) -> dict:
    """A second archive: a real old run of the same tissue and skull without the plate (revision R3, published into
    the same store). Open R' (it has the plate); attach the archive's physics (the plate turns), then R3's physics,
    whose results have no track of bone.plate."""
    a = archive
    tmp = tmp_path_factory.mktemp("c02_attach_no_plate")
    run3 = make_archive(tmp, plate=False)
    store_id, r3 = publish(a["store"], run3, INVENTORY_NO_PLATE)
    assert store_id == a["store_id"]
    steps = [open_step(a, a["R2"]), {"do": "frame", "frame": 1}, {"do": "dump"},
             attach(a, "physics"), {"do": "frame", "frame": 1}, {"do": "dump"},
             attach(a, "physics", results=run3), {"do": "frame", "frame": 1}, {"do": "dump"}]
    out = run_blender(tmp / "blender", steps)
    keys = ["open", "f_open", "opened", "att_a", "f_a", "with_a", "att_b", "f_b", "with_b"]
    return {"run3": run3, "R3": r3, **dict(zip(keys, out, strict=True))}


def test_a_bone_the_new_result_does_not_move_keeps_no_earlier_animation(archive, bone_pair):
    """Spec section 6 step 4: after R3's result (no plate track) replaces the archive's (plate turning), the plate is
    as the open scene left it: no keyframes, and at frame 1 the matrix it had right after Open."""
    done(bone_pair["open"], "Open R'")
    opened = one(ok(bone_pair["opened"])["dump"], O_P)
    done(bone_pair["att_a"], "attaching the archive's physics")
    with_a = one(ok(bone_pair["with_a"])["dump"], O_P)
    assert with_a["animation"] and with_a["matrix_world"] != opened["matrix_world"], (
        "set-up: the first result did not move the plate, so this test would prove nothing")
    done(bone_pair["att_b"], "attaching R3's physics (no plate)")
    with_b = ok(bone_pair["with_b"])["dump"]
    check_playing(with_b, archive, archive["R2"], "physics", PHYSICS[1], bone_pair["R3"])
    plate = one(with_b, O_P)
    assert plate["animation"] == opened["animation"], f"the plate kept the earlier result's keys: {plate['animation']}"
    assert plate["matrix_world"] == opened["matrix_world"], "the plate is not where the open scene put it"


# --- last: nothing of this session in the repository -------------------------------------------------------------


def test_the_session_left_nothing_in_the_repository_runs_folder():
    """Every Blender run of this file exports under its temporary folder: <repo>/runs/_playback holds nothing that was
    not there when the session started (an export or a renamed *.damaged-<hex> folder). Kept last in the file."""
    left = sorted(repo_playback_entries() - PLAYBACK_AT_START)
    assert not left, f"{len(left)} entries left in {REPO_PLAYBACK}: {left[:10]}"
