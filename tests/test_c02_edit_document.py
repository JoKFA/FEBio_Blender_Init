"""C02 / T-44 ticket 013: the Blender add-on's Physics setup gets "Edit parameters". An edit made in file B publishes a
child revision and only B moves to it; file A keeps the parent (spec sections 3, 6 and 7; rulings 37, 38, 39, 54; the
follow-up rulings 80 to 84 at the end of this file).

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
import re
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


ASSET_PREFIX = "ASRP "  # ruling 84: the name Open gives an object is this prefix plus the label


def open_name(name: str, label: str) -> bool:
    """The name Open gives: "ASRP " + label, or that with Blender's numeric suffix (".001") for a second object."""
    return re.fullmatch(re.escape(ASSET_PREFIX + label) + r"(\.\d{3,})?", name) is not None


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


def child_env(tmp: Path) -> dict:
    """No ASRP_* of this shell, the repository as the project, and ASRP_RUNS_DIR under the test's temporary folder, so
    the add-on exports nothing into the repository's runs folder."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("ASRP_")}
    env.update({"ASRP_PROJECT": str(REPO), "PYTHONIOENCODING": "utf-8", "ASRP_RUNS_DIR": str(tmp / "asrp_runs")})
    return env


REPORT = re.compile(r"^(Info|Warning|Error): (.*)$")


def step_reports(stdout: str) -> dict:
    """{step index: [(level, text)]}: the operator reports Blender printed between the driver's step markers."""
    out, current = {}, None
    for line in stdout.splitlines():
        m = re.match(r"^@@ASRP-STEP (\d+) (BEGIN|END)$", line.strip())
        if m:
            current = int(m.group(1)) if m.group(2) == "BEGIN" else None
            continue
        r = REPORT.match(line.strip())
        if current is not None and r:
            out.setdefault(current, []).append([r.group(1), r.group(2)])
    return out


def run_script(script: Path, tmp: Path, payload: dict, key: str) -> list:
    tmp.mkdir(parents=True, exist_ok=True)
    spec, result = tmp / f"{key}.json", tmp / f"{key}_result.json"
    result.unlink(missing_ok=True)
    spec.write_text(json.dumps({"result": str(result), **payload}, ensure_ascii=False), encoding="utf-8")
    done = subprocess.run([str(blender_exe()), "--background", "--factory-startup", "--python-exit-code", "1",
                           "--python", str(script), "--", str(spec)], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=1800, cwd=tmp, env=child_env(tmp))
    assert done.returncode == 0 and result.is_file(), done.stdout[-4000:] + done.stderr[-4000:]
    out = json.loads(result.read_text(encoding="utf-8"))[key]
    if key == "steps":
        reports = step_reports(done.stdout)
        for i, step in enumerate(out):
            step["reports"] = reports.get(i, [])
    return out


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
    # Rulings 86 and 44: a refusal that tells the user to press Apply names the button as drawn, "Apply edits".
    assert not re.search(r"\bpress(es)? (the )?Apply\b(?! edits)", step["error"], re.IGNORECASE), step["error"]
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


