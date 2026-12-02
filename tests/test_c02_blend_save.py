"""C02 / T-44 ticket 012: Blender's own Save, Save As and Save Copy write into the target file a reference that lets
it be reopened on its own: per bound Blender Scene an `asrp_ref`, and a file-level document id (spec section 7, with
section 6 for the marks on meshes and the cache that is saved disabled; rulings 26 and 47).

The add-on is driven in a headless Blender (tests/blender_c02_blend_save.py) through `bpy.ops.wm.save_mainfile` and
`bpy.ops.wm.save_as_mainfile` (with and without copy=True), never by writing a file in advance. Every saved file is
then read by a SECOND Blender process that does not load the add-on (tests/blender_c02_blend_read.py), so what is
checked is what the file on disk holds. Without Blender or FEBio on this machine the tests skip with NOT VERIFIED.

ASSUMED SHAPE AND PLACE (spec section 7 fixes the fields; where it leaves room the choice is stated here, so another
choice is a written change request):
- `asrp_ref` is a custom property of each bound Blender Scene, named "asrp_ref", whose value is a str holding UTF-8
  JSON: exactly {format:"asrp-blend-ref/1", binding_id, store_id, revision, store_hint, session_id, state_id,
  selection}. binding_id is a UUIDv4 string. selection is null or exactly {results_hint, results_sha256,
  subject_kind, subject_id, revision, object_id, surface_id, layer, absolute_frame}.
- store_hint and results_hint are Blender relative paths: "//" followed by a path relative to the folder of the .blend
  they are saved in (either slash, ".." allowed); null when no relative path exists (another Windows drive). The test
  resolves a hint against the saved file's own folder and compares real paths, case-folded.
- results_hint resolves to the run folder given to attach_result, or to a results.json inside it.
- The document id is a second custom property of each bound Scene, "asrp_document_id", a UUIDv4 string, the same on
  every bound Scene of one file. It is already on the bound Scenes in memory after Open, before the first save (spec
  section 7: an unsaved document has its own in-memory id, which the first save keeps).
- "asrp_first_save_owner" (spec section 7, RunJob) is a custom property of the bound Scenes holding the resolved path
  of the file the unnamed document was first saved to; after Save As or Save Copy it is absent, null or empty.
- The cache saved to disk is disabled: every Mesh Cache modifier in a saved file has show_viewport and show_render
  False. In memory, after a successful Save or Save As, it is enabled again (the verified visible layer is restored).
- On File > Open with the add-on registered, its load handler re-checks the saved binding (store found through the
  hint, R, the cache file against its receipt) synchronously, before the next line of the script runs, and enables
  the cache only when every check passes.
- The selection's absolute_frame is an int frame of the run (0 or 1 here); which frame it records is not checked.
- A byte search for paths runs on the file's uncompressed bytes: Blender 5.2 saves zstd-compressed by default
  (measured), and the reading process decompresses with the zstandard module Blender ships.

TEST BARRIER for the third check (the same mechanism as tests/test_c02_publish_kill.py; spec section 8 names the two
stages). The Blender child gets in its environment
    ASRP_TEST_BARRIER       blend_staged or blend_committed. The child stops the first time its save reaches it.
    ASRP_TEST_BARRIER_PIPE  an inherited, writable pipe: on Windows the OS handle value (open it with
                            msvcrt.open_osfhandle), elsewhere the file descriptor number.
At the stage the add-on writes ONE line to that pipe, JSON and a LF, flushed, carrying at least
    {"stage": <name>, "pid": <os.getpid() of the Blender process>, "path": <absolute path, below>}
    blend_staged     path = the temporary .blend that Blender's own save wrote for the target (Blender 5.2 writes
                     "<target>@" in the target's folder), complete and closed; the target is not yet replaced (an
                     existing target still holds its old bytes, a new one does not exist)
    blend_committed  path = the target, just committed with the new bytes; nothing after the commit has run yet
then blocks reading one byte from its standard input (one byte: carry on; end of file: exit at once), and the save
does not go on while it waits. The test kills the process named by "pid" (TerminateProcess / SIGKILL) once it has
the line. Measured on Blender 5.2.1 (this machine): a Save writes "<target>@" and renames it onto the target, and a
Python thread keeps running while Blender writes the file (the GIL is released), so a watcher can see the staged file.

Where expected values come from: the store, R and the rest fingerprint written here by the rules of spec sections 1
and 4 with hashlib (checked against the constants spec section 8 pins on tests/fixtures/s1); UUIDs and paths computed
here with uuid and os.path; the object/surface/layer/revision asked for; sha256 of file bytes read here. The selection's
results_sha256 and subject_id are compared with the receipt playback.json beside the cache the attach installed
(ticket 010's output, not this ticket's).
"""

import ctypes
import dataclasses
import hashlib
import json
import ntpath
import os
import shutil
import struct
import subprocess
import sys
import threading
import uuid
from pathlib import Path

import cube_scene as cs
import numpy as np
import pytest

from asrp_core import doctor, skinning, tetmesh, trajectory
from asrp_core import scene as scene_module

REPO = Path(__file__).resolve().parents[1]
S1 = REPO / "tests" / "fixtures" / "s1"
DRIVER = REPO / "tests" / "blender_c02_blend_save.py"
READER = REPO / "tests" / "blender_c02_blend_read.py"
WINDOWS = sys.platform == "win32"
WAIT_S = 600  # how long a held Blender child may take to reach its stage; only a broken child ever waits this long

# spec section 8, pinned for tests/fixtures/s1
S1_R = "dc84936c4a28aeb2c76ffa4cbe7c0f23178764043ecc2915a94000ba60b35c8b"
S1_MANIFEST_BYTES = 1604
S1_TISSUE = (58, 112, "b2a2dfd932a121cd1f3c0a3a4c65e2ae16dfe9f97e63db58b0f8b5b2ab96e680")
S1_INVENTORY = {"jaw.obj": ("reference_mesh", "obj"), "skull.obj": ("reference_mesh", "obj"),
                "tissue.obj": ("reference_mesh", "obj"), "tissue_tet.json": ("preferred_tet_mesh", "asrp-tetmesh/1")}
GROUPS = (("tissue", "soft_tissues"), ("bone", "bones"), ("anchor", "anchors"), ("driver", "drivers"),
          ("attachment", "attachments"))

# spec section 7
REF_FORMAT = "asrp-blend-ref/1"
REF_KEYS = {"format", "binding_id", "store_id", "revision", "store_hint", "session_id", "state_id", "selection"}
SELECTION_KEYS = {"results_hint", "results_sha256", "subject_kind", "subject_id", "revision", "object_id",
                  "surface_id", "layer", "absolute_frame"}

# The archive (ticket 010's and 011's): four-row tissue, two frames, the ticket's values.
O_T, F_T = "tissue.tissue", "surface.tissue.tissue.rest"
INVENTORY = {"tissue.obj": ("reference_mesh", "obj"), "tissue_tet.json": ("preferred_tet_mesh", "asrp-tetmesh/1"),
             "skull.obj": ("reference_mesh", "obj"), "plate.obj": ("reference_mesh", "obj"),
             "skin_mm.json": ("landmark_binding", "asrp-skin/1")}
TIE = 1.0 + 3 * 2.0 ** -24  # half way between two float32s: a value no other number of this scene has
REST = [[0.0, -0.0, 0.0], [2.0, 0.0, 0.0], [1.0, 1.0, 0.0], [TIE, 2.0, 0.0]]
FACES = [[0, 1, 2], [0, 2, 3]]
PLATE = [[5.0, 0.0, 3.0], [6.0, 0.0, 3.0], [6.0, 1.0, 3.0], [5.0, 1.0, 3.0]]
FPS = 30
PHYSICS = [REST, [[0.0, -0.0, 0.5], [2.0, 0.0, 1.0], [1.0, 1.0, 2.0], [TIE, 2.0, 1.5]]]
FINAL = [REST, [[0.0, -0.0, 3.0], [2.0, 0.0, 4.0], [1.0, 1.0, 5.0], [TIE, 2.0, 6.0]]]
CACHE_OF = {"physics": "playback.pc2", "final": "playback_final.pc2"}
LAYER = "final"  # the layer attached before saving: row 2 is at z = 5 mm in frame 1

# Ruling 47: what may not be kept in a scene custom property after this ticket (participant rows, geometry).
FORBIDDEN_KEYS = {"rows", "participants", "vertices_mm", "vertices", "faces", "polygons"}
GEOMETRY_TEXTS = (repr(TIE), repr(struct.unpack("<f", struct.pack("<f", TIE))[0]))
# The same, as they would appear as JSON text anywhere in a saved file's (uncompressed) bytes.
FORBIDDEN_BYTES = tuple(f'"{k}"'.encode() for k in sorted(FORBIDDEN_KEYS)) + tuple(t.encode() for t in GEOMETRY_TEXTS)

STAGES = ("blend_staged", "blend_committed")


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


def f32_rows(hex_text: str) -> list:
    raw = bytes.fromhex(hex_text)
    values = struct.unpack(f"<{len(raw) // 4}f", raw)
    return [list(values[i:i + 3]) for i in range(0, len(values), 3)]


def f32(x: float) -> float:
    return struct.unpack("<f", struct.pack("<f", x))[0]


def pc2_bytes(frames, start=0.0, rate=1.0) -> bytes:
    head = struct.pack("<12siiffi", b"POINTCACHE2\0", 1, len(frames[0]), start, rate, len(frames))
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
    def blob(data, purpose, fmt):
        return {"purpose": purpose, "format": fmt, "bytes": len(data), "sha256": sha(data)}

    scene = (folder / "scene.json").read_bytes()
    files = [{"path": n, "blob": blob((folder / n).read_bytes(), *inventory[n])} for n in sorted(inventory)]
    return canonical({"format": "asrp-v1-revision/1", "scene": blob(scene, "scene_declaration", "asrp-scene/1"),
                      "files": files, "entities": entities(json.loads(scene), names)})


def publish(store: Path, folder: Path, inventory: dict) -> tuple[str, str]:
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
    data = manifest(folder, inventory)
    revision = sha(data)
    (store / "scenes" / revision).mkdir(parents=True, exist_ok=True)
    (store / "scenes" / revision / "scene.json").write_bytes(data)
    return store_id, revision


def real(path) -> str:
    return os.path.normcase(os.path.realpath(os.fspath(path)))


def resolve_hint(hint, blend: Path) -> str:
    """A Blender relative path "//..." resolved against the folder of the .blend it is saved in."""
    assert isinstance(hint, str) and hint.startswith("//"), f"not a Blender relative path: {hint!r}"
    rest = hint[2:]
    assert rest and not ntpath.splitdrive(rest)[0] and not rest.startswith(("/", "\\")), f"not relative: {hint!r}"
    return real(blend.parent / rest)


def is_uuid4(text) -> bool:
    try:
        return isinstance(text, str) and len(text) == 36 and uuid.UUID(text).version == 4
    except ValueError:
        return False


