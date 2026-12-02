"""Shared set-up for the tests of T-44 ticket 011 (tests/test_c02_compare_preview.py, tests/test_c02_addon_boundary.py):
an archived old run of four rows and two frames with the ticket's values, a store holding its revision R and a
rename-only R', synthetic Ziva exports, hand-written old playback packages, and the driver that runs the add-on in a
headless Blender (tests/blender_c02_guard.py).

The archive is made exactly as ticket 010's tests make theirs (tests/test_c02_attach.py on its branch): a real
`asrp run` (FEBio) on a synthetic v1 scene whose tissue display surface is four rows and two triangles, then its display
arrays are set to the ticket's values (row 2: z = 0 at frame 0; 2 mm physics and 5 mm final at frame 1), the caches
rewritten as their float32 and provenance resealed. One difference: the plate's motion is still (identity transforms),
so that a Ziva export with a still jaw is "the same jaw motion" for `asrp compare` (it refuses two different motions).

Where expected values come from: the frames, rest rows and faces written here; float32 bytes by struct; the PC2 by the
header of spec section 6 and struct; R and the rest fingerprint by the rules of spec sections 1 and 4 with hashlib;
the bundle id by spec section 5.2 item 3 with hashlib; the heat distances (0 or 6 mm) by construction. Never from the
add-on or the core.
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
DRIVER_SCRIPT = REPO / "tests" / "blender_c02_guard.py"

# spec section 8, pinned for tests/fixtures/s1
S1_R = "dc84936c4a28aeb2c76ffa4cbe7c0f23178764043ecc2915a94000ba60b35c8b"
S1_TISSUE_H = "b2a2dfd932a121cd1f3c0a3a4c65e2ae16dfe9f97e63db58b0f8b5b2ab96e680"
S1_INVENTORY = {"jaw.obj": ("reference_mesh", "obj"), "skull.obj": ("reference_mesh", "obj"),
                "tissue.obj": ("reference_mesh", "obj"), "tissue_tet.json": ("preferred_tet_mesh", "asrp-tetmesh/1")}
GROUPS = (("tissue", "soft_tissues"), ("bone", "bones"), ("anchor", "anchors"), ("driver", "drivers"),
          ("attachment", "attachments"))

O_T, F_T = "tissue.tissue", "surface.tissue.tissue.rest"
O_P, F_P = "bone.plate", "surface.bone.plate.rest"
O_B, F_B = "bundle.object", "bundle.surface"  # spec 5.2 item 3: ids valid only inside one package
INVENTORY = {"tissue.obj": ("reference_mesh", "obj"), "tissue_tet.json": ("preferred_tet_mesh", "asrp-tetmesh/1"),
             "skull.obj": ("reference_mesh", "obj"), "plate.obj": ("reference_mesh", "obj"),
             "skin_mm.json": ("landmark_binding", "asrp-skin/1")}
RENAMES = {O_T: "嘴唇", O_P: "嘴唇"}  # R': two objects with one (Chinese) display name; Blender suffixes one

# The four-row tissue surface (ticket 010's): TIE lies exactly half way between two float32s, row 0 holds -0.0.
TIE = 1.0 + 3 * 2.0 ** -24
REST = [[0.0, -0.0, 0.0], [2.0, 0.0, 0.0], [1.0, 1.0, 0.0], [TIE, 2.0, 0.0]]
FACES = [[0, 1, 2], [0, 2, 3]]
PLATE = [[5.0, 0.0, 3.0], [6.0, 0.0, 3.0], [6.0, 1.0, 3.0], [5.0, 1.0, 3.0]]  # another surface of the same size
FPS = 30
# spec section 8, third row: row 2 is (1,1,0) at frame 0, physics (1,1,2), final (1,1,5) at frame 1.
PHYSICS = [REST, [[0.0, -0.0, 0.5], [2.0, 0.0, 1.0], [1.0, 1.0, 2.0], [TIE, 2.0, 1.5]]]
FINAL = [REST, [[0.0, -0.0, 3.0], [2.0, 0.0, 4.0], [1.0, 1.0, 5.0], [TIE, 2.0, 6.0]]]
# A producer that re-triangulates its second frame (spec section 6): rows 1 and 3 rise, it cuts along 1-3.
PRODUCER = [{"positions": REST, "faces": FACES},
            {"positions": [[0.0, -0.0, 0.0], [2.0, 0.0, 2.5], [1.0, 1.0, 0.0], [TIE, 2.0, 2.5]],
             "faces": [[0, 1, 3], [1, 2, 3]]}]
PC2_HEAD = "<12siiffi"
CACHE_OF = {"physics": "playback.pc2", "final": "playback_final.pc2"}
HOLD_ROWS = [0, 1]  # attachment "hold": tissue rows 0 and 1, weight 1, to the skull

# The Ziva side: Ziva's vertex v at frame f = ours + (0, 0, d) mm with d either 0 or 6, so each per-vertex distance is
# exactly 0 mm (blue) or at least 5 mm (red) on the fixed scale the panel draws ("Blue 0 mm, red 5 mm or more"); the
# four patterns differ, so a colour set names its layer and frame.
GAP_MM = 6.0
DISTANCES = {"physics": [[6, 0, 0, 0], [0, 6, 0, 6]], "final": [[0, 0, 6, 0], [6, 6, 0, 0]]}
BLUE, RED = (0.0, 0.0, 1.0, 1.0), (1.0, 0.0, 0.0, 1.0)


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
    flat = [x for p in points for x in p]
    return struct.pack(f"<{len(flat)}f", *flat).hex()


def f32(x: float) -> float:
    return struct.unpack("<f", struct.pack("<f", x))[0]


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


def _replace(obj, **changes):
    return dataclasses.replace(obj, **changes)


def four_row_scene(folder: Path) -> Path:
    """Ticket 010's scene (tet box with the four-row display surface REST, held hard to a fixed skull by rows 0 and 1,
    a spring to the plate whose surface is PLATE, two landmarks), with a still plate motion. Returns the trajectory."""
    pivot, axis = (1.0, -3.0, 1.0), (1.0, 0.0, 0.0)
    c = cs.write(folder, size=(2.0, 2.0, 1.0), cells=(2, 2, 1), hinge=(pivot, axis), write_k=False, fps=FPS)
    cs._obj(folder / "tissue.obj", REST, FACES)
    cs._obj(folder / "plate.obj", PLATE, FACES)
    obj_sha = tetmesh.file_sha256(folder / "tissue.obj")
    content = tetmesh.save(folder / "tissue_tet.json", tetmesh.TetMesh(c["nodes"], c["tets"]), {
        "units": "mm", "up_axis": "Z", "axes_from_maya": "none: a test box", "mm_per_scene_unit": 1.0,
        "source": {"path": "tissue.obj", "sha256": obj_sha}, "params": {"tool": "tests/c02_guard_support.py"}})
    names, eye = ["lm_a", "lm_b"], np.eye(4).ravel().tolist()
    # no "mesh" key (an older import's binding): `asrp compare` then finds the lips by topology, exactly one tissue
    # of four rows; with "mesh" it wants a source object called mesh_<name>.obj, which this synthetic scene lacks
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
    stiff = scene_module.Param(0.37, "ours", "test")
    atts = [scene_module.Attachment("hold", "tissue", "skull", "hard", scene_module.Param(None, "ours", "test"),
                                    [[0, 1.0], [1, 1.0]]),
            scene_module.Attachment("pull", "tissue", "plate", "spring", stiff, [[3, 1.0], [2, 0.0]])]
    s = _replace(s, soft_tissues=[tissue], bones=bones, attachments=atts,
                 landmarks=scene_module.Landmarks(names, [[0.0] * 3] * 2, ref("skin_mm.json")))
    scene_module.write(folder / "scene.json", s)
    motion = cs.motion(folder, cs.still(2), fps=FPS)
    t = trajectory.read(motion)
    moves = np.zeros((2, 2, 3))
    moves[1, 0, 0], moves[1, 1, 2] = 1.0, 0.5
    trajectory.write(motion, _replace(t, landmarks={"names": names, "translations_mm": moves.tolist()}))
    return motion


def as_old_run(run_dir: Path) -> None:
    """An old run before its bytes are edited on purpose: a results.json a newer `asrp run` may publish, and its
    marker, would name the old digests."""
    for name in ("results.json", "results-required.json"):
        (run_dir / name).unlink(missing_ok=True)


def reseal(run_dir: Path) -> None:
    """Rewrite provenance.json's digests and lengths of every listed output from the bytes on disk."""
    prov = json.loads((run_dir / "provenance.json").read_text(encoding="utf-8"))
    for name, entry in prov["outputs"].items():
        data = (run_dir / name).read_bytes()
        entry["sha256"], entry["bytes"] = sha(data), len(data)
    (run_dir / "provenance.json").write_text(json.dumps(prov, indent=2) + "\n", encoding="utf-8", newline="\n")