def test_the_open_name_helper():
    assert open_name("ASRP 骨头", DUP) and open_name("ASRP 骨头.001", DUP)
    assert not open_name("骨头", DUP) and not open_name("骨头.001", DUP) and not open_name("ASRP 骨头x", DUP)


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
    """Check 1: both bones labelled 骨头 in B; each object takes the name Open gives, "ASRP " plus the label (ruling 84),
    and Blender suffixes one of them; each mesh keeps its own id."""
    ready(main)
    done(main["apply"], "Apply")
    for dump in (ok(main["dump_after"])["dump"], ok(main["dump_reattach"])["dump"]):
        names = [one(dump, oid)["name"] for oid in BONES]
        assert all(open_name(n, DUP) for n in names) and names[0] != names[1], names
    saved = {o["marks"].get("asrp_object_id"): o["name"] for o in main["read"][real(main["B"])]["objects"]}
    assert all(open_name(saved[oid], DUP) for oid in BONES) and saved[BONES[0]] != saved[BONES[1]], saved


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
    draws an edit control or Apply, so the collapsed default layout does not grow. Ruling 81: the controls and Apply
    are in a child panel of Physics setup that is itself closed by default."""
    ready(main)
    p = ok(main["panel_b_r"])
    assert not p["errors"], p["errors"]
    assert "DEFAULT_CLOSED" in p["panels"]["ASRP_PT_setup"]["options"]
    holders = {x["panel"] for x in p["props"] if x["owner_id"] is not None or x["entity_id"] is not None}
    holders |= {o["panel"] for o in p["ops"] if o["idname"] == "asrp.apply_edits"}
    assert holders, "no panel draws the edit controls"
    for name in holders:
        info = p["panels"][name]
        assert name != "ASRP_PT_setup" and info["under_setup"], f"{name}: the controls are not in a child of Physics setup"
        assert "DEFAULT_CLOSED" in info["options"], f"{name}: the child panel with the controls is open by default"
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
    assert open_name(one(ok(single["dump_l"])["dump"], O_T)["name"], LABEL_T)  # ruling 84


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


# --- rulings 80 to 84 (the coordinator's rulings after the review of ticket 013) -------------------------------------
#
# Where the expected values come from: as above (START, the view's display names = the v1 row names, R computed here by
# spec sections 1 and 3). Assumption for ruling 81 (no private name): the edit fields are PropertyGroups reachable from
# a Python-defined property of a Blender Scene or of the window manager, with string attributes owner_id/field or
# entity_id (the driver's "fields" step); the drawn controls are found as the entry point at the top of this file says.

OTHER = "Other scene"
SOURCE_SCENE = "Scene"  # the one Blender Scene of --factory-startup
TYPED = "typed, not applied"


def view_labels(arc: dict) -> dict:
    """The view's display names before any rename: the v1 row names (spec section 1's entity rows)."""
    return {e["id"]: e["display_name"] for e in entities(json.loads((arc["run"] / "scene.json").read_bytes()))}


def shows(value, number: float) -> bool:
    """A field shows this number: its text reads as exactly it (ruling 60 as amended: no float32 allowance)."""
    if isinstance(value, str):
        try:
            return float(value.strip()) == number
        except ValueError:
            return False
    return isinstance(value, float) and value == number


def drawn(panel: dict) -> tuple[dict, dict]:
    assert not panel["errors"], panel["errors"]
    return ({(o, f): v for o, f, v in panel["values"]["params"]}, dict(panel["values"]["labels"]))


def holds_view_values(panel: dict, arc: dict, params: dict | None = None, labels: dict | None = None) -> None:
    """Every edit control shows the view's value (or the given ones): the four parameters, every label."""
    got_p, got_l = drawn(panel)
    assert set(got_p) == EDITABLE, got_p
    want_p = {(p[0], p[1]): v for p, v in {**START, **(params or {})}.items()}
    wrong = {k: (got_p[k], want_p[k]) for k in want_p if not shows(got_p[k], want_p[k])}
    assert not wrong, f"fields that do not show the view's value (shown, wanted): {wrong}"
    names = {**view_labels(arc), **(labels or {})}
    assert {O_T, *BONES} <= set(got_l), got_l
    wrong = {e: (got_l[e], names.get(e)) for e in got_l if got_l[e] != names.get(e)}
    assert not wrong, f"labels that are not the view's (shown, wanted): {wrong}"


def field_keys(fields: list, scene: str = SOURCE_SCENE) -> tuple[set, set]:
    here = [f for f in fields if f["scene"] in (scene, "")]
    return ({(f["owner_id"], f["field"]) for f in here if "owner_id" in f}, {f["entity_id"] for f in here if "entity_id" in f})


def edits_started(step: dict) -> list:
    return [s["argv"] for s in step["spawned"] if s["edit"]]


def test_the_helpers_of_rulings_80_to_84():
    assert shows("0.015", 0.015) and shows(" 0.015 ", 0.015) and not shows(f32(0.015), 0.015) and shows(0.015, 0.015)
    assert not shows("999.0", 0.015) and not shows("", 0.015) and not shows(0.0, 0.015) and not shows("0,015", 0.015)
    out = step_reports("x\n@@ASRP-STEP 3 BEGIN\nWarning: a b\nInfo: c\n@@ASRP-STEP 3 END\nError: outside\n")
    assert out == {3: [["Warning", "a b"], ["Info", "c"]]}


# ruling 81: the fields exist after Open without a draw; a draw does nothing; a reload never keeps the file's values

FIELDS_S1 = ["open", "fields", "spy", "panel", "set_e", "set_label", "tamper", "panel_tampered", "save"]
FIELDS_S2 = ["open_file", "fields", "spy", "panel", "apply_nothing", "set_e", "set_label", "apply", "fields_after",
             "panel_after", "spy_after"]
FIELDS_S3 = ["open_file", "fields", "panel", "apply"]


@pytest.fixture(scope="module")
def fields(archive) -> dict:
    root = archive["root"] / "fields"
    store = session_store(archive, root)
    x = root / "x" / "X.blend"
    x.parent.mkdir(parents=True)
    s1 = named(run_blender(root / "s1", [
        open_step(archive, store), {"do": "fields"}, {"do": "spy_draw"}, {"do": "panel"},
        set_param(E, NEW_E), set_label(BONES[0], TYPED),
        {"do": "tamper_fields", "keep": [[E[0], E[1]], [BONES[0]]]}, {"do": "panel"},
        {"do": "save", "how": "as", "filepath": str(x)}]), FIELDS_S1)
    out = {"store": store, "X": x, "s1": s1, "s2": None, "s3": None}
    if not s1["save"].get("finished"):
        return out
    out["events_before_s2"] = store_events(store)
    out["s2"] = named(run_blender(root / "s2", [
        {"do": "open_file", "filepath": str(x)}, {"do": "fields"}, {"do": "spy_draw"}, {"do": "panel"}, {"do": "apply"},
        set_param(E, NEW_E), set_label(O_T, LABEL_T), {"do": "apply"}, {"do": "fields"}, {"do": "panel"},
        {"do": "spy_draw"}]), FIELDS_S2)
    out["events_s2"] = store_events(store)
    moved = root / "moved store"  # the store cannot be found from X any more
    store.rename(moved)
    out.update(moved=moved, moved_before=official(moved))
    out["s3"] = named(run_blender(root / "s3", [{"do": "open_file", "filepath": str(x)}, {"do": "fields"},
                                                {"do": "panel"}, {"do": "apply"}]), FIELDS_S3)
    out["moved_after"] = official(moved)
    return out