def forbidden(value, where: str = "") -> list:
    """Ruling 47: places in a scene custom property value (recursively, JSON text parsed) that hold participant rows or
    geometry: a key named like rows/participants/vertices/faces, or a number only this scene's geometry has."""
    hits = []
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except ValueError:
            parsed = None
        if isinstance(parsed, (dict, list)):
            hits += forbidden(parsed, where + "<json>")
        hits += [f"{where}: geometry value {t}" for t in GEOMETRY_TEXTS if t in value]
    elif isinstance(value, dict):
        for k, v in value.items():
            if k in FORBIDDEN_KEYS:
                hits.append(f"{where}/{k}")
            hits += forbidden(v, f"{where}/{k}")
    elif isinstance(value, list):
        for i, v in enumerate(value):
            hits += forbidden(v, f"{where}[{i}]")
    elif isinstance(value, float) and value in (TIE, f32(TIE)):
        hits.append(f"{where}: geometry value {value!r}")
    return hits


def path_spellings(tail: str) -> set[str]:
    """How a path can be spelled in a file (ruling 77): single backslashes, doubled backslashes (a Windows path inside
    JSON text), forward slashes, and JSON with non-ASCII characters escaped (json.dumps' default, as in "\\u5e93")."""
    fwd = tail.replace("\\", "/")
    return {tail, tail.replace("\\", "\\\\"), fwd, json.dumps(tail)[1:-1], json.dumps(fwd)[1:-1]}


def path_needles(folder: Path) -> list[bytes]:
    """The forms an absolute path of `folder` could take in a file: without its drive (so with or without it), every
    spelling of path_spellings, case-folded, UTF-8 and UTF-16-LE."""
    out = []
    for p in {str(folder), os.path.realpath(folder)}:
        tail = ntpath.splitdrive(p)[1]
        for t in path_spellings(tail):
            out += [t.lower().encode("utf-8"), t.lower().encode("utf-16-le")]
    return out


def has_path(data: bytes, folder: Path) -> bool:
    low = data.lower()
    return any(n in low for n in path_needles(folder))


def path_hits(data: bytes, folders: dict) -> list[str]:
    """The names of the folders ({name: path}) whose absolute path is somewhere in `data`."""
    return [name for name, folder in folders.items() if has_path(data, folder)]


def asrp_texts(entry: dict) -> list[tuple[str, str]]:
    """(where, text) of every asrp* property the reader lists: each Scene's custom and registered properties, each
    mesh's marks. A value that is not a string is taken as its JSON text."""
    out = []
    for s in entry["scenes"]:
        for kind in ("props", "registered"):
            for k, v in s.get(kind, {}).items():
                if k.startswith("asrp"):
                    out.append((f"{s['name']}.{k} ({kind})", v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)))
    for o in entry["objects"]:
        for k, v in o["marks"].items():
            out.append((f"{o['name']}.data.{k}", v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)))
    return out


def known_folders(arc: dict) -> dict:
    """Every absolute folder this test knows a saved file must not name (ruling 47 and 77)."""
    return {"store": arc["store"], "runs folder": arc["run"].parent, "run folder": arc["run"],
            "export folder": CHILD_RUNS["dir"]}


# --- the archive: a real old run with the ticket's values (as tests/c02_guard_support.py makes it on ticket 011) -----


def _replace(obj, **changes):
    return dataclasses.replace(obj, **changes)


def four_row_scene(folder: Path) -> Path:
    pivot, axis = (1.0, -3.0, 1.0), (1.0, 0.0, 0.0)
    c = cs.write(folder, size=(2.0, 2.0, 1.0), cells=(2, 2, 1), hinge=(pivot, axis), write_k=False, fps=FPS)
    cs._obj(folder / "tissue.obj", REST, FACES)
    cs._obj(folder / "plate.obj", PLATE, FACES)
    obj_sha = tetmesh.file_sha256(folder / "tissue.obj")
    content = tetmesh.save(folder / "tissue_tet.json", tetmesh.TetMesh(c["nodes"], c["tets"]), {
        "units": "mm", "up_axis": "Z", "axes_from_maya": "none: a test box", "mm_per_scene_unit": 1.0,
        "source": {"path": "tissue.obj", "sha256": obj_sha}, "params": {"tool": "tests/test_c02_blend_save.py"}})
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


def reseal(run_dir: Path) -> None:
    prov = json.loads((run_dir / "provenance.json").read_text(encoding="utf-8"))
    for name, entry in prov["outputs"].items():
        data = (run_dir / name).read_bytes()
        entry["sha256"], entry["bytes"] = sha(data), len(data)
    (run_dir / "provenance.json").write_text(json.dumps(prov, indent=2) + "\n", encoding="utf-8", newline="\n")


def set_layer(run_dir: Path, layer: str, frames) -> None:
    np.save(run_dir / layer / "display.npy", np.asarray(frames, dtype=np.float64), allow_pickle=False)
    (run_dir / CACHE_OF[layer]).write_bytes(pc2_bytes(frames))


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
    root = tmp_path_factory.mktemp("c02_blend_save")
    folder = root / "scene"
    motion = four_row_scene(folder)
    runs = root / "runs"
    proc = subprocess.run([sys.executable, "-m", "asrp_core.cli", "run", str(folder / "scene.json"), str(motion),
                           "--threads", "1", "--runs-dir", str(runs)], cwd=root, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=1800)
    found = sorted(runs.iterdir()) if runs.is_dir() else []
    if proc.returncode != 0 or len(found) != 1:
        pytest.fail(f"SET-UP FAILED (`asrp run`, not the save):\nstdout: {proc.stdout}\nstderr: {proc.stderr}")
    run_dir = found[0]
    for name in ("results.json", "results-required.json"):
        (run_dir / name).unlink(missing_ok=True)
    set_layer(run_dir, "physics", PHYSICS)
    set_layer(run_dir, "final", FINAL)
    reseal(run_dir)
    store = root / "库 store"
    store_id, revision = publish(store, run_dir, INVENTORY)
    CHILD_RUNS["dir"] = root / "exports"
    return {"root": root, "run": run_dir, "store": store, "store_id": store_id, "R": revision,
            "H": fingerprint(REST, FACES)}


# --- running Blender ----------------------------------------------------------------------------------------------


CHILD_RUNS: dict = {}  # "dir": the runs folder every Blender child exports to, under the test's temp folder (`archive`)


def child_env(extra: dict | None = None) -> dict:
    """A Blender child's environment: no ASRP_* of this shell, the repository as the project, and ASRP_RUNS_DIR under
    the test's temporary folder, so that no export lands in <repo>/runs."""
    assert "dir" in CHILD_RUNS, "set-up: a Blender child started before the archive chose its runs folder"
    env = {k: v for k, v in os.environ.items() if not k.startswith("ASRP_")}
    env.update({"ASRP_PROJECT": str(REPO), "PYTHONIOENCODING": "utf-8", "ASRP_RUNS_DIR": str(CHILD_RUNS["dir"])})
    env.update(extra or {})
    return env


def blender_argv(script: Path, spec: Path) -> list[str]:
    return [str(blender_exe()), "--background", "--factory-startup", "--python-exit-code", "1", "--python",
            str(script), "--", str(spec)]


def run_blender(tmp: Path, steps: list[dict]) -> list[dict]:
    tmp.mkdir(parents=True, exist_ok=True)
    spec = tmp / "steps.json"
    result = tmp / "result.json"
    result.unlink(missing_ok=True)
    spec.write_text(json.dumps({"result": str(result), "steps": steps}, ensure_ascii=False), encoding="utf-8")
    done = subprocess.run(blender_argv(DRIVER, spec), capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=1800, cwd=tmp, env=child_env())
    assert done.returncode == 0 and result.is_file(), done.stdout[-4000:] + done.stderr[-4000:]
    out = json.loads(result.read_text(encoding="utf-8"))["steps"]
    assert len(out) == len(steps)
    return out


def read_files(tmp: Path, files: list[Path], edits: list[dict] | None = None) -> dict:
    """The saved files as a second Blender process without the add-on reads them; keyed by real path. `edits` (made
    first, by the same process): each opens src, sets one Scene custom property and saves as dst; every edit must
    have finished."""
    tmp.mkdir(parents=True, exist_ok=True)
    job = tmp / "read.json"
    result = tmp / "read_result.json"
    result.unlink(missing_ok=True)
    job.write_text(json.dumps({"result": str(result), "files": [str(f) for f in files], "edits": edits or []},
                              ensure_ascii=False), encoding="utf-8")
    done = subprocess.run(blender_argv(READER, job), capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=900, cwd=tmp, env=child_env())
    assert done.returncode == 0 and result.is_file(), done.stdout[-4000:] + done.stderr[-4000:]
    out = json.loads(result.read_text(encoding="utf-8"))
    for e in out.get("edits", []):
        assert e["finished"], f"set-up: the edit without the add-on failed: {e}"
    return {real(f["path"]): f for f in out["files"]}


def ok(step: dict) -> dict:
    assert "exception" not in step, step["exception"]
    return step


def done(step: dict, what: str) -> dict:
    assert "exception" not in step, step["exception"]
    assert step["finished"], f"{what} was refused or failed: {step['error']}"
    return step


def saved_ok(step: dict, what: str) -> dict:
    done(step, what)
    return step["memory"]


def refs(entry: dict) -> dict:
    """{scene name: parsed asrp_ref} of every Blender Scene of a read file that carries one."""
    assert entry["opened"], f"the file could not be opened by a second process: {entry['error']}"
    out = {}
    for s in entry["scenes"]:
        raw = merged(s).get("asrp_ref")
        if raw is None:
            continue
        assert isinstance(raw, str), f"scene {s['name']}: asrp_ref is not a JSON string but {type(raw).__name__}"
        value = json.loads(raw)
        if value is not None:
            out[s["name"]] = value
    return out


def blend_bytes(entry: dict) -> bytes:
    """The saved file's bytes before compression (the reader decompresses Blender's zstd frames), for a byte search;
    an uncompressed .blend starts with b"BLENDER"."""
    data = Path(entry["raw"]).read_bytes()
    assert data.startswith(b"BLENDER"), f"{entry['path']}: not a .blend after decompression: {data[:12]!r}"
    return data


def merged(scene: dict) -> dict:
    """A read Scene's custom properties, plus asrp_ref / asrp_document_id / asrp_first_save_owner when the add-on
    stores them as bpy.props string properties instead (Blender 5 keeps those apart; "" there means not set)."""
    out = dict(scene["props"])
    for k, v in scene.get("registered", {}).items():
        if out.get(k) is None and v != "":
            out[k] = v
    return out


def scene_props(entry: dict, name: str) -> dict:
    [s] = [s for s in entry["scenes"] if s["name"] == name]
    return merged(s)


def documents(entry: dict) -> set:
    """The asrp_document_id of every bound Scene of a read file."""
    return {scene_props(entry, name).get("asrp_document_id") for name in refs(entry)}


def owner_of(props: dict):
    return props.get("asrp_first_save_owner")


