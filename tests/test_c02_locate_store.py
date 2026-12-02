"""C02 / T-44 ticket 014: Locate store. A reopened .blend whose scene store is not where its hint says can be pointed
at the store's new place; the file's hint changes only after the candidate's identity U, revision R and closure
verify (spec section 7 "打开时解析提示 ...", section 8 "搬库测试 ...", section 2 for the store commands).

ASSUMED ENTRY POINT (the spec names none; this is the smallest surface the ticket's checks need, so another choice
is a written change request):

    bpy.ops.asrp.locate_store(store=<candidate store folder>)

acting on the binding of the current Blender Scene. The folder is an opaque path handed to the `asrp` command line
(the add-on reaches the core only through it). Its button is labelled "Locate store"; while the bound store is
missing it is drawn in the panel that carries the Open status line (a panel the default layout shows open, not
under Advanced), and at any time under Advanced (ASRP_PT_advanced or a sub-panel of it).

What a successful Locate changes: in memory, the binding's `asrp_ref` (ruling 54) keeps U, R and the selection and
its store_hint leads to the candidate (relative to the .blend's folder, or null across drives, ruling 55); the
attached layer is checked again and plays. Nothing reaches the file before Blender's own Save. A refused Locate
changes nothing in memory, so a later Save still writes the old hint. Which fact a refusal names is read from the
operator's reported error together with the panel lines that are new against a healthy session (the wording is the
implementer's; the facts are: a different store, the missing blob by digest or logical path, the revision, the
result).

TEST BARRIER for the third check (the mechanism of tests/test_c02_publish_kill.py; spec section 8 names the stages
`copy_incomplete` and `hint_pending`). The child gets ASRP_TEST_BARRIER (the stage) and ASRP_TEST_BARRIER_PIPE (an
inherited writable pipe: on Windows the OS handle value, open it with msvcrt.open_osfhandle; elsewhere the file
descriptor). At the stage it writes ONE line, JSON and a LF, flushed, with at least {"stage", "pid", "path"}, then
blocks reading one byte from its standard input (one byte: carry on; end of file: exit at once).

    copy_incomplete  emitted by the TEST's own copier (a user copying the store by hand; T-44 never copies or
                     moves a store): path = the blob file it has half written in the copy
    hint_pending     emitted by the add-on inside Locate: the candidate has verified completely (U, R, every blob,
                     the closure) and the new hint is not yet in the binding; path = the candidate store folder.
                     It is never reached for a candidate that does not verify.

The parent kills the process named by "pid" (TerminateProcess / SIGKILL) once it has the line.

Where expected values come from: stores, manifests and R written here by the rules of spec section 1 with hashlib
(checked against the constants spec section 8 pins on tests/fixtures/s1); every bad candidate is shown to be bad by
the core's own `asrp scene inspect --expect-store-id` (a guard that runs without the add-on); paths from os.path;
the row read back at frame 1 is the float32 rounding of the value written into the run here (FINAL, row 2, z = 5).
Without Blender or FEBio on this machine the Blender tests skip with NOT VERIFIED; the cross-drive case skips when
the repository and the temp folder share a drive.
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
DRIVER = REPO / "tests" / "blender_c02_locate_store.py"
WINDOWS = sys.platform == "win32"
WAIT_S = 600  # how long a held child may take to reach its stage; only a broken child ever waits this long

# spec section 8, pinned for tests/fixtures/s1
S1_R = "dc84936c4a28aeb2c76ffa4cbe7c0f23178764043ecc2915a94000ba60b35c8b"
S1_MANIFEST_BYTES = 1604
S1_INVENTORY = {"jaw.obj": ("reference_mesh", "obj"), "skull.obj": ("reference_mesh", "obj"),
                "tissue.obj": ("reference_mesh", "obj"), "tissue_tet.json": ("preferred_tet_mesh", "asrp-tetmesh/1")}
GROUPS = (("tissue", "soft_tissues"), ("bone", "bones"), ("anchor", "anchors"), ("driver", "drivers"),
          ("attachment", "attachments"))

# spec section 7
REF_KEYS = {"format", "binding_id", "store_id", "revision", "store_hint", "session_id", "state_id", "selection"}
LABEL_MAX = 34  # ruling 25 / tools/check_panel.py
BUDGET_PX = 650
LOCATE_OP, LOCATE_LABEL = "asrp.locate_store", "Locate store"

# The archive (as tickets 010 to 012 make it): a four-row tissue, two frames.
O_T, F_T = "tissue.tissue", "surface.tissue.tissue.rest"
INVENTORY = {"tissue.obj": ("reference_mesh", "obj"), "tissue_tet.json": ("preferred_tet_mesh", "asrp-tetmesh/1"),
             "skull.obj": ("reference_mesh", "obj"), "plate.obj": ("reference_mesh", "obj"),
             "skin_mm.json": ("landmark_binding", "asrp-skin/1")}
REST = [[0.0, -0.0, 0.0], [2.0, 0.0, 0.0], [1.0, 1.0, 0.0], [1.0, 2.0, 0.0]]
FACES = [[0, 1, 2], [0, 2, 3]]
PLATE = [[5.0, 0.0, 3.0], [6.0, 0.0, 3.0], [6.0, 1.0, 3.0], [5.0, 1.0, 3.0]]
FPS = 30
PHYSICS = [REST, [[0.0, -0.0, 0.5], [2.0, 0.0, 1.0], [1.0, 1.0, 2.0], [1.0, 2.0, 1.5]]]
FINAL = [REST, [[0.0, -0.0, 3.0], [2.0, 0.0, 4.0], [1.0, 1.0, 5.0], [1.0, 2.0, 6.0]]]
CACHE_OF = {"physics": "playback.pc2", "final": "playback_final.pc2"}
LAYER = "final"  # attached before saving: row 2 is at z = 5 mm in frame 1


# --- independent helpers (standard library) -----------------------------------------------------------------------


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical(value) -> bytes:
    """Spec section 1, encoding C."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")


def f32(x: float) -> float:
    return struct.unpack("<f", struct.pack("<f", x))[0]


def f32_rows(hex_text: str) -> list:
    raw = bytes.fromhex(hex_text)
    values = struct.unpack(f"<{len(raw) // 4}f", raw)
    return [list(values[i:i + 3]) for i in range(0, len(values), 3)]


def pc2_bytes(frames) -> bytes:
    head = struct.pack("<12siiffi", b"POINTCACHE2\0", 1, len(frames[0]), 0.0, 1.0, len(frames))
    return head + b"".join(struct.pack("<3f", *p) for frame in frames for p in frame)


def entities(v1: dict) -> list:
    out = []
    for kind, group in GROUPS:
        for row in v1.get(group) or []:
            oid = f"{kind}.{row['name']}"
            out.append({"id": oid, "kind": kind, "legacy_key": row["name"], "display_name": row["name"],
                        "surface_id": f"surface.{oid}.rest" if kind in ("tissue", "bone") else None})
    return out


def manifest(folder: Path, inventory: dict) -> bytes:
    def blob(data, purpose, fmt):
        return {"purpose": purpose, "format": fmt, "bytes": len(data), "sha256": sha(data)}

    scene = (folder / "scene.json").read_bytes()
    files = [{"path": n, "blob": blob((folder / n).read_bytes(), *inventory[n])} for n in sorted(inventory)]
    return canonical({"format": "asrp-v1-revision/1", "scene": blob(scene, "scene_declaration", "asrp-scene/1"),
                      "files": files, "entities": entities(json.loads(scene))})


def publish(store: Path, folder: Path, inventory: dict, store_id: str | None = None) -> tuple[str, str]:
    """Write one revision of `folder` into a new store exactly as spec section 1 lays a store out; (U, R)."""
    store.mkdir(parents=True, exist_ok=False)
    store_id = store_id or str(uuid.uuid4())
    (store / "store.json").write_bytes(canonical({"format": "asrp-store/1", "store_id": store_id}))
    (store / "blobs").mkdir()
    for name in [*inventory, "scene.json"]:
        data = (folder / name).read_bytes()
        (store / "blobs" / sha(data)).write_bytes(data)
    data = manifest(folder, inventory)
    revision = sha(data)
    (store / "scenes" / revision).mkdir(parents=True)
    (store / "scenes" / revision / "scene.json").write_bytes(data)
    return store_id, revision


def snapshot(root: Path) -> dict:
    """Every file under root (relative posix path -> sha256); {} for a folder that does not exist."""
    if not root.exists():
        return {}
    return {p.relative_to(root).as_posix(): sha(p.read_bytes()) for p in sorted(root.rglob("*")) if p.is_file()}


def real(path) -> str:
    return os.path.normcase(os.path.realpath(os.fspath(path)))


def same_drive(a, b) -> bool:
    return ntpath.splitdrive(real(a))[0].lower() == ntpath.splitdrive(real(b))[0].lower()


def resolve_hint(hint, blend: Path) -> str:
    """A Blender relative path "//..." resolved against the folder of the .blend it is saved in."""
    assert isinstance(hint, str) and hint.startswith("//"), f"not a Blender relative path: {hint!r}"
    rest = hint[2:]
    assert rest and not ntpath.splitdrive(rest)[0] and not rest.startswith(("/", "\\")), f"not relative: {hint!r}"
    return real(blend.parent / rest)


def has_path(data: bytes, folder: Path) -> bool:
    """Whether an absolute path of `folder` (without its drive, either slash, case-folded, UTF-8 or UTF-16-LE) is in
    the bytes."""
    low = data.lower()
    for p in {str(folder), os.path.realpath(folder)}:
        tail = ntpath.splitdrive(p)[1]
        for t in {tail, tail.replace("\\", "/")}:
            if t.lower().encode("utf-8") in low or t.lower().encode("utf-16-le") in low:
                return True
    return False


def squash(text: str) -> str:
    """Text without whitespace, case-folded: a 64-hex digest wrapped over panel lines is found again."""
    return "".join(text.split()).lower()


# --- the archive: a real old run with known values (as tickets 010 to 012 make it) ---------------------------------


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
        "source": {"path": "tissue.obj", "sha256": obj_sha}, "params": {"tool": "tests/test_c02_locate_store.py"}})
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
    """A real old run (FEBio) whose two layers are then set to the ticket's values and resealed."""
    try:
        doctor.febio_exe()
    except FileNotFoundError:
        pytest.skip("NOT VERIFIED: FEBio is not installed, the archive (a real old run) cannot be made")
    root = tmp_path_factory.mktemp("c02_locate_archive")
    folder = root / "scene"
    motion = four_row_scene(folder)
    runs = root / "runs"
    proc = subprocess.run([sys.executable, "-m", "asrp_core.cli", "run", str(folder / "scene.json"), str(motion),
                           "--threads", "1", "--runs-dir", str(runs)], cwd=root, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=1800)
    found = sorted(runs.iterdir()) if runs.is_dir() else []
    if proc.returncode != 0 or len(found) != 1:
        pytest.fail(f"SET-UP FAILED (`asrp run`, not the locate):\nstdout: {proc.stdout}\nstderr: {proc.stderr}")
    run_dir = found[0]
    for name in ("results.json", "results-required.json"):
        (run_dir / name).unlink(missing_ok=True)
    set_layer(run_dir, "physics", PHYSICS)
    set_layer(run_dir, "final", FINAL)
    reseal(run_dir)
    return {"root": root, "run": run_dir}


# --- the core's own store check, and the candidates -----------------------------------------------------------------


def inspect(store: Path, revision: str, store_id: str) -> tuple[int, dict]:
    """`asrp scene inspect R --store S --expect-store-id U`: (exit code, the stdout object or the stderr error)."""
    proc = subprocess.run([sys.executable, "-m", "asrp_core.cli", "scene", "inspect", revision, "--store", str(store),
                           "--expect-store-id", store_id], capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=300, cwd=REPO)
    text = proc.stdout if proc.returncode == 0 else proc.stderr
    try:
        return proc.returncode, json.loads(text)
    except ValueError:
        return proc.returncode, {"code": None, "message": text}