def test_the_edit_fields_exist_right_after_open_without_a_draw(fields, archive):
    """Ruling 81: Open makes the fields: before anything is drawn there is one per editable parameter (exactly the four
    of spec section 3) and one per label; the first draw then shows the view's values and writes nothing."""
    done(fields["s1"]["open"], "Open (ticket 009)")
    params, labels = field_keys(ok(fields["s1"]["fields"])["fields"])
    assert params == EDITABLE and {O_T, *BONES} <= labels, f"fields before any draw: params {params}, labels {labels}"
    assert ok(fields["s1"]["spy"])["changed"] == [], fields["s1"]["spy"]["changed"]
    holds_view_values(ok(fields["s1"]["panel"]), archive)


def test_drawing_physics_setup_starts_no_process_writes_nothing_and_arms_no_timer(fields):
    """Ruling 81: drawing Physics setup and the panels under it, right after Open, right after a reload and after an
    Apply: no process is started, no timer registered, nothing of Blender's data changes."""
    done(fields["s1"]["open"], "Open (ticket 009)")
    assert fields["s2"] is not None, f"Save As X failed: {fields['s1']['save']}"
    for where, step in (("after Open", fields["s1"]["spy"]), ("after the reload", fields["s2"]["spy"]),
                        ("after an Apply", fields["s2"]["spy_after"])):
        s = ok(step)
        assert not s["errors"], (where, s["errors"])
        assert s["spawned"] == [], f"{where}: the draw started {s['spawned']}"
        assert s["timers"] == [], f"{where}: the draw registered timers {s['timers']}"
        assert s["changed"] == [], f"{where}: the draw changed {s['changed']}"


def test_after_save_and_reopen_the_fields_hold_the_store_values_not_the_file_s(fields, archive):
    """Ruling 81: a typed E and a typed label (not applied) and made-up values written into every other part of every
    field are saved with X; reopened in a fresh Blender, every field shows the store's value, and Apply sends nothing."""
    s1 = fields["s1"]
    done(s1["save"], "Save As X")
    tampered_p, tampered_l = drawn(ok(s1["panel_tampered"]))  # set-up guard: X really carries other values
    assert shows(tampered_p[(E[0], E[1])], NEW_E) and tampered_l[BONES[0]] == TYPED, (tampered_p, tampered_l)
    assert shows(tampered_p[(NU[0], NU[1])], 999.0) and tampered_l[O_T] == "tampered", (tampered_p, tampered_l)
    s2 = fields["s2"]
    done(s2["open_file"], "File > Open X")
    params, labels = field_keys(ok(s2["fields"])["fields"])
    assert params == EDITABLE and {O_T, *BONES} <= labels, (params, labels)
    holds_view_values(ok(s2["panel"]), archive)
    assert edits_started(ok(s2["apply_nothing"])) == [], "Apply after the reload sent an edit: a saved value was used"
    assert fields["events_before_s2"] == [] and len(fields["events_s2"]) == 1, fields["events_s2"]


def test_after_an_apply_the_fields_hold_the_child_values(fields, archive):
    """Ruling 81: after an Apply (E and the tissue's label) the fields show the child's values: E the new number, the
    tissue's label the new one, everything else the view's."""
    s2 = fields["s2"]
    assert s2 is not None, f"Save As X failed: {fields['s1']['save']}"
    done(s2["apply"], "Apply after the reload")
    want = child(archive, [(E[2], NEW_E)], {O_T: LABEL_T})
    assert [(e["parent_revision"], e["revision"]) for e in fields["events_s2"]] == [(archive["R"], want)]
    holds_view_values(ok(s2["panel_after"]), archive, {E: NEW_E}, {O_T: LABEL_T})


def test_with_the_store_missing_on_reopen_there_are_no_fields_and_apply_refuses(fields):
    """Ruling 81: X reopened while its store cannot be found: no edit field exists or is drawn, Apply is refused and
    starts no edit, and the store (looked at where it was moved) is unchanged."""
    s3 = fields["s3"]
    assert s3 is not None, f"Save As X failed: {fields['s1']['save']}"
    ok(s3["open_file"])
    assert ok(s3["fields"])["fields"] == [], f"fields made without a verified scene: {s3['fields']['fields']}"
    p = ok(s3["panel"])
    assert p["controls"]["params"] == [] and p["controls"]["labels"] == [], p["controls"]
    step = refused(s3["apply"], "Apply without the store")
    assert edits_started(step) == [], edits_started(step)
    assert fields["moved_after"] == fields["moved_before"], "the store changed"


# ruling 80: an object or mesh shared with another Blender Scene

SHARED_KEYS = ["open", "attach", "frame", "set_e", "set_label", "other", "dump_src", "dump_other", "memory", "fields",
               "panel", "apply", "dump_src2", "dump_other2", "memory2", "fields2", "panel2"]