def set_layer(run_dir: Path, layer: str, frames) -> None:
    np.save(run_dir / layer / "display.npy", np.asarray(frames, dtype=np.float64), allow_pickle=False)
    (run_dir / CACHE_OF[layer]).write_bytes(pc2_bytes(frames))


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


def make_archive(root: Path) -> dict:
    """The old run, R and R' in a store; returns the paths and ids."""
    febio_or_skip()
    folder = root / "scene"
    motion = four_row_scene(folder)
    runs = root / "runs"
    proc = subprocess.run([sys.executable, "-m", "asrp_core.cli", "run", str(folder / "scene.json"), str(motion),
                           "--threads", "1", "--runs-dir", str(runs)], cwd=root, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=1800)
    folders = sorted(runs.iterdir()) if runs.is_dir() else []
    if proc.returncode != 0 or len(folders) != 1:
        pytest.fail(f"SET-UP FAILED (`asrp run`, not the add-on):\nstdout: {proc.stdout}\nstderr: {proc.stderr}")
    run_dir = folders[0]
    for layer in ("physics", "final"):
        if not (run_dir / layer / "display.npy").is_file():
            pytest.fail(f"SET-UP FAILED: the run has no {layer} layer: {sorted(p.name for p in run_dir.iterdir())}")
    as_old_run(run_dir)
    set_layer(run_dir, "physics", PHYSICS)
    set_layer(run_dir, "final", FINAL)
    reseal(run_dir)
    store = root / "库 store"
    store_id, revision = publish(store, run_dir, INVENTORY)
    store2, renamed = publish(store, run_dir, INVENTORY, RENAMES)
    assert store2 == store_id
    return {"root": root, "scene": folder, "run": run_dir, "store": store, "store_id": store_id, "R": revision,
            "R2": renamed, "H": fingerprint(REST, FACES), "H_plate": fingerprint(PLATE, FACES)}