def check_ref(ref: dict, blend: Path, arc: dict, where: str) -> None:
    """Spec section 7: the exact fields, U and R, a UUIDv4 binding, null session and state, and the store hint
    relative to THIS file's folder."""
    assert set(ref) == REF_KEYS, f"{where}: fields {sorted(ref)}"
    assert ref["format"] == REF_FORMAT, where
    assert (ref["store_id"], ref["revision"]) == (arc["store_id"], arc["R"]), where
    assert is_uuid4(ref["binding_id"]), f"{where}: binding_id {ref['binding_id']!r} is not a UUIDv4"
    assert ref["session_id"] is None and ref["state_id"] is None, f"{where}: a T-44 cold start has no session/state"
    assert resolve_hint(ref["store_hint"], blend) == real(arc["store"]), (
        f"{where}: store_hint {ref['store_hint']!r} does not lead from {blend.parent} to the store")


def check_selection(sel, blend: Path, arc: dict, receipt: dict, where: str) -> None:
    assert isinstance(sel, dict) and set(sel) == SELECTION_KEYS, f"{where}: selection {sel!r}"
    assert (sel["object_id"], sel["surface_id"], sel["layer"], sel["revision"]) == (O_T, F_T, LAYER, arc["R"]), where
    assert sel["subject_kind"] == "legacy_run", where
    assert (sel["results_sha256"], sel["subject_id"]) == (receipt["results_sha256"], receipt["subject_id"]), where
    assert resolve_hint(sel["results_hint"], blend) in {real(arc["run"]), real(arc["run"] / "results.json")}, (
        f"{where}: results_hint {sel['results_hint']!r} does not lead from {blend.parent} to the run")
    assert type(sel["absolute_frame"]) is int and sel["absolute_frame"] in (0, 1), where


# --- guards: the helpers -------------------------------------------------------------------------------------------


def test_the_helpers_reproduce_the_pinned_s1_constants():
    data = manifest(S1, S1_INVENTORY)
    assert (len(data), sha(data)) == (S1_MANIFEST_BYTES, S1_R)
    points, faces = read_obj(S1 / "tissue.obj")
    assert (len(points), len(faces), fingerprint(points, faces)) == S1_TISSUE


def test_the_hint_resolver_and_the_scanners_tell_right_from_wrong(tmp_path):
    blend = tmp_path / "b" / "deep" / "B.blend"
    store = tmp_path / "库 store"
    assert resolve_hint("//../../库 store", blend) == real(store)
    assert resolve_hint("//..\\..\\库 store", blend) == real(store)
    assert resolve_hint("//../库 store", blend) != real(store)  # the hint of a file one level up
    for bad in (str(store), "C:/x", "\\\\server\\share", None, "../../库 store"):
        with pytest.raises(AssertionError):
            resolve_hint(bad, blend)
    assert is_uuid4(str(uuid.uuid4())) and not is_uuid4(str(uuid.uuid1())) and not is_uuid4("x" * 36)
    # the 009 cache (scene_view.setup_rows' binding) is found; a clean asrp_ref is not
    cache = json.dumps({"binding": {"attachments": {"attachment.hold": {"rows": [0, 1]}}}})
    assert forbidden(cache) and forbidden({"v": [[TIE, 2.0, 0.0]]}) and forbidden(json.dumps([f32(TIE)]))
    clean = json.dumps({"format": REF_FORMAT, "binding_id": str(uuid.uuid4()), "store_hint": "//../x",
                        "selection": {"absolute_frame": 1, "layer": "final"}})
    assert not forbidden(clean) and not forbidden({"line": "lips: 4 vertices, hard"})
    blob = b"BLENDER-v502" + ("x" + str(store).replace("\\", "/").upper()).encode("utf-8") + b"\0"
    assert has_path(blob, store) and not has_path(b"BLENDER //../../\xe5\xba\x93 store", store)
    assert has_path(str(store).encode("utf-16-le"), store)


def test_the_path_scanner_finds_every_spelling_of_every_known_folder(tmp_path):
    """Guard for ruling 77: an absolute folder path is found in bytes in each spelling (single backslash, doubled
    backslash as JSON writes it, forward slash, JSON with the non-ASCII character escaped), in any case, inside a JSON
    record like the one an attach leaves; a relative hint and another folder are not found."""
    run = tmp_path / "runs" / "20260101-000000_run"
    folders = {"store": tmp_path / "库 store", "runs folder": run.parent, "run folder": run,
               "export folder": tmp_path / "exports"}
    for name, folder in folders.items():
        p = str(folder)
        spelled = {"single": p.encode("utf-8"), "doubled": p.replace("\\", "\\\\").encode("utf-8"),
                   "forward": p.replace("\\", "/").encode("utf-8"), "json": json.dumps(p).encode("ascii"),
                   "upper": p.upper().encode("utf-8")}
        for how, raw in spelled.items():
            blob = b"BLENDER-v502\0\0" + b'{"results": ' + raw + b', "layer": "final"}' + b"\0IDPR"
            assert name in path_hits(blob, folders), (name, how, raw)
        record = json.dumps({"results": p, "object_id": O_T}).encode("utf-8")  # json.dumps: doubled backslashes
        assert b"\\\\" in record and name in path_hits(record, folders), (name, record)
        assert has_path(json.dumps({"results": p}, ensure_ascii=False).encode("utf-8"), folder), name
    assert json.dumps(str(folders["store"])).find("\\u5e93") > 0  # the escaped spelling really is another byte string
    clean = b'{"results_hint": "//../runs/20260101-000000_run", "store_hint": "//../\xe5\xba\x93 store"}'
    assert not path_hits(clean, folders), path_hits(clean, folders)
    assert not path_hits(str(tmp_path / "elsewhere" / "x").encode("utf-8"), folders)
    texts = asrp_texts({"scenes": [{"name": "Scene", "props": {"asrp_ref": "{}", "other": str(run)},
                                    "registered": {"asrp_attached": json.dumps({"results": str(run)})}}],
                        "objects": [{"name": "t", "marks": {"asrp_attached": json.dumps({"results": str(run)})}}]})
    hits = [w for w, t in texts if path_hits(t.encode("utf-8"), folders)]
    assert hits == ["Scene.asrp_attached (registered)", "t.data.asrp_attached"], hits


# --- checks 1 and 2: first save, Save, Save As, Save Copy, failed saves --------------------------------------------


@pytest.fixture(scope="module")
def saved(archive) -> dict:
    """One Blender session: Open R in Scene and in a second Blender Scene "Second", attach the final layer in Scene,
    go to frame 1; a cancelled Save As picker; first save to a/A.blend; Save; Save As to b/deep/B.blend (another
    depth); Save Copy to c/C.blend; two Save As that fail after save_pre (missing folder, target is a folder). Then a
    second process reads A, B and C."""
    root = archive["root"]
    a, b, c = root / "a" / "A.blend", root / "b" / "deep" / "B.blend", root / "c" / "C.blend"
    for p in (a, b, c):
        p.parent.mkdir(parents=True, exist_ok=True)
    (root / "adir.blend").mkdir(exist_ok=True)
    store = {"store": str(archive["store"]), "revision": archive["R"], "store_id": archive["store_id"]}
    steps = [
        {"do": "open", **store},
        {"do": "attach", "results": str(archive["run"]), "object_id": O_T, "surface_id": F_T, "layer": LAYER},
        {"do": "new_scene", "name": "Second"},
        {"do": "open", **store},
        {"do": "switch_scene", "name": "Scene"},
        {"do": "frame", "frame": 1},
        {"do": "memory"},
        {"do": "save", "how": "invoke"},
        {"do": "save", "how": "as", "filepath": str(a)},
        {"do": "save", "how": "save"},
        {"do": "sha", "path": str(a)},
        {"do": "save", "how": "as", "filepath": str(b)},
        {"do": "sha", "path": str(a)},
        {"do": "sha", "path": str(b)},
        {"do": "save", "how": "copy", "filepath": str(c)},
        {"do": "sha", "path": str(b)},
        {"do": "save", "how": "as", "filepath": str(root / "nope" / "X.blend")},
        {"do": "save", "how": "as", "filepath": str(root / "adir.blend")},
        {"do": "dump"},
    ]
    out = run_blender(root / "session", steps)
    keys = ["open", "attach", "new_scene", "open2", "switch", "frame", "unsaved", "invoke", "first", "save", "a1",
            "as", "a2", "b1", "copy", "b2", "fail_missing", "fail_dir", "dump"]
    run = dict(zip(keys, out, strict=True))
    run.update(paths={"A": a, "B": b, "C": c}, read=None)
    if all("exception" not in run[k] and run[k].get("finished") for k in ("open", "attach", "open2")):
        run["read"] = read_files(root / "read", [a, b, c])
    return run


def ready(saved: dict) -> None:
    """The set-up this ticket builds on: Open (ticket 009) twice and attach (ticket 010) worked."""
    done(saved["open"], "Open (ticket 009)")
    done(saved["attach"], "attach_result (ticket 010)")
    done(saved["open2"], "Open in the second Blender Scene (ticket 009)")


def receipt(saved: dict) -> dict:
    """The receipt beside the cache attach_result installed on the tissue (read in memory before any save)."""
    mods = [m for m in ok(saved["unsaved"])["memory"]["modifiers"] if m["object_id"] == O_T]
    assert len(mods) == 1 and isinstance(mods[0]["receipt"], dict), f"set-up: the attached cache: {mods}"
    return mods[0]["receipt"]


def entry(saved: dict, name: str) -> dict:
    return saved["read"][real(saved["paths"][name])]


def test_save_and_save_as_write_asrp_ref_relative_to_each_file(saved, archive):
    """Check 1: in A (first save, then Save) and B (Save As one level deeper elsewhere), read by a second process,
    each bound Scene has asrp_ref with U/R, a UUIDv4 binding, null session/state, a store hint and a results hint
    computed from that file's own folder; Scene carries the attached selection, Second (nothing attached) null."""
    ready(saved)
    saved_ok(saved["first"], "the first save")
    saved_ok(saved["save"], "Save")
    saved_ok(saved["as"], "Save As")
    rc = receipt(saved)
    for name in ("A", "B"):
        blend = saved["paths"][name]
        found = refs(entry(saved, name))
        assert set(found) == {"Scene", "Second"}, f"{name}: bound Scenes with asrp_ref: {sorted(found)}"
        for scene, ref in found.items():
            check_ref(ref, blend, archive, f"{name}/{scene}")
        check_selection(found["Scene"]["selection"], blend, archive, rc, f"{name}/Scene")
        assert found["Second"]["selection"] is None, f"{name}/Second: {found['Second']['selection']}"
    a, b = refs(entry(saved, "A")), refs(entry(saved, "B"))
    assert a["Scene"]["store_hint"] != b["Scene"]["store_hint"], "B kept A's hint: it is not relative to B's folder"
    assert a["Scene"]["selection"]["absolute_frame"] == b["Scene"]["selection"]["absolute_frame"]