@pytest.fixture(scope="module", params=["linked_copy", "linked_mesh"])
def shared(request, archive) -> dict:
    case = request.param
    root = archive["root"] / f"shared_{case}"
    store = session_store(archive, root)
    other = ({"do": "copy_scene", "type": "LINK_COPY", "name": OTHER} if case == "linked_copy"
             else {"do": "twin", "object_id": O_T, "scene": OTHER, "name": "Twin"})
    look = [{"do": "dump"}, {"do": "dump", "scene": OTHER}, {"do": "memory"}, {"do": "fields"}, {"do": "panel"}]
    steps = [open_step(archive, store), attach(archive), {"do": "frame", "frame": 1}, set_param(E, NEW_E),
             set_label(BONES[0], DUP), other, *look, {"do": "apply"}, *look]
    before = official(store)
    out = named(run_blender(root / "session", steps), SHARED_KEYS)
    out.update(case=case, store=store, before=before, after=official(store))
    return out


def test_an_edit_is_refused_when_an_object_or_its_mesh_is_in_another_scene(shared, archive):
    """Ruling 80: with a linked copy of the Scene, or another object in another Scene using the tissue's mesh, Apply is
    refused before anything is published (no edit started, the store unchanged) and names the object and the other
    Scene."""
    done(shared["open"], "Open (ticket 009)")
    done(shared["attach"], "attach_result (ticket 010)")
    other = ok(shared["other"])
    src = ok(shared["dump_src"])["dump"]
    if shared["case"] == "linked_copy":  # set-up guard: the copy holds the very same objects
        assert other.get("finished") and other["scene"] == OTHER and other["current"] == SOURCE_SCENE, other
        one(ok(shared["dump_other"])["dump"], O_T)
        names = [o["name"] for o in src["objects"] if o.get("marks", {}).get("asrp_object_id")]
    else:
        assert other["mesh_users"] == 2 and other["scene"] == OTHER, other
        names = [one(src, O_T)["name"], other["twin"]]
    step = refused(shared["apply"], "Apply")
    assert edits_started(step) == [], f"an edit was started: {edits_started(step)}"
    assert shared["after"] == shared["before"], "the store changed"
    assert OTHER in step["error"] and any(n in step["error"] for n in names), (step["error"], names)


def test_a_refused_shared_edit_changes_nothing_in_either_scene(shared, archive):
    """Ruling 80: after the refusal both Scenes are as before: objects, names, marks, rows, caches, evaluated rows,
    every Scene's asrp_ref and document id, the fields (the typed values are still there)."""
    done(shared["open"], "Open (ticket 009)")
    refused(shared["apply"], "Apply")
    keep = ("name", "type", "marks", "rows", "co_f32_hex", "polygons", "modifiers", "eval_local_f32_hex")
    for a, b in (("dump_src", "dump_src2"), ("dump_other", "dump_other2")):
        before, after = ok(shared[a])["dump"], ok(shared[b])["dump"]
        assert [{k: o.get(k) for k in keep} for o in after["objects"]] == [
            {k: o.get(k) for k in keep} for o in before["objects"]], a
    plays_final(ok(shared["dump_src2"])["dump"], archive, archive["R"], archive["R"])
    ids = lambda m: {n: (s.get("asrp_ref"), s.get("asrp_document_id")) for n, s in m["memory"]["scenes"].items()}  # noqa: E731
    assert ids(ok(shared["memory2"])) == ids(ok(shared["memory"]))
    assert ok(shared["fields2"])["fields"] == ok(shared["fields"])["fields"]
    assert drawn(ok(shared["panel2"])) == drawn(ok(shared["panel"]))
    assert shows(drawn(ok(shared["panel2"]))[0][(E[0], E[1])], NEW_E)


FULL_S1 = ["open", "attach", "frame", "copy", "set_e", "apply", "frame2", "dump_src", "dump_copy", "save"]
FULL_S2 = ["open_file", "switch", "dump_copy", "switch_back", "dump_src"]
COPY = "Copy scene"


def full_copy_session(archive: dict, root: Path, with_edit: bool) -> dict:
    store = session_store(archive, root)
    f = root / "f" / "F.blend"
    f.parent.mkdir(parents=True)
    edit = [set_param(E, NEW_E), {"do": "apply"}] if with_edit else [{"do": "dirty"}, {"do": "dirty"}]
    s1 = named(run_blender(root / "s1", [
        open_step(archive, store), attach(archive), {"do": "frame", "frame": 1},
        {"do": "copy_scene", "type": "FULL_COPY", "name": COPY}, *edit, {"do": "frame", "frame": 1}, {"do": "dump"},
        {"do": "dump", "scene": COPY}, {"do": "save", "how": "as", "filepath": str(f)}]), FULL_S1)
    out = {"store": store, "s1": s1, "s2": None, "events": store_events(store)}
    if s1["save"].get("finished"):
        out["s2"] = named(run_blender(root / "s2", [
            {"do": "open_file", "filepath": str(f)}, {"do": "switch_scene", "name": COPY}, {"do": "dump"},
            {"do": "switch_scene", "name": SOURCE_SCENE}, {"do": "dump"}]), FULL_S2)
    return out