def copy_run(archive: dict, dest: Path) -> Path:
    """A copy of the whole archived run folder (spec 5: moving a whole root keeps its identity)."""
    out = dest / archive["run"].name
    shutil.copytree(archive["run"], out)
    return out


def scene_json_bytes(archive: dict) -> set[bytes]:
    """Every scene.json the add-on might read behind the CLI's back: the run's sealed v1 scene, the source folder's,
    and the revision manifests (store/scenes/R/scene.json); their blobs are the same bytes under another name."""
    found = {(archive["run"] / "scene.json").read_bytes(), (archive["scene"] / "scene.json").read_bytes()}
    found |= {p.read_bytes() for p in (archive["store"] / "scenes").rglob("scene.json")}
    return found


# --- Ziva exports -------------------------------------------------------------------------------------------------


def ziva_mm(layer: str) -> list:
    """Ziva's frames of a layer in mm, Z up: ours + (0, 0, d) with d from DISTANCES."""
    ours = PHYSICS if layer == "physics" else FINAL
    return [[[p[0], p[1], p[2] + d] for p, d in zip(frame, DISTANCES[layer][f])] for f, frame in enumerate(ours)]


def ziva_pc2(layer: str) -> bytes:
    """The PC2 a reference package of these frames holds: their float32 (the export stores float32 scene units whose
    axis change to mm Z-up is a negation and a swap, both exact in float32)."""
    return pc2_bytes(ziva_mm(layer))


def make_ziva_export(folder: Path, final: bool = True) -> Path:
    """A Ziva export folder in the machine's format (as tests/test_compare_command.py:make_export writes one) holding
    ziva_mm(physics/final) as scene units (mm_per_scene_unit 1, (x, y, z)_mm = (xs, -zs, ys)), two frames at 30 fps,
    a still jaw. final=False: lips_final does not match its seal, so Ziva's final is unavailable."""
    folder.mkdir(parents=True)
    streams, files = [], {}
    for sid, layer in (("lips_physics", "physics"), ("lips_final", "final")):
        scene_units = [[[x, z, -y] for x, y, z in frame] for frame in ziva_mm(layer)]
        points = np.asarray(scene_units, dtype="<f4")
        (folder / f"{sid}.points.f32").write_bytes(points.tobytes())
        (folder / f"{sid}.obj").write_text("".join(f"v {p[0]!r} {p[1]!r} {p[2]!r}\n" for p in points[0].tolist())
                                           + "f 1 2 3\nf 1 3 4\n", encoding="utf-8", newline="\n")
        digest = sha(points.tobytes()) if (final or layer == "physics") else "0" * 64
        files[f"{sid}.points.f32"] = {"bytes": points.nbytes, "sha256": digest}
        streams.append({"id": sid, "role": layer, "vertices": 4, "topology": "abc", "frames": [0, 1],
                        "rest_obj": f"{sid}.obj", "samples": f"{sid}.points.f32", "topology_varies": True})
    (folder / "session_report.json").write_text(json.dumps({
        "streams": streams, "requested_frames": [0, 1], "fps": 30.0, "linear_unit": "mm"}), encoding="utf-8", newline="\n")
    key = "|head|jaw01"
    (folder / "motion.json").write_text(json.dumps({"frame_ids": [0, 1], "frames": [{key: np.eye(4).ravel().tolist()}] * 2}),
                                        encoding="utf-8", newline="\n")
    data = (folder / "motion.json").read_bytes()
    files["motion.json"] = {"bytes": len(data), "sha256": sha(data)}
    (folder / "seal.json").write_text(json.dumps({"files": files}), encoding="utf-8", newline="\n")
    (folder / "readback_report.json").write_text(json.dumps({"ok": True, "alembic_verified": True, "streams_checked": 2,
                                                             "max_error": 1e-6, "problems": []}), encoding="utf-8", newline="\n")
    return folder