def test_save_as_gives_b_a_new_document_and_leaves_a_byte_identical(saved):
    """Check 1: the first save keeps the unsaved document's id (Open put it on the bound Scenes) and a normal Save
    keeps it; Save As gives B a new UUIDv4 document id, memory carries B's afterwards, and A's bytes are the same
    before and after the Save As."""
    ready(saved)
    unsaved = ok(saved["unsaved"])["memory"]
    d0 = {s["props"].get("asrp_document_id") for s in unsaved["scenes"] if s["name"] in ("Scene", "Second")}
    assert len(d0) == 1 and is_uuid4(next(iter(d0))), f"after Open the bound Scenes hold the document ids {d0}"
    d0 = d0.pop()
    saved_ok(saved["first"], "the first save")
    saved_ok(saved["save"], "Save")
    after_as = saved_ok(saved["as"], "Save As")
    a1, a2 = ok(saved["a1"]), ok(saved["a2"])
    assert a1["exists"] and a1["sha256"] == a2["sha256"], "Save As to B changed A's bytes"
    assert documents(entry(saved, "A")) == {d0}, "A (first save, then Save) does not keep the unsaved document id"
    doc_b = documents(entry(saved, "B"))
    assert len(doc_b) == 1 and is_uuid4(next(iter(doc_b))) and doc_b != {d0}, f"B's document ids {doc_b}, A's {d0}"
    in_memory = {s["props"].get("asrp_document_id") for s in after_as["scenes"] if s["name"] in ("Scene", "Second")}
    assert in_memory == doc_b, f"after Save As memory holds {in_memory}, B holds {doc_b}"
    assert real(after_as["filepath"]) == real(saved["paths"]["B"])


def test_every_bound_scene_shares_the_document_and_keeps_its_own_binding(saved):
    """Check 1: the two bound Scenes of one file share its document id and have different binding ids; Save As and
    Save Copy keep each Scene's binding id."""
    ready(saved)
    files = {n: refs(entry(saved, n)) for n in ("A", "B", "C")}
    for name, found in files.items():
        assert len(documents(entry(saved, name))) == 1, f"{name}: the bound Scenes have different document ids"
        assert found["Scene"]["binding_id"] != found["Second"]["binding_id"], f"{name}: one binding for two Scenes"
    for scene in ("Scene", "Second"):
        assert len({files[n][scene]["binding_id"] for n in files}) == 1, f"{scene}: the binding changed on save"


def test_the_row_attribute_and_marks_survive_the_save(saved, archive):
    """Check 1: read by the second process, the tissue mesh in A, B and C still has its marks (U/R/O/F/H), the
    POINT/INT asrp_source_row equal to the row index, its float32 rows and polygons, in both Blender Scenes."""
    ready(saved)
    for name in ("A", "B", "C"):
        e = entry(saved, name)
        assert e["opened"], e["error"]
        tissues = [o for o in e["objects"] if o["marks"].get("asrp_object_id") == O_T]
        assert {s for o in tissues for s in o["scenes"]} >= {"Scene", "Second"}, f"{name}: {[o['scenes'] for o in tissues]}"
        for o in tissues:
            want = {"asrp_store_id": archive["store_id"], "asrp_revision": archive["R"], "asrp_object_id": O_T,
                    "asrp_surface_id": F_T, "asrp_reference_sha256": archive["H"]}
            assert {k: o["marks"].get(k) for k in want} == want, (name, o["name"], o["marks"])
            assert {"name": "asrp_source_row", "domain": "POINT", "data_type": "INT"} in o["attributes"], (name, o["name"])
            assert o["rows"] == [0, 1, 2, 3], (name, o["name"], o["rows"])
            assert o["co_f32_hex"] == f32_hex(REST) and o["polygons"] == FACES, (name, o["name"])


def test_the_saved_files_hold_no_rows_geometry_or_absolute_store_path(saved, archive):
    """Ruling 47 (after this ticket): no scene custom property of A, B or C holds participant rows or geometry, and
    no absolute path of the store is anywhere in the file's bytes (the hint is relative)."""
    ready(saved)
    for name in ("A", "B", "C"):
        e = entry(saved, name)
        assert e["opened"], e["error"]
        hits = [h for s in e["scenes"] for k, v in s["props"].items() for h in forbidden(v, f"{s['name']}.{k}")]
        assert not hits, f"{name}: scene custom properties hold rows or geometry: {hits}"
        data = blend_bytes(e)
        assert not has_path(data, archive["store"]), f"{name} holds the store's absolute path {archive['store']}"
        # a property defined with bpy.props is invisible to a reader without the add-on (Blender 5): search the bytes
        found = [n.decode() for n in FORBIDDEN_BYTES if n in data]
        assert not found, f"{name}: the file holds rows or geometry of the view in some property: {found}"


def test_the_saved_files_hold_no_absolute_path_of_a_run_or_results_folder(saved, archive):
    """Ruling 77 (with 47): neither the bytes of A, B and C (uncompressed) nor any asrp* property the second process
    reads (Scene custom and registered properties, mesh marks, so also the record an attach leaves on the mesh and on
    the Scene) hold an absolute path of the store, the runs folder, the run folder or the export folder, in any
    spelling; a result is found again only through the relative results_hint."""
    ready(saved)
    folders = known_folders(archive)
    problems = []
    for name in ("A", "B", "C"):
        e = entry(saved, name)
        assert e["opened"], e["error"]
        hits = path_hits(blend_bytes(e), folders)
        if hits:
            problems.append(f"{name} bytes: {hits}")
        for where, text in asrp_texts(e):
            hits = path_hits(text.encode("utf-8"), folders)
            if hits:
                problems.append(f"{name} {where}: {hits}")
    assert not problems, "absolute paths saved:\n" + "\n".join(problems)


def test_the_blender_children_export_under_the_test_folder(saved):
    """Set-up guard: the attach of the Blender child exported its cache under ASRP_RUNS_DIR (the test's temporary
    folder), not into <repo>/runs."""
    ready(saved)
    files = [m["file"] for m in ok(saved["unsaved"])["memory"]["modifiers"]]
    assert files and all(f.startswith(real(CHILD_RUNS["dir"]) + os.sep) for f in files), files


def test_the_cache_is_saved_disabled_and_stays_visible_in_memory(saved):
    """Spec section 7 (the saved cache disabled by default) and section 6 (re-enabled only after the checks): in A,
    B and C every Mesh Cache modifier is saved disabled; in the open Blender, after Save and Save As, the attached
    layer still plays: the tissue's row 2 is at z = 5 mm in frame 1 (FINAL, float32)."""
    ready(saved)
    for name in ("A", "B", "C"):
        caches = [m for o in entry(saved, name)["objects"] for m in o["caches"]]
        assert caches, f"{name}: the attached cache was not saved at all"
        on = [m for m in caches if m["show_viewport"] or m["show_render"]]
        assert not on, f"{name}: Mesh Cache modifiers saved enabled: {on}"
    for key in ("save", "as"):
        mods = [m for m in saved_ok(saved[key], key)["modifiers"] if m["object_id"] == O_T]
        assert mods and all(m["show_viewport"] for m in mods), f"after {key} the layer is no longer shown: {mods}"
    dump = ok(saved["dump"])["dump"]
    [tissue] = [o for o in dump["objects"] if o["type"] == "MESH" and o["marks"].get("asrp_object_id") == O_T
                and any(m["type"] == "MESH_CACHE" for m in o["modifiers"])]
    assert dump["frame"] == 1
    assert f32_rows(tissue["eval_local_f32_hex"])[2] == [f32(x) for x in FINAL[1][2]], "the final layer no longer plays"


def test_save_copy_leaves_memory_exactly_as_before(saved):
    """Check 2: right after Save Copy the open Blender is exactly as before it: document id, every scene property
    (hints, selection), every mesh mark, the cache modifiers' switches and files, the active file path; B's bytes
    are not touched."""
    ready(saved)
    before = saved_ok(saved["as"], "Save As")
    after = saved_ok(saved["copy"], "Save Copy")
    for key in ("filepath", "scenes", "meshes", "modifiers"):
        assert after[key] == before[key], f"Save Copy changed {key} in memory:\nbefore {before[key]}\nafter  {after[key]}"
    assert ok(saved["b1"])["sha256"] == ok(saved["b2"])["sha256"], "Save Copy changed B on disk"


def test_the_copy_has_its_own_document_and_its_own_hints(saved, archive):
    """Check 2: C (Save Copy) has a document id that is neither A's nor B's, hints relative to C's folder, the
    same bindings, U/R and selection."""
    ready(saved)
    c = refs(entry(saved, "C"))
    assert set(c) == {"Scene", "Second"}
    for scene, ref in c.items():
        check_ref(ref, saved["paths"]["C"], archive, f"C/{scene}")
    check_selection(c["Scene"]["selection"], saved["paths"]["C"], archive, receipt(saved), "C/Scene")
    doc_c = documents(entry(saved, "C"))
    assert len(doc_c) == 1 and is_uuid4(next(iter(doc_c))), doc_c
    assert not doc_c & (documents(entry(saved, "A")) | documents(entry(saved, "B"))), "the copy shares a document id"


def test_the_first_save_names_its_owner_and_save_as_or_copy_clear_it(saved):
    """Check 2: the first save of the unnamed document records asrp_first_save_owner = A's resolved path (so only A
    may claim the unnamed document's jobs); B (Save As) and C (Save Copy) carry no owner."""
    ready(saved)
    for scene in ("Scene", "Second"):
        owner = owner_of(scene_props(entry(saved, "A"), scene))
        assert isinstance(owner, str) and ntpath.isabs(owner) and real(owner) == real(saved["paths"]["A"]), (
            f"A/{scene}: asrp_first_save_owner is {owner!r}")
        for name in ("B", "C"):
            assert owner_of(scene_props(entry(saved, name), scene)) in (None, ""), (
                f"{name}/{scene} keeps the first-save owner {owner_of(scene_props(entry(saved, name), scene))!r}")


@pytest.mark.parametrize("key", ["fail_missing", "fail_dir"])
def test_a_save_that_fails_after_save_pre_restores_memory(saved, key):
    """Check 2: a Save As that Blender cannot write (folder missing / target is a folder; measured on Blender 5.2.1:
    save_pre runs, then save_post_fail) leaves memory exactly as before it: ids, hints, selection, switches."""
    ready(saved)
    step = ok(saved[key])
    assert not step["finished"] and step["error"], f"set-up: this save was meant to fail: {step}"
    before = saved_ok(saved["copy"], "Save Copy") if key == "fail_missing" else ok(saved["fail_missing"])["memory"]
    for part in ("filepath", "scenes", "meshes", "modifiers"):
        assert step["memory"][part] == before[part], f"{key} left {part} changed:\nbefore {before[part]}\nafter  {step['memory'][part]}"


def test_a_cancelled_picker_changes_nothing(saved):
    """Check 2 (guard: no save handler runs, measured): Save As whose file browser does not complete changes nothing
    in memory."""
    ready(saved)
    step = ok(saved["invoke"])
    assert not step["finished"]
    before = ok(saved["unsaved"])["memory"]
    for part in ("filepath", "scenes", "meshes", "modifiers"):
        assert step["memory"][part] == before[part], part


# --- check 2: reopening a file whose cache or revision is damaged --------------------------------------------------


def reopen(tmp: Path, blend: Path) -> list:
    return run_blender(tmp, [{"do": "open_file", "filepath": str(blend)}, {"do": "frame", "frame": 1}, {"do": "dump"}])


def tissue_state(out: list) -> dict:
    done(out[0], "File > Open")
    dump = ok(out[2])["dump"]
    tissues = [o for o in dump["objects"] if o["type"] == "MESH" and o["marks"].get("asrp_object_id") == O_T]
    assert len(tissues) == 1, [o["name"] for o in tissues]
    t = tissues[0]
    return {"enabled": [m for m in t["modifiers"] if m["type"] == "MESH_CACHE" and (m["show_viewport"] or m["show_render"])],
            "row2": f32_rows(t["eval_local_f32_hex"])[2]}