def candidates(good: Path, root: Path, run_dir: Path, store_id: str, revision: str) -> dict:
    """Bad candidates beside the good store (each named in its own folder with the good store's folder name):
    {case: (folder, the fact a refusal must name as squashed tokens, any one suffices)}."""
    name = good.name
    out = {}
    other = root / "cand_other" / name  # a store with the same folder name, another U, another R
    variant = root / "variant"
    shutil.copytree(run_dir, variant, ignore=shutil.ignore_patterns("*.pc2", "*.npy", "*.feb", "*.log", "*.xplt"))
    scene = json.loads((variant / "scene.json").read_text(encoding="utf-8"))
    scene["solver"]["damping"]["value"] = 0.25  # a different declaration: a different R
    (variant / "scene.json").write_text(json.dumps(scene, indent=2) + "\n", encoding="utf-8", newline="\n")
    _, r_other = publish(other, variant, INVENTORY)
    assert r_other != revision
    out["other_store_same_name"] = (other, ["store_mismatch"])
    same_r = root / "cand_same_r" / name  # every byte of the good store, but another U
    shutil.copytree(good, same_r)
    (same_r / "store.json").write_bytes(canonical({"format": "asrp-store/1", "store_id": str(uuid.uuid4())}))
    out["same_r_other_u"] = (same_r, ["store_mismatch"])
    tissue = sha((run_dir / "tissue.obj").read_bytes())
    no_blob = root / "cand_no_blob" / name
    shutil.copytree(good, no_blob)
    (no_blob / "blobs" / tissue).unlink()
    out["missing_blob"] = (no_blob, [tissue[:12], "tissue.obj"])
    bad_manifest = root / "cand_bad_manifest" / name
    shutil.copytree(good, bad_manifest)
    path = bad_manifest / "scenes" / revision / "scene.json"
    data = bytearray(path.read_bytes())
    data[len(data) // 2] ^= 0x01  # one byte, same size
    path.write_bytes(bytes(data))
    out["manifest_byte"] = (bad_manifest, [revision[:12], "manifest", "revision"])
    no_r = root / "cand_no_r" / name
    shutil.copytree(good, no_r)
    shutil.rmtree(no_r / "scenes" / revision)
    out["missing_revision"] = (no_r, [revision[:12], "revision"])
    empty = root / "cand_empty" / name
    empty.mkdir(parents=True)
    out["empty_folder"] = (empty, ["store"])
    return out


EXPECTED_CODES = {"other_store_same_name": {"store_mismatch"}, "same_r_other_u": {"store_mismatch"},
                  "missing_blob": {"missing"}, "manifest_byte": {"digest_mismatch", "invalid"},
                  "missing_revision": {"missing"}, "empty_folder": {"missing", "invalid", "store_mismatch"}}


# --- running Blender ----------------------------------------------------------------------------------------------


def runs_dir(tmp: Path) -> Path:
    """One runs folder per fixture (the folder mktemp("c02_locate_...") made), as one user's Blender keeps one across
    sessions; fixtures do not share export folders. Outside a fixture folder: under the child's own folder."""
    for p in (tmp, *tmp.parents):
        if p.name.startswith("c02_locate_"):
            return p / "asrp_runs"
    return tmp / "asrp_runs"


def child_env(tmp: Path, extra: dict | None = None) -> dict:
    """No ASRP_* of this shell, the repository as the project, and ASRP_RUNS_DIR in the test's temporary folders, so
    nothing a child exports lands in <repo>/runs."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("ASRP_")}
    env.update({"ASRP_PROJECT": str(REPO), "PYTHONIOENCODING": "utf-8", "ASRP_RUNS_DIR": str(runs_dir(tmp))})
    env.update(extra or {})
    return env


def blender_argv(job: Path) -> list[str]:
    return [str(blender_exe()), "--background", "--factory-startup", "--python-exit-code", "1", "--python",
            str(DRIVER), "--", str(job)]


def write_job(tmp: Path, body: dict) -> tuple[Path, Path]:
    tmp.mkdir(parents=True, exist_ok=True)
    job, result = tmp / "job.json", tmp / "result.json"
    result.unlink(missing_ok=True)
    job.write_text(json.dumps({**body, "result": str(result)}, ensure_ascii=False), encoding="utf-8")
    return job, result


def run_blender(tmp: Path, steps: list[dict], env: dict | None = None) -> list[dict]:
    job, result = write_job(tmp, {"mode": "steps", "steps": steps})
    done_ = subprocess.run(blender_argv(job), capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=1800, cwd=tmp, env=child_env(tmp, env))
    assert done_.returncode == 0 and result.is_file(), done_.stdout[-4000:] + done_.stderr[-4000:]
    out = json.loads(result.read_text(encoding="utf-8"))["steps"]
    assert len(out) == len(steps)
    return out


def read_files(tmp: Path, files: list[Path]) -> dict:
    """The saved files as a second Blender process without the add-on reads them; keyed by real path."""
    job, result = write_job(tmp, {"mode": "read", "files": [str(f) for f in files]})
    done_ = subprocess.run(blender_argv(job), capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=900, cwd=tmp, env=child_env(tmp))
    assert done_.returncode == 0 and result.is_file(), done_.stdout[-4000:] + done_.stderr[-4000:]
    return {real(f["path"]): f for f in json.loads(result.read_text(encoding="utf-8"))["files"]}


def ok(step: dict) -> dict:
    assert "exception" not in step, step["exception"]
    return step


def done(step: dict, what: str) -> dict:
    ok(step)
    assert step["finished"], f"{what} was refused or failed: {step['error']}"
    return step


def ref_of_props(props: dict, registered: dict | None = None):
    raw = props.get("asrp_ref")
    if raw in (None, "") and registered:
        raw = registered.get("asrp_ref") or None
    if raw is None:
        return None
    assert isinstance(raw, str), f"asrp_ref is not a JSON string but {type(raw).__name__}"
    return json.loads(raw)


def mem_ref(memory: dict, scene: str = "Scene"):
    """The parsed asrp_ref of a Blender Scene in a memory state."""
    [s] = [s for s in memory["scenes"] if s["name"] == scene]
    return ref_of_props(s["props"])


def file_ref(entry: dict, scene: str = "Scene"):
    """The parsed asrp_ref of a Blender Scene of a file read by the second process."""
    assert entry["opened"], f"{entry['path']} could not be opened by a second process: {entry['error']}"
    [s] = [s for s in entry["scenes"] if s["name"] == scene]
    return ref_of_props(s["props"], s.get("registered"))


def tissue(dump_step: dict) -> dict:
    """The tissue in a dump: whether a Mesh Cache is enabled on it, and its row 2 in local mm (evaluated)."""
    dump = ok(dump_step)["dump"]
    found = [o for o in dump["objects"] if o["marks"].get("asrp_object_id") == O_T]
    assert len(found) == 1, f"objects marked {O_T}: {[o['name'] for o in found]}"
    t = found[0]
    return {"enabled": [c for c in t["caches"] if c["show_viewport"] or c["show_render"]],
            "row2": f32_rows(t["eval_local_f32_hex"])[2], "frame": dump["frame"]}


PLAYS = [f32(x) for x in FINAL[1][2]]  # row 2 at frame 1 of the final layer: (1, 1, 5) mm as float32
AT_REST = [f32(x) for x in REST[2]]


def panel_texts(step: dict) -> list[dict]:
    """[{panel, what, text}] of every item a panel draws, an operator by the label it shows."""
    p = ok(step)["panel"]
    assert not p["errors"], f"panels raised while drawing: {p['errors']}"
    return [{"panel": name, "what": i["what"], "text": i.get("shown") or i["text"]}
            for name, meta in p["panels"].items() for i in meta["items"]]


def said(step: dict, panel_step: dict, healthy: set) -> str:
    """What the user is told after a step: its reported error and the panel lines that a healthy session does not
    draw, squashed for a token search."""
    new = [t["text"] for t in panel_texts(panel_step) if t["text"] not in healthy]
    return squash(" ".join([step.get("error") or "", *new]))


def advanced_panels(p: dict) -> set:
    names = {"ASRP_PT_advanced"}
    grew = True
    while grew:
        more = {n for n, m in p["panels"].items() if m["parent"] in names} - names
        names |= more
        grew = bool(more)
    return names


# --- a base: A and B saved against one store --------------------------------------------------------------------


def make_base(root: Path, archive: dict, second: bool = False) -> dict:
    """Under root: a copy of the run, a store published from it ("库 store"), and in one Blender session Open R,
    attach the final layer, frame 1, Save As a/A.blend, Save As b/deep/B.blend (A and B reference the same store);
    then both read by a second process. The set-up this ticket builds on is checked step by step."""
    root.mkdir(parents=True)
    run_dir = root / "run" / archive["run"].name
    shutil.copytree(archive["run"], run_dir)
    store = root / "库 store"
    store_id, revision = publish(store, run_dir, INVENTORY)
    a, b = root / "a" / "A.blend", root / "b" / "deep" / "B.blend"
    for p in (a, b):
        p.parent.mkdir(parents=True)
    opening = {"do": "open", "store": str(store), "revision": revision, "store_id": store_id}
    extra = [{"do": "new_scene", "name": "Second"}, opening, {"do": "switch_scene", "name": "Scene"}] if second else []
    out = run_blender(root / "base_session", [
        opening,
        {"do": "attach", "results": str(run_dir), "object_id": O_T, "surface_id": F_T, "layer": LAYER},
        {"do": "frame", "frame": 1},
        {"do": "panel"}, *extra,
        {"do": "save", "how": "as", "filepath": str(a)},
        {"do": "save", "how": "as", "filepath": str(b)}])
    if second:
        done(out[5], "SET-UP: Open in the second Blender Scene (ticket 009)")
        out = out[:4] + out[7:]
    done(out[0], "SET-UP: Open (ticket 009)")
    done(out[1], "SET-UP: attach_result (ticket 010)")
    done(out[4], "SET-UP: Save As A (ticket 012)")
    done(out[5], "SET-UP: Save As B (ticket 012)")
    files = read_files(root / "base_read", [a, b])
    refs = {}
    for name, path in (("A", a), ("B", b)):
        ref = file_ref(files[real(path)])
        assert ref is not None and set(ref) == REF_KEYS, f"SET-UP (ticket 012): {name}'s asrp_ref is {ref!r}"
        assert (ref["store_id"], ref["revision"]) == (store_id, revision), f"SET-UP (ticket 012): {name} {ref}"
        assert resolve_hint(ref["store_hint"], path) == real(store), f"SET-UP (ticket 012): {name} {ref['store_hint']}"
        assert isinstance(ref["selection"], dict), f"SET-UP (ticket 012): {name} has no selection"
        refs[name] = ref
    healthy = {t["text"] for t in panel_texts(out[3])}
    return {"root": root, "run": run_dir, "store": store, "U": store_id, "R": revision, "A": a, "B": b,
            "refs": refs, "healthy": healthy}


def same_selection(sel: dict, before: dict, blend: Path, run_dir: Path, where: str) -> None:
    """The selection is the one saved before: every field equal, the results hint leading to the same run."""
    assert isinstance(sel, dict), f"{where}: selection {sel!r}"
    keep = {k: v for k, v in sel.items() if k != "results_hint"}
    want = {k: v for k, v in before.items() if k != "results_hint"}
    assert keep == want, f"{where}: the selection changed:\nbefore {want}\nafter  {keep}"
    assert resolve_hint(sel["results_hint"], blend) in {real(run_dir), real(run_dir / "results.json")}, (
        f"{where}: results_hint {sel['results_hint']!r}")


# --- guards: the helpers and the candidates ------------------------------------------------------------------------


def test_the_helpers_reproduce_the_pinned_s1_constants():
    data = manifest(S1, S1_INVENTORY)
    assert (len(data), sha(data)) == (S1_MANIFEST_BYTES, S1_R)


def test_the_hint_resolver_and_scanners_tell_right_from_wrong(tmp_path):
    blend = tmp_path / "b" / "deep" / "B.blend"
    store = tmp_path / "x" / "搬家 store"
    assert resolve_hint("//../../x/搬家 store", blend) == real(store)
    assert resolve_hint("//..\\..\\x\\搬家 store", blend) == real(store)
    assert resolve_hint("//../x/搬家 store", blend) != real(store)
    for bad in (str(store), "C:/x", "\\\\server\\share", None, "../../x"):
        with pytest.raises(AssertionError):
            resolve_hint(bad, blend)
    assert has_path(b"BLENDER" + str(store).upper().encode("utf-8"), store)
    assert not has_path(b"BLENDER //../../x/" + "搬家 store".encode(), store)
    assert squash("Blob ab12\n cd34 missing") == "blobab12cd34missing"
    (tmp_path / "s" / "d").mkdir(parents=True)
    (tmp_path / "s" / "d" / "f").write_bytes(b"1")
    before = snapshot(tmp_path / "s")
    (tmp_path / "s" / "d" / "f").write_bytes(b"2")
    assert snapshot(tmp_path / "s") != before and snapshot(tmp_path / "nope") == {}


def test_each_bad_candidate_is_refused_by_the_core_and_the_good_one_reads(archive, tmp_path):
    """Guard on the fixtures, without the add-on: the core's own check (`asrp scene inspect R --store S
    --expect-store-id U`) reads the good store and refuses every bad candidate with the code spec section 2 gives
    (store_mismatch for another U, missing for an absent blob or revision, digest_mismatch for a changed manifest
    byte). So a refusal in Blender is a refusal of a really bad store, and a pass a pass of a really good one."""
    run_dir = archive["run"]
    good = tmp_path / "good" / "搬家 store"
    u, r = publish(good, run_dir, INVENTORY)
    code, view = inspect(good, r, u)
    assert code == 0 and view.get("store_id") == u, view
    for case, (folder, _) in candidates(good, tmp_path, run_dir, u, r).items():
        code, err = inspect(folder, r, u)
        assert code == 1 and err.get("code") in EXPECTED_CODES[case], f"{case}: exit {code}, {err}"


COPIER = r"""
import json, os, sys
from pathlib import Path
src, dst = Path(sys.argv[1]), Path(sys.argv[2])
stage, pipe = os.environ["ASRP_TEST_BARRIER"], os.environ["ASRP_TEST_BARRIER_PIPE"]
if sys.platform == "win32":
    import msvcrt
    fd = msvcrt.open_osfhandle(int(pipe), os.O_WRONLY)
else:
    fd = int(pipe)
files = sorted((p for p in src.rglob("*") if p.is_file()), key=lambda p: (p.parts[len(src.parts)] == "blobs", str(p)))
blobs = 0
for f in files:
    target = dst / f.relative_to(src)
    target.parent.mkdir(parents=True, exist_ok=True)
    data = f.read_bytes()
    if f.parent.name == "blobs":
        blobs += 1
    if f.parent.name == "blobs" and blobs == 2 and stage == "copy_incomplete":
        with open(target, "wb") as out:
            out.write(data[: len(data) // 2])
            out.flush()
            os.fsync(out.fileno())
        os.write(fd, (json.dumps({"stage": stage, "pid": os.getpid(), "path": str(target)}) + "\n").encode())
        if not sys.stdin.buffer.read(1):
            os._exit(0)
        with open(target, "ab") as out:
            out.write(data[len(data) // 2:])
        continue
    target.write_bytes(data)
"""


# --- holding a child at a named stage ------------------------------------------------------------------------------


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


class Held:
    """A child process started with the test barrier armed at `stage`."""

    def __init__(self, tmp: Path, argv: list[str], stage: str):
        self.stage = stage
        tmp.mkdir(parents=True, exist_ok=True)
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
        self.logfile = tmp / "child.log"
        self.log = open(self.logfile, "wb")  # noqa: SIM115  closed in finish()
        self.proc = subprocess.Popen(argv, cwd=tmp, stdin=subprocess.PIPE, stdout=self.log, stderr=subprocess.STDOUT,
                                     env=child_env(tmp, {"ASRP_TEST_BARRIER": stage, "ASRP_TEST_BARRIER_PIPE": value}), **extra)
        os.close(write_end)  # from here on only the child holds the write end: its end is end of file
        self.line = None

    def wait_line(self) -> bytes:
        """The child's line, or b"" when the child ended without writing one."""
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
            pytest.fail(f"the child neither reached stage {self.stage} nor ended within {WAIT_S} s")
        return box["line"]

    def report(self) -> dict:
        raw = self.wait_line()
        if not raw.endswith(b"\n"):
            self.finish()
            pytest.fail(f"the child ended before it reached stage {self.stage} (exit {self.proc.returncode}); "
                        f"pipe: {raw!r}\n{self.logfile.read_text(encoding='utf-8', errors='replace')[-4000:]}")
        self.line = json.loads(raw.decode("utf-8"))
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
        finally:
            self.finish()

    def finish(self) -> None:
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
            self.proc.wait(timeout=WAIT_S)
        finally:
            if self.proc.poll() is None:
                self.proc.kill()
            try:
                os.close(self.read_end)
            except OSError:
                pass
            self.log.close()


def test_the_copier_leaves_a_copy_that_is_really_incomplete(tmp_path):
    """Guard on the third check's set-up (no add-on): the test's own copier, killed at copy_incomplete, leaves a copy
    with the store's file but a blob cut in half and another blob absent; the source is untouched."""
    src = tmp_path / "src"
    src.mkdir()
    (src / "store.json").write_bytes(b"{}")
    (src / "blobs").mkdir()
    for i in range(3):
        (src / "blobs" / f"b{i}").write_bytes(bytes(range(256)) * (i + 1))
    before = snapshot(src)
    dst = tmp_path / "dst"
    held = Held(tmp_path / "copier", [sys.executable, "-c", COPIER, str(src), str(dst)], "copy_incomplete")
    try:
        line = held.report()
    finally:
        if held.line is not None:
            held.kill()
        else:
            held.finish()
    half = Path(line["path"])
    assert half.parent == dst / "blobs" and 0 < half.stat().st_size < (src / "blobs" / half.name).stat().st_size
    assert (dst / "store.json").is_file() and len(list((dst / "blobs").iterdir())) == 2
    assert snapshot(src) == before


# --- the entry point exists --------------------------------------------------------------------------------------


def test_the_locate_operator_is_registered_with_a_store_argument(tmp_path):
    """The assumed entry point: bpy.ops.asrp.locate_store, labelled "Locate store", taking the candidate as `store`."""
    blender_exe()
    [step] = run_blender(tmp_path / "s", [{"do": "has_locate"}])
    ok(step)
    assert step["exists"], "bpy.ops.asrp.locate_store is not registered"
    assert step["label"] == LOCATE_LABEL and "store" in step["properties"], step


# --- check 1: A and B on one store, the store moved, A located and saved, B located on its own -----------------------


@pytest.fixture(scope="module")
def moved(archive, tmp_path_factory) -> dict:
    blender_exe()
    root = tmp_path_factory.mktemp("c02_locate_moved")
    base = make_base(root / "base", archive)
    a, b = base["A"], base["B"]
    new = root / "base" / "elsewhere" / "deeper" / "搬家 store"
    new.parent.mkdir(parents=True)
    os.rename(base["store"], new)  # the user moves the whole folder
    new_before, b_before = snapshot(new), sha(b.read_bytes())
    s = run_blender(root / "s_a", [
        {"do": "open_file", "filepath": str(a)},  # 0
        {"do": "panel"},  # 1  the missing-store state
        {"do": "locate", "store": str(new)},  # 2
        {"do": "frame", "frame": 1},  # 3
        {"do": "dump"},  # 4
        {"do": "save", "how": "save"},  # 5
        {"do": "panel"}])  # 6  healthy again
    reopen = run_blender(root / "s_a_reopen", [{"do": "open_file", "filepath": str(a)}, {"do": "frame", "frame": 1},
                                               {"do": "dump"}, {"do": "panel"}])
    files = read_files(root / "r_a", [a, b])
    after_a = {"a_sha": sha(a.read_bytes()), "b_sha": sha(b.read_bytes()), "new": snapshot(new)}
    # B: its saved cache damaged (one byte, same size): the store is located, the damaged cache is not played
    caches = [c for o in files[real(b)]["objects"] if o["marks"].get("asrp_object_id") == O_T for c in o["caches"]]
    assert len(caches) == 1 and Path(caches[0]["resolved"]).is_file(), f"SET-UP (ticket 012): B's saved cache {caches}"
    cache = Path(caches[0]["resolved"])
    good = cache.read_bytes()
    bad = bytearray(good)
    bad[len(bad) - 5] ^= 0x01
    cache.write_bytes(bytes(bad))
    try:
        damaged = run_blender(root / "s_b_damaged", [{"do": "open_file", "filepath": str(b)},
                                                     {"do": "locate", "store": str(new)}, {"do": "frame", "frame": 1},
                                                     {"do": "dump"}, {"do": "panel"}])
        damaged_after = sha(cache.read_bytes())
    finally:
        cache.write_bytes(good)
    # B: the derived cache never generated (its export folder is not there): re-exported from the verified result
    export = cache.parent
    inside = [real(p) for p in (base["run"], *base["run"].parents)]
    assert real(export) not in inside and not real(export).startswith(real(new)) and real(export).startswith(
        real(root)) and {p.name for p in export.iterdir()} <= {"playback.pc2", "playback.json"}, (
        f"SET-UP: the cache's folder {export} is not an export folder of its own")
    shutil.rmtree(export)
    fresh = run_blender(root / "s_b_fresh", [{"do": "open_file", "filepath": str(b)}, {"do": "locate", "store": str(new)},
                                             {"do": "frame", "frame": 1}, {"do": "dump"}, {"do": "save", "how": "save"}])
    files_b = read_files(root / "r_b", [a, b])
    return {"base": base, "new": new, "new_before": new_before, "b_before": b_before, "s": s, "reopen": reopen,
            "files": files, "after_a": after_a, "damaged": damaged, "damaged_after": damaged_after,
            "bad_sha": sha(bytes(bad)), "fresh": fresh, "files_b": files_b}


def test_locate_in_a_reads_the_original_store_and_plays_the_original_layer(moved):
    """Check 1: A reopened with its store moved does not play; Locate store on the new place verifies, keeps U, R
    and the selection in memory, its hint leads to the new place, and the final layer plays (row 2 at z = 5 mm in
    frame 1)."""
    base, s = moved["base"], moved["s"]
    done(s[0], "File > Open of A")
    done(s[2], "Locate store")
    ref = mem_ref(s[2]["memory"])
    assert (ref["store_id"], ref["revision"]) == (base["U"], base["R"]), ref
    assert resolve_hint(ref["store_hint"], base["A"]) == real(moved["new"]), ref["store_hint"]
    same_selection(ref["selection"], base["refs"]["A"]["selection"], base["A"], base["run"], "A in memory")
    state = tissue(s[4])
    assert state["enabled"] and state["row2"] == PLAYS, f"after Locate the final layer does not play: {state}"


def test_after_save_a_reopens_on_its_own_from_the_new_place(moved):
    """Check 1: after Save, a fresh Blender opens A and plays the final layer without a Locate; read by a process
    without the add-on, A holds U, R, the selection and a hint (relative to A) to the new place."""
    base = moved["base"]
    done(moved["s"][5], "Save")
    done(moved["reopen"][0], "File > Open of A")
    state = tissue(moved["reopen"][2])
    assert state["enabled"] and state["row2"] == PLAYS, f"reopened A does not play the final layer: {state}"
    ref = file_ref(moved["files"][real(base["A"])])
    assert set(ref) == REF_KEYS and (ref["store_id"], ref["revision"]) == (base["U"], base["R"]), ref
    assert resolve_hint(ref["store_hint"], base["A"]) == real(moved["new"]), ref["store_hint"]
    same_selection(ref["selection"], base["refs"]["A"]["selection"], base["A"], base["run"], "A saved")
    raw = Path(moved["files"][real(base["A"])]["raw"]).read_bytes()
    assert not has_path(raw, moved["new"]), "A holds the new store's absolute path"
    assert not has_path(raw, base["run"]), "A holds the run's absolute path (ruling 77)"
    caches = [c for o in moved["files"][real(base["A"])]["objects"] for c in o["caches"]]
    assert caches and not [c for c in caches if c["show_viewport"] or c["show_render"]], (
        f"A's caches are not all saved disabled (ruling 79): {caches}")


def test_only_a_s_hint_changes_and_no_store_data_is_touched(moved):
    """Check 1: locating and saving A leaves B byte for byte as it was, B's hint still leads to the old place; the
    moved store is byte for byte as the user left it and nothing was put at the old place."""
    base = moved["base"]
    assert moved["after_a"]["b_sha"] == moved["b_before"], "B was changed by locating A"
    ref_b = file_ref(moved["files"][real(base["B"])])
    assert resolve_hint(ref_b["store_hint"], base["B"]) == real(base["store"]), "B's hint was refreshed with A's"
    assert moved["after_a"]["new"] == moved["new_before"], "the store's data changed"
    assert not base["store"].exists(), "something was created at the store's old place (an empty store?)"


def test_b_with_a_damaged_cache_reports_it_and_does_not_play(moved):
    """Check 1: B located while its existing cache has one byte changed: the store is located, but the cache is not
    played (the tissue stays at rest), the damaged bytes are left as they are, and the user is told about the
    cache."""
    base, d = moved["base"], moved["damaged"]
    done(d[0], "File > Open of B")
    ref = mem_ref(d[1]["memory"])
    assert resolve_hint(ref["store_hint"], base["B"]) == real(moved["new"]), "the store itself was not located"
    state = tissue(d[3])
    assert not state["enabled"] and state["row2"] == AT_REST, f"a damaged cache plays: {state}"
    assert moved["damaged_after"] == moved["bad_sha"], "the damaged cache was replaced without a word"
    told = said(d[1], d[4], base["healthy"])
    assert "cache" in told or "playback" in told, f"nothing tells the user the cache is damaged: {told!r}"


def test_b_located_on_its_own_regenerates_a_never_made_cache(moved):
    """Check 1: B, located separately (its export folder never made), exports the cache again from the verified
    result and plays the final layer; after Save B's hint leads to the new place; A is as it was after its own
    save."""
    base, f = moved["base"], moved["fresh"]
    done(f[0], "File > Open of B")
    done(f[1], "Locate store in B")
    state = tissue(f[3])
    assert state["enabled"] and state["row2"] == PLAYS, f"B does not play after Locate: {state}"
    done(f[4], "Save of B")
    ref_b = file_ref(moved["files_b"][real(base["B"])])
    assert (ref_b["store_id"], ref_b["revision"]) == (base["U"], base["R"])
    assert resolve_hint(ref_b["store_hint"], base["B"]) == real(moved["new"]), ref_b["store_hint"]
    assert sha(base["A"].read_bytes()) == moved["after_a"]["a_sha"], "locating B changed A"
    assert snapshot(moved["new"]) == moved["new_before"], "the store's data changed"


# --- check 3 (panel part): the missing-store state on the Open status line, Locate under Advanced --------------------


def locate_buttons(panel_step: dict) -> dict:
    p = ok(panel_step)["panel"]
    assert not p["errors"], p["errors"]
    out = {}
    for name, meta in p["panels"].items():
        for i in meta["items"]:
            if i["what"] == "op" and i.get("idname") == LOCATE_OP:
                out.setdefault(name, []).append(i["shown"])
    return out


def test_the_missing_store_shows_locate_store_on_the_open_line_and_under_advanced(moved):
    """Check 3: while A's store is missing, a panel open in the default layout (not Advanced) says so on a line of
    its own and offers "Locate store"; Advanced offers it too. Once located, the main flow no longer offers it but
    Advanced still does."""
    s = moved["s"]
    p = ok(s[1])["panel"]
    buttons = locate_buttons(s[1])
    adv = advanced_panels(p)
    main = {n for n in buttons if n not in adv and "DEFAULT_CLOSED" not in p["panels"][n]["options"]}
    assert main, f"missing store: no Locate store button in an open panel outside Advanced: {buttons}"
    assert adv & set(buttons), f"missing store: Advanced has no Locate store button: {buttons}"
    assert all(t == LOCATE_LABEL for ts in buttons.values() for t in ts), buttons
    lines = [i["text"] for n in main for i in p["panels"][n]["items"] if i["what"] == "label"]
    assert any("store" in t.lower() for t in lines) and not set(lines) <= moved["base"]["healthy"], (
        f"the Open line does not say the store is missing: {lines}")
    healthy = locate_buttons(s[6])
    p6 = ok(s[6])["panel"]
    assert set(healthy) <= advanced_panels(p6) and healthy, f"store found: Locate store is drawn in {sorted(healthy)}"


def test_after_locate_the_file_reference_panel_no_longer_tells_the_store_problem(moved):
    """Ticket 014 (mutation check): while A's store is missing the File reference panel tells it; after a successful
    Locate that restored the saved result, the panel says nothing at all (its poll fails or it draws no text)."""
    s = moved["s"]
    before = ok(s[1])["panel"]["panels"].get("ASRP_PT_file_reference", {})
    assert before.get("poll") and [i for i in before["items"] if i["text"]], (
        f"SET-UP: the File reference panel says nothing while the store is missing: {before}")
    done(s[2], "Locate store")
    assert tissue(s[4])["row2"] == PLAYS, "SET-UP: the saved result was not shown again"
    after = ok(s[6])["panel"]["panels"].get("ASRP_PT_file_reference", {})
    texts = [i["text"] for i in after.get("items", []) if i["text"]]
    assert not (after.get("poll") and texts), f"after Locate the File reference panel still says: {texts}"


def test_a_successful_locate_marks_the_file_changed_and_a_refused_one_does_not(moved, refusals, interrupted):
    """Ticket 014 (mutation check): a successful Locate sets bpy.data.is_dirty, so Blender asks before the new place is
    lost: for a Scene refused for its store (case (a), the moved store) and for a working Scene moved to another copy
    (case (b)); each was clean just before. A refused Locate leaves the flag as it was."""
    for what, step in (("case (a)", moved["s"][2]), ("case (b)", interrupted["clean"][1])):
        done(step, f"Locate store, {what}")
        assert step["dirty_before"] is False, f"SET-UP {what}: the file was already marked changed before Locate"
        assert step["dirty"] is True, f"{what}: a successful Locate did not mark the file changed"
    for case, (step, _panel) in refusals["by_case"].items():
        ok(step)
        assert not step["finished"] and step["dirty"] == step["dirty_before"], f"{case}: a refused Locate changed is_dirty"


@pytest.mark.parametrize("which", ["missing", "located"])
def test_panel_text_is_english_and_fits(moved, which):
    """Check 3 / ruling 25: in both states every drawn line is English (printable ASCII) and at most 34 characters,
    and the default layout down to Results is at most 650 px."""
    step = moved["s"][1 if which == "missing" else 6]
    texts = panel_texts(step)
    long = [t for t in texts if len(t["text"]) > LABEL_MAX]
    assert not long, f"lines over {LABEL_MAX} characters: {long}"
    foreign = [t for t in texts if not all(" " <= ch <= "~" for ch in t["text"])]
    assert not foreign, f"lines that are not English text: {foreign}"
    assert ok(step)["panel"]["height_px"] <= BUDGET_PX


# --- check 2: candidates that must be refused, and nothing changes ---------------------------------------------------


@pytest.fixture(scope="module")
def refusals(archive, tmp_path_factory) -> dict:
    blender_exe()
    root = tmp_path_factory.mktemp("c02_locate_refusals")
    base = make_base(root / "base", archive)
    new = root / "base" / "elsewhere" / "搬家 store"
    new.parent.mkdir(parents=True)
    os.rename(base["store"], new)
    cands = candidates(new, root / "cands", base["run"], base["U"], base["R"])
    before = {case: snapshot(folder) for case, (folder, _) in cands.items()}
    new_before = snapshot(new)
    steps = [{"do": "open_file", "filepath": str(base["A"])}, {"do": "memory"}]
    for folder, _ in cands.values():
        steps += [{"do": "locate", "store": str(folder)}, {"do": "panel"}]
    steps += [{"do": "frame", "frame": 1}, {"do": "dump"}, {"do": "save", "how": "save"}]
    out = run_blender(root / "s", steps)
    by_case = {case: (out[2 + 2 * i], out[3 + 2 * i]) for i, case in enumerate(cands)}
    files = read_files(root / "r", [base["A"]])
    after = {case: snapshot(folder) for case, (folder, _) in cands.items()}
    return {"base": base, "new": new, "cands": cands, "before": before, "after": after, "out": out,
            "by_case": by_case, "files": files, "new_before": new_before}


CASES = ["other_store_same_name", "same_r_other_u", "missing_blob", "manifest_byte", "missing_revision",
         "empty_folder"]


@pytest.mark.parametrize("case", CASES)
def test_a_bad_candidate_is_refused_names_the_failure_and_changes_nothing(refusals, case):
    """Check 2: a store with the same folder name but another U (also with the same R), a copy missing one blob,
    one with a byte of its manifest changed, one without R, an empty folder: Locate refuses; the binding in memory
    is exactly as before (U, R, the old hint, the selection); the candidate is byte for byte as it was (an empty
    folder stays empty: no store is created); the user is told what failed (another U: store_mismatch or "another
    store"; the blob by digest or logical path; the revision; a store)."""
    base = refusals["base"]
    done(refusals["out"][0], "File > Open of A")
    before = mem_ref(ok(refusals["out"][1])["memory"])
    step, panel_step = refusals["by_case"][case]
    ok(step)
    assert not step["finished"], f"{case}: Locate store accepted a bad candidate"
    assert mem_ref(step["memory"]) == before, f"{case}: the binding changed:\nbefore {before}\nafter  {mem_ref(step['memory'])}"
    assert refusals["after"][case] == refusals["before"][case], f"{case}: the candidate's files changed"
    told = said(step, panel_step, base["healthy"])
    facts = refusals["cands"][case][1]
    if facts == ["store_mismatch"]:
        hit = "store_mismatch" in told or ("store" in told and any(w in told for w in ("another", "different", "other",
                                                                                         "mismatch", "wrong")))
    else:
        hit = any(squash(f) in told for f in facts)
    assert hit, f"{case}: the refusal does not name {facts}: {told!r}"


def test_after_the_refusals_save_keeps_the_old_hint_and_no_data_moved(refusals):
    """Check 2: Save after all refusals writes A's old hint (to the place the store is gone from), U, R and the
    selection; the real store and the old place are untouched."""
    base = refusals["base"]
    done(refusals["out"][-1], "Save")
    ref = file_ref(refusals["files"][real(base["A"])])
    assert (ref["store_id"], ref["revision"]) == (base["U"], base["R"])
    assert resolve_hint(ref["store_hint"], base["A"]) == real(base["store"]), f"a refused Locate left {ref['store_hint']}"
    same_selection(ref["selection"], base["refs"]["A"]["selection"], base["A"], base["run"], "A saved")
    assert snapshot(refusals["new"]) == refusals["new_before"]
    assert not base["store"].exists(), "an (empty) store was created at the old place"


@pytest.fixture(scope="module")
def result_missing(archive, tmp_path_factory) -> dict:
    """The store moved AND the run folder moved away: the store is located, the result is not found."""
    blender_exe()
    root = tmp_path_factory.mktemp("c02_locate_result")
    base = make_base(root / "base", archive)
    new = root / "base" / "elsewhere" / "搬家 store"
    new.parent.mkdir(parents=True)
    os.rename(base["store"], new)
    run_away = base["run"].parent.with_name("run.away")
    os.rename(base["run"].parent, run_away)
    try:
        out = run_blender(root / "s", [{"do": "open_file", "filepath": str(base["A"])},
                                       {"do": "locate", "store": str(new)}, {"do": "panel"}, {"do": "frame", "frame": 1},
                                       {"do": "dump"}, {"do": "save", "how": "save"}])
        files = read_files(root / "r", [base["A"]])
    finally:
        os.rename(run_away, base["run"].parent)
    return {"base": base, "new": new, "out": out, "files": files}


def test_a_located_store_with_a_missing_result_is_told_apart_and_keeps_the_selection(result_missing):
    """Check 2: with the run folder gone, Locate still relocates the store (the hint leads to the new place, U and
    R kept), the result is reported as not found, nothing plays, and the saved selection is not replaced or cleared
    (same fields, the results hint still leads to the run's place)."""
    base, out = result_missing["base"], result_missing["out"]
    done(out[0], "File > Open of A")
    ref = mem_ref(ok(out[1])["memory"])
    assert (ref["store_id"], ref["revision"]) == (base["U"], base["R"])
    assert resolve_hint(ref["store_hint"], base["A"]) == real(result_missing["new"]), "the store was not located"
    same_selection(ref["selection"], base["refs"]["A"]["selection"], base["A"], base["run"], "A in memory")
    state = tissue(out[4])
    assert not state["enabled"] and state["row2"] == AT_REST, f"something plays without its result: {state}"
    told = said(out[1], out[2], base["healthy"])
    assert "result" in told, f"the missing result is not named: {told!r}"
    done(out[5], "Save")
    saved = file_ref(result_missing["files"][real(base["A"])])
    assert resolve_hint(saved["store_hint"], base["A"]) == real(result_missing["new"])
    same_selection(saved["selection"], base["refs"]["A"]["selection"], base["A"], base["run"], "A saved")


@pytest.fixture(scope="module")
def cross_drive(archive, tmp_path_factory) -> dict:
    """The store copied to the repository's drive (under the git-ignored .local/), A on the temp drive."""
    blender_exe()
    root = tmp_path_factory.mktemp("c02_locate_cross")
    if same_drive(REPO, root):
        pytest.skip("NOT VERIFIED: the repository and the temp folder are on one drive; no second drive to test")
    base = make_base(root / "base", archive)
    other = REPO / ".local" / f"c02_locate_{uuid.uuid4().hex[:8]}"
    store = other / "库 store"
    try:
        shutil.copytree(base["store"], store)
        before, src_before = snapshot(store), snapshot(base["store"])
        out = run_blender(root / "s", [{"do": "open_file", "filepath": str(base["A"])},
                                       {"do": "locate", "store": str(store)}, {"do": "frame", "frame": 1},
                                       {"do": "dump"}, {"do": "save", "how": "save"}])
        files = read_files(root / "r", [base["A"]])
        after, src_after = snapshot(store), snapshot(base["store"])
    finally:
        shutil.rmtree(other, ignore_errors=True)
    return {"base": base, "store": store, "out": out, "files": files, "before": before, "after": after,
            "src_before": src_before, "src_after": src_after}


def test_a_store_on_another_drive_is_located_and_saved_as_a_null_hint(cross_drive):
    """Check 2: a verified store on another drive is accepted (the layer plays); saved, its hint is null (no relative
    path exists) with U and R kept, and its absolute path is not written instead; neither store changed."""
    base, out = cross_drive["base"], cross_drive["out"]
    done(out[0], "File > Open of A")
    done(out[1], "Locate store on another drive")
    ref = mem_ref(out[1]["memory"])
    assert (ref["store_id"], ref["revision"]) == (base["U"], base["R"])
    state = tissue(out[3])
    assert state["enabled"] and state["row2"] == PLAYS, state
    done(out[4], "Save")
    entry = cross_drive["files"][real(base["A"])]
    saved = file_ref(entry)
    assert (saved["store_id"], saved["revision"]) == (base["U"], base["R"])
    assert saved["store_hint"] is None, f"store_hint across drives is {saved['store_hint']!r}"
    assert not has_path(Path(entry["raw"]).read_bytes(), cross_drive["store"]), "the store's absolute path was saved"
    assert cross_drive["after"] == cross_drive["before"] and cross_drive["src_after"] == cross_drive["src_before"]


# --- rulings 81 and 86: edit fields come with a verified view, Locate included -------------------------------------

E_FIELD = (O_T, "material.E_mpa")  # ruling 60's parameter id, as tests/test_c02_edit_document.py names it
OLD_E = 0.015  # tests/cube_scene.py writes the tissue's E_mpa as 0.015 (checked against the run's scene.json below)
NEW_E = 0.03125  # a float32 number other than OLD_E


@pytest.fixture(scope="module")
def edits(archive, tmp_path_factory) -> dict:
    """A's store moved. In one session: open A (store missing): the fields, an Apply; a refused Locate (an empty
    folder): the fields, an Apply; Locate the moved store: the fields, E_mpa set to NEW_E, Apply."""
    blender_exe()
    root = tmp_path_factory.mktemp("c02_locate_edits")
    base = make_base(root / "base", archive)
    scene = json.loads((base["run"] / "scene.json").read_text(encoding="utf-8"))
    assert scene["soft_tissues"][0]["material"]["E_mpa"]["value"] == OLD_E, "SET-UP: the tissue's E_mpa"
    new = root / "base" / "elsewhere" / "搬家 store"
    new.parent.mkdir(parents=True)
    os.rename(base["store"], new)
    empty = root / "cand_empty" / "搬家 store"
    empty.mkdir(parents=True)
    new_before = snapshot(new)
    out = run_blender(root / "s", [
        {"do": "open_file", "filepath": str(base["A"])},  # 0
        {"do": "controls"},  # 1
        {"do": "apply"},  # 2
        {"do": "locate", "store": str(empty)},  # 3
        {"do": "controls"},  # 4
        {"do": "apply"},  # 5
        {"do": "locate", "store": str(new)},  # 6
        {"do": "controls"},  # 7
        {"do": "set", "owner_id": E_FIELD[0], "field": E_FIELD[1], "value": NEW_E},  # 8
        {"do": "apply"}])  # 9
    return {"base": base, "new": new, "empty": empty, "out": out, "new_before": new_before,
            "new_after": snapshot(new), "empty_after": snapshot(empty)}


def no_fields_and_apply_refused(controls_step: dict, apply_step: dict, where: str) -> None:
    c = ok(controls_step)["controls"]
    assert c == {"params": [], "labels": []}, f"{where}: edit fields are drawn without a verified view: {c}"
    ok(apply_step)
    assert not apply_step["finished"], f"{where}: Apply edits did not refuse"
    assert apply_step["spawned"] == [], f"{where}: Apply started a process: {apply_step['spawned']}"


def test_while_the_store_is_missing_there_are_no_fields_and_apply_refuses(edits):
    """Rulings 81 and 86: A reopened with its store moved has no verified view, so Physics setup draws no edit field
    and Apply edits refuses without starting any process; the same after a refused Locate."""
    out = edits["out"]
    done(out[0], "File > Open of A")
    no_fields_and_apply_refused(out[1], out[2], "store missing")
    ok(out[3])
    assert not out[3]["finished"], "Locate store accepted an empty folder"
    no_fields_and_apply_refused(out[4], out[5], "after a refused Locate")
    assert edits["empty_after"] == {}, "the empty candidate was written to"


def test_after_locate_the_fields_are_the_located_revision_and_apply_publishes_there(edits):
    """Rulings 81 and 86: after a successful Locate the Scene's edit fields exist with the located revision's values
    (E_mpa 0.015, the tissue's label "tissue"); Apply edits with E_mpa changed publishes one child in the located
    store (its manifest's scene declaration says E_mpa = NEW_E, independently read from the blob), moves the binding
    to it, and creates nothing at the old place."""
    base, out, new = edits["base"], edits["out"], edits["new"]
    done(out[6], "Locate store")
    c = ok(out[7])["controls"]
    params = {(o, f): (n, v) for o, f, n, v in c["params"]}
    labels = {e: (n, v) for e, n, v in c["labels"]}
    assert E_FIELD in params and params[E_FIELD][0] == 1, f"no single E_mpa field after Locate: {c}"
    assert float(params[E_FIELD][1]) in (OLD_E, f32(OLD_E)), f"E_mpa field shows {params[E_FIELD][1]!r}"
    assert labels.get(O_T, (0, None)) == (1, "tissue"), f"the tissue's label field: {labels.get(O_T)}"
    ok(out[8])
    done(out[9], "Apply edits after Locate")
    edit_calls = [a for a in out[9]["spawned"] if "scene" in a and "edit" in a]
    assert len(edit_calls) == 1, f"Apply started {out[9]['spawned']}"
    store_args = [a[a.index("--store") + 1] for a in edit_calls if "--store" in a]
    assert store_args and real(store_args[0]) == real(new), f"the edit went to {store_args}, not {new}"
    added = sorted(set(edits["new_after"]) - set(edits["new_before"]))
    children = {p.split("/")[1] for p in added if p.startswith("scenes/")}
    assert len(children) == 1 and any(p.startswith("history/") for p in added), f"files added to the store: {added}"
    [child] = children
    data = (new / "scenes" / child / "scene.json").read_bytes()
    assert sha(data) == child, "the child's manifest is not its own R"
    declared = json.loads((new / "blobs" / json.loads(data)["scene"]["sha256"]).read_bytes())
    assert declared["soft_tissues"][0]["material"]["E_mpa"]["value"] == NEW_E
    assert all(edits["new_after"][k] == v for k, v in edits["new_before"].items()), "existing store files changed"
    ref = mem_ref(out[9]["memory"])
    assert (ref["store_id"], ref["revision"]) == (base["U"], child), ref
    assert resolve_hint(ref["store_hint"], base["A"]) == real(new), ref["store_hint"]
    assert not base["store"].exists(), "something was created at the store's old place"


# --- check 3: an incomplete copy, and a Locate killed at hint_pending ----------------------------------------------


@pytest.fixture(scope="module")
def interrupted(archive, tmp_path_factory) -> dict:
    """The store stays where A's hint says; the user copies it elsewhere. (1) The copy is killed half way
    (copy_incomplete); Locate on it, with hint_pending armed, must refuse before that stage; Save. (2) A complete
    copy; Locate killed at hint_pending. (3) The same Locate without a barrier, then Save."""
    blender_exe()
    root = tmp_path_factory.mktemp("c02_locate_kill")
    base = make_base(root / "base", archive)
    a, src = base["A"], base["store"]
    src_before = snapshot(src)
    partial = root / "copy_partial" / "库 store"
    copier = Held(root / "copier", [sys.executable, "-c", COPIER, str(src), str(partial)], "copy_incomplete")
    try:
        cut = copier.report()
    finally:
        if copier.line is not None:
            copier.kill()
        else:
            copier.finish()
    partial_before = snapshot(partial)
    out = {"cut": cut, "partial": partial, "partial_before": partial_before, "src_before": src_before}
    job, result = write_job(root / "s_partial", {"mode": "steps", "steps": [
        {"do": "open_file", "filepath": str(a)}, {"do": "locate", "store": str(partial)}, {"do": "panel"},
        {"do": "frame", "frame": 1}, {"do": "dump"}, {"do": "save", "how": "save"}]})
    held = Held(root / "s_partial", blender_argv(job), "hint_pending")
    raw = held.wait_line()
    if raw:
        held.line = json.loads(raw.decode("utf-8"))
        held.kill()
    else:
        held.finish()
    out["partial_line"] = raw
    out["partial_exit"] = held.proc.returncode
    out["partial_steps"] = json.loads(result.read_text(encoding="utf-8"))["steps"] if result.is_file() else None
    out["partial_read"] = read_files(root / "r_partial", [a])
    out["partial_after"] = snapshot(partial)
    out["src_after_partial"] = snapshot(src)
    # (2) a complete copy, Locate killed at hint_pending
    full = root / "copy_full" / "库 store"
    shutil.copytree(src, full)
    full_before = snapshot(full)
    a_before = sha(a.read_bytes())
    job2, _ = write_job(root / "s_kill", {"mode": "steps", "steps": [
        {"do": "open_file", "filepath": str(a)}, {"do": "locate", "store": str(full)}, {"do": "save", "how": "save"}]})
    held = Held(root / "s_kill", blender_argv(job2), "hint_pending")
    try:
        line = held.report()
    finally:
        if held.line is not None:
            held.kill()
        else:
            held.finish()
    print(f"\n[hint_pending] file system {filesystem(root)}, killed pid {line['pid']} at {line['path']}")
    out.update(full=full, full_before=full_before, a_before=a_before, kill_line=line, a_after_kill=sha(a.read_bytes()),
               kill_read=read_files(root / "r_kill", [a]), full_after_kill=snapshot(full),
               src_after_kill=snapshot(src))
    # (3) the same Locate, not interrupted
    out["clean"] = run_blender(root / "s_clean", [{"do": "open_file", "filepath": str(a)},
                                                  {"do": "locate", "store": str(full)}, {"do": "frame", "frame": 1},
                                                  {"do": "dump"}, {"do": "save", "how": "save"}])
    out["clean_read"] = read_files(root / "r_clean", [a])
    out["full_after_clean"], out["src_after_clean"] = snapshot(full), snapshot(src)
    out["base"] = base
    return out


def test_an_incomplete_copy_is_refused_before_hint_pending(interrupted):
    """Check 3: Locate on a copy killed half way (copy_incomplete: a blob cut, others absent) refuses without ever
    reaching hint_pending; the layer of the original store still plays; Save writes the original hint; neither the
    original store nor the partial copy is changed or deleted."""
    base = interrupted["base"]
    cut = Path(interrupted["cut"]["path"])
    assert cut.is_file() and real(cut).startswith(real(interrupted["partial"])), interrupted["cut"]
    assert interrupted["partial_line"] == b"", (
        f"hint_pending was reached for an incomplete copy: {interrupted['partial_line']!r}")
    steps = interrupted["partial_steps"]
    assert interrupted["partial_exit"] == 0 and steps is not None, f"the Blender child exit {interrupted['partial_exit']}"
    done(steps[0], "File > Open of A")
    ok(steps[1])
    assert not steps[1]["finished"], "Locate store accepted an incomplete copy"
    assert resolve_hint(mem_ref(steps[1]["memory"])["store_hint"], base["A"]) == real(base["store"])
    state = tissue(steps[4])
    assert state["enabled"] and state["row2"] == PLAYS, f"the refused Locate stopped the verified layer: {state}"
    done(steps[5], "Save")
    ref = file_ref(interrupted["partial_read"][real(base["A"])])
    assert resolve_hint(ref["store_hint"], base["A"]) == real(base["store"]), f"the refused copy left {ref['store_hint']}"
    assert interrupted["partial_after"] == interrupted["partial_before"], "the partial copy was changed"
    assert interrupted["src_after_partial"] == interrupted["src_before"], "the original store was changed"


def test_a_locate_killed_at_hint_pending_leaves_the_old_hint_and_both_stores(interrupted):
    """Check 3: a Locate killed at hint_pending (the copy verified, the new hint not committed) leaves A byte for
    byte as it was; a second process reads A's original hint, U and R; the original store and the copy are
    byte for byte as before."""
    base, line = interrupted["base"], interrupted["kill_line"]
    assert real(line["path"]) == real(interrupted["full"]), f"hint_pending names {line['path']}"
    assert interrupted["a_after_kill"] == interrupted["a_before"], "A changed although the Locate was killed"
    ref = file_ref(interrupted["kill_read"][real(base["A"])])
    assert (ref["store_id"], ref["revision"]) == (base["U"], base["R"])
    assert resolve_hint(ref["store_hint"], base["A"]) == real(base["store"]), ref["store_hint"]
    assert interrupted["full_after_kill"] == interrupted["full_before"], "the copy changed"
    assert interrupted["src_after_kill"] == interrupted["src_before"], "the original store changed"


def test_the_same_locate_not_interrupted_commits_the_new_hint_and_deletes_nothing(interrupted):
    """Check 3 (the committed side): the same Locate run to its end, then Save: A's hint leads to the copy and the
    layer plays; the original store is still there byte for byte (T-44 never moves or deletes a store)."""
    base, clean = interrupted["base"], interrupted["clean"]
    done(clean[0], "File > Open of A")
    done(clean[1], "Locate store")
    state = tissue(clean[3])
    assert state["enabled"] and state["row2"] == PLAYS, state
    done(clean[4], "Save")
    ref = file_ref(interrupted["clean_read"][real(base["A"])])
    assert (ref["store_id"], ref["revision"]) == (base["U"], base["R"])
    assert resolve_hint(ref["store_hint"], base["A"]) == real(interrupted["full"]), ref["store_hint"]
    assert interrupted["src_after_clean"] == interrupted["src_before"], "the original store was changed or deleted"
    assert interrupted["full_after_clean"] == interrupted["full_before"], "the copy changed"


# --- ruling 88: where Locate applies, and what it leaves alone -----------------------------------------------------


def edit_files(tmp: Path, edits: list[dict]) -> None:
    """Change saved files in a Blender WITHOUT the add-on (one custom property of one Scene, saved under a new name
    in the same folder), as a user with a plain Blender could."""
    job, result = write_job(tmp, {"mode": "edit", "edits": edits})
    done_ = subprocess.run(blender_argv(job), capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=900, cwd=tmp, env=child_env(tmp))
    assert done_.returncode == 0 and result.is_file(), done_.stdout[-4000:] + done_.stderr[-4000:]


def scene_prop(entry: dict, scene: str, name: str):
    [s] = [s for s in entry["scenes"] if s["name"] == scene]
    return s["props"].get(name) or s["registered"].get(name) or None


def scene_memory(memory: dict, scene: str) -> dict:
    [s] = [s for s in memory["scenes"] if s["name"] == scene]
    return s["props"]


def offered_in_open_step(panel_step: dict) -> list:
    """Locate store buttons drawn outside Advanced in a panel whose poll passes, and lines there that say the store
    is missing."""
    p = ok(panel_step)["panel"]
    assert not p["errors"], p["errors"]
    adv = advanced_panels(p)
    hits = []
    for name, meta in p["panels"].items():
        if name in adv or not meta["poll"]:
            continue
        for i in meta["items"]:
            if i["what"] == "op" and i.get("idname") == LOCATE_OP:
                hits.append((name, "button"))
            low = i["text"].lower()
            if i["what"] == "label" and "store" in low and ("missing" in low or "did not verify" in low):
                hits.append((name, i["text"]))
    return hits


def objects_state(dump_step: dict) -> list:
    """Every mesh of the current scene: name, marks, rows, enabled caches (what a binding would change)."""
    return [(o["name"], o["marks"], o["rows"], [c for c in o["caches"] if c["show_viewport"] or c["show_render"]])
            for o in ok(dump_step)["dump"]["objects"]]


LOOK = [{"do": "panel"}, {"do": "memory"}, {"do": "controls"}, {"do": "dump"}]
NO_FIELDS = {"params": [], "labels": []}
# the operator's refusal names the reason (assumed words; the rest of the wording is the implementer's)
REASON = {"docs": ("document",), "damaged": ("damaged",), "noref": ("reference",), "copy": ("cop",)}


@pytest.fixture(scope="module")
def elsewhere(archive, tmp_path_factory) -> dict:
    """Ruling 88, situations where Locate does not apply. A base with two bound Scenes; a copy of A whose Second
    Scene has another document id (docs) and one whose Scene's asrp_ref carries a session id (damaged), both made in
    a Blender without the add-on; then the store moved, so a missing store is also what a careless load would see.
    Each file reopened: look, Locate the moved (right) store, look. And a fresh Blender's own Scene (no reference)."""
    blender_exe()
    root = tmp_path_factory.mktemp("c02_locate_where")
    base = make_base(root / "base", archive, second=True)
    a = base["A"]
    entry = read_files(root / "r0", [a])[real(a)]
    ref = file_ref(entry)
    assert scene_prop(entry, "Scene", "asrp_document_id") and file_ref(entry, "Second") is not None, (
        "SET-UP (ticket 012): A's two bound Scenes")
    files = {"docs": a.with_name("A_docs.blend"), "damaged": a.with_name("A_damaged.blend")}
    edit_files(root / "edit", [
        {"src": str(a), "dst": str(files["docs"]), "scene": "Second", "prop": "asrp_document_id",
         "value": str(uuid.uuid4())},
        {"src": str(a), "dst": str(files["damaged"]), "scene": "Scene", "prop": "asrp_ref",
         "value": json.dumps({**ref, "session_id": str(uuid.uuid4())}, separators=(",", ":"))}])
    edited = read_files(root / "r1", list(files.values()))
    docs = {scene_prop(edited[real(files["docs"])], s, "asrp_document_id") for s in ("Scene", "Second")}
    assert len(docs) == 2, f"SET-UP: the docs file's Scenes agree: {docs}"
    assert file_ref(edited[real(files["damaged"])])["session_id"] is not None, "SET-UP: the damaged edit did not stick"
    new = root / "base" / "elsewhere" / "搬家 store"
    new.parent.mkdir(parents=True)
    os.rename(base["store"], new)
    new_before = snapshot(new)
    out = {key: run_blender(root / key, [{"do": "open_file", "filepath": str(f)}, *LOOK,
                                         {"do": "locate", "store": str(new)}, *LOOK])
           for key, f in files.items()}
    out["noref"] = run_blender(root / "noref", [*LOOK, {"do": "locate", "store": str(new)}, *LOOK])
    # ruling 88 as amended: the same files with a store at the saved place that does not verify (one blob byte)
    shutil.copytree(new, base["store"])
    blob = base["store"] / "blobs" / sha((base["run"] / "tissue.obj").read_bytes())
    data = bytearray(blob.read_bytes())
    data[len(data) // 2] ^= 0x01
    blob.write_bytes(bytes(data))
    try:
        for key, f in files.items():
            out[f"{key}_bad_store"] = run_blender(root / f"{key}_bad", [{"do": "open_file", "filepath": str(f)}, *LOOK,
                                                                         {"do": "locate", "store": str(new)}, *LOOK])
    finally:
        shutil.rmtree(base["store"])  # the damaged copy this test made at the saved place
    return {"base": base, "new": new, "new_before": new_before, "new_after": snapshot(new), "out": out}


@pytest.mark.parametrize("case", ["docs", "damaged", "noref", "docs_bad_store", "damaged_bad_store"])
def test_locate_does_not_apply_where_the_load_refused_for_another_reason(elsewhere, case):
    """Ruling 88: Scenes that disagree on their document, a damaged reference, a Scene with no reference; the first
    two with the store missing, and again (*_bad_store) with a store at the saved place that does not verify (the
    amendment of case (a) must not widen to them). The Open step neither says the store is missing or did not verify
    nor draws Locate store; Locate with the right store is refused and says why; nothing is bound: no edit fields, no
    cache enabled, marks and rows as they were, every Scene property (the asrp_ref included) as before, the File
    reference panel still says what is wrong, the store untouched."""
    out = elsewhere["out"][case]
    first = 0 if case == "noref" else 1
    if case != "noref":
        done(out[0], "File > Open")
    panel0, mem0, ctl0, dump0, loc, panel1, mem1, ctl1, dump1 = out[first:first + 9]
    assert not offered_in_open_step(panel0), f"{case}: Locate is offered: {offered_in_open_step(panel0)}"
    ok(loc)
    assert not loc["finished"], f"{case}: Locate store accepted the store here"
    reason = REASON[case.removesuffix("_bad_store")]
    assert any(w in loc["error"].lower() for w in reason), f"{case}: the refusal does not say why: {loc['error']!r}"
    assert loc["memory"]["scenes"] == ok(mem0)["memory"]["scenes"], f"{case}: Scene properties changed"
    assert ok(mem1)["memory"]["scenes"] == ok(mem0)["memory"]["scenes"]
    assert ok(ctl0)["controls"] == NO_FIELDS and ok(ctl1)["controls"] == NO_FIELDS, f"{case}: edit fields appeared"
    assert objects_state(dump1) == objects_state(dump0), f"{case}: the meshes changed"
    assert not [o for o in objects_state(dump1) if o[3]], f"{case}: a cache plays"
    assert not offered_in_open_step(panel1), f"{case}: Locate is offered after the refusal"
    if case != "noref":
        shown = ok(panel1)["panel"]["panels"].get("ASRP_PT_file_reference", {})
        assert shown.get("poll") and [i for i in shown["items"] if i["text"]], f"{case}: the problem is no longer shown"
    assert elsewhere["new_after"] == elsewhere["new_before"]


@pytest.fixture(scope="module")
def copied(archive, tmp_path_factory) -> dict:
    """Ruling 88: a full copy of a bound Scene made in Blender while the store is present."""
    blender_exe()
    root = tmp_path_factory.mktemp("c02_locate_copy")
    base = make_base(root / "base", archive)
    store_before = snapshot(base["store"])
    out = run_blender(root / "s", [
        {"do": "open_file", "filepath": str(base["A"])}, {"do": "frame", "frame": 1},  # 0 1
        {"do": "memory"}, {"do": "controls"}, {"do": "dump"},  # 2 3 4  the source before
        {"do": "copy_scene", "type": "FULL_COPY", "name": "Copy"}, {"do": "switch_scene", "name": "Copy"},  # 5 6
        *LOOK,  # 7 8 9 10
        {"do": "locate", "store": str(base["store"])},  # 11
        *LOOK,  # 12 13 14 15
        {"do": "switch_scene", "name": "Scene"}, {"do": "frame", "frame": 1},  # 16 17
        {"do": "memory"}, {"do": "controls"}, {"do": "dump"}])  # 18 19 20
    return {"base": base, "out": out, "store_before": store_before, "store_after": snapshot(base["store"])}


def test_a_full_copy_of_a_bound_scene_is_not_located_and_the_source_is_untouched(copied):
    """Ruling 88: in a Blender copy of a bound Scene Locate is not offered, and is refused with the store present,
    saying why; the copy gets no edit fields and its properties and meshes do not change. The source Scene then has
    the same properties, fields, marks, rows and playing cache as before the copy."""
    out = copied["out"]
    done(out[0], "File > Open of A")
    assert ok(out[3])["controls"] != NO_FIELDS, "SET-UP: the source Scene has no edit fields after the load"
    assert tissue(out[4])["row2"] == PLAYS, "SET-UP: the source does not play after the load"
    ok(out[5])
    assert not offered_in_open_step(out[7]), f"the copy offers Locate: {offered_in_open_step(out[7])}"
    loc = ok(out[11])
    assert not loc["finished"], "Locate store accepted Blender's copy of a Scene"
    assert any(w in loc["error"].lower() for w in REASON["copy"]), f"the refusal does not say why: {loc['error']!r}"
    copy_before = scene_memory(ok(out[8])["memory"], "Copy")
    assert scene_memory(loc["memory"], "Copy") == copy_before
    assert scene_memory(ok(out[13])["memory"], "Copy") == copy_before
    assert ok(out[9])["controls"] == NO_FIELDS and ok(out[14])["controls"] == NO_FIELDS, "the copy has edit fields"
    assert objects_state(out[15]) == objects_state(out[10]), "the copy's meshes changed"
    assert not offered_in_open_step(out[12])
    assert scene_memory(ok(out[18])["memory"], "Scene") == scene_memory(ok(out[2])["memory"], "Scene"), "source changed"
    assert ok(out[19])["controls"] == ok(out[3])["controls"], "the source's edit fields changed"
    assert objects_state(out[20]) == objects_state(out[4]), "the source's meshes or cache changed"
    assert copied["store_after"] == copied["store_before"]


@pytest.fixture(scope="module")
def working(archive, tmp_path_factory) -> dict:
    """Ruling 88 (b): a Scene bound in this session (store present, result shown). The shown layer switched to
    physics (the file saved final), E_mpa typed but not applied; Locate to a copy that does not verify (same bytes,
    another U), then to a complete copy elsewhere; the .blend's bytes checked; Save; read; reopened. Also the same
    Scene while a run is in progress."""
    blender_exe()
    root = tmp_path_factory.mktemp("c02_locate_working")
    base = make_base(root / "base", archive)
    a = base["A"]
    cand = root / "elsewhere" / "搬家 store"
    shutil.copytree(base["store"], cand)
    bad = root / "bad" / "搬家 store"
    shutil.copytree(base["store"], bad)
    (bad / "store.json").write_bytes(canonical({"format": "asrp-store/1", "store_id": str(uuid.uuid4())}))
    before = {"store": snapshot(base["store"]), "cand": snapshot(cand)}
    running = run_blender(root / "running", [
        {"do": "open_file", "filepath": str(a)}, {"do": "stage_running", "on": True}, {"do": "panel"},
        {"do": "memory"}, {"do": "locate", "store": str(cand)}, {"do": "stage_running", "on": False}])
    a_sha = sha(a.read_bytes())
    out = run_blender(root / "s", [
        {"do": "open_file", "filepath": str(a)},  # 0
        {"do": "set_layer", "layer": "physics"}, {"do": "frame", "frame": 1},  # 1 2
        {"do": "dump"}, {"do": "memory"},  # 3 4
        {"do": "set", "owner_id": E_FIELD[0], "field": E_FIELD[1], "value": NEW_E}, {"do": "controls"},  # 5 6
        {"do": "locate", "store": str(bad)}, {"do": "controls"}, {"do": "dump"},  # 7 8 9
        {"do": "locate", "store": str(cand)}, {"do": "controls"}, {"do": "dump"},  # 10 11 12
        {"do": "sha", "path": str(a)}, {"do": "panel"}, {"do": "save", "how": "save"}])  # 13 14 15
    read = read_files(root / "r", [a])
    reopen = run_blender(root / "reopen", [{"do": "open_file", "filepath": str(a)}, {"do": "frame", "frame": 1},
                                           {"do": "dump"}])
    return {"base": base, "cand": cand, "running": running, "a_sha": a_sha, "out": out, "read": read,
            "reopen": reopen, "before": before, "after": {"store": snapshot(base["store"]), "cand": snapshot(cand)}}


def without_hint(ref: dict) -> dict:
    return {k: v for k, v in ref.items() if k != "store_hint"}


def test_locate_on_a_working_scene_only_moves_the_store(working):
    """Ruling 88 (b): Locate under Advanced on a bound Scene showing the physics layer (the file saved final) with a
    typed, unapplied E_mpa. A candidate that does not verify changes nothing. The complete copy: afterwards the shown
    layer and its cache are the switched ones, the typed value is still in its field, the other fields, marks and rows
    are as before, asrp_ref differs only in its hint, which leads to the copy; the .blend's bytes are as before."""
    base, out = working["base"], working["out"]
    done(out[0], "File > Open of A")
    done(out[1], "the physics layer button")
    assert tissue(out[3])["row2"] == [f32(x) for x in PHYSICS[1][2]], "SET-UP: the physics layer does not play"
    ok(out[5])
    typed = ok(out[6])["controls"]
    assert any((o, f) == E_FIELD and float(v) == NEW_E for o, f, _, v in typed["params"]), f"SET-UP: {typed}"
    mem4 = ok(out[4])["memory"]
    ref4 = mem_ref(mem4)
    bad = ok(out[7])
    assert not bad["finished"], "a store with another U was accepted"
    assert mem_ref(bad["memory"]) == ref4 and bad["memory"]["modifiers"] == mem4["modifiers"]
    assert ok(out[8])["controls"] == typed and objects_state(out[9]) == objects_state(out[3])
    good = done(out[10], "Locate store under Advanced")
    assert without_hint(mem_ref(good["memory"])) == without_hint(ref4), "Locate changed the selection or the binding"
    assert resolve_hint(mem_ref(good["memory"])["store_hint"], base["A"]) == real(working["cand"])
    assert good["memory"]["modifiers"] == mem4["modifiers"], "the shown cache changed"
    assert ok(out[11])["controls"] == typed, "the edit fields or the typed value changed"
    assert objects_state(out[12]) == objects_state(out[3]), "the meshes or the shown layer changed"
    assert tissue(out[12])["row2"] == [f32(x) for x in PHYSICS[1][2]]
    assert ok(out[13])["sha256"] == working["a_sha"], "Locate wrote the .blend"
    assert working["after"] == working["before"], "a store changed"


def test_after_save_the_working_file_reads_from_the_candidate(working):
    """Ruling 88 (b): after Save, a process without the add-on reads A's hint to the copy; a new Blender with the
    add-on opens A and plays the layer the saved selection names."""
    base = working["base"]
    done(working["out"][15], "Save")
    ref = file_ref(working["read"][real(base["A"])])
    assert resolve_hint(ref["store_hint"], base["A"]) == real(working["cand"]), ref["store_hint"]
    done(working["reopen"][0], "File > Open of A")
    want = {"physics": PHYSICS, "final": FINAL}[ref["selection"]["layer"]][1][2]
    state = tissue(working["reopen"][2])
    assert state["enabled"] and state["row2"] == [f32(x) for x in want], state


def test_locate_is_refused_and_disabled_while_a_run_is_in_progress(working):
    """Ruling 88: while the add-on's run session is running, the Locate store button under Advanced is disabled and
    the operator is refused, changing nothing."""
    out = working["running"]
    done(out[0], "File > Open of A")
    assert ok(out[1])["running"], "SET-UP: the run session does not read as running"
    p = ok(out[2])["panel"]
    buttons = [i for n in advanced_panels(p) for i in p["panels"].get(n, {}).get("items", [])
               if i.get("idname") == LOCATE_OP]
    assert buttons and not any(b["enabled"] for b in buttons), f"Locate store under Advanced while running: {buttons}"
    loc = ok(out[4])
    assert not loc["finished"], "Locate store ran during a run"
    assert loc["memory"]["scenes"] == ok(out[3])["memory"]["scenes"]


def test_the_open_step_offers_locate_beside_open_asset_and_grows_two_rows_at_most(moved):
    """Ruling 88 (as corrected): while the current Scene's store is missing, the Open step (ASRP_PT_asset) draws the
    line, Locate store and the Open asset button, both enabled; it has at most two rows more than the same file once
    located (rows counted from the recording layout as tools/check_panel.py counts them headless); after a successful
    Locate the Open step draws no Locate store."""
    s = moved["s"]

    def ops(step):
        return {i["idname"]: i["enabled"] for i in ok(step)["panel"]["panels"]["ASRP_PT_asset"]["items"]
                if i["what"] == "op"}

    missing = ops(s[1])
    assert missing.get(LOCATE_OP) is True and missing.get("asrp.open_asset") is True, missing
    done(s[2], "Locate store")
    assert LOCATE_OP not in ops(s[6]), "the Open step still offers Locate store after a successful Locate"
    assert not offered_in_open_step(s[6]), f"after Locate the Open step still says: {offered_in_open_step(s[6])}"
    rows_missing = ok(s[1])["panel"]["panels"]["ASRP_PT_asset"]["rows"]
    rows_located = ok(s[6])["panel"]["panels"]["ASRP_PT_asset"]["rows"]
    assert rows_missing <= rows_located + 2, f"the Open step has {rows_missing} rows missing, {rows_located} located"


@pytest.fixture(scope="module")
def result_kept(archive, tmp_path_factory) -> dict:
    """Ruling 88: the store in place, the saved result's run folder gone at reopen; Save; reopen; Save."""
    blender_exe()
    root = tmp_path_factory.mktemp("c02_locate_kept")
    base = make_base(root / "base", archive)
    entry = read_files(root / "r0", [base["A"]])[real(base["A"])]
    [cache] = [c["resolved"] for o in entry["objects"] if o["marks"].get("asrp_object_id") == O_T for c in o["caches"]]
    export = Path(cache).parent  # the run folder AND the cache exported from it are gone: the result cannot be shown
    assert real(export).startswith(real(root)) and real(export) != real(base["run"]), f"SET-UP: export folder {export}"
    moves = [(base["run"].parent, base["run"].parent.with_name("run.away")), (export, export.with_name("export.away"))]
    for src, dst in moves:
        os.rename(src, dst)
    try:
        steps = [{"do": "open_file", "filepath": str(base["A"])}, {"do": "frame", "frame": 1}, {"do": "dump"},
                 {"do": "save", "how": "save"}]
        s1 = run_blender(root / "s1", steps)
        r1 = read_files(root / "r1", [base["A"]])
        s2 = run_blender(root / "s2", steps)
        r2 = read_files(root / "r2", [base["A"]])
    finally:
        for src, dst in moves:
            os.rename(dst, src)
    return {"base": base, "s": [s1, s2], "r": [r1, r2]}


def test_a_selection_that_could_not_be_shown_is_kept_by_save(result_kept):
    """Ruling 88: a Scene whose saved result is missing at reopen keeps that selection in its reference at the next
    Save, and at the Save after another reopen."""
    base = result_kept["base"]
    want = base["refs"]["A"]["selection"]
    for i in (0, 1):
        done(result_kept["s"][i][0], "File > Open of A")
        assert not tissue(result_kept["s"][i][2])["enabled"], "SET-UP: the result still plays although it is gone"
        done(result_kept["s"][i][3], "Save")
        ref = file_ref(result_kept["r"][i][real(base["A"])])
        assert ref["selection"] == want, f"after save {i + 1} the selection is {ref['selection']}, saved was {want}"


# --- ruling 88 (a) as amended: a store at the saved place that does not verify, a good copy elsewhere ---------------

NOT_VERIFIED_LINE, MISSING_LINE = "The scene store did not verify.", "The scene store is missing."


@pytest.fixture(scope="module", params=["blob_byte", "other_id"])
def unverified(request, archive, tmp_path_factory) -> dict:
    """A's store copied completely elsewhere (the good copy); then at the saved place either one blob byte changed
    (same size) or another store (same bytes, another id). Reopen A: look; Locate the damaged folder itself; look;
    Locate the good copy; look; Save; read by a second process; reopened in a new Blender."""
    blender_exe()
    root = tmp_path_factory.mktemp(f"c02_locate_unverified_{request.param}")
    base = make_base(root / "base", archive)
    good = root / "elsewhere" / "搬家 store"
    shutil.copytree(base["store"], good)
    if request.param == "blob_byte":
        blob = base["store"] / "blobs" / sha((base["run"] / "tissue.obj").read_bytes())
        data = bytearray(blob.read_bytes())
        data[len(data) // 2] ^= 0x01
        blob.write_bytes(bytes(data))
    else:
        (base["store"] / "store.json").write_bytes(canonical({"format": "asrp-store/1", "store_id": str(uuid.uuid4())}))
    bad_before, good_before = snapshot(base["store"]), snapshot(good)
    out = run_blender(root / "s", [
        {"do": "open_file", "filepath": str(base["A"])},  # 0
        *LOOK,  # 1 2 3 4
        {"do": "locate", "store": str(base["store"])},  # 5
        {"do": "controls"}, {"do": "dump"},  # 6 7
        {"do": "locate", "store": str(good)},  # 8
        {"do": "controls"}, {"do": "frame", "frame": 1}, {"do": "dump"}, {"do": "panel"},  # 9 10 11 12
        {"do": "save", "how": "save"}])  # 13
    read = read_files(root / "r", [base["A"]])
    reopen = run_blender(root / "reopen", [{"do": "open_file", "filepath": str(base["A"])}, {"do": "frame", "frame": 1},
                                           {"do": "dump"}])
    return {"case": request.param, "base": base, "good": good, "out": out, "read": read, "reopen": reopen,
            "bad_before": bad_before, "bad_after": snapshot(base["store"]), "good_before": good_before,
            "good_after": snapshot(good)}


def test_a_store_that_does_not_verify_is_offered_locate_and_a_good_copy_binds(unverified):
    """Ruling 88 (a) as amended: the store at the saved place does not verify (a blob byte / another store id). On
    reopen the Scene is not bound (no fields, nothing plays); the Open step draws "The scene store did not verify."
    (not "is missing") with Locate store and Open asset. Locate to that folder itself is refused and changes nothing.
    Locate to the good copy binds (fields), restores the saved selection (the final layer plays, the selection and
    U/R as saved), its hint leads to the copy; after Save a second process reads the hint to the copy and a new Blender
    plays the layer again. Neither folder's bytes change."""
    base, out, case = unverified["base"], unverified["out"], unverified["case"]
    done(out[0], "File > Open of A")
    assert ok(out[3])["controls"] == NO_FIELDS, f"{case}: the Scene is bound although its store did not verify"
    assert not tissue(out[4])["enabled"], f"{case}: a cache plays although the store did not verify"
    items = ok(out[1])["panel"]["panels"]["ASRP_PT_asset"]["items"]
    labels = [i["text"] for i in items if i["what"] == "label"]
    ops = {i["idname"]: i["enabled"] for i in items if i["what"] == "op"}
    assert NOT_VERIFIED_LINE in labels and MISSING_LINE not in labels, f"{case}: the Open step says {labels}"
    assert ops.get(LOCATE_OP) is True and ops.get("asrp.open_asset") is True, f"{case}: the Open step draws {ops}"
    mem0 = ok(out[2])["memory"]
    bad = ok(out[5])
    assert not bad["finished"], f"{case}: Locate accepted the folder that did not verify"
    assert bad["memory"]["scenes"] == mem0["scenes"], f"{case}: the refused Locate changed Scene properties"
    assert ok(out[6])["controls"] == NO_FIELDS and objects_state(out[7]) == objects_state(out[4])
    good = done(out[8], "Locate store to the good copy")
    ref = mem_ref(good["memory"])
    assert (ref["store_id"], ref["revision"]) == (base["U"], base["R"]), ref
    assert resolve_hint(ref["store_hint"], base["A"]) == real(unverified["good"]), ref["store_hint"]
    same_selection(ref["selection"], base["refs"]["A"]["selection"], base["A"], base["run"], f"{case} in memory")
    assert ok(out[9])["controls"] != NO_FIELDS, f"{case}: Locate did not bind the view (no edit fields)"
    state = tissue(out[11])
    assert state["enabled"] and state["row2"] == PLAYS, f"{case}: the saved selection was not restored: {state}"
    assert LOCATE_OP not in [i.get("idname") for i in ok(out[12])["panel"]["panels"]["ASRP_PT_asset"]["items"]]
    done(out[13], "Save")
    saved = file_ref(unverified["read"][real(base["A"])])
    assert resolve_hint(saved["store_hint"], base["A"]) == real(unverified["good"]), saved["store_hint"]
    done(unverified["reopen"][0], "File > Open of A")
    again = tissue(unverified["reopen"][2])
    assert again["enabled"] and again["row2"] == PLAYS, f"{case}: the reopened file does not play: {again}"
    assert unverified["bad_after"] == unverified["bad_before"], f"{case}: the folder that did not verify was changed"
    assert unverified["good_after"] == unverified["good_before"], f"{case}: the good copy was changed"


# --- ruling 91: a check that could not run is not "did not verify"; any attach ends a kept selection ---------------


@pytest.fixture(scope="module")
def unchecked(archive, tmp_path_factory) -> dict:
    """A good store at the saved place, but the core cannot be started: the Blender child gets ASRP_PROJECT naming a
    folder that does not exist. Reopen A: look; Locate the same good store; look. Control: the same file in a child
    with the real project."""
    blender_exe()
    root = tmp_path_factory.mktemp("c02_locate_unchecked")
    base = make_base(root / "base", archive)
    store_before = snapshot(base["store"])
    nowhere = root / "no project here"
    out = run_blender(root / "s", [{"do": "open_file", "filepath": str(base["A"])}, *LOOK,
                                   {"do": "locate", "store": str(base["store"])}, {"do": "controls"}, {"do": "panel"}],
                      env={"ASRP_PROJECT": str(nowhere)})
    control = run_blender(root / "control", [{"do": "open_file", "filepath": str(base["A"])}, {"do": "controls"},
                                             {"do": "frame", "frame": 1}, {"do": "dump"}])
    return {"base": base, "out": out, "control": control, "nowhere_exists": nowhere.exists(),
            "store_before": store_before, "store_after": snapshot(base["store"])}


def test_a_check_that_could_not_run_is_not_offered_locate(unchecked):
    """Ruling 91: with the core unstartable (no project folder), the Scene is not bound (no edit fields, nothing
    plays); the Open step says neither "did not verify" nor "is missing" and draws no Locate store; the File reference
    panel says the scene could not be checked and why (the project); Locate with the same good store is refused as
    "could not be checked", never as "not the scene store", and changes nothing. The same file with the real project
    is restored (control)."""
    out = unchecked["out"]
    assert not unchecked["nowhere_exists"]
    done(out[0], "File > Open of A")
    panel0, mem0, ctl0, dump0, loc, ctl1, panel1 = out[1:8]
    assert ok(ctl0)["controls"] == NO_FIELDS and not tissue(dump0)["enabled"], "bound although nothing was checked"
    labels = [i["text"] for i in ok(panel0)["panel"]["panels"]["ASRP_PT_asset"]["items"] if i["what"] == "label"]
    assert NOT_VERIFIED_LINE not in labels and MISSING_LINE not in labels, f"the Open step says {labels}"
    assert not offered_in_open_step(panel0), f"Locate is offered: {offered_in_open_step(panel0)}"
    ref_panel = ok(panel0)["panel"]["panels"].get("ASRP_PT_file_reference", {})
    told = squash(" ".join(i["text"] for i in ref_panel.get("items", [])))
    assert ref_panel.get("poll") and "couldnotbechecked" in told and "project" in told, (
        f"the File reference panel does not say the scene could not be checked and why: {told!r}")
    ok(loc)
    assert not loc["finished"], "Locate store ran although the store could not be checked"
    err = squash(loc["error"])
    assert "notthescenestore" not in err and "couldnotbechecked" in err, f"the refusal says {loc['error']!r}"
    assert loc["memory"]["scenes"] == ok(mem0)["memory"]["scenes"], "the refused Locate changed Scene properties"
    assert ok(ctl1)["controls"] == NO_FIELDS and not offered_in_open_step(panel1)
    assert unchecked["store_after"] == unchecked["store_before"]
    control = unchecked["control"]
    done(control[0], "File > Open of A with the real project")
    assert ok(control[1])["controls"] != NO_FIELDS, "control: the Scene is not bound with the real project"
    state = tissue(control[3])
    assert state["enabled"] and state["row2"] == PLAYS, f"control: the saved layer does not play: {state}"


def write_package(folder: Path) -> Path:
    """An old stand-alone package (asrp-playback/1), written with json and struct only, with the fields
    tests/c02_guard_support.py:bundle_package writes: the tissue's four rows, two frames, physics only."""
    folder.mkdir(parents=True)
    pb = {"format": "asrp-playback/1", "units": "mm", "fps": 24.0, "frame_count": len(PHYSICS), "node_ids": None,
          "vertices": REST, "faces": FACES, "face_materials": [0] * len(FACES), "materials": ["tissue"],
          "cache": "playback.pc2", "source": {"feb": "model.feb", "feb_sha256": "0" * 64, "surface": "tissue.obj"}}
    (folder / "playback.pc2").write_bytes(pc2_bytes(PHYSICS))
    (folder / "playback.json").write_bytes(json.dumps(pb, indent=1).encode("utf-8"))
    return folder


def hide_saved_result(base: dict, root: Path) -> list:
    """Move the saved result's run folder and the cache exported from it out of the way (the store stays): at reopen
    the saved selection cannot be shown (ruling 88's kept selection). Returns the moves, to undo them."""
    entry = read_files(root / "r0", [base["A"]])[real(base["A"])]
    [cache] = [c["resolved"] for o in entry["objects"] if o["marks"].get("asrp_object_id") == O_T for c in o["caches"]]
    export = Path(cache).parent
    assert real(export).startswith(real(root)) and real(export) != real(base["run"]), f"SET-UP: export folder {export}"
    moves = [(base["run"].parent, base["run"].parent.with_name("run.away")), (export, export.with_name("export.away"))]
    for src, dst in moves:
        os.rename(src, dst)
    return moves


def undo_moves(moves: list) -> None:
    for src, dst in moves:
        os.rename(dst, src)


PKG_OBJECT, PKG_SURFACE = "bundle.object", "bundle.surface"  # ruling 42: a package's own object and surface ids


@pytest.fixture(scope="module")
def kept_with_package(archive, tmp_path_factory) -> dict:
    """The kept selection (saved result gone at reopen, store fine). Session 1: a package loaded through Advanced >
    Load result; Save; read; reopened. Session 2 (on that saved file): the package loaded and attach_result on it
    (ruling 74); Save; read; reopened."""
    blender_exe()
    root = tmp_path_factory.mktemp("c02_locate_package")
    base = make_base(root / "base", archive)
    package = write_package(root / "pkg")
    a = str(base["A"])
    moves = hide_saved_result(base, root)
    try:
        s1 = run_blender(root / "s1", [
            {"do": "open_file", "filepath": a}, {"do": "frame", "frame": 1}, {"do": "dump"},
            {"do": "load_playback", "directory": str(package), "version": "physics"}, {"do": "save", "how": "save"}])
        r1 = read_files(root / "r1", [base["A"]])
        o1 = run_blender(root / "o1", [{"do": "open_file", "filepath": a}, {"do": "memory"}])
        s2 = run_blender(root / "s2", [
            {"do": "open_file", "filepath": a},
            {"do": "load_playback", "directory": str(package), "version": "physics"},
            {"do": "attach", "results": str(package), "object_id": PKG_OBJECT, "surface_id": PKG_SURFACE,
             "layer": "physics"}, {"do": "save", "how": "save"}])
        r2 = read_files(root / "r2", [base["A"]])
        o2 = run_blender(root / "o2", [{"do": "open_file", "filepath": a}, {"do": "memory"}])
    finally:
        undo_moves(moves)
    return {"base": base, "s1": s1, "r1": r1, "o1": o1, "s2": s2, "r2": r2, "o2": o2}


def test_a_package_does_not_end_the_kept_selection(kept_with_package):
    """Ruling 91 (corrected), rulings 42 and 59: a package shown on its own preview mesh is not part of the Scene's
    binding, so neither Advanced > Load result of a package nor attach_result on it ends a kept selection: each Save
    still writes the original selection, and a new Blender reopening the file holds it."""
    k = kept_with_package
    base, old = k["base"], k["base"]["refs"]["A"]["selection"]
    done(k["s1"][0], "File > Open of A")
    assert not tissue(k["s1"][2])["enabled"], "SET-UP: the saved result still plays although it is gone"
    done(k["s1"][3], "Load result of a package (tickets 010, 011)")
    done(k["s1"][4], "Save")
    assert file_ref(k["r1"][real(base["A"])])["selection"] == old, "Load result of a package ended the kept selection"
    assert mem_ref(ok(k["o1"][1])["memory"])["selection"] == old, "the reopened file lost the kept selection"
    done(k["s2"][1], "Load result of a package")
    done(k["s2"][2], "attach_result on the package (ruling 74)")
    done(k["s2"][3], "Save")
    assert file_ref(k["r2"][real(base["A"])])["selection"] == old, "attach_result on a package ended the kept selection"
    assert mem_ref(ok(k["o2"][1])["memory"])["selection"] == old, "the reopened file lost the kept selection"


FINAL_2 = [REST, [[0.0, -0.0, 3.5], [2.0, 0.0, 4.5], [1.0, 1.0, 7.0], [1.0, 2.0, 6.5]]]  # another run: row 2 at z = 7


@pytest.fixture(scope="module")
def kept_then_run(archive, tmp_path_factory) -> dict:
    """The kept selection, then another valid run of the same scene (the run copied, its final layer other values,
    resealed) attached to the tissue; Save; read."""
    blender_exe()
    root = tmp_path_factory.mktemp("c02_locate_run2")
    base = make_base(root / "base", archive)
    run2 = root / "base" / "run2" / base["run"].name
    shutil.copytree(base["run"], run2)
    set_layer(run2, "final", FINAL_2)
    reseal(run2)
    a = str(base["A"])
    moves = hide_saved_result(base, root)
    try:
        s1 = run_blender(root / "s1", [
            {"do": "open_file", "filepath": a},
            {"do": "attach", "results": str(run2), "object_id": O_T, "surface_id": F_T, "layer": LAYER},
            {"do": "frame", "frame": 1}, {"do": "dump"}, {"do": "save", "how": "save"}])
        r1 = read_files(root / "r1", [base["A"]])
    finally:
        undo_moves(moves)
    return {"base": base, "run2": run2, "s1": s1, "r1": r1}


def test_a_run_attached_to_the_tissue_replaces_the_kept_selection(kept_then_run):
    """Ruling 91 (corrected): attaching another run's result to the tissue ends the kept selection: Save writes the
    new run's selection (its results hint leads to that run, its digest differs), not the original."""
    k = kept_then_run
    base, old = k["base"], k["base"]["refs"]["A"]["selection"]
    done(k["s1"][0], "File > Open of A")
    done(k["s1"][1], "attach_result of another run (ticket 010)")
    assert tissue(k["s1"][3])["row2"] == [f32(x) for x in FINAL_2[1][2]], "SET-UP: the other run does not play"
    done(k["s1"][4], "Save")
    sel = file_ref(k["r1"][real(base["A"])])["selection"]
    assert isinstance(sel, dict) and sel["results_sha256"] != old["results_sha256"], f"Save wrote {sel}"
    assert resolve_hint(sel["results_hint"], base["A"]) in {real(k["run2"]), real(k["run2"] / "results.json")}, sel