@pytest.fixture(scope="module")
def full_copy(archive) -> dict:
    return full_copy_session(archive, archive["root"] / "full_copy", True)


def test_a_full_copy_of_the_scene_is_not_in_the_way_and_keeps_the_parent(full_copy, archive):
    """Ruling 80: a full copy of the Scene has its own meshes: an edit in the source moves the source only; the copy
    stays on R and still plays its result, and both stay so in the saved file."""
    s1 = full_copy["s1"]
    done(s1["open"], "Open (ticket 009)")
    done(s1["attach"], "attach_result (ticket 010)")
    copy = done(s1["copy"], "Blender's Scene copy (FULL_COPY)")
    assert copy["scene"] == COPY and copy["current"] == SOURCE_SCENE, copy
    done(s1["apply"], "Apply in the source Scene")
    want = child(archive, [(E[2], NEW_E)])
    assert [(e["parent_revision"], e["revision"]) for e in full_copy["events"]] == [(archive["R"], want)]
    src, cp = ok(s1["dump_src"])["dump"], ok(s1["dump_copy"])["dump"]
    assert one(src, O_T)["marks"].get("asrp_revision") == want
    assert one(src, O_T)["mesh_name"] != one(cp, O_T)["mesh_name"], "set-up: the copy shares the source's mesh"
    plays_final(cp, archive, archive["R"], archive["R"])
    s2 = full_copy["s2"]
    assert s2 is not None, f"Save As F failed: {s1['save']}"
    done(s2["open_file"], "File > Open F")
    # Not asserted: that the copy's cache is enabled again right after the reload (ruling 79). Measured: it is not, even
    # with no edit at all; reported as a defect outside ticket 013.
    assert one(ok(s2["dump_copy"])["dump"], O_T)["marks"].get("asrp_revision") == archive["R"]
    assert one(ok(s2["dump_src"])["dump"], O_T)["marks"].get("asrp_revision") == want


# ruling 82: what a number field accepts; ruling 84: the refusal names "Open asset", the last line of Physics setup

BAD_NUMBERS = ["1_6e-2", "０.０１６", "inf", "nan", "", "0,015"]  # float() takes the first four
GOOD_NUMBERS = {E: " 0.02 ", NU: "+2e-2", RHO: "2E-2", DAMP: ".02"}  # each is the number 0.02
GOOD_LAST = "2."  # the number 2.0 (a float: "2." is a decimal-point literal), typed into damping


def good_children(arc: dict) -> tuple[str, str]:
    c1 = child(arc, [(p[2], 0.02) for p in GOOD_NUMBERS])
    return c1, child(arc, [(p[2], 0.02) for p in (E, NU, RHO)] + [(DAMP[2], 2.0)])


def test_the_number_inputs_are_what_ruling_82_names():
    """Guard: float() takes 1_6e-2 (0.16), the full-width 0.016, inf and nan, so a check that leans on float() alone
    lets them through; it refuses the empty text and 0,015; the good forms are all 0.02 (and 2.0)."""
    assert [float(t) for t in BAD_NUMBERS[:2]] == [0.16, 0.016] and BAD_NUMBERS[1].isascii() is False
    assert float(BAD_NUMBERS[2]) == float("inf") and float(BAD_NUMBERS[3]) != float(BAD_NUMBERS[3])
    for text in BAD_NUMBERS[4:]:
        with pytest.raises(ValueError):
            float(text)
    assert {float(t) for t in GOOD_NUMBERS.values()} == {0.02} and float(GOOD_LAST) == 2.0


def parse_keys() -> list:
    keys = ["apply_unbound", "open", "panel"]
    for i in range(len(BAD_NUMBERS)):
        keys += [f"set_bad{i}", f"apply_bad{i}", f"panel_bad{i}"]
    return keys


ACCEPT_KEYS = ["open", *[f"set_good{i}" for i in range(len(GOOD_NUMBERS))], "apply_good", "set_last", "apply_last"]


@pytest.fixture(scope="module")
def parsing(archive) -> dict:
    root = archive["root"] / "parsing"
    store = session_store(archive, root)
    steps = [{"do": "apply"}, open_step(archive, store), {"do": "panel"}]
    for text in BAD_NUMBERS:
        steps += [set_param(RHO, text), {"do": "apply"}, {"do": "panel"}]
    before = official(store)
    out = named(run_blender(root / "session", steps), parse_keys())
    out.update(store=store, before=before, after=official(store))
    return out


@pytest.fixture(scope="module")
def accepting(archive) -> dict:
    root = archive["root"] / "accepting"
    store = session_store(archive, root)
    steps = [open_step(archive, store), *[set_param(p, t) for p, t in GOOD_NUMBERS.items()], {"do": "apply"},
             set_param(DAMP, GOOD_LAST), {"do": "apply"}]
    out = named(run_blender(root / "session", steps), ACCEPT_KEYS)
    out.update(store=store, events=store_events(store))
    return out