@pytest.fixture(scope="module")
def reopened(saved, archive) -> dict:
    """B reopened in a fresh Blender with the add-on three times: as saved; with one byte of its cache file changed
    (same size); with the revision folder of R moved out of the store. Each damage is undone afterwards."""
    ready(saved)
    root, b = archive["root"], saved["paths"]["B"]
    caches = [m for o in entry(saved, "B")["objects"] if o["marks"].get("asrp_object_id") == O_T for m in o["caches"]]
    assert len(caches) == 1 and Path(caches[0]["resolved"]).is_file(), f"set-up: B's saved cache {caches}"
    cache = Path(caches[0]["resolved"])
    out = {"intact": reopen(root / "reopen_intact", b)}
    good = cache.read_bytes()
    bad = bytearray(good)
    bad[len(bad) - 5] ^= 0x01  # a coordinate of the last frame, same size, header untouched
    cache.write_bytes(bytes(bad))
    try:
        out["damaged_cache"] = reopen(root / "reopen_damaged", b)
        out["damaged_after"] = sha(cache.read_bytes())
    finally:
        cache.write_bytes(good)
    rdir = archive["store"] / "scenes" / archive["R"]
    away = rdir.with_name(rdir.name + ".away")
    rdir.rename(away)
    try:
        out["missing_r"] = reopen(root / "reopen_missing_r", b)
    finally:
        away.rename(rdir)
    out["bad_sha"] = sha(bytes(bad))
    return out


def test_reopening_b_restores_the_verified_layer(reopened):
    """Positive control for the next test: B as saved, opened in a fresh Blender, plays the final layer again
    (row 2 at z = 5 mm in frame 1) after the add-on's checks, found through B's own hints."""
    state = tissue_state(reopened["intact"])
    assert state["enabled"], "the saved cache was not enabled again after its checks"
    assert state["row2"] == [f32(x) for x in FINAL[1][2]], state


@pytest.mark.parametrize("case", ["damaged_cache", "missing_r"])
def test_reopening_with_a_damaged_cache_or_a_missing_revision_does_not_attach(reopened, case):
    """Check 2: with one byte of the cache changed, or R missing from the store, the existing modifier is not
    enabled: the tissue stays at rest (row 2 at z = 0), and the damaged cache is not silently re-exported over."""
    state = tissue_state(reopened[case])
    assert not state["enabled"], f"{case}: the modifier was enabled: {state['enabled']}"
    assert state["row2"] == [f32(x) for x in REST[2]], f"{case}: the tissue does not stay at rest: {state['row2']}"
    if case == "damaged_cache":
        assert reopened["damaged_after"] == reopened["bad_sha"], "the damaged cache was replaced without a word"


# --- check 2: a store on another drive -----------------------------------------------------------------------------


@pytest.fixture(scope="module")
def cross_drive(archive) -> dict:
    """The store copied to another drive than the .blend (the repository's drive, under the git-ignored .local/),
    opened, and saved on the temp drive."""
    root = archive["root"]
    if ntpath.splitdrive(str(REPO))[0].lower() == ntpath.splitdrive(str(root))[0].lower():
        pytest.skip("NOT VERIFIED: the repository and the temp folder are on one drive; no second drive to test")
    other = REPO / ".local" / f"c02_blend_save_{uuid.uuid4().hex[:8]}"
    store = other / "库 store"
    shutil.copytree(archive["store"], store)
    x = root / "x" / "X.blend"
    x.parent.mkdir(parents=True, exist_ok=True)
    try:
        out = run_blender(root / "cross", [
            {"do": "open", "store": str(store), "revision": archive["R"], "store_id": archive["store_id"]},
            {"do": "save", "how": "as", "filepath": str(x)}])
        files = read_files(root / "cross_read", [x]) if out[0].get("finished") and out[1].get("finished") else {}
    finally:
        shutil.rmtree(other, ignore_errors=True)
    return {"out": out, "files": files, "x": x, "store": store}


def test_a_store_on_another_drive_is_saved_as_a_null_hint(cross_drive, archive):
    """Check 2: no relative path leads from the .blend's drive to the store's, so store_hint is null; U and R are
    kept, and the store's absolute path is not written instead."""
    done(cross_drive["out"][0], "Open (ticket 009)")
    done(cross_drive["out"][1], "Save As")
    e = cross_drive["files"][real(cross_drive["x"])]
    [ref] = refs(e).values()
    assert set(ref) == REF_KEYS and ref["format"] == REF_FORMAT
    assert (ref["store_id"], ref["revision"]) == (archive["store_id"], archive["R"])
    assert ref["store_hint"] is None, f"store_hint across drives is {ref['store_hint']!r}, not null"
    assert not has_path(blend_bytes(e), cross_drive["store"]), "the store's absolute path was saved"


# --- check 3: a save killed at a named stage -----------------------------------------------------------------------


def _kernel32():
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.restype = wintypes.HANDLE
    k.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    k.TerminateProcess.argtypes = (wintypes.HANDLE, wintypes.UINT)
    k.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    k.CloseHandle.argtypes = (wintypes.HANDLE,)
    return k


def filesystem(path: Path) -> str:
    if not WINDOWS:
        return "posix"
    name = ctypes.create_unicode_buffer(64)
    got = ctypes.windll.kernel32.GetVolumeInformationW(ctypes.c_wchar_p(path.anchor), None, 0, None, None, None, name, 64)
    return name.value if got else "unknown"


class HeldSave:
    """A Blender child running the driver with the test barrier armed at `stage`."""

    def __init__(self, tmp: Path, steps: list[dict], stage: str):
        self.stage = stage
        tmp.mkdir(parents=True, exist_ok=True)
        spec = tmp / "steps.json"
        spec.write_text(json.dumps({"result": str(tmp / "result.json"), "steps": steps}, ensure_ascii=False),
                        encoding="utf-8")
        self.read_end, write_end = os.pipe()
        if WINDOWS:
            import msvcrt
            handle = msvcrt.get_osfhandle(write_end)
            os.set_handle_inheritable(handle, True)
            value = str(handle)
            extra = {"startupinfo": subprocess.STARTUPINFO(lpAttributeList={"handle_list": [handle]})}
        else:
            os.set_inheritable(write_end, True)
            value = str(write_end)
            extra = {"pass_fds": (write_end,)}
        self.log = open(tmp / "child.log", "wb")  # noqa: SIM115  closed in kill()
        self.proc = subprocess.Popen(blender_argv(DRIVER, spec), cwd=tmp, stdin=subprocess.PIPE, stdout=self.log,
                                     stderr=subprocess.STDOUT,
                                     env=child_env({"ASRP_TEST_BARRIER": stage, "ASRP_TEST_BARRIER_PIPE": value}), **extra)
        os.close(write_end)  # from here on only the child holds the write end: its death is end of file
        self.logfile = tmp / "child.log"
        self.line = None

    def report(self) -> dict:
        box = {}

        def read():
            buf = b""
            while not buf.endswith(b"\n"):
                c = os.read(self.read_end, 1)
                if not c:
                    break
                buf += c
            box["line"] = buf

        t = threading.Thread(target=read, daemon=True)
        t.start()
        t.join(WAIT_S)
        if t.is_alive():
            self.proc.kill()
            pytest.fail(f"the Blender child did not reach stage {self.stage} within {WAIT_S} s")
        if not box["line"].endswith(b"\n"):
            self.proc.wait(timeout=WAIT_S)
            self.log.close()
            pytest.fail(f"the Blender child ended before it reached stage {self.stage} (exit {self.proc.returncode}); "
                        f"pipe: {box['line']!r}\n{self.logfile.read_text(encoding='utf-8', errors='replace')[-4000:]}")
        self.line = json.loads(box["line"].decode("utf-8"))
        assert isinstance(self.line, dict) and self.line.get("stage") == self.stage, self.line
        assert {"stage", "pid", "path"} <= set(self.line), self.line
        return self.line

    def kill(self) -> None:
        pid = self.line["pid"]
        try:
            if WINDOWS:
                k = _kernel32()
                h = k.OpenProcess(0x0001 | 0x00100000 | 0x1000, False, pid)
                assert h, f"process {pid} named on the pipe is not running"
                try:
                    assert k.TerminateProcess(h, 9)
                    assert k.WaitForSingleObject(h, 30_000) == 0, f"process {pid} did not end"
                finally:
                    k.CloseHandle(h)
            else:
                import signal
                os.kill(pid, signal.SIGKILL)
            self.proc.wait(timeout=60)
        finally:
            if self.proc.poll() is None:
                self.proc.kill()
            os.close(self.read_end)
            self.log.close()


def old_at_target(b: Path, old_b: bytes | None) -> bool:
    """Before the commit: a new target does not exist; an existing target holds its old bytes, or (Blender's own
    backup step, measured on 5.2.1: a Save over an existing file renames it to <name>.blend1 just before it renames
    the staged file onto it) it is absent and <name>.blend1 holds the old bytes."""
    now = b.read_bytes() if b.exists() else None
    if old_b is None or now is not None:
        return now == old_b
    backup = b.with_name(b.name + "1")
    return backup.is_file() and backup.read_bytes() == old_b


@pytest.fixture(scope="module")
def kill_base(archive) -> dict:
    """A (first save of an opened, attached scene) and an older B (Save As of it) in kbase/, read once."""
    root = archive["root"] / "kbase"
    a, b = root / "a" / "A.blend", root / "b" / "deep" / "B.blend"
    for p in (a, b):
        p.parent.mkdir(parents=True, exist_ok=True)
    out = run_blender(root / "session", [
        {"do": "open", "store": str(archive["store"]), "revision": archive["R"], "store_id": archive["store_id"]},
        {"do": "attach", "results": str(archive["run"]), "object_id": O_T, "surface_id": F_T, "layer": LAYER},
        {"do": "frame", "frame": 1},
        {"do": "save", "how": "as", "filepath": str(a)},
        {"do": "save", "how": "as", "filepath": str(b)}])
    for step, what in zip(out, ("Open (ticket 009)", "attach_result (ticket 010)", "frame", "save A", "Save As B")):
        if what != "frame":
            done(step, what)
    files = read_files(root / "read", [a, b])
    return {"root": root, "A": a, "B": b, "readA": files[real(a)], "readB": files[real(b)]}