def heat_colours(layer: str, frame: int) -> list:
    """The per-vertex colours of a layer's frame on the panel's fixed scale: 0 mm blue, 5 mm or more red."""
    return [list(RED if d >= 5 else BLUE) for d in DISTANCES[layer][frame]]


# --- old stand-alone packages (asrp-playback/1) ------------------------------------------------------------------


def bundle_package(folder: Path, rest, faces, physics, final=None, fps: float = 24.0) -> Path:
    """An asrp-playback/1 package written with json and struct only (the fields the old writer puts there, as
    tests/test_c02_bundle.py:hand_package writes them); final=None: one layer."""
    folder.mkdir(parents=True, exist_ok=True)
    pb = {"format": "asrp-playback/1", "units": "mm", "fps": fps, "frame_count": len(physics), "node_ids": None,
          "vertices": rest, "faces": faces, "face_materials": [0] * len(faces), "materials": ["tissue"],
          "cache": "playback.pc2", "source": {"feb": "model.feb", "feb_sha256": "0" * 64, "surface": "tissue.obj"}}
    if final is not None:
        pb["versions"] = {"physics": "playback.pc2", "final": "playback_final.pc2"}
        (folder / "playback_final.pc2").write_bytes(pc2_bytes(final))
    (folder / "playback.pc2").write_bytes(pc2_bytes(physics))
    (folder / "playback.json").write_bytes(json.dumps(pb, indent=1).encode("utf-8"))
    return folder


def file_entry(folder: Path, name: str) -> dict:
    """File={path,format,bytes,sha256} of spec 5.1, format by 5.2 (PC2 pc2/1, JSON its own format string)."""
    data = (folder / name).read_bytes()
    fmt = "pc2/1" if name.endswith(".pc2") else json.loads(data.decode("utf-8"))["format"]
    return {"path": name, "format": fmt, "bytes": len(data), "sha256": sha(data)}


def bundle_id(folder: Path) -> str:
    """Spec 5.2 item 3: "legacy-bundle." + SHA256(C(the package's File list sorted by path)); the package evidence is
    playback.json plus the caches it declares."""
    pb = json.loads((folder / "playback.json").read_text(encoding="utf-8"))
    names = sorted({"playback.json", pb.get("cache"), *(pb.get("versions") or {}).values()} - {None})
    return "legacy-bundle." + sha(canonical([file_entry(folder, n) for n in names]))


# --- running the add-on -------------------------------------------------------------------------------------------


def run_blender(tmp: Path, steps: list[dict], script: Path = DRIVER_SCRIPT, timeout: float = 1800) -> list[dict]:
    tmp.mkdir(parents=True, exist_ok=True)
    spec = tmp / "steps.json"
    result = tmp / "result.json"
    spec.write_text(json.dumps({"result": str(result), "steps": steps}, ensure_ascii=False), encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith("ASRP_")}
    # every export (and a Run's folder) goes under this test's temporary folder, never into <repo>/runs
    env.update({"ASRP_PROJECT": str(REPO), "ASRP_RUNS_DIR": str(tmp / "asrp_runs"), "PYTHONIOENCODING": "utf-8"})
    done = subprocess.run([str(blender_exe()), "--background", "--factory-startup", "--python-exit-code", "1",
                           "--python", str(script), "--", str(spec)], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout, cwd=tmp, env=env)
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


def refused(step: dict, what: str = "the operator") -> dict:
    assert "exception" not in step, step["exception"]
    assert not step["finished"] and step["error"], f"{what}: expected a refusal, got {step}"
    assert "could not be found" not in step["error"], f"{what}: the operator does not exist: {step['error']}"
    return step


def instances(dump: dict, object_id: str) -> list:
    """Mesh objects of the dumped scene whose mesh is marked object_id; highlights (point clouds) left out."""
    return [o for o in dump["objects"] if o["type"] == "MESH" and o.get("points") is None
            and o.get("marks", {}).get("asrp_object_id") == object_id]


def one(dump: dict, object_id: str) -> dict:
    found = instances(dump, object_id)
    assert len(found) == 1, f"{len(found)} objects of scene {dump['scene']} are marked {object_id}: {[o['name'] for o in found]}"
    return found[0]


def caches(obj: dict) -> list:
    return [m for m in obj["modifiers"] if m["type"] == "MESH_CACHE"]


def highlights(dump: dict) -> list:
    return [o for o in dump["objects"] if o.get("points") is not None]