def test_a_number_field_refuses_what_is_not_plain_ascii_digits(parsing, archive):
    """Ruling 82: 1_6e-2, full-width digits, inf, nan, an empty field and 0,015 in the density field: each Apply is
    refused naming the field, starts no process at all and publishes nothing; the field still holds what was typed."""
    done(parsing["open"], "Open (ticket 009)")
    for i, text in enumerate(BAD_NUMBERS):
        ok(parsing[f"set_bad{i}"])
        step = refused(parsing[f"apply_bad{i}"], f"Apply with density {text!r}")
        assert step["spawned"] == [], f"{text!r}: processes started {[s['argv'] for s in step['spawned']]}"
        assert "density" in step["error"].lower(), f"{text!r}: the refusal does not name the field: {step['error']}"
        assert drawn(ok(parsing[f"panel_bad{i}"]))[0][(RHO[0], RHO[1])] == text, f"{text!r}: the field lost the text"
    assert parsing["after"] == parsing["before"], "a refused number changed the store"


def test_a_number_field_accepts_ascii_forms_and_publishes_exactly_that_number(accepting, archive):
    """Ruling 82: " 0.02 ", "+2e-2", "2E-2" and ".02" (E, nu, density, damping in one Apply) and then "2." (damping)
    are accepted; the children are the independently computed R, and `asrp scene inspect` (a separate process) reads
    exactly 0.02 four times and then damping 2.0."""
    done(accepting["open"], "Open (ticket 009)")
    done(accepting["apply_good"], "Apply of the ASCII forms")
    done(accepting["apply_last"], "Apply of 2.")
    c1, c2 = good_children(archive)
    assert sorted((e["parent_revision"], e["revision"]) for e in accepting["events"]) == sorted(
        [(archive["R"], c1), (c1, c2)]), accepting["events"]
    for revision, damping in ((c1, 0.02), (c2, 2.0)):
        proc = subprocess.run([sys.executable, "-m", "asrp_core.cli", "scene", "inspect", revision, "--store",
                               str(accepting["store"]), "--expect-store-id", archive["store_id"]], capture_output=True,
                              text=True, encoding="utf-8", errors="replace", timeout=300, cwd=archive["root"])
        assert proc.returncode == 0, proc.stderr
        values = {(p["owner_id"], p["field"]): p["value"] for p in json.loads(proc.stdout)["parameters"]}
        for param in (E, NU, RHO, DAMP):
            want = damping if param is DAMP else 0.02
            got = values[(param[0], param[1])]
            assert type(got) is float and got == want, (revision[:8], param[1], got)


def test_a_refusal_that_asks_to_open_a_scene_names_open_asset(parsing):
    """Rulings 84 and 44: Apply in a Blender Scene with nothing opened is refused and names the button "Open asset"."""
    step = refused(parsing["apply_unbound"], "Apply with nothing opened")
    assert "Open asset" in step["error"], step["error"]


def test_the_last_line_of_physics_setup(parsing):
    """Ruling 84: Physics setup no longer says "Read-only in this version." and keeps "Marking meshes as bone or
    tissue in Blender comes later." (compared without spaces: the panel wraps long lines)."""
    done(parsing["open"], "Open (ticket 009)")
    p = ok(parsing["panel"])
    assert "ASRP_PT_setup" not in p["errors"], p["errors"]
    text = "".join(t["text"] for t in p["texts"] if t["panel"] == "ASRP_PT_setup").replace(" ", "")
    assert "Marking meshes as bone or tissue in Blender comes later.".replace(" ", "") in text, text
    assert "Read-only in this version.".replace(" ", "") not in text, text


# ruling 83: a rename-only Apply whose shown result no longer verifies

LOST_KEYS = ["open", "attach", "frame", "dump_before", "set_label", "damage_run", "damage_cache", "apply", "dirty",
             "frame2", "dump_after", "probe", "memory"]


@pytest.fixture(scope="module")
def lost(archive) -> dict:
    root = archive["root"] / "lost_result"
    store = session_store(archive, root)
    run = root / "run copy"  # this session's own copy of the run folder: it is damaged below
    shutil.copytree(archive["run"], run)
    probe = root / "p" / "P.blend"
    probe.parent.mkdir(parents=True)
    steps = [open_step(archive, store), {**attach(archive), "results": str(run)}, {"do": "frame", "frame": 1},
             {"do": "dump"}, set_label(O_T, LABEL_T),
             {"do": "damage", "path": str(run / "final" / "display.npy")}, {"do": "damage", "object_id": O_T},
             {"do": "apply"}, {"do": "dirty"}, {"do": "frame", "frame": 1}, {"do": "dump"},
             {"do": "save", "how": "copy", "filepath": str(probe)}, {"do": "memory"}]
    out = named(run_blender(root / "session", steps), LOST_KEYS)
    out.update(store=store, probe_path=probe, events=store_events(store), read=None)
    if out["probe"].get("finished"):
        out["read"] = read_files(root / "read", [probe])
    return out