@pytest.mark.parametrize("target", ["existing", "new"])
@pytest.mark.parametrize("stage", STAGES)
def test_a_save_killed_at_a_named_stage_leaves_an_old_or_a_whole_file(kill_base, archive, stage, target):
    """Check 3: Save As from A onto an existing B or a new B, in a real Blender, killed when the add-on reports the
    temporary .blend complete but not committed (blend_staged), or the target just committed (blend_committed).
    Then, read by a second process: A is byte for byte as it was and still binds R; B is the old B or a whole new B
    (bound to R, its own new document, hints from B's folder, A's bindings); a new B not yet committed does not
    exist; every .blend left in B's folder opens and binds R of the unchanged store."""
    case = archive["root"] / f"k_{stage}_{target}"
    shutil.copytree(kill_base["root"], case, ignore=shutil.ignore_patterns("session", "read"))
    a, b = case / "a" / "A.blend", case / "b" / "deep" / "B.blend"
    if target == "new":
        b.unlink()
    a_bytes = a.read_bytes()
    old_b = b.read_bytes() if b.exists() else None
    store_before = {p.relative_to(archive["store"]).as_posix(): sha(p.read_bytes())
                    for p in sorted(archive["store"].rglob("*")) if p.is_file()}
    held = HeldSave(case / "child", [{"do": "open_file", "filepath": str(a)},
                                     {"do": "save", "how": "as", "filepath": str(b)}], stage)
    staged_copy = b.parent / "staged-copy.blend"
    try:
        line = held.report()
        path = Path(line["path"])
        if stage == "blend_staged":
            assert real(path) != real(b) and path.is_file(), f"blend_staged names {path}"
            assert ntpath.splitdrive(real(path))[0] == ntpath.splitdrive(real(b))[0], "the staged file is on another volume"
            data = path.read_bytes()
            assert data.startswith((b"BLENDER", bytes.fromhex("28b52ffd"))), "the staged file is not a .blend"
            staged_copy.write_bytes(data)
            assert old_at_target(b, old_b), "the target was replaced before blend_committed"
        else:
            assert real(path) == real(b) and b.is_file(), f"blend_committed names {path}, the target is {b}"
            assert b.read_bytes() != old_b, "blend_committed was reported, but the target holds the old bytes"
    finally:
        if held.line is not None:
            held.kill()
    print(f"\n[{stage}/{target}] file system {filesystem(case)}, killed pid {line['pid']} at {line['path']}")
    assert a.read_bytes() == a_bytes, "A was changed by a Save As to B"
    if stage == "blend_staged":
        assert old_at_target(b, old_b), "B is neither the old B nor absent after the kill"
    visible = sorted(p for p in b.parent.iterdir() if p.suffix in (".blend", ".blend1") and p != staged_copy)
    to_read = [a, *visible] + ([staged_copy] if stage == "blend_staged" else [])
    files = read_files(case / "read", to_read)
    old_a_refs = refs(kill_base["readA"])
    assert refs(files[real(a)]) == old_a_refs, "A's references changed"
    assert documents(files[real(a)]) == documents(kill_base["readA"])
    for p in visible:
        for scene, ref in refs(files[real(p)]).items():
            assert (ref["store_id"], ref["revision"]) == (archive["store_id"], archive["R"]), (p.name, scene)
    new = staged_copy if stage == "blend_staged" else b
    found = refs(files[real(new)])
    assert set(found) == set(old_a_refs), f"{new.name}: bound Scenes {sorted(found)}"
    for scene, ref in found.items():
        check_ref(ref, b, archive, f"{new.name}/{scene}")  # hints are those of the target B, whatever file holds them
        assert ref["binding_id"] == old_a_refs[scene]["binding_id"], f"{new.name}/{scene}: binding changed"
    doc = documents(files[real(new)])
    assert len(doc) == 1 and is_uuid4(next(iter(doc))), doc
    assert not doc & documents(kill_base["readA"]), "the new B has A's document id"
    if old_b is not None:
        assert not doc & documents(kill_base["readB"]), "the new B has the old B's document id"
    store_after = {p.relative_to(archive["store"]).as_posix(): sha(p.read_bytes())
                   for p in sorted(archive["store"].rglob("*")) if p.is_file()}
    assert store_after == store_before, "the store changed during a save"


# --- ruling 76: Save Copy of a document that was never saved --------------------------------------------------------


def scene_doc(memory: dict, name: str = "Scene"):
    [s] = [s for s in memory["scenes"] if s["name"] == name]
    return s["props"].get("asrp_document_id")


@pytest.fixture(scope="module")
def never_saved(archive) -> dict:
    """One Blender Scene: Open R, attach the final layer, frame 1, never saved; Save Copy to c/C.blend, then the real
    first save (Save As) to a/A.blend. A second process reads C and A."""
    root = archive["root"] / "r76"
    a, c = root / "a" / "A.blend", root / "c" / "C.blend"
    for p in (a, c):
        p.parent.mkdir(parents=True, exist_ok=True)
    out = run_blender(root / "session", [
        {"do": "open", "store": str(archive["store"]), "revision": archive["R"], "store_id": archive["store_id"]},
        {"do": "attach", "results": str(archive["run"]), "object_id": O_T, "surface_id": F_T, "layer": LAYER},
        {"do": "frame", "frame": 1},
        {"do": "memory"},
        {"do": "save", "how": "copy", "filepath": str(c)},
        {"do": "save", "how": "as", "filepath": str(a)}])
    run = dict(zip(["open", "attach", "frame", "unsaved", "copy", "first"], out, strict=True))
    done(run["open"], "Open (ticket 009)")
    done(run["attach"], "attach_result (ticket 010)")
    run.update(A=a, C=c, read=read_files(root / "read", [a, c]))
    return run


def test_a_copy_of_a_never_saved_document_gets_its_own_id_and_no_owner(never_saved):
    """Ruling 76: Save Copy of a never-saved document, then its real first save. Read by a second process, C has a
    document id that is not A's and no first-save owner; A keeps the id the document had in memory before either save
    and names A's resolved path as its owner. (The copy can never claim the document's jobs.)"""
    saved_ok(never_saved["copy"], "Save Copy")
    saved_ok(never_saved["first"], "the first save")
    d0 = scene_doc(ok(never_saved["unsaved"])["memory"])
    assert is_uuid4(d0), f"set-up: after Open the document id in memory is {d0!r}"
    a, c = (never_saved["read"][real(never_saved[k])] for k in ("A", "C"))
    assert set(refs(a)) == set(refs(c)) == {"Scene"}, (sorted(refs(a)), sorted(refs(c)))
    doc_c = documents(c)
    assert len(doc_c) == 1 and is_uuid4(next(iter(doc_c))), doc_c
    assert documents(a) == {d0}, f"A holds the document ids {documents(a)}, memory had {d0}"
    assert doc_c != {d0}, f"the copy C carries the document's own id {d0}"
    owner_c = owner_of(scene_props(c, "Scene"))
    assert owner_c in (None, ""), f"the copy C names a first-save owner: {owner_c!r}"
    owner_a = owner_of(scene_props(a, "Scene"))
    assert isinstance(owner_a, str) and real(owner_a) == real(never_saved["A"]), f"A's owner is {owner_a!r}"


def test_a_copy_of_a_never_saved_document_leaves_memory_as_before(never_saved):
    """Ruling 76 (control): right after the Save Copy the open Blender is exactly as before it: no file path, the
    document id, every Scene property (the selection), the mesh marks, the visible cache."""
    before = ok(never_saved["unsaved"])["memory"]
    after = saved_ok(never_saved["copy"], "Save Copy")
    assert before["filepath"] == "" and scene_doc(after) == scene_doc(before)
    for key in ("filepath", "scenes", "meshes", "modifiers"):
        assert after[key] == before[key], f"Save Copy changed {key} in memory:\nbefore {before[key]}\nafter  {after[key]}"
    assert [m for m in after["modifiers"] if m["object_id"] == O_T and m["show_viewport"]], after["modifiers"]


# --- ruling 78: Open again in a saved file; a copied Blender Scene ---------------------------------------------------


@pytest.fixture(scope="module")
def open_again(never_saved, archive) -> dict:
    """A (one bound Scene, saved by `never_saved`) opened in a fresh Blender with the add-on; Open of the same revision
    again in its Scene; then Blender's own Scene copy (FULL_COPY) and a Save As to g/G.blend, read by a second process."""
    saved_ok(never_saved["first"], "the first save of A")
    root = archive["root"] / "r78"
    g = root / "g" / "G.blend"
    g.parent.mkdir(parents=True, exist_ok=True)
    out = run_blender(root / "session", [
        {"do": "open_file", "filepath": str(never_saved["A"])},
        {"do": "open", "store": str(archive["store"]), "revision": archive["R"], "store_id": archive["store_id"]},
        {"do": "memory"},
        {"do": "copy_scene"},
        {"do": "save", "how": "as", "filepath": str(g)}])
    run = dict(zip(["load", "open", "after_open", "copy", "save"], out, strict=True))
    run.update(G=g, readA=never_saved["read"][real(never_saved["A"])])
    run["read"] = read_files(root / "read", [g]) if run["save"].get("finished") else {}
    return run


def test_opening_again_in_a_saved_file_keeps_its_document_id(open_again):
    """Ruling 78: after File > Open of A, Open of the same revision again in its Scene keeps A's document id."""
    loaded = done(open_again["load"], "File > Open of A")["memory"]
    done(open_again["open"], "Open again (ticket 009)")
    doc_a = documents(open_again["readA"])
    assert len(doc_a) == 1 and {scene_doc(loaded)} == doc_a, f"set-up: loaded {scene_doc(loaded)}, A holds {doc_a}"
    now = scene_doc(ok(open_again["after_open"])["memory"])
    assert {now} == doc_a, f"Open again replaced the file's document id {doc_a} with {now!r}"


def test_a_copied_blender_scene_shares_the_document_and_gets_its_own_binding(open_again):
    """Ruling 78: a Blender Scene copied with bpy.ops.scene.new(type="FULL_COPY") and saved: read by a second process,
    the two Scenes share the document id and have different binding ids."""
    copy = done(open_again["copy"], "the Scene copy")
    assert copy["scene"] != "Scene", copy
    saved_ok(open_again["save"], "Save As G")
    e = open_again["read"][real(open_again["G"])]
    found = refs(e)
    assert set(found) == {"Scene", copy["scene"]}, f"bound Scenes in G: {sorted(found)}"
    assert len(documents(e)) == 1 and is_uuid4(next(iter(documents(e)))), documents(e)
    bindings = [ref["binding_id"] for ref in found.values()]
    assert all(is_uuid4(b) for b in bindings) and len(set(bindings)) == 2, f"the two Scenes share a binding: {bindings}"


# --- ruling 79: every add-on cache saved disabled; every Scene's overlays verified on load ---------------------------