def test_a_rename_whose_shown_result_no_longer_verifies_still_moves_the_file(lost, archive):
    """Ruling 83: the shown result's files are damaged (the run's final array and the cache the modifier plays) before
    a rename-only Apply: the edit is published, the file moves to the child (marks, reference, the object's name), the
    shown result is cleared (at rest, no selection), the Apply says so, and the file is marked changed."""
    done(lost["open"], "Open (ticket 009)")
    done(lost["attach"], "attach_result (ticket 010)")
    plays_final(ok(lost["dump_before"])["dump"], archive, archive["R"], archive["R"])
    ok(lost["damage_run"]), ok(lost["damage_cache"])
    want = child(archive, [], {O_T: LABEL_T})
    assert [(e["parent_revision"], e["revision"]) for e in lost["events"]] == [(archive["R"], want)], lost["events"]
    step = ok(lost["apply"])
    said = [step["error"]] + [text for _level, text in step["reports"]]
    assert any("result" in s.lower() for s in said), f"the Apply does not say the shown result was cleared: {said}"
    dump = ok(lost["dump_after"])["dump"]
    t = one(dump, O_T)
    assert t["marks"].get("asrp_revision") == want, t["marks"]
    at_rest(dump)
    assert open_name(t["name"], LABEL_T), t["name"]  # ruling 84
    assert ok(lost["dirty"])["dirty"] is True, "the file is not marked changed"
    ref = the_ref(lost["read"][real(lost["probe_path"])])
    assert ref["revision"] == want and ref["selection"] is None, ref


# ruling 86: edit fields count only when this Blender session made them (by binding a verified view to that Scene)

FOREIGN = "Foreign scene"
FOREIGN_KEYS = ["open", "panel_src", "remember", "make", "make2", "switch", "fields", "panel", "set_stored", "apply",
                "switch_back", "open_again", "set_e", "apply_src"]


@pytest.fixture(scope="module", params=["full_copy", "appended", "reregistered"])
def foreign(request, archive) -> dict:
    """Fields that reach a Blender Scene without this session's Open: Blender's full copy of the opened Scene, the
    Scene appended (File > Append) from a saved copy of the file into the open file, the add-on disabled and enabled
    again while the file stays open. Then the source Scene edits again (after a new Open in the third case)."""
    case = request.param
    root = archive["root"] / f"foreign_{case}"
    store = session_store(archive, root)
    a = root / "a" / "A.blend"
    a.parent.mkdir(parents=True)
    where = SOURCE_SCENE if case == "reregistered" else FOREIGN
    copy = a.with_name("A_copy.blend")  # Blender cannot append from the open file itself: append from a byte copy
    make = {
        "full_copy": [{"do": "copy_scene", "type": "FULL_COPY", "name": FOREIGN}, {"do": "dirty"}],
        "appended": [{"do": "save", "how": "as", "filepath": str(a)}, {"do": "copy_file", "src": str(a), "dst": str(copy)},
                     {"do": "append_scene", "path": str(copy), "source": SOURCE_SCENE, "name": FOREIGN}],
        "reregistered": [set_param(E, SIB_E), {"do": "reregister"}],
    }[case]
    steps = [open_step(archive, store), {"do": "panel"}, {"do": "remember_control", "owner_id": E[0], "field": E[1]},
             *make]
    steps += [{"do": "switch_scene", "name": where}, {"do": "fields"}, {"do": "panel"},
              {"do": "set_stored", "scene": where, "owner_id": E[0], "field": E[1], "value": repr(NEW_E)},
              {"do": "apply"}, {"do": "switch_scene", "name": SOURCE_SCENE},
              open_step(archive, store) if case == "reregistered" else {"do": "dirty"},
              set_param(E, NEW_E), {"do": "apply"}]
    keys = FOREIGN_KEYS[:3] + (["make", "make1", "make2"] if case == "appended" else ["make", "make2"]) + FOREIGN_KEYS[5:]
    out = named(run_blender(root / "session", steps), keys)
    out.update(case=case, where=where, store=store, events=store_events(store))
    return out


def test_fields_that_reached_a_scene_without_this_session_s_open_are_not_shown(foreign):
    """Ruling 86: the Scene carries the edit fields (set-up guard), but the edit panel draws no field and no Apply
    button that works."""
    done(foreign["open"], "Open (ticket 009)")
    for k in ("make", "make2", "switch", "set_stored"):
        ok(foreign[k])
    params, _labels = field_keys(ok(foreign["fields"])["fields"], foreign["where"])
    assert (E[0], E[1]) in params, f"set-up: the {foreign['case']} Scene carries no edit fields: {params}"
    p = ok(foreign["panel"])
    assert p["controls"]["params"] == [] and p["controls"]["labels"] == [], f"fields drawn: {p['controls']}"
    working = [o for o in p["ops"] if o["idname"] == "asrp.apply_edits" and o["enabled"]]
    assert not working, f"a working Apply is drawn: {working}"