@pytest.fixture(scope="module")
def overlays(archive) -> dict:
    """Two bound Blender Scenes. "Scene": Open R. "Second": Open R, attach the final layer of a copy of the run, Compare
    with a synthetic Ziva export (tests/c02_guard_support.py, no lab data), "Show Ziva's lips" on, and Advanced "Load
    run folder" of the reference package the comparison wrote. Back to Scene; Save As z/Z.blend, read by a second
    process. Then the reference package's point caches are cut short and Z is reopened in a fresh Blender."""
    from c02_guard_support import make_ziva_export

    root = archive["root"] / "r79"
    run = root / "run" / archive["run"].name
    shutil.copytree(archive["run"], run)
    ziva = make_ziva_export(root / "ziva_AA_full")
    package = run / "compare" / "ziva_playback"
    z = root / "z" / "Z.blend"
    z.parent.mkdir(parents=True, exist_ok=True)
    store = {"store": str(archive["store"]), "revision": archive["R"], "store_id": archive["store_id"]}
    steps = [("open", {"do": "open", **store}),
             ("second", {"do": "new_scene", "name": "Second"}), ("open2", {"do": "open", **store}),
             ("attach", {"do": "attach", "results": str(run), "object_id": O_T, "surface_id": F_T, "layer": LAYER}),
             ("frame", {"do": "frame", "frame": 1}),
             ("zf", {"do": "ziva_folder", "folder": str(ziva)}), ("compare", {"do": "compare"}),
             ("show", {"do": "prop", "name": "asrp_show_ziva", "value": True}),
             ("load", {"do": "load_run_folder", "directory": str(package)}),
             ("frame2", {"do": "frame", "frame": 1}), ("before", {"do": "scene_state", "name": "Second"}),
             ("back", {"do": "switch_scene", "name": "Scene"}),
             ("save", {"do": "save", "how": "as", "filepath": str(z)})]
    out = run_blender(root / "session", [s for _, s in steps])
    res = {k: v for (k, _), v in zip(steps, out, strict=True)}
    res.update(Z=z, run=run, package=package)
    for key, what in (("open", "Open"), ("open2", "Open in Second"), ("attach", "attach_result"), ("compare", "Compare"),
                      ("load", "Load run folder of the reference package"), ("save", "Save As Z")):
        done(res[key], what)
    res["read"] = read_files(root / "read", [z])[real(z)]
    res["reopened_intact"] = run_blender(root / "reopen_intact", [{"do": "open_file", "filepath": str(z)},
                                                                  {"do": "scene_state", "name": "Second"}])
    caches_ = sorted(package.glob("*.pc2"))
    assert caches_, f"set-up: the comparison wrote no point cache into {package}"
    kept = {p: p.read_bytes() for p in caches_}
    for p, data in kept.items():
        p.write_bytes(data[:-12])  # the last point of the last frame cut off: no check of this cache can pass
    try:
        res["reopened"] = run_blender(root / "reopen", [{"do": "open_file", "filepath": str(z)},
                                                        {"do": "scene_state", "name": "Second"}])
    finally:
        for p, data in kept.items():
            p.write_bytes(data)
    return res


def add_on_caches(state: dict, package: Path) -> dict:
    """{kind: objects} of the Second Scene's state: Ziva's lips (the overlay) and the reference package's own preview."""
    pkg = real(package)
    return {"ziva": [o for o in state["objects"] if o["name"] == "Ziva lips" and o["caches"]],
            "package": [o for o in state["objects"] if o["name"].startswith("ASRP ziva_playback") and o["caches"]
                        and all(c["file"].startswith(pkg + os.sep) for c in o["caches"])]}


def test_every_add_on_mesh_cache_is_saved_disabled(overlays):
    """Ruling 79 (with 56): in Z every Mesh Cache modifier is saved disabled, including the one the Ziva overlay put
    on "Ziva lips" and the one Advanced "Load run folder" put on the reference package's preview."""
    before = add_on_caches(ok(overlays["before"])["state"], overlays["package"])
    for kind, objs in before.items():
        assert len(objs) == 1 and any(c["show_viewport"] for c in objs[0]["caches"]), (
            f"set-up: no shown {kind} cache in Second before the save: {ok(overlays['before'])['state']['objects']}")
    objects = overlays["read"]["objects"]
    for name in ("Ziva lips", before["package"][0]["name"]):
        assert [o for o in objects if o["name"] == name and o["caches"]], f"Z has no cache on {name}"
    on = [(o["name"], c) for o in objects for c in o["caches"] if c["show_viewport"] or c["show_render"]]
    assert not on, f"Mesh Cache modifiers saved enabled in Z: {on}"


def test_reopening_restores_the_tissue_of_the_scene_that_is_not_current(overlays):
    """Ruling 79 (control): Z reopened (reference package cut short) restores, in Second, which is not current, the
    tissue's verified cache from the export folder."""
    out = overlays["reopened"]
    done(out[0], "File > Open of Z")
    state = ok(out[1])["state"]
    assert state["current"] == "Scene", state["current"]
    tissue = [o for o in state["objects"] if o["marks"].get("asrp_object_id") == O_T]
    assert len(tissue) == 1, [o["name"] for o in state["objects"]]
    on = [c for c in tissue[0]["caches"] if c["show_viewport"]]
    assert len(on) == 1 and on[0]["file"].startswith(real(CHILD_RUNS["dir"]) + os.sep), tissue[0]["caches"]


def test_reopening_plays_nothing_unverified_in_the_scene_that_is_not_current(overlays):
    """Ruling 79: Z reopened with the reference package's point caches cut short (no check of them can pass). In
    Second, which is not current, nothing visible plays a cache that was not verified again: no shown object has an
    enabled Mesh Cache on a file of the package (Ziva's lips and the package's preview stay off or hidden)."""
    out = overlays["reopened"]
    done(out[0], "File > Open of Z")
    state = ok(out[1])["state"]
    assert state["current"] == "Scene", state["current"]
    pkg = real(overlays["package"])
    playing = [(o["name"], c) for o in state["objects"] if not o["hide_viewport"] for c in o["caches"]
               if c["show_viewport"] and c["file"].startswith(pkg + os.sep)]
    assert not playing, f"in Second unverified caches play: {playing}"


# --- follow-up A: an Advanced result in a Scene that is not current ------------------------------------------------


def test_an_advanced_result_in_a_scene_not_current_leaves_no_absolute_path(overlays, archive):
    """Ruling 77: Z (saved with Scene current) holds, in its bytes and in every asrp* property the second process
    reads, no absolute path of the run folder (and its reference package) that Advanced "Load run folder" loaded in
    Second, nor of the store, the runs or the export folder."""
    folders = {**known_folders(archive), "copied run": overlays["run"], "copied runs folder": overlays["run"].parent,
               "reference package": overlays["package"]}
    e = overlays["read"]
    problems = [f"bytes: {path_hits(blend_bytes(e), folders)}"] if path_hits(blend_bytes(e), folders) else []
    problems += [f"{w}: {path_hits(t.encode('utf-8'), folders)}" for w, t in asrp_texts(e)
                 if path_hits(t.encode("utf-8"), folders)]
    assert not problems, "absolute paths saved in Z:\n" + "\n".join(problems)


def test_an_advanced_result_in_a_scene_not_current_plays_again_once_verified(overlays):
    """Ruling 79: Z reopened as saved in a fresh Blender: in Second, which is not current, the reference package's
    preview that Advanced "Load run folder" made plays its whole cache file again (the package and the cache were
    verified on load). The damaged case is test_reopening_plays_nothing_unverified_in_the_scene_that_is_not_current."""
    out = overlays["reopened_intact"]
    done(out[0], "File > Open of Z")
    state = ok(out[1])["state"]
    assert state["current"] == "Scene", state["current"]
    pkg = real(overlays["package"])
    preview = [o for o in state["objects"] if o["name"].startswith("ASRP ziva_playback")]
    assert len(preview) == 1, [o["name"] for o in state["objects"]]
    on = [c for c in preview[0]["caches"] if c["show_viewport"] and c["file"].startswith(pkg + os.sep)]
    assert not preview[0]["hide_viewport"] and len(on) == 1, f"the verified Advanced result does not play: {preview[0]}"
    assert on[0]["bytes"] == len(pc2_bytes(FINAL)), on[0]


# --- follow-up B: save_pre itself fails -----------------------------------------------------------------------------


@pytest.fixture(scope="module")
def failing_save(archive) -> dict:
    """One Scene: Open R, attach, frame 1, first save to a/A.blend; then a plain Save of A with os.path.relpath failing
    (every hint is made with it); a Save As to x/X.blend and a Save Copy to y/Y.blend with uuid.uuid4 failing (a new
    document id is drawn for another target); then a normal Save As to w/W.blend. A second process reads all four."""
    root = archive["root"] / "rB"
    paths = {k: root / k.lower() / f"{k}.blend" for k in ("A", "X", "Y", "W")}
    for p in paths.values():
        p.parent.mkdir(parents=True, exist_ok=True)
    steps = [("open", {"do": "open", "store": str(archive["store"]), "revision": archive["R"], "store_id": archive["store_id"]}),
             ("attach", {"do": "attach", "results": str(archive["run"]), "object_id": O_T, "surface_id": F_T, "layer": LAYER}),
             ("frame", {"do": "frame", "frame": 1}),
             ("first", {"do": "save", "how": "as", "filepath": str(paths["A"])}),
             ("plain", {"do": "save", "how": "save", "inject": "relpath"}),
             ("as", {"do": "save", "how": "as", "filepath": str(paths["X"]), "inject": "uuid4"}),
             ("copy", {"do": "save", "how": "copy", "filepath": str(paths["Y"]), "inject": "uuid4"}),
             ("normal", {"do": "save", "how": "as", "filepath": str(paths["W"])})]
    out = run_blender(root / "session", [s for _, s in steps])
    res = {k: v for (k, _), v in zip(steps, out, strict=True)}
    done(res["open"], "Open")
    done(res["attach"], "attach_result")
    saved_ok(res["first"], "the first save of A")
    res.update(paths=paths, read=read_files(root / "read", list(paths.values())))
    return res


def injected(step: dict, what: str) -> dict:
    """A save whose save_pre met the injected failure: the injection really fired and Blender's save still finished."""
    assert ok(step)["injected_calls"] > 0, f"set-up: the injection was never called in {what}"
    return saved_ok(step, what)


def no_rows_and_caches_off(e: dict, name: str) -> None:
    data = blend_bytes(e)
    found = [n.decode() for n in FORBIDDEN_BYTES if n in data]
    assert not found, f"{name} holds rows or geometry: {found}"
    for s in e["scenes"]:
        setup = s["registered"].get("asrp_asset_setup", "")
        assert not forbidden(setup) and '"binding"' not in setup, f"{name}/{s['name']}: Physics setup rows saved: {setup[:200]}"
    caches = [(o["name"], m) for o in e["objects"] for m in o["caches"]]
    assert caches, f"{name}: the add-on's cache was not saved at all"
    on = [c for c in caches if c[1]["show_viewport"] or c[1]["show_render"]]
    assert not on, f"{name}: Mesh Cache modifiers saved enabled: {on}"


def test_a_failing_save_pre_still_writes_a_file_without_rows_identity_or_shown_caches(failing_save):
    """Ruling 79 (last sentence): Save As to X and Save Copy to Y, each with save_pre failing, still write their file;
    read by a second process, it holds no Physics setup rows, its add-on caches are disabled, and no Scene carries a
    reference, a document id or a first-save owner."""
    for key, name in (("as", "X"), ("copy", "Y")):
        injected(failing_save[key], f"the {name} save")
        e = failing_save["read"][real(failing_save["paths"][name])]
        assert e["opened"], e["error"]
        no_rows_and_caches_off(e, name)
        for s in e["scenes"]:
            props = merged(s)
            held = {k: props.get(k) for k in ("asrp_ref", "asrp_document_id", "asrp_first_save_owner")
                    if props.get(k) not in (None, "")}
            assert not held, f"{name}/{s['name']} carries an identity after a failed save_pre: {held}"