def test_fields_that_reached_a_scene_without_this_session_s_open_are_not_used(foreign, archive):
    """Ruling 86: after a field value is changed in that Scene's properties, Apply there is refused before any process
    starts, names "Open asset", and nothing is published; the source Scene then edits normally (in the third case
    after it is opened again)."""
    done(foreign["open"], "Open (ticket 009)")
    ok(foreign["set_stored"])
    step = refused(foreign["apply"], f"Apply in the {foreign['case']} Scene")
    assert step["spawned"] == [], f"processes started: {[s['argv'] for s in step['spawned']]}"
    assert "Open asset" in step["error"], step["error"]
    done(foreign["apply_src"], "Apply in the source Scene afterwards")
    want = child(archive, [(E[2], NEW_E)])
    assert [(e["parent_revision"], e["revision"]) for e in foreign["events"]] == [(archive["R"], want)], (
        "something other than the source's own edit was published")


# after the coordinator's mutation check of ticket 013: spellings of the same number, the reference in memory

SPELLINGS = ["0.0150", "1.5e-2", " 0.015 "]  # each reads as the view's E, 0.015 (START), in another spelling


def test_the_spellings_are_the_view_s_number():
    assert all(float(s) == START[E] and s != repr(START[E]) for s in SPELLINGS)


@pytest.fixture(scope="module")
def spelling(archive) -> dict:
    root = archive["root"] / "spelling"
    store = session_store(archive, root)
    steps = [open_step(archive, store)]
    for text in SPELLINGS:
        steps += [set_param(E, text), {"do": "apply"}]
    before = official(store)
    out = named(run_blender(root / "session", steps),
                ["open", *[k for i in range(len(SPELLINGS)) for k in (f"set{i}", f"apply{i}")]])
    out.update(before=before, after=official(store))
    return out


def test_a_typed_number_equal_to_the_view_s_in_another_spelling_changes_nothing(spelling):
    """Rulings 38 and 60 as amended: E typed as 0.0150, 1.5e-2 or " 0.015 " (the view has 0.015) is unchanged: Apply
    starts no process, publishes nothing and says nothing was changed, as for untouched fields."""
    done(spelling["open"], "Open (ticket 009)")
    for i, text in enumerate(SPELLINGS):
        ok(spelling[f"set{i}"])
        step = ok(spelling[f"apply{i}"])
        assert step["spawned"] == [], f"{text!r}: processes started {[s['argv'] for s in step['spawned']]}"
        said = [step["error"]] + [t for _level, t in step["reports"]]
        assert any("nothing was changed" in s.lower() for s in said), f"{text!r}: {said}"
    assert spelling["after"] == spelling["before"], "the store changed"


REF_KEYS = ["open", "attach", "frame", "save", "memory0", "set_label", "apply_label", "memory1", "set_e", "apply_e", "memory2"]


@pytest.fixture(scope="module")
def ref_memory(archive) -> dict:
    root = archive["root"] / "ref_memory"
    store = session_store(archive, root)
    blend = root / "m" / "M.blend"  # saved once BEFORE the edits, so the reference in memory carries the selection
    blend.parent.mkdir(parents=True)
    steps = [open_step(archive, store), attach(archive), {"do": "frame", "frame": 1},
             {"do": "save", "how": "as", "filepath": str(blend)}, {"do": "memory"}, set_label(O_T, LABEL_T), {"do": "apply"}, {"do": "memory"}, set_param(E, NEW_E), {"do": "apply"},
             {"do": "memory"}]
    return named(run_blender(root / "session", steps), REF_KEYS)


def memory_ref(step: dict) -> dict:
    """The asrp_ref of the source Scene in memory (before any Save)."""
    raw = ok(step)["memory"]["scenes"][SOURCE_SCENE].get("asrp_ref")
    assert isinstance(raw, str) and raw, f"no asrp_ref in memory: {step['memory']['scenes'][SOURCE_SCENE]}"
    return json.loads(raw)


def test_after_an_apply_the_reference_in_memory_names_the_child(ref_memory, archive):
    """Spec section 7 and ruling 61: right after each Apply, before any Save, the Scene's asrp_ref in memory names the
    child revision (rename-only, then numeric)."""
    done(ref_memory["open"], "Open (ticket 009)")
    done(ref_memory["apply_label"], "Apply (rename)")
    done(ref_memory["apply_e"], "Apply (E)")
    assert memory_ref(ref_memory["memory0"])["revision"] == archive["R"]
    assert memory_ref(ref_memory["memory1"])["revision"] == child(archive, [], {O_T: LABEL_T})
    assert memory_ref(ref_memory["memory2"])["revision"] == child(archive, [(E[2], NEW_E)], {O_T: LABEL_T})


def test_the_selection_in_memory_survives_a_rename_and_not_a_numeric_edit(ref_memory, archive):
    """Ruling 61: after a rename-only Apply whose result verifies, asrp_ref.selection in memory is unchanged; after a
    numeric Apply it is null, with no Save after the edits. (The file is saved once before them: right after an
    attach the selection is not in the in-memory asrp_ref yet; measured, it is written at save time.)"""
    done(ref_memory["attach"], "attach_result (ticket 010)")
    done(ref_memory["apply_label"], "Apply (rename)")
    done(ref_memory["apply_e"], "Apply (E)")
    before = memory_ref(ref_memory["memory0"])["selection"]
    assert isinstance(before, dict) and before["revision"] == archive["R"], before
    assert memory_ref(ref_memory["memory1"])["selection"] == before
    assert memory_ref(ref_memory["memory2"])["selection"] is None