def test_a_failing_save_pre_leaves_memory_as_before(failing_save):
    """Ruling 79: after each save whose save_pre failed, memory is exactly as before it (a Save As moves only the
    active file path to its target)."""
    chain = (("first", "plain", True), ("plain", "as", False), ("as", "copy", True))
    for before_key, key, with_path in chain:
        before = saved_ok(failing_save[before_key], before_key)
        after = injected(failing_save[key], key)
        for part in ("scenes", "meshes", "modifiers") + (("filepath",) if with_path else ()):
            assert after[part] == before[part], f"{key} changed {part}:\nbefore {before[part]}\nafter  {after[part]}"
    assert real(failing_save["as"]["memory"]["filepath"]) == real(failing_save["paths"]["X"])


def test_a_normal_save_after_failed_ones_writes_a_correct_file(failing_save, archive):
    """Ruling 79: the normal Save As to W after the failed saves writes a correct file: the reference with hints from
    W's folder and the attached selection, a new document id, no owner, no rows, caches disabled."""
    first = saved_ok(failing_save["first"], "the first save of A")
    saved_ok(failing_save["normal"], "Save As W")
    w = failing_save["paths"]["W"]
    e = failing_save["read"][real(w)]
    found = refs(e)
    assert set(found) == {"Scene"}, sorted(found)
    check_ref(found["Scene"], w, archive, "W/Scene")
    [mod] = [m for m in first["modifiers"] if m["object_id"] == O_T]
    check_selection(found["Scene"]["selection"], w, archive, mod["receipt"], "W/Scene")
    doc = documents(e)
    assert len(doc) == 1 and is_uuid4(next(iter(doc))) and doc != {scene_doc(first)}, (doc, scene_doc(first))
    assert owner_of(scene_props(e, "Scene")) in (None, "")
    no_rows_and_caches_off(e, "W")


def test_a_failing_plain_save_keeps_the_files_identity(failing_save):
    """Ruling 79: a plain Save of A whose save_pre failed (os.path.relpath raising) still writes A, without rows and
    with its caches disabled; A keeps its identity: the reference, the document id and the owner it had in memory."""
    mem = injected(failing_save["plain"], "the plain Save of A")
    a = failing_save["paths"]["A"]
    assert real(mem["filepath"]) == real(a)
    e = failing_save["read"][real(a)]
    want = json.loads(next(s for s in mem["scenes"] if s["name"] == "Scene")["props"]["asrp_ref"])
    assert refs(e) == {"Scene": want}, refs(e)
    assert documents(e) == {scene_doc(mem)} and is_uuid4(scene_doc(mem))
    owner = owner_of(scene_props(e, "Scene"))
    assert isinstance(owner, str) and real(owner) == real(a), owner
    no_rows_and_caches_off(e, "A")


# --- follow-up C: other valid results at the hinted place ----------------------------------------------------------


def core_manifest(results: Path) -> dict:
    proc = subprocess.run([sys.executable, "-m", "asrp_core.cli", "results", "inspect", str(results)], capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=600)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return json.loads(proc.stdout)


@pytest.fixture(scope="module")
def replaced(archive) -> dict:
    """Open R, attach the final layer of a copy of the run, save q/Q.blend. Then the results at Q's hinted place become
    other valid results of the same scene: the same run, now bound (scene-binding.json, the results-required marker and
    the results.json the core derives), so its subject and revision are the same and its digest is another. Q is
    reopened in a fresh Blender, saved again with a plain Save and read by a second process."""
    from asrp_core import legacy_results
    from asrp_core import results as results_module

    root = archive["root"] / "rC"
    run = root / "run" / archive["run"].name
    shutil.copytree(archive["run"], run)
    q = root / "q" / "Q.blend"
    q.parent.mkdir(parents=True, exist_ok=True)
    out = run_blender(root / "session", [
        {"do": "open", "store": str(archive["store"]), "revision": archive["R"], "store_id": archive["store_id"]},
        {"do": "attach", "results": str(run), "object_id": O_T, "surface_id": F_T, "layer": LAYER},
        {"do": "frame", "frame": 1},
        {"do": "save", "how": "as", "filepath": str(q)}])
    for step, what in zip(out, ("Open", "attach_result", None, "Save As Q")):
        if what:
            done(step, what)
    before = core_manifest(run)
    saved_sel = refs(read_files(root / "read1", [q])[real(q)])["Scene"]["selection"]
    scene_bytes = (run / "scene.json").read_bytes()
    names = {row["id"]: row["legacy_key"] for row in entities(json.loads(scene_bytes))}
    (run / legacy_results.BINDING).write_bytes(canonical({
        "format": results_module.BINDING_FORMAT, "store_id": archive["store_id"], "revision": archive["R"],
        "display_names": names, "scene_input_sha256": sha(scene_bytes)}))
    (run / results_module.REQUIRED_NAME).write_bytes(canonical({"format": results_module.REQUIRED_FORMAT}))
    (run / results_module.RESULTS_NAME).write_bytes(
        canonical(legacy_results.read_run_folder(run, allow_binding=True).manifest))
    after = core_manifest(run)
    reopened = run_blender(root / "reopen", [{"do": "open_file", "filepath": str(q)}, {"do": "file_panel"},
                                             {"do": "scene_state", "name": "Scene"}, {"do": "memory"},
                                             {"do": "save", "how": "save"}])
    return {"before": before, "after": after, "saved_sel": saved_sel, "reopened": reopened, "Q": q,
            "read2": read_files(root / "read2", [q])[real(q)]}


def test_other_valid_results_at_the_hinted_place_are_not_attached(replaced):
    """Spec section 7, check 2: the results at the saved place are replaced by other valid results of the same scene
    (same subject and revision, another digest). Reopened: nothing is attached, the tissue's cache stays off, the File
    reference panel says these are not the results the file was showing, and asrp_ref.selection still names the
    original results, also after the next Save (never silently replaced)."""
    sel, before, after = replaced["saved_sel"], replaced["before"], replaced["after"]
    d_before, d_after = sha(canonical(before)), sha(canonical(after))
    assert sel["results_sha256"] == d_before, "set-up: Q does not name the results it was saved with"
    assert d_after != d_before, "set-up: the replacing results have the same digest"
    assert after["subject"]["id"] == before["subject"]["id"] == sel["subject_id"], "set-up: another subject"
    assert after["scene"]["revision"] == before["scene"]["revision"] == sel["revision"], "set-up: another revision"
    load, panel, state, memory_, save = replaced["reopened"]
    done(load, "File > Open of Q")
    [tissue] = [o for o in ok(state)["state"]["objects"] if o["marks"].get("asrp_object_id") == O_T]
    assert not [c for c in tissue["caches"] if c["show_viewport"] or c["show_render"]], f"attached: {tissue['caches']}"
    p = ok(panel)["panel"]["Scene"]
    assert p["shown"] and any("not the results this file was showing" in t for t in p["texts"]), p
    [scene] = [s for s in ok(memory_)["memory"]["scenes"] if s["name"] == "Scene"]
    assert json.loads(scene["props"]["asrp_ref"])["selection"] == sel, "the selection in memory was replaced"
    saved_ok(save, "the plain Save after the reopen")
    again = refs(replaced["read2"])["Scene"]["selection"]
    assert again["results_sha256"] == d_before and again["results_hint"] == sel["results_hint"], again


# --- follow-ups D and E: references a user changed without the add-on ---------------------------------------------


@pytest.fixture(scope="module")
def edited(saved) -> dict:
    """A (two bound Scenes) changed in a Blender without the add-on and saved beside A: one Scene's document id
    changed (docs), the selected Scene's asrp_ref with a session_id or a state_id (session, state), and a control
    that sets the document id to the value it already has (same). Each is reopened in a fresh Blender with the add-on."""
    ready(saved)
    a = saved["paths"]["A"]
    props = scene_props(entry(saved, "A"), "Scene")
    doc, ref = props["asrp_document_id"], json.loads(props["asrp_ref"])
    files = {"same": ("Second", "asrp_document_id", doc), "docs": ("Second", "asrp_document_id", str(uuid.uuid4())),
             "session": ("Scene", "asrp_ref", dumps({**ref, "session_id": str(uuid.uuid4())})),
             "state": ("Scene", "asrp_ref", dumps({**ref, "state_id": str(uuid.uuid4())}))}
    dst = {k: a.with_name(f"A_{k}.blend") for k in files}
    edits = [{"src": str(a), "dst": str(dst[k]), "scene": s, "prop": p, "value": v} for k, (s, p, v) in files.items()]
    root = a.parent.parent / "edited"
    read = read_files(root / "read", list(dst.values()), edits)
    reopened = {k: run_blender(root / k, [{"do": "open_file", "filepath": str(f)}, {"do": "file_panel"},
                                          {"do": "scene_state", "name": "Scene"}, {"do": "scene_state", "name": "Second"}])
                for k, f in dst.items()}
    return {"read": {k: read[real(f)] for k, f in dst.items()}, "reopened": reopened}


def dumps(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def reopen_view(out: list) -> dict:
    done(out[0], "File > Open")
    return {"panel": ok(out[1])["panel"],
            "on": {name: [(o["name"], c["file"]) for o in ok(step)["state"]["objects"] for c in o["caches"]
                          if c["show_viewport"] or c["show_render"]] for name, step in (("Scene", out[2]), ("Second", out[3]))}}


def test_a_file_changed_without_the_add_on_but_still_valid_reopens(edited):
    """Control for D and E: the same way of changing a file, setting the document id to the value it has, leaves a
    file whose Scene is opened again: its tissue plays, no File reference panel is drawn."""
    assert len(documents(edited["read"]["same"])) == 1
    view = reopen_view(edited["reopened"]["same"])
    assert not any(p["shown"] for p in view["panel"].values()), view["panel"]
    assert view["on"]["Scene"], "the unchanged file's attached result does not play again"


def test_scenes_that_disagree_on_their_document_are_not_opened_again(edited):
    """D: the bound Scenes of a file disagree on asrp_document_id (one changed without the add-on). Reopened with the
    add-on: no Scene is opened again (no cache plays in either) and each says so in the File reference panel."""
    assert len(documents(edited["read"]["docs"])) == 2, "set-up: the edit did not give the Scenes two document ids"
    view = reopen_view(edited["reopened"]["docs"])
    for name in ("Scene", "Second"):
        p = view["panel"][name]
        assert p["shown"] and any("do not agree on their document" in t for t in p["texts"]), (name, p)
        assert not view["on"][name], f"{name}: caches play although the document is in doubt: {view['on'][name]}"


@pytest.mark.parametrize("field", ["session", "state"])
def test_a_reference_with_a_session_or_state_is_damaged(edited, field):
    """E: asrp_ref of the selected Scene carries a non-null session_id or state_id (spec section 7: both are null in a
    file). Reopened: that reference counts as damaged, its Scene is not opened again (its tissue stays off) and the
    File reference panel says so."""
    raw = scene_props(edited["read"][field], "Scene")["asrp_ref"]
    assert json.loads(raw)[f"{field}_id"] is not None, "set-up: the edit did not stick"
    view = reopen_view(edited["reopened"][field])
    p = view["panel"]["Scene"]
    assert p["shown"] and any("damaged" in t for t in p["texts"]), p
    assert not view["on"]["Scene"], f"the Scene with a damaged reference plays: {view['on']['Scene']}"
